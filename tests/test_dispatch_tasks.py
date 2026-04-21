"""
tests/test_dispatch_tasks.py — unit tests for workers/dispatch_tasks.py.

Isolated from real infrastructure:
- DB helpers are patched at workers.dispatch_tasks.* (where the names are
  bound after the top-level imports) — patch where the name is used, not
  where it is defined.
- get_direct_connection() is patched to return a mock asyncpg.Connection
  (not a pool) so the conn.fetchrow / conn.execute / conn.close pattern works.
- Outbound HTTP is intercepted by respx (no real POSTs).
- get_settings() is patched per-test to control DISPATCH_ENABLED.

Run from project root:
    PYTHONPATH=backend python -m pytest tests/test_dispatch_tasks.py -v
"""
from __future__ import annotations

import hashlib
import hmac as hmac_lib
import os
import sys
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
import respx
from httpx import Response as HttpxResponse

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

from workers.dispatch_tasks import (
    AUTO_DEACTIVATE_THRESHOLD,
    RETRY_COUNTDOWNS,
    _build_payload,
    _do_deliver,
    _fan_out,
    _serialize_payload,
    _sign,
)

# ── Shared test data ─────────────────────────────────────────────────────────

FAKE_SECRET = "deadbeef" * 8          # 64-char hex = 32 bytes
SUB_ID = uuid4()
EVENT_ID = uuid4()
SUB_URL = "https://subscriber.example.com/hook"

SHOCK_EVENT = {
    "event_id": EVENT_ID,
    "timestamp": datetime(2026, 4, 11, 12, 0, 0, tzinfo=timezone.utc),
    "asset_symbol": "GM",
    "z_score": -2.1,
    "direction": "down",
    "source_url": "https://benzinga.com/article/123",
}

SUB_ROW = {
    "id": SUB_ID,
    "url": SUB_URL,
    "hmac_secret": FAKE_SECRET,
    "active": True,
}

SENTIMENT = {
    "w_t": -1.4,
    "confidence": 0.91,
    "model_used": "finbert",
    "source_type": "news",
}


# ── Mock self for bound Celery tasks ─────────────────────────────────────────


class _RetryException(Exception):
    def __init__(self, countdown=None):
        self.countdown = countdown
        super().__init__(f"retry requested (countdown={countdown})")


def _make_self(retries: int = 0):
    m = MagicMock()
    m.request.retries = retries

    def _retry(exc=None, countdown=None, **kwargs):
        raise _RetryException(countdown=countdown)

    m.retry.side_effect = _retry
    return m


# ── Connection mock that returns SUB_ROW from fetchrow ────────────────────────


def _conn_returning(row):
    """
    Return an AsyncMock that, when awaited, yields a mock asyncpg Connection
    whose fetchrow() returns `row`.  Mimics get_direct_connection().
    """
    conn = AsyncMock()
    conn.fetchrow = AsyncMock(return_value=row)
    conn.fetch = AsyncMock(return_value=[])
    conn.execute = AsyncMock(return_value="UPDATE 1")
    conn.close = AsyncMock()
    return AsyncMock(return_value=conn)


# ── Base patch context for _do_deliver ───────────────────────────────────────


def _base_patches(
    *,
    sub_row=None,
    shock_event=None,
    sentiment=None,
    vix=None,
    dispatch_enabled=True,
    insert_delivery=None,
    insert_failed=None,
    update_ts=None,
    inc_fail=None,
    deactivate=None,
):
    """Return a dict of {patch_target: mock} for use in each test."""
    if sub_row is None:
        sub_row = SUB_ROW
    if shock_event is None:
        shock_event = SHOCK_EVENT

    settings_mock = MagicMock()
    settings_mock.dispatch_enabled = dispatch_enabled

    return {
        "workers.dispatch_tasks.get_shock_event":                     AsyncMock(return_value=shock_event),
        "workers.dispatch_tasks.get_active_subscriptions_for_symbol": AsyncMock(return_value=[sub_row]),
        "workers.dispatch_tasks.insert_delivery":        insert_delivery or AsyncMock(),
        "workers.dispatch_tasks.insert_failed_delivery": insert_failed or AsyncMock(),
        "workers.dispatch_tasks.update_last_delivery_at": update_ts or AsyncMock(),
        "workers.dispatch_tasks.increment_failures":     inc_fail or AsyncMock(return_value=1),
        "workers.dispatch_tasks.deactivate_subscription": deactivate or AsyncMock(return_value=True),
        "workers.dispatch_tasks.get_direct_connection":   _conn_returning(sub_row),
        "workers.dispatch_tasks._load_sentiment_score":  AsyncMock(return_value=sentiment),
        "workers.dispatch_tasks._load_vix_at_ts":        AsyncMock(return_value=vix),
        "workers.dispatch_tasks.get_settings":            MagicMock(return_value=settings_mock),
    }


