"""
db/alerts.py — Subscription + delivery log persistence.

All queries use asyncpg parameterised binds. Raw SQL string interpolation is
forbidden.

Every helper accepts an optional `conn` parameter:
  - If `conn` is provided (asyncpg.Connection), it is used directly.
    This is the Celery-task path — the caller opened a direct connection with
    get_direct_connection() to avoid the event-loop mismatch that arises when
    asyncio.run() is used with the global pool.
  - If `conn` is None, the shared pool is acquired via get_pool().
    This is the FastAPI-route path — no changes to existing API routes needed.

RULE: hmac_secret plaintext is stored in the subscriptions table so the
dispatcher can compute HMAC-SHA256 over outbound payloads. It is shown once
at subscribe time and must never be returned to the client again.
In production this column should be encrypted at rest (Phase 1.1).
(CLAUDE.md rule 7)
"""
from __future__ import annotations

import logging
from typing import Optional
from uuid import UUID

from db.timescale import get_pool

logger = logging.getLogger(__name__)


# ── Subscriptions ────────────────────────────────────────────────────────


async def insert_subscription(
    *,
    url: str,
    asset_symbols: list[str],
    hmac_secret: str,
    name: Optional[str] = None,
) -> dict:
    """Insert a new subscription row and return the persisted record."""
    pool = await get_pool()
    row = await pool.fetchrow(
        """
        INSERT INTO subscriptions (url, asset_symbols, name, hmac_secret)
        VALUES ($1, $2, $3, $4)
        RETURNING id, url, asset_symbols, name, created_at, active
        """,
        url,
        asset_symbols,
        name,
        hmac_secret,
    )
    return dict(row)


async def deactivate_subscription(subscription_id: UUID, conn=None) -> bool:
    """
    Soft-delete a subscription by setting active = FALSE.

    Returns True if a matching row was updated, False if the id is unknown.
    In-flight deliveries are intentionally not cancelled — the dispatcher
    checks `active` on the next dequeue.
    """
    c = conn or await get_pool()
    result = await c.execute(
        "UPDATE subscriptions SET active = FALSE WHERE id = $1",
        subscription_id,
    )
    # asyncpg returns the command tag e.g. "UPDATE 1" / "UPDATE 0"
    if isinstance(result, str) and result.startswith("UPDATE "):
        try:
            return int(result.split()[-1]) == 1
        except ValueError:
            return False
    return False


async def get_subscription(subscription_id: UUID) -> Optional[dict]:
    """Return the subscription record (no hmac_secret), or None if unknown."""
    pool = await get_pool()
    row = await pool.fetchrow(
        """
        SELECT id, url, asset_symbols, name, created_at, active
        FROM subscriptions
        WHERE id = $1
        """,
        subscription_id,
    )
    return dict(row) if row else None


async def get_active_subscriptions_for_symbol(
    asset_symbol: str,
    conn=None,
) -> list[dict]:
    """
    Return all active subscriptions that include the given asset_symbol.

    Uses the GIN index on asset_symbols for efficient array containment check.
    Returns hmac_secret (plaintext) for HMAC signing — never expose this to
    API consumers; it is for internal dispatcher use only.
    """
    c = conn or await get_pool()
    rows = await c.fetch(
        """
        SELECT id, url, hmac_secret, asset_symbols
        FROM subscriptions
        WHERE active = TRUE AND asset_symbols @> ARRAY[$1]::TEXT[]
        """,
        asset_symbol,
    )
    return [dict(r) for r in rows]


async def update_last_delivery_at(subscription_id: UUID, conn=None) -> None:
    """Record the time of a successful delivery on the subscription row."""
    c = conn or await get_pool()
    await c.execute(
        "UPDATE subscriptions SET last_delivery_at = NOW() WHERE id = $1",
        subscription_id,
    )


async def increment_failures(subscription_id: UUID, conn=None) -> int:
    """
    Atomically increment failures_count and return the new value.

    The dispatcher uses the return value to decide whether to auto-deactivate
    the subscription (threshold: 5 consecutive dead-letters).
    """
    c = conn or await get_pool()
    row = await c.fetchrow(
        """
        UPDATE subscriptions
        SET failures_count = failures_count + 1
        WHERE id = $1
        RETURNING failures_count
        """,
        subscription_id,
    )
    return int(row["failures_count"]) if row else 0


# ── Shock events ─────────────────────────────────────────────────────────


async def get_shock_event(event_id: UUID, conn=None) -> Optional[dict]:
    """Return a shock_events row by primary key, or None if not found."""
    c = conn or await get_pool()
    row = await c.fetchrow(
        """
        SELECT event_id, timestamp, asset_symbol, z_score, direction, source_url
        FROM shock_events
        WHERE event_id = $1
        """,
        event_id,
    )
    return dict(row) if row else None


# ── Deliveries ───────────────────────────────────────────────────────────


async def insert_delivery(
    *,
    event_id: UUID,
    subscription_id: UUID,
    status: str,
    http_code: Optional[int],
    attempt: int,
    conn=None,
) -> None:
    """Write one shock_deliveries row (one attempt per row)."""
    c = conn or await get_pool()
    await c.execute(
        """
        INSERT INTO shock_deliveries (event_id, subscription_id, status, http_code, attempt)
        VALUES ($1, $2, $3, $4, $5)
        """,
        event_id,
        subscription_id,
        status,
        http_code,
        attempt,
    )


async def insert_failed_delivery(
    *,
    event_id: UUID,
    subscription_id: UUID,
    final_error: Optional[str],
    conn=None,
) -> None:
    """Write one failed_deliveries (dead-letter) row."""
    c = conn or await get_pool()
    await c.execute(
        """
        INSERT INTO failed_deliveries (event_id, subscription_id, final_error)
        VALUES ($1, $2, $3)
        """,
        event_id,
        subscription_id,
        final_error,
    )


async def get_recent_deliveries(
    subscription_id: UUID,
    limit: int = 50,
) -> list[dict]:
    """Return up to `limit` most recent delivery attempts for a subscription."""
    pool = await get_pool()
    rows = await pool.fetch(
        """
        SELECT id, event_id, status, http_code, attempt, ts
        FROM shock_deliveries
        WHERE subscription_id = $1
        ORDER BY ts DESC
        LIMIT $2
        """,
        subscription_id,
        limit,
    )
    return [dict(r) for r in rows]
