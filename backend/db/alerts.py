"""
db/alerts.py — Subscription + delivery log persistence.

All queries use asyncpg parameterised binds via the shared pool in
db.timescale.get_pool(). Raw SQL string interpolation is forbidden.

RULE: hmac_secret is stored as a SHA-256 hash only — the plaintext is
shown once at subscribe time and never retrievable thereafter.
(CLAUDE.md rule 7)
"""
from __future__ import annotations

from typing import Optional
from uuid import UUID

from db.timescale import get_pool


# ── Subscriptions ────────────────────────────────────────────────────────


async def insert_subscription(
    *,
    url: str,
    asset_symbols: list[str],
    hmac_secret_hash: str,
    name: Optional[str] = None,
) -> dict:
    """Insert a new subscription row and return the persisted record."""
    pool = await get_pool()
    row = await pool.fetchrow(
        """
        INSERT INTO subscriptions (url, asset_symbols, name, hmac_secret_hash)
        VALUES ($1, $2, $3, $4)
        RETURNING id, url, asset_symbols, name, created_at, active
        """,
        url,
        asset_symbols,
        name,
        hmac_secret_hash,
    )
    return dict(row)


async def deactivate_subscription(subscription_id: UUID) -> bool:
    """
    Soft-delete a subscription by setting active = FALSE.

    Returns True if a matching row was updated, False if the id is unknown.
    In-flight deliveries are intentionally not cancelled — the dispatcher
    checks `active` on the next dequeue.
    """
    pool = await get_pool()
    result = await pool.execute(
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
    """Return the subscription record, or None if the id is unknown."""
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


# ── Deliveries ───────────────────────────────────────────────────────────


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
