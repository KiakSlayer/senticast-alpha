"""
tests/test_price_fetch.py — TDD test suite for Polygon.io 1-minute price fetch library.

Tests (7):
  1. test_symbol_mapping          — canonical_to_polygon mapping + ValueError on unknown
  2. test_cache_roundtrip         — parquet cache written on first call, not re-fetched on second
  3. test_resample_equity_15min   — 390 1m bars (09:30–16:00) → 26 bars at 15min
  4. test_resample_crypto_15min   — 1440 1m bars (24h) → 96 bars at 15min (no dropna)
  5. test_pagination              — 50001 rows across two pages, no duplicates
  6. test_missing_data_raises     — empty results → PriceDataMissingError, no parquet written
  7. test_api_key_absent          — no env key → EnvironmentError before any HTTP call
"""
from __future__ import annotations

import os
import sys
import json
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import patch, MagicMock, call
import pandas as pd
import numpy as np
import pytest

# Ensure backend is importable
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

# ---------------------------------------------------------------------------
# Autouse fixture — reset rate limiter before every test so throttle state
# from a previous test (or an earlier session) does not leak in.
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _reset_rl():
    """Reset the Polygon rate-limiter before each test."""
    import backtest.price_fetch as pf
    pf._reset_rate_limiter()
    yield


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

PROJECT_ROOT = Path(__file__).parent.parent


def _make_bars(n: int, start_ms: int, interval_ms: int = 60_000) -> list[dict]:
    """Generate n synthetic 1-minute bar dicts in Polygon API format."""
    bars = []
    for i in range(n):
        t = start_ms + i * interval_ms
        bars.append({
            "t": t,
            "o": 100.0 + i * 0.01,
            "h": 101.0 + i * 0.01,
            "l": 99.0 + i * 0.01,
            "c": 100.5 + i * 0.01,
            "v": 1000 + i,
        })
    return bars


def _polygon_response(bars: list[dict], next_url: str | None = None) -> dict:
    resp = {
        "ticker": "GM",
        "resultsCount": len(bars),
        "results": bars,
        "count": len(bars),
        "status": "OK",
    }
    if next_url:
        resp["next_url"] = next_url
    return resp


# ---------------------------------------------------------------------------
# Test 1: symbol mapping
# ---------------------------------------------------------------------------

class TestSymbolMapping:
    def test_btc_maps_to_polygon(self):
        from backtest.symbols import canonical_to_polygon
        assert canonical_to_polygon("BTC") == "X:BTCUSD"

    def test_gm_maps_to_self(self):
        from backtest.symbols import canonical_to_polygon
        assert canonical_to_polygon("GM") == "GM"

    def test_eth_maps_to_polygon(self):
        from backtest.symbols import canonical_to_polygon
        assert canonical_to_polygon("ETH") == "X:ETHUSD"

    def test_spy_maps_to_self(self):
        from backtest.symbols import canonical_to_polygon
        assert canonical_to_polygon("SPY") == "SPY"

    def test_unknown_raises_value_error(self):
        from backtest.symbols import canonical_to_polygon
        with pytest.raises(ValueError, match="Unknown asset symbol"):
            canonical_to_polygon("UNKNOWN_XYZ")

    def test_all_canonical_keys_present(self):
        from backtest.symbols import POLYGON_MAP
        expected = {"GM", "STLA", "F", "GLD", "SLV", "SPY", "BTC", "ETH", "VIX"}
        assert expected.issubset(set(POLYGON_MAP.keys()))


# ---------------------------------------------------------------------------
# Test 2: cache roundtrip
# ---------------------------------------------------------------------------