async def _call_do_deliver(patches: dict, self_mock=None, sub_id=None, event_id=None):
    """Apply patches and call _do_deliver."""
    if self_mock is None:
        self_mock = _make_self(retries=0)
    if sub_id is None:
        sub_id = SUB_ID
    if event_id is None:
        event_id = EVENT_ID

    with _apply_patches(patches):
        await _do_deliver(
            self=self_mock,
            shock_event_id=str(event_id),
            subscription_id=str(sub_id),
            attempt=self_mock.request.retries + 1,
        )


from contextlib import contextmanager


@contextmanager
def _apply_patches(patches: dict):
    """Context manager that applies all patches in `patches` simultaneously."""
    with patch.multiple("", **{k: v for k, v in patches.items()}, create=True):
        yield


# simpler approach — just stack individual patches
from unittest.mock import patch as _patch


@contextmanager
def _multi_patch(patches: dict):
    stack = list(patches.items())

    def _enter(remaining, ctx_managers):
        if not remaining:
            yield ctx_managers
            return
        target, mock = remaining[0]
        with _patch(target, mock):
            yield from _enter(remaining[1:], ctx_managers + [mock])

    yield from _enter(stack, [])


# ── Tests ────────────────────────────────────────────────────────────────────


# ── 1. Happy path: 2xx → delivered + last_delivery_at updated ─────────────────

@pytest.mark.asyncio
@respx.mock
async def test_happy_path_delivered():
    respx.post(SUB_URL).mock(return_value=HttpxResponse(200))
    insert_del = AsyncMock()
    update_ts = AsyncMock()
    self_mock = _make_self(retries=0)

    with (
        patch("workers.dispatch_tasks.get_shock_event", AsyncMock(return_value=SHOCK_EVENT)),
        patch("workers.dispatch_tasks.insert_delivery", insert_del),
        patch("workers.dispatch_tasks.insert_failed_delivery", AsyncMock()),
        patch("workers.dispatch_tasks.update_last_delivery_at", update_ts),
        patch("workers.dispatch_tasks.increment_failures", AsyncMock(return_value=1)),
        patch("workers.dispatch_tasks.deactivate_subscription", AsyncMock(return_value=True)),
        patch("workers.dispatch_tasks.get_direct_connection", _conn_returning(SUB_ROW)),
        patch("workers.dispatch_tasks._load_sentiment_score", AsyncMock(return_value=SENTIMENT)),
        patch("workers.dispatch_tasks._load_vix_at_ts", AsyncMock(return_value=None)),
        patch("workers.dispatch_tasks.get_settings", return_value=MagicMock(dispatch_enabled=True)),
    ):
        await _do_deliver(
            self=self_mock,
            shock_event_id=str(EVENT_ID),
            subscription_id=str(SUB_ID),
            attempt=1,
        )

    insert_del.assert_awaited_once()
    assert insert_del.await_args.kwargs["status"] == "delivered"
    assert insert_del.await_args.kwargs["http_code"] == 200
    assert insert_del.await_args.kwargs["attempt"] == 1
    update_ts.assert_awaited_once()


# ── 2. No matching subscriptions: fan-out exits silently ──────────────────────

