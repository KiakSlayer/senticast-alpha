"""
tests/test_shock_detector.py — unit tests for detect_and_dispatch() and
get_latest_vix() in features/shock_detector.py.

Existing tests for is_shock() and SHOCK_THRESHOLD live in test_features.py
and are not repeated here.

Patch targets are at source modules (db.timescale.get_pool,
workers.dispatch_tasks.dispatch_shock_alert) because both are lazy-imported
inside function bodies to avoid circular dependencies.

Run from project root:
    PYTHONPATH=backend python -m pytest tests/test_shock_detector.py -v
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))


# ── helpers ──────────────────────────────────────────────────────────────────


def _pool_with_fetchrow(value):
    """Return a mock asyncpg pool whose fetchrow() returns value."""
    pool = AsyncMock()
    pool.fetchrow = AsyncMock(return_value=value)
    pool.execute = AsyncMock(return_value=None)
    return pool


def _now() -> datetime:
    return datetime(2026, 4, 11, 12, 0, 0, tzinfo=timezone.utc)


# ── get_latest_vix ────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_get_latest_vix_returns_float_when_row_present():
    row = {"close": 22.5}
    pool = _pool_with_fetchrow(row)
    with patch("db.timescale.get_pool", AsyncMock(return_value=pool)):
        from features.shock_detector import get_latest_vix

        result = await get_latest_vix()
    assert result == pytest.approx(22.5)
    assert isinstance(result, float)


@pytest.mark.asyncio
async def test_get_latest_vix_returns_none_when_no_row():
    pool = _pool_with_fetchrow(None)
    with patch("db.timescale.get_pool", AsyncMock(return_value=pool)):
        from features.shock_detector import get_latest_vix

        result = await get_latest_vix()
    assert result is None


# ── detect_and_dispatch — no shock ───────────────────────────────────────────


@pytest.mark.asyncio
async def test_detect_no_shock_below_threshold():
    """Z=1.4 with VIX=None (threshold=1.5) → no shock, returns None."""
    pool = AsyncMock()
    pool.fetchrow = AsyncMock(return_value=None)   # VIX unavailable
    pool.execute = AsyncMock()

    mock_task = MagicMock()
    with patch("db.timescale.get_pool", AsyncMock(return_value=pool)), \
         patch("workers.dispatch_tasks.dispatch_shock_alert", mock_task):
        from features.shock_detector import detect_and_dispatch

        result = await detect_and_dispatch(
            z_score=1.4,
            asset_symbol="GM",
            timestamp=_now(),
            source_url="https://example.com/article",
        )

    assert result is None
    pool.execute.assert_not_called()
    mock_task.delay.assert_not_called()


@pytest.mark.asyncio
async def test_detect_no_shock_exactly_at_threshold():
    """Z=1.5 with VIX=None (threshold=1.5) → boundary, strict > not >=, no shock."""
    pool = AsyncMock()
    pool.fetchrow = AsyncMock(return_value=None)
    pool.execute = AsyncMock()

    mock_task = MagicMock()
    with patch("db.timescale.get_pool", AsyncMock(return_value=pool)), \
         patch("workers.dispatch_tasks.dispatch_shock_alert", mock_task):
        from features.shock_detector import detect_and_dispatch

        result = await detect_and_dispatch(
            z_score=1.5,
            asset_symbol="GM",
            timestamp=_now(),
            source_url="https://example.com/article",
        )

    assert result is None
    pool.execute.assert_not_called()
    mock_task.delay.assert_not_called()


# ── detect_and_dispatch — shock fires ────────────────────────────────────────


@pytest.mark.asyncio
async def test_detect_shock_fires_above_threshold():
    """Z=2.0 with VIX=None (threshold=1.5) → shock fires, returns UUID."""
    pool = AsyncMock()
    pool.fetchrow = AsyncMock(return_value=None)   # VIX unavailable → threshold 1.5
    pool.execute = AsyncMock()

    mock_task = MagicMock()
    with patch("db.timescale.get_pool", AsyncMock(return_value=pool)), \
         patch("workers.dispatch_tasks.dispatch_shock_alert", mock_task):
        from features.shock_detector import detect_and_dispatch

        result = await detect_and_dispatch(
            z_score=2.0,
            asset_symbol="GM",
            timestamp=_now(),
            source_url="https://example.com/article",
        )

    assert isinstance(result, UUID)
    pool.execute.assert_awaited_once()
    mock_task.delay.assert_called_once_with(str(result))


@pytest.mark.asyncio
async def test_detect_shock_negative_z_score():
    """Negative Z=-2.0 with risk-on threshold → shock fires (|Z|=2.0 > 1.5)."""
    pool = AsyncMock()
    pool.fetchrow = AsyncMock(return_value=None)
    pool.execute = AsyncMock()

    mock_task = MagicMock()
    with patch("db.timescale.get_pool", AsyncMock(return_value=pool)), \
         patch("workers.dispatch_tasks.dispatch_shock_alert", mock_task):
        from features.shock_detector import detect_and_dispatch

        result = await detect_and_dispatch(
            z_score=-2.0,
            asset_symbol="F",
            timestamp=_now(),
            source_url="https://example.com/article2",
        )

    assert result is not None
    # Direction should be 'down' — verify in the execute call args
    call_args = pool.execute.await_args
    assert "down" in call_args.args


@pytest.mark.asyncio
async def test_detect_shock_direction_positive():
    """Positive Z → direction='positive' stored in shock_events row."""
    pool = AsyncMock()
    pool.fetchrow = AsyncMock(return_value=None)
    pool.execute = AsyncMock()

    with patch("db.timescale.get_pool", AsyncMock(return_value=pool)), \
         patch("workers.dispatch_tasks.dispatch_shock_alert"):
        from features.shock_detector import detect_and_dispatch

        await detect_and_dispatch(
            z_score=3.0,
            asset_symbol="BTC",
            timestamp=_now(),
            source_url="https://example.com/article3",
        )

    call_args = pool.execute.await_args
    assert "up" in call_args.args


# ── VIX-aware threshold adapts correctly ─────────────────────────────────────


@pytest.mark.asyncio
async def test_detect_no_shock_with_high_vix_threshold():
    """Z=1.8, VIX=35 → threshold=2.0 → |Z|=1.8 < 2.0 → no shock."""
    vix_row = {"close": 35.0}
    pool = AsyncMock()
    pool.fetchrow = AsyncMock(return_value=vix_row)
    pool.execute = AsyncMock()

    mock_task = MagicMock()
    with patch("db.timescale.get_pool", AsyncMock(return_value=pool)), \
         patch("workers.dispatch_tasks.dispatch_shock_alert", mock_task):
        from features.shock_detector import detect_and_dispatch

        result = await detect_and_dispatch(
            z_score=1.8,
            asset_symbol="GM",
            timestamp=_now(),
            source_url="https://example.com/article4",
        )

    assert result is None
    mock_task.delay.assert_not_called()


@pytest.mark.asyncio
async def test_detect_shock_fires_with_low_vix_threshold():
    """Z=1.6, VIX=15 → threshold=1.5 → |Z|=1.6 > 1.5 → shock fires."""
    vix_row = {"close": 15.0}
    pool = AsyncMock()
    pool.fetchrow = AsyncMock(return_value=vix_row)
    pool.execute = AsyncMock()

    mock_task = MagicMock()
    with patch("db.timescale.get_pool", AsyncMock(return_value=pool)), \
         patch("workers.dispatch_tasks.dispatch_shock_alert", mock_task):
        from features.shock_detector import detect_and_dispatch

        result = await detect_and_dispatch(
            z_score=1.6,
            asset_symbol="TSLA",
            timestamp=_now(),
            source_url="https://example.com/article5",
        )

    assert result is not None
    mock_task.delay.assert_called_once()


# ── naive timestamp is coerced to UTC ────────────────────────────────────────


@pytest.mark.asyncio
async def test_detect_naive_timestamp_coerced_to_utc():
    """Naive datetime passed as timestamp must be stored as UTC-aware."""
    pool = AsyncMock()
    pool.fetchrow = AsyncMock(return_value=None)
    pool.execute = AsyncMock()
    naive_ts = datetime(2026, 4, 11, 12, 0, 0)  # no tzinfo

    with patch("db.timescale.get_pool", AsyncMock(return_value=pool)), \
         patch("workers.dispatch_tasks.dispatch_shock_alert"):
        from features.shock_detector import detect_and_dispatch

        await detect_and_dispatch(
            z_score=2.0,
            asset_symbol="GM",
            timestamp=naive_ts,
            source_url="https://example.com/article6",
        )

    call_args = pool.execute.await_args
    stored_ts = call_args.args[2]  # $2 is timestamp (0-indexed: event_id, timestamp, ...)
    assert stored_ts.tzinfo is not None