class TestCacheRoundtrip:
    def test_cache_roundtrip(self, tmp_path, monkeypatch):
        """First call fetches + writes parquet; second call reads parquet without HTTP."""
        from backtest import price_fetch
        from backtest.price_fetch import get_intraday_around

        # Override the cache directory to tmp_path
        monkeypatch.setattr(price_fetch, "_CACHE_DIR_OVERRIDE", tmp_path)

        # Build 10 synthetic bars starting at a known timestamp
        start_ms = int(datetime(2024, 6, 1, 9, 30, tzinfo=timezone.utc).timestamp() * 1000)
        bars = _make_bars(10, start_ms)
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = _polygon_response(bars)

        t0 = datetime(2024, 6, 1, 10, 0, tzinfo=timezone.utc)

        with patch.dict(os.environ, {"POLYGON_API_KEY": "test_key_abc"}):
            with patch("backtest.price_fetch.requests.get", return_value=mock_response) as mock_get:
                # First call — should hit the network
                df1 = get_intraday_around("GM", t0, "evt_cache_test")
                assert len(df1) == 10
                assert mock_get.call_count == 1

                # Second call — should read from parquet, no additional HTTP
                df2 = get_intraday_around("GM", t0, "evt_cache_test")
                assert len(df2) == 10
                assert mock_get.call_count == 1  # still 1 — no second fetch

        # DataFrames should be equivalent
        pd.testing.assert_frame_equal(df1.reset_index(), df2.reset_index())


# ---------------------------------------------------------------------------
# Test 3: resample equity 15min
# ---------------------------------------------------------------------------

class TestResampleEquity15min:
    def test_resample_equity_15min(self, tmp_path, monkeypatch):
        """390 1m bars (full equity session 09:30–16:00) → exactly 26 bars at 15min."""
        from backtest import price_fetch
        from backtest.price_fetch import get_intraday_resampled

        monkeypatch.setattr(price_fetch, "_CACHE_DIR_OVERRIDE", tmp_path)

        # 390 minutes = 09:30:00 to 15:59:00 (one NYSE session)
        session_start = datetime(2024, 6, 3, 9, 30, tzinfo=timezone.utc)
        start_ms = int(session_start.timestamp() * 1000)
        bars = _make_bars(390, start_ms)

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = _polygon_response(bars)

        t0 = datetime(2024, 6, 3, 10, 0, tzinfo=timezone.utc)

        with patch.dict(os.environ, {"POLYGON_API_KEY": "test_key_abc"}):
            with patch("backtest.price_fetch.requests.get", return_value=mock_response):
                df = get_intraday_resampled("GM", t0, "evt_equity_15m", resolution="15min")

        # 390 1m bars / 15 = 26 bars
        assert len(df) == 26, f"Expected 26 bars, got {len(df)}"
        assert "close" in df.columns
        assert "open" in df.columns


# ---------------------------------------------------------------------------
# Test 4: resample crypto 15min — no dropna
# ---------------------------------------------------------------------------

class TestResampleCrypto15min:
    def test_resample_crypto_15min(self, tmp_path, monkeypatch):
        """1440 1m bars (24h crypto) → 96 bars at 15min. Crypto: no dropna."""
        from backtest import price_fetch
        from backtest.price_fetch import get_intraday_resampled

        monkeypatch.setattr(price_fetch, "_CACHE_DIR_OVERRIDE", tmp_path)

        # 1440 minutes = 24h, starting midnight UTC
        day_start = datetime(2024, 6, 1, 0, 0, tzinfo=timezone.utc)
        start_ms = int(day_start.timestamp() * 1000)
        bars = _make_bars(1440, start_ms)

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = _polygon_response(bars)

        t0 = datetime(2024, 6, 1, 12, 0, tzinfo=timezone.utc)

        with patch.dict(os.environ, {"POLYGON_API_KEY": "test_key_abc"}):
            with patch("backtest.price_fetch.requests.get", return_value=mock_response):
                df = get_intraday_resampled("BTC", t0, "evt_crypto_15m", resolution="15min")

        # 1440 / 15 = 96 bars — all kept because crypto has no off-session gaps
        assert len(df) == 96, f"Expected 96 bars, got {len(df)}"


# ---------------------------------------------------------------------------
# Test 5: pagination
# ---------------------------------------------------------------------------