@pytest.mark.asyncio
async def test_no_matching_subscriptions():
    insert_del = AsyncMock()
    with (
        patch("workers.dispatch_tasks.get_direct_connection", _conn_returning(None)),
        patch("workers.dispatch_tasks.get_shock_event", AsyncMock(return_value=SHOCK_EVENT)),
        patch("workers.dispatch_tasks.get_active_subscriptions_for_symbol", AsyncMock(return_value=[])),
        patch("workers.dispatch_tasks.insert_delivery", insert_del),
    ):
        await _fan_out(str(EVENT_ID))

    insert_del.assert_not_awaited()


# ── 3. 5xx on attempt 1 → retry scheduled at 60s ─────────────────────────────

@pytest.mark.asyncio
@respx.mock
async def test_5xx_schedules_retry_at_60s():
    respx.post(SUB_URL).mock(return_value=HttpxResponse(503))
    self_mock = _make_self(retries=0)

    with pytest.raises(_RetryException) as exc_info:
        with (
            patch("workers.dispatch_tasks.get_shock_event", AsyncMock(return_value=SHOCK_EVENT)),
            patch("workers.dispatch_tasks.insert_delivery", AsyncMock()),
            patch("workers.dispatch_tasks.insert_failed_delivery", AsyncMock()),
            patch("workers.dispatch_tasks.update_last_delivery_at", AsyncMock()),
            patch("workers.dispatch_tasks.increment_failures", AsyncMock(return_value=1)),
            patch("workers.dispatch_tasks.deactivate_subscription", AsyncMock(return_value=True)),
            patch("workers.dispatch_tasks.get_direct_connection", _conn_returning(SUB_ROW)),
            patch("workers.dispatch_tasks._load_sentiment_score", AsyncMock(return_value=None)),
            patch("workers.dispatch_tasks._load_vix_at_ts", AsyncMock(return_value=None)),
            patch("workers.dispatch_tasks.get_settings", return_value=MagicMock(dispatch_enabled=True)),
        ):
            await _do_deliver(
                self=self_mock,
                shock_event_id=str(EVENT_ID),
                subscription_id=str(SUB_ID),
                attempt=1,
            )

    assert exc_info.value.countdown == RETRY_COUNTDOWNS[0]  # 60


# ── 4. 3× 5xx → dead-lettered + failed_delivery written ──────────────────────

@pytest.mark.asyncio
@respx.mock
async def test_max_retries_dead_letters():
    respx.post(SUB_URL).mock(return_value=HttpxResponse(500))
    self_mock = _make_self(retries=3)   # budget exhausted
    insert_del = AsyncMock()
    insert_fail = AsyncMock()
    inc_fail = AsyncMock(return_value=1)

    with (
        patch("workers.dispatch_tasks.get_shock_event", AsyncMock(return_value=SHOCK_EVENT)),
        patch("workers.dispatch_tasks.insert_delivery", insert_del),
        patch("workers.dispatch_tasks.insert_failed_delivery", insert_fail),
        patch("workers.dispatch_tasks.update_last_delivery_at", AsyncMock()),
        patch("workers.dispatch_tasks.increment_failures", inc_fail),
        patch("workers.dispatch_tasks.deactivate_subscription", AsyncMock(return_value=True)),
        patch("workers.dispatch_tasks.get_direct_connection", _conn_returning(SUB_ROW)),
        patch("workers.dispatch_tasks._load_sentiment_score", AsyncMock(return_value=None)),
        patch("workers.dispatch_tasks._load_vix_at_ts", AsyncMock(return_value=None)),
        patch("workers.dispatch_tasks.get_settings", return_value=MagicMock(dispatch_enabled=True)),
    ):
        await _do_deliver(
            self=self_mock,
            shock_event_id=str(EVENT_ID),
            subscription_id=str(SUB_ID),
            attempt=4,
        )

    insert_fail.assert_awaited_once()
    inc_fail.assert_awaited_once()
    insert_del.assert_awaited_once()
    assert insert_del.await_args.kwargs["status"] == "dead_lettered"


