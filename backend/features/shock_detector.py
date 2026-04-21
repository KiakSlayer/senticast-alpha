"""
shock_detector.py — Shock gate.

Pure gate: is_shock() + SHOCK_THRESHOLD remain unchanged for backward compat.

VIX-aware gate: detect_and_dispatch() uses regime.get_shock_threshold() so
the threshold adapts to market stress (1.5 risk-on → 2.0 risk-off).

Source: docs/architecture.md key formulas.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional
from uuid import UUID, uuid4

logger = logging.getLogger(__name__)

# ── Legacy pure gate (unchanged) ─────────────────────────────────────────────

SHOCK_THRESHOLD: float = 1.5


def is_shock(z_score: float) -> bool:
    """
    Return True if the absolute Z-score strictly exceeds the shock threshold.

    Args:
        z_score: S_surprise value from s_surprise.compute_s_surprise()

    Returns:
        True  if |z_score| > 1.5
        False if |z_score| <= 1.5
    """
    return abs(z_score) > SHOCK_THRESHOLD


# ── VIX helper ───────────────────────────────────────────────────────────────


async def get_latest_vix() -> Optional[float]:
    """
    Return the most recent VIX close price from ohlcv_prices, or None.

    Uses the bar closest to now regardless of bar_interval. Returns None if
    no VIX bar has ever been ingested (safe: callers fall back to risk-on).
    """
    from db.timescale import get_pool

    pool = await get_pool()
    row = await pool.fetchrow(
        """
        SELECT close
        FROM ohlcv_prices
        WHERE asset_symbol = 'VIX'
        ORDER BY timestamp DESC
        LIMIT 1
        """,
    )
    return float(row["close"]) if row else None


# ── VIX-aware detect + dispatch ───────────────────────────────────────────────


async def detect_and_dispatch(
    *,
    z_score: float,
    asset_symbol: str,
    timestamp: datetime,
    source_url: str,
) -> Optional[UUID]:
    """
    VIX-aware shock gate. If the shock fires, persist a shock_events row and
    enqueue a Celery dispatch task. Returns the new event_id on shock, else None.

    Args:
        z_score:      S_surprise value from compute_s_surprise().
        asset_symbol: Asset the sentiment signal belongs to (e.g. 'GM').
        timestamp:    UTC timestamp of the originating news/social event.
        source_url:   Canonical URL of the source article or post.

    Returns:
        UUID of the new shock_events row if a shock was detected, else None.

    Notes:
        - Threshold adapts to VIX via regime.get_shock_threshold().
        - If VIX data is unavailable, falls back to 1.5 (risk-on default).
        - The shock_events INSERT is written BEFORE the Celery task is queued
          so the dispatcher always finds the row.
        - DISPATCH_ENABLED is checked inside _deliver_one, not here.
    """
    from features.regime import get_shock_threshold
    from db.timescale import get_pool

    vix = await get_latest_vix()
    threshold = get_shock_threshold(vix)

    if abs(z_score) <= threshold:
        return None

    direction: str = "up" if z_score > 0 else "down"
    event_id: UUID = uuid4()

    # Ensure timestamp is UTC-aware (callers may pass naive datetimes).
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)

    # Cooldown dedup (migration 003) — reuse cluster_id on same-direction
    # rapid fires; keep a new cluster on sign flip. VIX is never shock-
    # eligible so check_cooldown short-circuits cleanly if it ever slips
    # through. Suppressed rows are still persisted for auditability but
    # skip the dispatcher enqueue below.
    from features.dedup import check_cooldown

    pool = await get_pool()
    suppressed, reuse_cid = await check_cooldown(
        asset_symbol=asset_symbol,
        timestamp=timestamp,
        direction=direction,
        pool=pool,
    )
    cluster_id: UUID = reuse_cid if reuse_cid is not None else uuid4()

    # INSERT shock_events BEFORE enqueuing the task so the dispatcher row is
    # always present when _deliver_one reads it.
    await pool.execute(
        """
        INSERT INTO shock_events
            (event_id, timestamp, asset_symbol, z_score, direction,
             source_url, suppressed_by_cooldown, cluster_id)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
        """,
        event_id,
        timestamp,
        asset_symbol,
        z_score,
        direction,
        source_url,
        suppressed,
        cluster_id,
    )

    logger.info(
        "Shock detected | asset=%s z=%.3f threshold=%.3f vix=%s event=%s "
        "suppressed=%s cluster=%s",
        asset_symbol,
        z_score,
        threshold,
        vix,
        event_id,
        suppressed,
        cluster_id,
    )

    if suppressed:
        # Persisted for audit but the downstream subscribers already got
        # a webhook for the cluster head — do not re-notify.
        return event_id

    # Late import to avoid circular dependency at module load time.
    from workers.dispatch_tasks import dispatch_shock_alert

    dispatch_shock_alert.delay(str(event_id))

    return event_id