class TestPagination:
    def test_pagination(self, tmp_path, monkeypatch):
        """50001 rows split across two pages → len == 50001, no duplicates."""
        from backtest import price_fetch
        from backtest.price_fetch import fetch_polygon_1m

        # We don't need the cache override here since fetch_polygon_1m is lower-level
        # but set it anyway for safety
        monkeypatch.setattr(price_fetch, "_CACHE_DIR_OVERRIDE", tmp_path)

        start_ms = int(datetime(2024, 1, 1, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)

        # Page 1: 50000 bars
        page1_bars = _make_bars(50000, start_ms)
        page1_resp = _polygon_response(page1_bars, next_url="https://api.polygon.io/v2/aggs/next?cursor=abc")

        # Page 2: 1 bar (distinct timestamp — offset by 50000 minutes)
        page2_start_ms = start_ms + 50000 * 60_000
        page2_bars = _make_bars(1, page2_start_ms)
        page2_resp = _polygon_response(page2_bars, next_url=None)

        mock_resp1 = MagicMock()
        mock_resp1.status_code = 200
        mock_resp1.json.return_value = page1_resp

        mock_resp2 = MagicMock()
        mock_resp2.status_code = 200
        mock_resp2.json.return_value = page2_resp

        with patch.dict(os.environ, {"POLYGON_API_KEY": "test_key_abc", "POLYGON_TIER": "paid"}):
            with patch("backtest.price_fetch.requests.get", side_effect=[mock_resp1, mock_resp2]):
                df = fetch_polygon_1m("GM", "2024-01-01", "2024-01-31")

        assert len(df) == 50001, f"Expected 50001 rows, got {len(df)}"
        # No duplicate timestamps
        assert df.index.duplicated().sum() == 0, "Duplicate timestamps found"


# ---------------------------------------------------------------------------
# Test 6: missing data raises PriceDataMissingError
# ---------------------------------------------------------------------------

class TestMissingDataRaises:
    def test_missing_data_raises(self, tmp_path, monkeypatch):
        """Empty results list → PriceDataMissingError; no parquet file written."""
        from backtest import price_fetch
        from backtest.price_fetch import get_intraday_around, PriceDataMissingError

        monkeypatch.setattr(price_fetch, "_CACHE_DIR_OVERRIDE", tmp_path)

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {"results": [], "count": 0, "status": "OK"}

        t0 = datetime(2024, 6, 1, 10, 0, tzinfo=timezone.utc)

        with patch.dict(os.environ, {"POLYGON_API_KEY": "test_key_abc"}):
            with patch("backtest.price_fetch.requests.get", return_value=mock_response):
                with pytest.raises(PriceDataMissingError):
                    get_intraday_around("GM", t0, "evt_missing_data")

        # No parquet should have been created
        parquet_files = list(tmp_path.glob("*.parquet"))
        assert len(parquet_files) == 0, f"Unexpected parquet files: {parquet_files}"


# ---------------------------------------------------------------------------
# Test 7: API key absent → EnvironmentError before any HTTP call
# ---------------------------------------------------------------------------

class TestApiKeyAbsent:
    def test_api_key_absent(self, monkeypatch):
        """All API key env vars unset → EnvironmentError raised before any HTTP call."""
        from backtest.price_fetch import fetch_polygon_1m

        # Remove all possible API key env vars
        monkeypatch.delenv("POLYGON_API_KEY", raising=False)
        monkeypatch.delenv("POLYGON_API_KEY_STOCKS", raising=False)
        monkeypatch.delenv("POLYGON_API_KEY_CRYPTO", raising=False)

        with patch("backtest.price_fetch.requests.get") as mock_get:
            with pytest.raises(EnvironmentError, match="POLYGON_API_KEY"):
                fetch_polygon_1m("GM", "2024-01-01", "2024-01-31")

            # HTTP must never have been called
            mock_get.assert_not_called()


# ---------------------------------------------------------------------------
# Test 8: rate limiting — free tier sleeps 12s between calls, paid tier 50ms
# ---------------------------------------------------------------------------

class TestRateLimiting:
    def _mock_resp(self, n_bars=1):
        start_ms = int(datetime(2024, 6, 1, 0, 0, tzinfo=timezone.utc).timestamp() * 1000)
        bars = _make_bars(n_bars, start_ms)
        m = MagicMock()
        m.status_code = 200
        m.json.return_value = _polygon_response(bars)
        return m

    def test_free_tier_10_calls_sleep_108s(self, tmp_path, monkeypatch):
        """Free tier: 10 sequential fetches accumulate 9 × 12s = 108s of sleep."""
        import backtest.price_fetch as pf

        sleep_durations = []

        def mock_sleep(d):
            sleep_durations.append(d)

        def mock_monotonic():
            return 0.0  # always returns 0 → elapsed always 0 < throttle → always sleeps

        mock_resp = self._mock_resp()

        with patch.dict(os.environ, {"POLYGON_API_KEY": "key", "POLYGON_TIER": "free"}):
            with patch("backtest.price_fetch.time.sleep", mock_sleep):
                with patch("backtest.price_fetch.time.monotonic", mock_monotonic):
                    with patch("backtest.price_fetch.requests.get", return_value=mock_resp):
                        monkeypatch.setattr(pf, "_CACHE_DIR_OVERRIDE", tmp_path)
                        for i in range(10):
                            pf.fetch_polygon_1m("GM", "2024-06-01", "2024-06-01")

        total_throttle_sleep = sum(sleep_durations)
        # 9 inter-call sleeps × 12s = 108s (first call never throttled)
        assert total_throttle_sleep >= 108.0, (
            f"Expected >= 108s of throttle sleep for 10 free-tier calls, "
            f"got {total_throttle_sleep:.1f}s (sleep calls: {sleep_durations})"
        )

    def test_paid_tier_10_calls_under_1s(self, tmp_path, monkeypatch):
        """Paid tier: 10 sequential fetches total < 1s of sleep (9 × 50ms = 450ms)."""
        import backtest.price_fetch as pf

        sleep_durations = []

        def mock_sleep(d):
            sleep_durations.append(d)

        def mock_monotonic():
            return 0.0

        mock_resp = self._mock_resp()

        with patch.dict(os.environ, {"POLYGON_API_KEY": "key", "POLYGON_TIER": "paid"}):
            with patch("backtest.price_fetch.time.sleep", mock_sleep):
                with patch("backtest.price_fetch.time.monotonic", mock_monotonic):
                    with patch("backtest.price_fetch.requests.get", return_value=mock_resp):
                        monkeypatch.setattr(pf, "_CACHE_DIR_OVERRIDE", tmp_path)
                        for i in range(10):
                            pf.fetch_polygon_1m("GM", "2024-06-01", "2024-06-01")

        total_throttle_sleep = sum(sleep_durations)
        assert total_throttle_sleep < 1.0, (
            f"Expected < 1s of throttle sleep for 10 paid-tier calls, "
            f"got {total_throttle_sleep:.3f}s"
        )


# ---------------------------------------------------------------------------
# Test 9: historical ceiling — free tier rejects events older than 2 years
# ---------------------------------------------------------------------------

class TestHistoricalCeiling:
    def test_old_event_raises_on_free_tier(self, monkeypatch):
        """Fetch for event >2 years old raises PriceDataMissingError with helpful message."""
        from backtest.price_fetch import fetch_polygon_1m, PriceDataMissingError

        # Use a date well beyond 2 years ago (2019 is safely outside the 2yr window)
        ancient_start = "2019-01-01"

        with patch.dict(os.environ, {"POLYGON_API_KEY": "key", "POLYGON_TIER": "free"}):
            with patch("backtest.price_fetch.requests.get") as mock_get:
                with pytest.raises(PriceDataMissingError, match="free tier"):
                    fetch_polygon_1m("GM", ancient_start, "2019-01-31")

                mock_get.assert_not_called()

    def test_paid_tier_bypasses_ceiling_check(self, monkeypatch, tmp_path):
        """Paid tier never raises the ceiling error regardless of date."""
        import backtest.price_fetch as pf
        from backtest.price_fetch import fetch_polygon_1m

        bars = _make_bars(5, int(datetime(2019, 1, 1, 0, 0, tzinfo=timezone.utc).timestamp() * 1000))
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = _polygon_response(bars)

        monkeypatch.setattr(pf, "_CACHE_DIR_OVERRIDE", tmp_path)
        with patch.dict(os.environ, {"POLYGON_API_KEY": "key", "POLYGON_TIER": "paid"}):
            with patch("backtest.price_fetch.requests.get", return_value=mock_resp):
                df = fetch_polygon_1m("GM", "2019-01-01", "2019-01-31")
        assert len(df) == 5