# ── 5. 5 consecutive dead-letters → subscription deactivated ─────────────────

@pytest.mark.asyncio
@respx.mock
async def test_5_dead_letters_deactivates_subscription():
    respx.post(SUB_URL).mock(return_value=HttpxResponse(500))
    self_mock = _make_self(retries=3)
    deactivate = AsyncMock(return_value=True)
    # increment_failures returns AUTO_DEACTIVATE_THRESHOLD → triggers deactivation
    inc_fail = AsyncMock(return_value=AUTO_DEACTIVATE_THRESHOLD)

    with (
        patch("workers.dispatch_tasks.get_shock_event", AsyncMock(return_value=SHOCK_EVENT)),
        patch("workers.dispatch_tasks.insert_delivery", AsyncMock()),
        patch("workers.dispatch_tasks.insert_failed_delivery", AsyncMock()),
        patch("workers.dispatch_tasks.update_last_delivery_at", AsyncMock()),
        patch("workers.dispatch_tasks.increment_failures", inc_fail),
        patch("workers.dispatch_tasks.deactivate_subscription", deactivate),
        patch("workers.dispatch_tasks.get_direct_connection", _conn_returning(SUB_ROW)),
        patch("workers.dispatch_tasks._load_sentiment_score", AsyncMock(return_value=None)),
        patch("workers.dispatch_tasks._load_vix_at_ts", AsyncMock(return_value=None)),
        patch("workers.dispatch_tasks.get_settings", return_value=MagicMock(dispatch_enabled=True)),
    ):
        await _do_deliver(
            self=self_mock,
            shock_event_id=str(EVENT_ID),
            subscription_id=str(SUB_ID),
            attempt=4,
        )

    deactivate.assert_awaited_once()


# ── 6. 4xx (non-429) → no retry, failed row with http_code ───────────────────

@pytest.mark.asyncio
@respx.mock
async def test_4xx_no_retry_failed_row():
    respx.post(SUB_URL).mock(return_value=HttpxResponse(400))
    self_mock = _make_self(retries=0)
    insert_del = AsyncMock()

    # Should NOT raise _RetryException
    with (
        patch("workers.dispatch_tasks.get_shock_event", AsyncMock(return_value=SHOCK_EVENT)),
        patch("workers.dispatch_tasks.insert_delivery", insert_del),
        patch("workers.dispatch_tasks.insert_failed_delivery", AsyncMock()),
        patch("workers.dispatch_tasks.update_last_delivery_at", AsyncMock()),
        patch("workers.dispatch_tasks.increment_failures", AsyncMock(return_value=1)),
        patch("workers.dispatch_tasks.deactivate_subscription", AsyncMock(return_value=True)),
        patch("workers.dispatch_tasks.get_direct_connection", _conn_returning(SUB_ROW)),
        patch("workers.dispatch_tasks._load_sentiment_score", AsyncMock(return_value=None)),
        patch("workers.dispatch_tasks._load_vix_at_ts", AsyncMock(return_value=None)),
        patch("workers.dispatch_tasks.get_settings", return_value=MagicMock(dispatch_enabled=True)),
    ):
        await _do_deliver(
            self=self_mock,
            shock_event_id=str(EVENT_ID),
            subscription_id=str(SUB_ID),
            attempt=1,
        )

    self_mock.retry.assert_not_called()
    insert_del.assert_awaited_once()
    assert insert_del.await_args.kwargs["status"] == "failed"
    assert insert_del.await_args.kwargs["http_code"] == 400


# ── 7. DISPATCH_ENABLED=False → no HTTP call, dry_run row written ─────────────

