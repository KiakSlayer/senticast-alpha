"""
tests/test_api_alerts.py — unit tests for POST/DELETE/GET /v1/alerts/*.

Isolated from real infrastructure:
- Redis is replaced with fakeredis.aioredis.FakeRedis (for the rate limiter).
- TimescaleDB persistence is stubbed by patching the db.alerts helpers that
  api.routes.alerts imports at module load.

Run from project root:
    PYTHONPATH=backend python -m pytest tests/test_api_alerts.py -v
"""
from __future__ import annotations

import hashlib
import os
import sys
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from fakeredis import aioredis as fake_aioredis
from httpx import ASGITransport, AsyncClient

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

from api import deps as api_deps  # noqa: E402


# ── Fixtures ────────────────────────────────────────────────────────────────


@pytest_asyncio.fixture
async def fake_redis():
    """Fresh fakeredis per test so the rate limiter starts clean."""
    client = fake_aioredis.FakeRedis(decode_responses=True)
    api_deps.set_redis_for_tests(client)
    try:
        yield client
    finally:
        await client.aclose()
        api_deps._redis = None


@pytest_asyncio.fixture
async def app_client(fake_redis):
    """Minimal FastAPI app that bypasses lifespan startup."""
    from fastapi import FastAPI

    from api.routes import alerts

    app = FastAPI()
    app.include_router(alerts.router, prefix="/v1")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


def _sub_row(
    *,
    sub_id: UUID | None = None,
    url: str = "https://example.com/hook",
    asset_symbols: list[str] | None = None,
    name: str | None = "test",
    active: bool = True,
) -> dict:
    return {
        "id": sub_id or uuid4(),
        "url": url,
        "asset_symbols": asset_symbols or ["GM", "F"],
        "name": name,
        "created_at": datetime.now(timezone.utc),
        "active": active,
    }


# ── POST /v1/alerts/subscribe ───────────────────────────────────────────────


@pytest.mark.asyncio
async def test_post_subscribe_happy_path(app_client):
    captured: dict = {}

    async def _fake_insert(**kwargs):
        # Capture what the route tried to persist so the test can verify
        # that the plaintext secret never reaches the DB layer.
        captured.update(kwargs)
        return _sub_row(
            url=kwargs["url"],
            asset_symbols=kwargs["asset_symbols"],
            name=kwargs.get("name"),
        )

    with patch("api.routes.alerts.insert_subscription", side_effect=_fake_insert):
        r = await app_client.post(
            "/v1/alerts/subscribe",
            json={
                "url": "https://example.com/hook",
                "asset_symbols": ["GM", "BTC"],
                "name": "test-sub",
            },
        )

    assert r.status_code == 201
    body = r.json()
    assert "hmac_secret" in body
    secret = body["hmac_secret"]
    assert isinstance(secret, str) and len(secret) == 64  # 32 bytes hex
    assert body["asset_symbols"] == ["GM", "BTC"]
    assert body["url"] == "https://example.com/hook"
    assert body["active"] is True
    assert UUID(body["id"])  # parseable UUID
    assert body["created_at"] is not None

    # The DB layer must have received a SHA-256 hash, never the plaintext.
    assert "hmac_secret_hash" in captured
    assert captured["hmac_secret_hash"] != secret
    assert captured["hmac_secret_hash"] == hashlib.sha256(secret.encode()).hexdigest()
    # Defensive: the plaintext key must not appear in the insert kwargs at all.
    assert "hmac_secret" not in captured


@pytest.mark.asyncio
async def test_post_subscribe_http_url_rejected(app_client):
    with patch("api.routes.alerts.insert_subscription", AsyncMock()) as mock_insert:
        r = await app_client.post(
            "/v1/alerts/subscribe",
            json={"url": "http://example.com/hook", "asset_symbols": ["GM"]},
        )
    assert r.status_code == 422
    mock_insert.assert_not_called()


@pytest.mark.asyncio
async def test_post_subscribe_invalid_symbol_rejected(app_client):
    with patch("api.routes.alerts.insert_subscription", AsyncMock()) as mock_insert:
        r = await app_client.post(
            "/v1/alerts/subscribe",
            json={"url": "https://example.com/hook", "asset_symbols": ["XYZ"]},
        )
    assert r.status_code == 422
    mock_insert.assert_not_called()


@pytest.mark.asyncio
async def test_post_subscribe_empty_symbols_rejected(app_client):
    with patch("api.routes.alerts.insert_subscription", AsyncMock()) as mock_insert:
        r = await app_client.post(
            "/v1/alerts/subscribe",
            json={"url": "https://example.com/hook", "asset_symbols": []},
        )
    assert r.status_code == 422
    mock_insert.assert_not_called()


# ── DELETE /v1/alerts/subscribe/{id} ────────────────────────────────────────


@pytest.mark.asyncio
async def test_delete_subscribe_happy_path(app_client):
    sub_id = uuid4()
    deactivated: dict = {}

    async def _fake_deactivate(subscription_id):
        deactivated["id"] = subscription_id
        deactivated["active"] = False
        return True

    with patch(
        "api.routes.alerts.deactivate_subscription", side_effect=_fake_deactivate
    ):
        r = await app_client.delete(f"/v1/alerts/subscribe/{sub_id}")

    assert r.status_code == 204
    assert r.content == b""
    assert deactivated["id"] == sub_id
    assert deactivated["active"] is False


@pytest.mark.asyncio
async def test_delete_subscribe_unknown_id_returns_404(app_client):
    with patch(
        "api.routes.alerts.deactivate_subscription",
        AsyncMock(return_value=False),
    ):
        r = await app_client.delete(f"/v1/alerts/subscribe/{uuid4()}")
    assert r.status_code == 404


# ── GET /v1/alerts/{id}/deliveries ──────────────────────────────────────────


def _delivery_row(idx: int) -> dict:
    return {
        "id": uuid4(),
        "event_id": uuid4(),
        "status": "delivered",
        "http_code": 200,
        "attempt": 1,
        "ts": datetime.now(timezone.utc),
    }


@pytest.mark.asyncio
async def test_get_deliveries_happy_path(app_client):
    sub_id = uuid4()
    rows = [_delivery_row(i) for i in range(50)]

    with patch(
        "api.routes.alerts.get_subscription",
        AsyncMock(return_value=_sub_row(sub_id=sub_id)),
    ), patch(
        "api.routes.alerts.get_recent_deliveries",
        AsyncMock(return_value=rows),
    ) as mock_recent:
        r = await app_client.get(f"/v1/alerts/{sub_id}/deliveries")

    assert r.status_code == 200
    body = r.json()
    assert body["subscription_id"] == str(sub_id)
    assert len(body["deliveries"]) == 50
    first = body["deliveries"][0]
    assert set(first.keys()) == {"id", "event_id", "status", "http_code", "attempt", "ts"}
    assert first["status"] == "delivered"
    assert first["http_code"] == 200
    # Route must request at most 50 rows from the DB layer.
    assert mock_recent.await_args.kwargs.get("limit") == 50 or mock_recent.await_args.args[-1] == 50


@pytest.mark.asyncio
async def test_get_deliveries_unknown_id_returns_404(app_client):
    with patch(
        "api.routes.alerts.get_subscription", AsyncMock(return_value=None)
    ), patch(
        "api.routes.alerts.get_recent_deliveries", AsyncMock()
    ) as mock_recent:
        r = await app_client.get(f"/v1/alerts/{uuid4()}/deliveries")
    assert r.status_code == 404
    mock_recent.assert_not_called()
