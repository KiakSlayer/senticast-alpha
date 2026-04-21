"""
workers/dispatch_tasks.py — Outbound webhook dispatcher.

Two-task fan-out architecture:
  dispatch_shock_alert  — loads shock_event + active subscriptions, enqueues
                          one _deliver_one task per subscriber.
  _deliver_one          — builds signed payload, POSTs to subscriber URL,
                          logs delivery row, handles retry + dead-letter.

DISPATCH_ENABLED guard is inside _deliver_one so the full signing path
runs in dry-run mode and can be validated before go-live. (CLAUDE.md rule 8)

Concurrency model: Celery prefork (default). asyncio.run() is safe in sync
tasks under prefork because each worker process has its own event loop.
Each task wraps its async work in a single asyncio.run() call per invocation.

DB connections: Celery tasks use get_direct_connection() (one connection per
asyncio.run() call) instead of get_pool(). The global asyncpg pool is bound
to the FastAPI event loop; reusing it across asyncio.run() boundaries causes
InterfaceError. Each top-level async function (_fan_out, _do_deliver) opens
one direct connection and closes it in a finally block.

RULE: sentiment extracted relative to named entity only — never ticker symbol
broadly. (CLAUDE.md rule 1) — enforced upstream; dispatcher reads only what
the scoring pipeline has already written.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import time
from datetime import datetime, timezone
from typing import Any, Optional
from uuid import UUID

import httpx
from celery import group

from config import get_settings
from workers.celery_app import celery_app
from features.regime import get_shock_threshold
from db.timescale import get_direct_connection
from db.alerts import get_shock_event, get_active_subscriptions_for_symbol
from db.alerts import (
    deactivate_subscription,
    increment_failures,
    insert_delivery,
    insert_failed_delivery,
    update_last_delivery_at,
)

logger = logging.getLogger(__name__)

# ── Constants ────────────────────────────────────────────────────────────────

HTTP_TIMEOUT_SECONDS: float = 5.0      # hard timeout for subscriber POST
AUTO_DEACTIVATE_THRESHOLD: int = 5     # consecutive dead-letters → deactivate

# Retry countdown schedule: attempt 1→2: 60s, 2→3: 5 min, 3→4: 30 min.
# Index = self.request.retries (0-based) at the time the retry is scheduled.
RETRY_COUNTDOWNS: list[int] = [60, 300, 1800]


# ── Signing contract ─────────────────────────────────────────────────────────
#
# SIGNING CONTRACT — DO NOT CHANGE WITHOUT VERSIONING.
# 1. Payload serialised with json.dumps(payload, sort_keys=True, separators=(',', ':'))
#    sort_keys=True and compact separators are REQUIRED for deterministic byte output.
#    Any drift here breaks every subscriber's verification.
# 2. HMAC-SHA256 computed over the UTF-8 encoded body bytes.
# 3. Hex digest sent in X-Senticast-Signature header.
# 4. Subscriber verifies: hmac.compare_digest(expected_sig, received_sig)
#    using their stored copy of hmac_secret.
#
# schema_version="v1" in the payload body signals this contract version.
# Bump to "v2" when any breaking change is made.


def _serialize_payload(payload: dict) -> bytes:
    """
    Deterministic JSON serialisation for HMAC signing.
    sort_keys and compact separators are part of the v1 signing contract.
    """
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")


def _sign(body_bytes: bytes, hmac_secret: str) -> str:
    """Return HMAC-SHA256 hex digest of body_bytes using hmac_secret."""
    return hmac.new(
        hmac_secret.encode("utf-8"),
        body_bytes,
        hashlib.sha256,
    ).hexdigest()


# ── Payload builder ──────────────────────────────────────────────────────────


def _build_payload(
    shock_event: dict,
    sentiment_score: Optional[dict],
    vix_at_ts: Optional[float],
    z_threshold_used: Optional[float] = None,
) -> dict:
    """
    Build the v1 webhook payload.

    Fields sourced from shock_events are always present.
    Fields from sentiment_scores are best-effort (null when missing).
    Fields from ohlcv_prices (VIX) are best-effort (null when missing).
    """
    entity = (sentiment_score or {}).get("entity") or shock_event["asset_symbol"]
    # TODO Phase 1.1: entity resolver — replace fallback with CEO name from alias map.
    # For now, asset_symbol is used when entity is not present in sentiment_scores.

    ts = shock_event["timestamp"]
    if isinstance(ts, datetime) and ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)

    raw_source_url = shock_event.get("source_url", "")
    source_body = (sentiment_score or {}).get("body", "") or ""
    source_excerpt = source_body[:200] if source_body else None

    propagation_from = None
    if (sentiment_score or {}).get("source_type") == "propagated":
        propagation_from = (sentiment_score or {}).get("propagation_from")

    return {
        "schema_version": "v1",
        "signature_algo": "HMAC-SHA256",
        "event_id": str(shock_event["event_id"]),
        "asset_symbol": shock_event["asset_symbol"],
        "entity": entity,
        "s_surprise": shock_event["z_score"],
        "z_threshold_used": z_threshold_used,
        "w_t": (sentiment_score or {}).get("w_t"),
        "direction": shock_event["direction"],
        "confidence": (sentiment_score or {}).get("confidence"),
        "model_used": (sentiment_score or {}).get("model_used"),
        "vix_at_ts": vix_at_ts,
        "source_url": raw_source_url,
        "source_excerpt": source_excerpt,
        "source_type": (sentiment_score or {}).get("source_type"),
        "propagation_from": propagation_from,
        "timestamp_utc": ts.isoformat() if isinstance(ts, datetime) else str(ts),
    }


# ── Async DB enrichment helpers ──────────────────────────────────────────────


async def _load_sentiment_score(source_url: str, conn) -> Optional[dict]:
    """Best-effort: fetch the sentiment_scores row whose source_url matches."""
    try:
        row = await conn.fetchrow(
            """
            SELECT w_t, confidence, model_used, source_type
            FROM sentiment_scores
            WHERE source_url = $1
            ORDER BY timestamp DESC
            LIMIT 1
            """,
            source_url,
        )
        return dict(row) if row else None
    except Exception:
        logger.warning("_load_sentiment_score failed for url=%s", source_url, exc_info=True)
        return None


async def _load_vix_at_ts(ts: datetime, conn) -> Optional[float]:
    """Best-effort: nearest VIX bar at or before the shock timestamp."""
    try:
        row = await conn.fetchrow(
            """
            SELECT close FROM ohlcv_prices
            WHERE asset_symbol = 'VIX' AND timestamp <= $1
            ORDER BY timestamp DESC
            LIMIT 1
            """,
            ts,
        )
        return float(row["close"]) if row else None
    except Exception:
        logger.warning("_load_vix_at_ts failed for ts=%s", ts, exc_info=True)
        return None


# ── Celery tasks ─────────────────────────────────────────────────────────────


@celery_app.task(
    name="workers.dispatch_tasks.dispatch_shock_alert",
    bind=True,
    ignore_result=True,
)
def dispatch_shock_alert(self, shock_event_id: str) -> None:
    """
    Fan-out dispatcher: load shock_event, query active subscriptions, enqueue
    one _deliver_one task per subscriber.

    Each subscriber's retry budget is independent — a single bad endpoint
    cannot block or double-deliver to other subscribers.
    """
    asyncio.run(_fan_out(shock_event_id))


async def _fan_out(shock_event_id: str) -> None:
    conn = await get_direct_connection()
    try:
        event_id = UUID(shock_event_id)
        shock_event = await get_shock_event(event_id, conn=conn)
        if shock_event is None:
            logger.error(
                "dispatch_shock_alert: shock_event not found | event_id=%s",
                shock_event_id,
            )
            return

        asset_symbol = shock_event["asset_symbol"]
        subscriptions = await get_active_subscriptions_for_symbol(asset_symbol, conn=conn)

        if not subscriptions:
            logger.info(
                "dispatch_shock_alert: no active subscriptions for %s | event_id=%s",
                asset_symbol,
                shock_event_id,
            )
            return

        logger.info(
            "dispatch_shock_alert: fanning out to %d subscribers | event_id=%s symbol=%s",
            len(subscriptions),
            shock_event_id,
            asset_symbol,
        )

        tasks = group(
            _deliver_one.s(shock_event_id, str(sub["id"]))
            for sub in subscriptions
        )
        tasks.apply_async()
    finally:
        await conn.close()


@celery_app.task(
    name="workers.dispatch_tasks._deliver_one",
    bind=True,
    max_retries=3,
    ignore_result=True,
)
def _deliver_one(self, shock_event_id: str, subscription_id: str) -> None:
    """
    Deliver a signed webhook POST to a single subscriber.

    Retry schedule (RETRY_COUNTDOWNS): 60s, 300s, 1800s.
    After max_retries exhausted: dead-letter to failed_deliveries,
    increment failures_count, auto-deactivate subscription at 5 failures.
    """
    attempt = self.request.retries + 1  # 1-indexed
    try:
        asyncio.run(_do_deliver(
            self=self,
            shock_event_id=shock_event_id,
            subscription_id=subscription_id,
            attempt=attempt,
        ))
    except Exception as exc:
        # Retriable failures are re-raised as self.retry() inside _do_deliver.
        # Anything reaching here is unexpected — log and surface.
        logger.exception(
            "_deliver_one unhandled exception | event=%s sub=%s attempt=%d",
            shock_event_id,
            subscription_id,
            attempt,
        )
        raise


async def _do_deliver(
    *,
    self,
    shock_event_id: str,
    subscription_id: str,
    attempt: int,
) -> None:


    event_id = UUID(shock_event_id)
    sub_id = UUID(subscription_id)
    settings = get_settings()

    conn = await get_direct_connection()
    try:
        # ── Load shock_event ──────────────────────────────────────────────
        shock_event = await get_shock_event(event_id, conn=conn)
        if shock_event is None:
            logger.error(
                "_deliver_one: shock_event not found — dropping | event=%s sub=%s",
                shock_event_id,
                subscription_id,
            )
            return

        # ── Load subscription (re-check active flag) ──────────────────────
        # Re-fetch subscription directly so we get hmac_secret and can
        # re-check active to handle a race with a concurrent DELETE /subscribe.
        sub_row = await conn.fetchrow(
            "SELECT id, url, hmac_secret, active FROM subscriptions WHERE id = $1",
            sub_id,
        )
        if sub_row is None or not sub_row["active"]:
            logger.info(
                "_deliver_one: subscription inactive or missing — skipping | sub=%s",
                subscription_id,
            )
            return

        # ── Enrich payload ────────────────────────────────────────────────
        sentiment_score = await _load_sentiment_score(
            shock_event.get("source_url", ""), conn
        )
        ts = shock_event.get("timestamp")
        vix_at_ts = await _load_vix_at_ts(ts, conn) if isinstance(ts, datetime) else None
        z_threshold_used = get_shock_threshold(vix_at_ts)

        payload = _build_payload(shock_event, sentiment_score, vix_at_ts, z_threshold_used)

        # ── Sign ──────────────────────────────────────────────────────────
        body_bytes = _serialize_payload(payload)
        signature = _sign(body_bytes, sub_row["hmac_secret"])
        dispatch_ts = int(time.time())

        headers = {
            "Content-Type": "application/json",
            "X-Senticast-Signature": signature,
            "X-Senticast-Timestamp": str(dispatch_ts),
            "X-Senticast-Event-Id": shock_event_id,
        }

        # ── DISPATCH_ENABLED guard ────────────────────────────────────────
        # Guard is here (after signing) so dry-run mode exercises the full
        # signing path and serialisation bugs are caught before go-live.
        if not settings.dispatch_enabled:
            body_str = body_bytes.decode("utf-8")
            logger.info(
                "DISPATCH_ENABLED=False — dry run | event=%s sub=%s payload=%s",
                shock_event_id,
                subscription_id,
                body_str,
            )
            await insert_delivery(
                event_id=event_id,
                subscription_id=sub_id,
                status="dry_run",
                http_code=None,
                attempt=attempt,
                conn=conn,
            )
            return

        # ── POST ──────────────────────────────────────────────────────────
        url = sub_row["url"]
        try:
            with httpx.Client(timeout=HTTP_TIMEOUT_SECONDS) as client:
                response = client.post(url, content=body_bytes, headers=headers)
        except httpx.TimeoutException as exc:
            logger.warning(
                "_deliver_one: timeout | event=%s sub=%s attempt=%d url=%s",
                shock_event_id, subscription_id, attempt, url,
            )
            await _schedule_retry_or_dead_letter(
                self=self,
                exc=exc,
                event_id=event_id,
                sub_id=sub_id,
                attempt=attempt,
                final_error=f"Timeout: {exc}",
                conn=conn,
            )
            return

        http_code = response.status_code

        # ── Response handling ─────────────────────────────────────────────
        if 200 <= http_code < 300:
            await insert_delivery(
                event_id=event_id,
                subscription_id=sub_id,
                status="delivered",
                http_code=http_code,
                attempt=attempt,
                conn=conn,
            )
            await update_last_delivery_at(sub_id, conn=conn)
            logger.info(
                "_deliver_one: delivered | event=%s sub=%s http=%d attempt=%d",
                shock_event_id, subscription_id, http_code, attempt,
            )
            return

        if http_code == 429:
            # Honour Retry-After if subscriber provides it; else use schedule.
            retry_after_header = response.headers.get("Retry-After")
            countdown = int(retry_after_header) if retry_after_header and retry_after_header.isdigit() \
                else RETRY_COUNTDOWNS[min(self.request.retries, len(RETRY_COUNTDOWNS) - 1)]
            logger.warning(
                "_deliver_one: 429 rate-limited | event=%s sub=%s countdown=%ds",
                shock_event_id, subscription_id, countdown,
            )
            exc = httpx.HTTPStatusError(f"HTTP 429", request=response.request, response=response)
            await _schedule_retry_or_dead_letter(
                self=self,
                exc=exc,
                event_id=event_id,
                sub_id=sub_id,
                attempt=attempt,
                final_error=f"HTTP {http_code}",
                countdown_override=countdown,
                conn=conn,
            )
            return

        if 400 <= http_code < 500:
            # Client error — do NOT retry; the subscriber rejected the payload.
            await insert_delivery(
                event_id=event_id,
                subscription_id=sub_id,
                status="failed",
                http_code=http_code,
                attempt=attempt,
                conn=conn,
            )
            logger.warning(
                "_deliver_one: 4xx non-retriable | event=%s sub=%s http=%d",
                shock_event_id, subscription_id, http_code,
            )
            return

        # 5xx or any unexpected code — retriable server error.
        logger.warning(
            "_deliver_one: %d retriable error | event=%s sub=%s attempt=%d",
            http_code, shock_event_id, subscription_id, attempt,
        )
        exc = httpx.HTTPStatusError(f"HTTP {http_code}", request=response.request, response=response)
        await _schedule_retry_or_dead_letter(
            self=self,
            exc=exc,
            event_id=event_id,
            sub_id=sub_id,
            attempt=attempt,
            final_error=f"HTTP {http_code}",
            conn=conn,
        )
    finally:
        await conn.close()


async def _schedule_retry_or_dead_letter(
    *,
    self,
    exc: Exception,
    event_id: UUID,
    sub_id: UUID,
    attempt: int,
    final_error: str,
    conn,
    countdown_override: Optional[int] = None,
) -> None:
    """
    Either schedule a Celery retry (if budget remains) or dead-letter the
    delivery and potentially auto-deactivate the subscription.

    Must be called with await from inside _do_deliver (running under asyncio.run
    in _deliver_one). Raises self.retry() directly — exceptions propagate out
    of async functions and up through asyncio.run() to Celery. The finally
    block in _do_deliver still executes and closes the connection.
    """
    retries = self.request.retries

    if retries < len(RETRY_COUNTDOWNS):
        countdown = countdown_override if countdown_override is not None \
            else RETRY_COUNTDOWNS[retries]
        raise self.retry(exc=exc, countdown=countdown)

    # Budget exhausted → dead-letter path
    await _dead_letter(
        event_id=event_id,
        sub_id=sub_id,
        attempt=attempt,
        final_error=final_error,
        conn=conn,
    )


async def _dead_letter(
    *,
    event_id: UUID,
    sub_id: UUID,
    attempt: int,
    final_error: str,
    conn,
) -> None:
    await insert_delivery(
        event_id=event_id,
        subscription_id=sub_id,
        status="dead_lettered",
        http_code=None,
        attempt=attempt,
        conn=conn,
    )
    await insert_failed_delivery(
        event_id=event_id,
        subscription_id=sub_id,
        final_error=final_error,
        conn=conn,
    )

    new_count = await increment_failures(sub_id, conn=conn)
    logger.warning(
        "_deliver_one: dead-lettered | sub=%s failures=%d final_error=%s",
        sub_id,
        new_count,
        final_error,
    )

    if new_count >= AUTO_DEACTIVATE_THRESHOLD:
        await deactivate_subscription(sub_id, conn=conn)
        logger.warning(
            "Subscription %s auto-deactivated after %d consecutive failures",
            sub_id,
            new_count,
        )