@pytest.mark.asyncio
@respx.mock
async def test_dispatch_disabled_dry_run():
    # No routes registered — any real HTTP call would raise
    insert_del = AsyncMock()
    self_mock = _make_self(retries=0)

    with (
        patch("workers.dispatch_tasks.get_shock_event", AsyncMock(return_value=SHOCK_EVENT)),
        patch("workers.dispatch_tasks.insert_delivery", insert_del),
        patch("workers.dispatch_tasks.insert_failed_delivery", AsyncMock()),
        patch("workers.dispatch_tasks.update_last_delivery_at", AsyncMock()),
        patch("workers.dispatch_tasks.increment_failures", AsyncMock(return_value=1)),
        patch("workers.dispatch_tasks.deactivate_subscription", AsyncMock(return_value=True)),
        patch("workers.dispatch_tasks.get_direct_connection", _conn_returning(SUB_ROW)),
        patch("workers.dispatch_tasks._load_sentiment_score", AsyncMock(return_value=SENTIMENT)),
        patch("workers.dispatch_tasks._load_vix_at_ts", AsyncMock(return_value=None)),
        patch("workers.dispatch_tasks.get_settings", return_value=MagicMock(dispatch_enabled=False)),
    ):
        await _do_deliver(
            self=self_mock,
            shock_event_id=str(EVENT_ID),
            subscription_id=str(SUB_ID),
            attempt=1,
        )

    # No HTTP request should have fired
    assert len(respx.calls) == 0
    insert_del.assert_awaited_once()
    assert insert_del.await_args.kwargs["status"] == "dry_run"
    assert insert_del.await_args.kwargs["http_code"] is None


# ── 8. HMAC signature header matches expected digest ─────────────────────────

@pytest.mark.asyncio
@respx.mock
async def test_hmac_signature_header_matches():
    captured: dict = {}

    def _capture(request):
        captured["headers"] = dict(request.headers)
        captured["body"] = bytes(request.content)
        return HttpxResponse(200)

    respx.post(SUB_URL).mock(side_effect=_capture)
    self_mock = _make_self(retries=0)

    with (
        patch("workers.dispatch_tasks.get_shock_event", AsyncMock(return_value=SHOCK_EVENT)),
        patch("workers.dispatch_tasks.insert_delivery", AsyncMock()),
        patch("workers.dispatch_tasks.insert_failed_delivery", AsyncMock()),
        patch("workers.dispatch_tasks.update_last_delivery_at", AsyncMock()),
        patch("workers.dispatch_tasks.increment_failures", AsyncMock(return_value=1)),
        patch("workers.dispatch_tasks.deactivate_subscription", AsyncMock(return_value=True)),
        patch("workers.dispatch_tasks.get_direct_connection", _conn_returning(SUB_ROW)),
        patch("workers.dispatch_tasks._load_sentiment_score", AsyncMock(return_value=SENTIMENT)),
        patch("workers.dispatch_tasks._load_vix_at_ts", AsyncMock(return_value=None)),
        patch("workers.dispatch_tasks.get_settings", return_value=MagicMock(dispatch_enabled=True)),
    ):
        await _do_deliver(
            self=self_mock,
            shock_event_id=str(EVENT_ID),
            subscription_id=str(SUB_ID),
            attempt=1,
        )

    assert "x-senticast-signature" in captured["headers"]
    received_sig = captured["headers"]["x-senticast-signature"]
    expected_sig = _sign(captured["body"], FAKE_SECRET)
    assert hmac_lib.compare_digest(expected_sig, received_sig)


# ── 9. Payload serialisation is deterministic ─────────────────────────────────

def test_payload_serialisation_is_deterministic():
    payload = _build_payload(SHOCK_EVENT, SENTIMENT, vix_at_ts=18.5)
    b1 = _serialize_payload(payload)
    b2 = _serialize_payload(payload)
    assert b1 == b2
    # Compact format — no spaces
    assert b" " not in b1


# ── 10. Entity fallback to asset_symbol when not in sentiment row ─────────────

def test_entity_fallback_to_asset_symbol():
    payload = _build_payload(SHOCK_EVENT, sentiment_score=None, vix_at_ts=None)
    assert payload["entity"] == "GM"

    payload_with_entity = _build_payload(
        SHOCK_EVENT,
        sentiment_score={**SENTIMENT, "entity": "Mary Barra"},
        vix_at_ts=None,
    )
    assert payload_with_entity["entity"] == "Mary Barra"
