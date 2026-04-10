"""
tests/test_smoke_timescale.py — Integration smoke test for TimescaleDB.

Writes one test score row, reads it back, and asserts the round-trip succeeds.

Requires the TimescaleDB container to be running:
  docker compose -f backend/docker-compose.yml up timescaledb

Run with:
  TEST_DSN=postgresql://senticast:senticast@localhost:5432/senticast pytest tests/test_smoke_timescale.py -v

The TEST_DSN env var overrides the default so the test connects to localhost
(host side) rather than the Docker-internal service name 'timescaledb'.
"""
from __future__ import annotations

import asyncio
import os
import sys
from datetime import datetime, timezone
from uuid import uuid4

import pytest

# Allow imports from backend/ when running from project root
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))


# ── Override DSN for host-side connection ─────────────────────────────────────

TEST_DSN = os.environ.get(
    "TEST_DSN",
    "postgresql://senticast:senticast@localhost:5432/senticast",
)


@pytest.fixture(scope="module", autouse=True)
def patch_dsn(monkeypatch_module):
    """Patch the settings DSN so db.timescale connects to localhost."""
    import config
    # Clear lru_cache so patched env is picked up
    config.get_settings.cache_clear()
    monkeypatch_module.setenv("TIMESCALE_DSN", TEST_DSN)
    yield
    config.get_settings.cache_clear()


@pytest.fixture(scope="module")
def monkeypatch_module(request):
    """Module-scoped monkeypatch (pytest only provides function scope by default)."""
    from pytest import MonkeyPatch
    mp = MonkeyPatch()
    yield mp
    mp.undo()


# ── Tests ─────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_write_and_read_score():
    """Write one score row to TimescaleDB and confirm it can be read back."""
    from db.timescale import get_pool, write_score, get_latest_score, close_pool

    test_symbol = f"SMOKE_{uuid4().hex[:6].upper()}"
    test_ts = datetime.now(tz=timezone.utc)
    test_url = f"https://example.com/smoke-test/{uuid4().hex}"

    try:
        # RULE: write before surfacing — smoke test respects the same invariant.
        event_id = await write_score(
            timestamp=test_ts,
            asset_symbol=test_symbol,
            source_type="news",
            raw_score=0.75,
            s_surprise=2.1,
            w_t=0.65,
            confidence=0.88,
            shock_flag=True,
            model_used="finbert",
            source_url=test_url,
        )

        assert event_id is not None, "write_score must return a UUID"

        row = await get_latest_score(test_symbol)
        assert row is not None, f"get_latest_score returned None for {test_symbol}"
        assert str(row["event_id"]) == str(event_id)
        assert row["asset_symbol"] == test_symbol
        assert abs(row["raw_score"] - 0.75) < 1e-6
        assert abs(row["s_surprise"] - 2.1) < 1e-6
        assert row["shock_flag"] is True
        assert row["source_url"] == test_url

    finally:
        # Clean up test row so re-runs are idempotent
        pool = await get_pool()
        await pool.execute(
            "DELETE FROM sentiment_scores WHERE asset_symbol = $1",
            test_symbol,
        )
        await close_pool()


@pytest.mark.asyncio
async def test_source_url_null_rejected():
    """source_url must never be null — DB enforces NOT NULL constraint."""
    import asyncpg
    from db.timescale import get_pool, close_pool

    pool = await get_pool()
    try:
        with pytest.raises((asyncpg.NotNullViolationError, Exception)):
            await pool.execute(
                """
                INSERT INTO sentiment_scores
                    (timestamp, asset_symbol, source_type, raw_score,
                     s_surprise, w_t, confidence, shock_flag, model_used, source_url)
                VALUES (NOW(), 'TEST_NULL', 'news', 0.5, 0.5, 0.5, 0.9, FALSE, 'finbert', NULL)
                """,
            )
    finally:
        await close_pool()
