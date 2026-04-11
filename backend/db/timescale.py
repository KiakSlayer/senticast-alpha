"""
TimescaleDB connection pool and query helpers.

All writes must include a non-null timestamp and source_url.
The audit record must be written BEFORE any score is surfaced. (CLAUDE.md rule 5)
"""

from __future__ import annotations

import asyncpg
from datetime import datetime
from uuid import UUID, uuid4
from typing import Optional

from config import get_settings

_pool: Optional[asyncpg.Pool] = None


async def get_pool() -> asyncpg.Pool:
    global _pool
    if _pool is None:
        settings = get_settings()
        _pool = await asyncpg.create_pool(
            settings.timescale_dsn,
            min_size=2,
            max_size=10,
        )
    return _pool


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


async def get_direct_connection() -> asyncpg.Connection:
    """
    Return a single direct asyncpg connection (no pool).

    Use ONLY inside Celery tasks where asyncio.run() creates a fresh event
    loop per invocation — the global pool is bound to the FastAPI event loop
    and cannot be safely reused across asyncio.run() boundaries.

    Do NOT use in FastAPI routes — use get_pool() there.
    Caller is responsible for closing the connection (conn.close()).
    """
    settings = get_settings()
    return await asyncpg.connect(settings.timescale_dsn)


# ── Sentiment scores ──────────────────────────────────────────────────────


async def write_score(
    *,
    timestamp: datetime,
    asset_symbol: str,
    source_type: str,
    raw_score: float,
    s_surprise: float,
    w_t: float,
    confidence: float,
    shock_flag: bool,
    model_used: str,
    source_url: str,          # mandatory — never null (CLAUDE.md rule 5)
    engagement_wt: float = 1.0,
    event_id: Optional[UUID] = None,
) -> UUID:
    """
    Write one sentiment score row to TimescaleDB.

    RULE: this function must be called BEFORE the score is returned to any
    API consumer or surfaced to any downstream consumer. (CLAUDE.md rule 5)

    RULE: sentiment extracted relative to entity name, never ticker symbol
    broadly. The caller is responsible for this invariant. (CLAUDE.md rule 1)
    """
    pool = await get_pool()
    eid = event_id or uuid4()
    await pool.execute(
        """
        INSERT INTO sentiment_scores (
            event_id, timestamp, asset_symbol, source_type,
            raw_score, s_surprise, w_t, confidence,
            engagement_wt, shock_flag, model_used, source_url
        )
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
        """,
        eid,
        timestamp,
        asset_symbol,
        source_type,
        raw_score,
        s_surprise,
        w_t,
        confidence,
        engagement_wt,
        shock_flag,
        model_used,
        source_url,
    )
    return eid


async def get_latest_score(asset_symbol: str) -> Optional[dict]:
    """Return the most recent score row for an asset, or None.

    Returned dict contains every field the free-tier
    /v1/assets/{symbol}/sentiment endpoint needs to serve, so the API
    layer has a single source of truth for latest-score reads.
    """
    pool = await get_pool()
    row = await pool.fetchrow(
        """
        SELECT event_id, timestamp, asset_symbol, source_type,
               raw_score, s_surprise, w_t, confidence,
               shock_flag, model_used, source_url
        FROM sentiment_scores
        WHERE asset_symbol = $1
        ORDER BY timestamp DESC
        LIMIT 1
        """,
        asset_symbol,
    )
    return dict(row) if row else None


async def get_score_history(
    asset_symbol: str,
    limit: int = 100,
) -> list[dict]:
    """Return recent score history for an asset, newest first."""
    pool = await get_pool()
    rows = await pool.fetch(
        """
        SELECT event_id, timestamp, asset_symbol, raw_score,
               s_surprise, w_t, shock_flag, model_used
        FROM sentiment_scores
        WHERE asset_symbol = $1
        ORDER BY timestamp DESC
        LIMIT $2
        """,
        asset_symbol,
        limit,
    )
    return [dict(r) for r in rows]


# ── OHLCV prices (Polygon.io) ─────────────────────────────────────────────


async def write_ohlcv(
    *,
    timestamp: datetime,   # mandatory — never dropped (CLAUDE.md rule 4)
    asset_symbol: str,
    open: float,
    high: float,
    low: float,
    close: float,
    volume: float,
    bar_interval: str,     # '1h' | '4h'
) -> None:
    """Write one OHLCV bar to TimescaleDB. Silently skips duplicates."""
    pool = await get_pool()
    await pool.execute(
        """
        INSERT INTO ohlcv_prices
            (timestamp, asset_symbol, open, high, low, close, volume, bar_interval)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
        ON CONFLICT DO NOTHING
        """,
        timestamp,
        asset_symbol,
        open,
        high,
        low,
        close,
        volume,
        bar_interval,
    )


async def get_ohlcv(
    asset_symbol: str,
    bar_interval: str,
    limit: int = 720,       # 30 days of 1h bars
) -> list[dict]:
    """Return recent OHLCV bars for an asset, newest first."""
    pool = await get_pool()
    rows = await pool.fetch(
        """
        SELECT timestamp, open, high, low, close, volume
        FROM ohlcv_prices
        WHERE asset_symbol = $1 AND bar_interval = $2
        ORDER BY timestamp DESC
        LIMIT $3
        """,
        asset_symbol,
        bar_interval,
        limit,
    )
    return [dict(r) for r in rows]


async def get_ohlcv_in_range(
    asset_symbol: str,
    from_ts: datetime,
    to_ts: datetime,
    bar_interval: str = "1h",
) -> list[dict]:
    """
    Return OHLCV bars in [from_ts, to_ts] sorted ASC by timestamp.

    Used by the backtest CAR module to fetch an event window and a
    pre-event beta-estimation window. Empty list if no bars exist —
    callers MUST handle this and skip the event rather than fabricate
    prices (CLAUDE.md rule: no synthetic fills).
    """
    pool = await get_pool()
    rows = await pool.fetch(
        """
        SELECT timestamp, open, high, low, close, volume
        FROM ohlcv_prices
        WHERE asset_symbol = $1 AND bar_interval = $2
          AND timestamp >= $3 AND timestamp <= $4
        ORDER BY timestamp ASC
        """,
        asset_symbol,
        bar_interval,
        from_ts,
        to_ts,
    )
    return [dict(r) for r in rows]


async def get_vix_at(ts: datetime) -> Optional[float]:
    """
    Point-in-time VIX: latest close at or before ts.

    Returns None if no VIX bar exists ≤ ts — the caller should fall back
    to the risk-on threshold (regime.get_shock_threshold(None) == 1.5).
    Used by the backtest replay to compute the historical VIX-aware
    shock threshold for any given article timestamp.
    """
    pool = await get_pool()
    row = await pool.fetchrow(
        """
        SELECT close FROM ohlcv_prices
        WHERE asset_symbol = 'VIX' AND timestamp <= $1
        ORDER BY timestamp DESC
        LIMIT 1
        """,
        ts,
    )
    return float(row["close"]) if row else None
