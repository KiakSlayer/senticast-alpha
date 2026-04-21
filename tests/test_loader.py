"""
tests/test_loader.py — Phase 3 loader + signed CAR contract tests.

Covers the spec in the /swarm-orchestration request:
  * load_events returns the canonical columns with types populated
  * compute_signed_car returns finite bps on a real GM event
  * BTC event: crypto path (no benchmark, raw returns)
  * Sign correctness: DOWN + falling -> positive; DOWN + rising -> negative
  * Horizon routing: <= 1440 min uses intraday; > 1440 min uses daily
  * Beta window excludes [t0-10d, t0] contamination zone
  * No live Polygon calls during CAR computation
"""
from __future__ import annotations

import math
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd
import pytest

import sys
_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "backend"))

from backtest import loader  # noqa: E402


# ── Synthetic fixtures ──────────────────────────────────────────────────────

def _synthetic_daily(start="2025-01-01", periods=200, start_price=100.0, drift=0.0):
    idx = pd.date_range(start, periods=periods, freq="D", tz="UTC")
    prices = start_price * np.exp(np.cumsum(np.full(periods, drift)))
    return pd.DataFrame({"close": prices}, index=idx)


def _synthetic_intraday(start="2025-05-08 14:00:00", periods=600, start_price=50.0, drift=0.0):
    idx = pd.date_range(start, periods=periods, freq="1min", tz="UTC")
    prices = start_price * np.exp(np.cumsum(np.full(periods, drift)))
    return pd.DataFrame({"close": prices}, index=idx)


def _gm_event(ts="2025-05-08T15:00:00+00:00", direction="up", z=3.0):
    return {
        "event_id": "test-gm-0001",
        "asset_symbol": "GM",
        "entity": "benzinga:body",
        "ts": pd.Timestamp(ts, tz="UTC"),
        "s_surprise": z if direction == "up" else -z,
        "z_threshold_used": 1.5,
        "direction": direction,
        "confidence": 0.8,
        "model_used": "benzinga_symbol_tag",
        "vix_at_ts": 18.0,
        "source_url": "https://example.test/news/gm-article",
    }


def _btc_event(ts="2025-06-01T12:00:00+00:00", direction="up", z=2.0):
    return {
        "event_id": "test-btc-0001",
        "asset_symbol": "BTC",
        "entity": "benzinga:headline",
        "ts": pd.Timestamp(ts, tz="UTC"),
        "s_surprise": z if direction == "up" else -z,
        "z_threshold_used": 1.5,
        "direction": direction,
        "confidence": 0.7,
        "model_used": "benzinga_symbol_tag",
        "vix_at_ts": 15.0,
        "source_url": "https://example.test/news/btc-article",
    }


# ── Contract: benchmark map ────────────────────────────────────────────────

def test_get_benchmark_equity_returns_spy():
    assert loader.get_benchmark("GM") == "SPY"
    assert loader.get_benchmark("F") == "SPY"
    assert loader.get_benchmark("STLA") == "SPY"


def test_get_benchmark_metal_returns_spy_approximation():
    assert loader.get_benchmark("GLD") == "SPY"
    assert loader.get_benchmark("SLV") == "SPY"


def test_get_benchmark_crypto_returns_self():
    assert loader.get_benchmark("BTC") == "SELF"
    assert loader.get_benchmark("ETH") == "SELF"


def test_get_benchmark_unknown_raises():
    with pytest.raises(ValueError):
        loader.get_benchmark("UNKNOWN")


# ── Contract: load_events ──────────────────────────────────────────────────

def test_load_events_returns_canonical_columns():
    """Runs against the real fired_shocks.unique.jsonl — integration check."""
    df = loader.load_events(min_z=1.5)
    assert set(loader.EVENT_COLUMNS).issubset(df.columns), (
        f"missing cols: {set(loader.EVENT_COLUMNS) - set(df.columns)}"
    )
    # 101 primary events per Phase 1 state; tolerate small future churn
    assert len(df) >= 50, f"expected at least 50 primary events, got {len(df)}"
    assert df["ts"].dt.tz is not None
    assert (df["s_surprise"].abs() >= 1.5).all()
    assert df["direction"].isin({"up", "down"}).all()


def test_load_events_filters_min_z():
    df = loader.load_events(min_z=3.0)
    assert (df["s_surprise"].abs() >= 3.0).all()


# ── Contract: signed CAR sign semantics ────────────────────────────────────

def test_signed_car_down_shock_price_falls_is_positive():
    """DOWN shock + falling price -> predicted direction matched -> positive CAR."""
    t0 = pd.Timestamp("2025-05-08T15:00:00", tz="UTC")
    # Daily series drifting down after t0
    daily = _synthetic_daily(start="2025-01-01", periods=200, start_price=100.0, drift=0.0)
    # Inject a 2% drop at horizon bar
    mask = daily.index >= t0
    daily.loc[mask, "close"] = daily.loc[mask, "close"] * np.linspace(1.0, 0.98, mask.sum())
    # Flat benchmark -> abnormal = asset return
    bench = _synthetic_daily(start="2025-01-01", periods=200, start_price=500.0, drift=0.0)

    event = _gm_event(ts=t0.isoformat(), direction="down", z=3.0)
    car = loader.compute_signed_car(event, daily, None, bench, horizon_minutes=5 * 1440)
    assert car is not None
    assert car > 0, f"DOWN shock + falling price expected positive CAR, got {car:.2f} bps"


def test_signed_car_down_shock_price_rises_is_negative():
    """DOWN shock + rising price -> signal wrong direction -> negative CAR."""
    t0 = pd.Timestamp("2025-05-08T15:00:00", tz="UTC")
    daily = _synthetic_daily(start="2025-01-01", periods=200, start_price=100.0, drift=0.0)
    mask = daily.index >= t0
    daily.loc[mask, "close"] = daily.loc[mask, "close"] * np.linspace(1.0, 1.02, mask.sum())
    bench = _synthetic_daily(start="2025-01-01", periods=200, start_price=500.0, drift=0.0)

    event = _gm_event(ts=t0.isoformat(), direction="down", z=3.0)
    car = loader.compute_signed_car(event, daily, None, bench, horizon_minutes=5 * 1440)
    assert car is not None
    assert car < 0, f"DOWN shock + rising price expected negative CAR, got {car:.2f} bps"


def test_signed_car_up_shock_price_rises_is_positive():
    t0 = pd.Timestamp("2025-05-08T15:00:00", tz="UTC")
    daily = _synthetic_daily(start="2025-01-01", periods=200, start_price=100.0, drift=0.0)
    mask = daily.index >= t0
    daily.loc[mask, "close"] = daily.loc[mask, "close"] * np.linspace(1.0, 1.02, mask.sum())
    bench = _synthetic_daily(start="2025-01-01", periods=200, start_price=500.0, drift=0.0)

    event = _gm_event(ts=t0.isoformat(), direction="up", z=3.0)
    car = loader.compute_signed_car(event, daily, None, bench, horizon_minutes=5 * 1440)
    assert car is not None
    assert car > 0


# ── Contract: BTC crypto path documented (no benchmark beta adjustment) ────

def test_signed_car_btc_runs_without_benchmark(caplog):
    """Crypto path: benchmark_daily=None should not error; returns raw-return CAR."""
    t0 = pd.Timestamp("2025-06-01T12:00:00", tz="UTC")
    # Flat 50000 through t0+1d, step to 50000*1.05 from t0+2d onwards.
    # Forward window [t0, t0+5d] sees first=50000, last=52500 -> log(1.05).
    idx = pd.date_range("2025-01-01", periods=200, freq="D", tz="UTC")
    closes = np.full(200, 50000.0)
    step_boundary = t0 + pd.Timedelta(days=2)
    closes[idx >= step_boundary] = 50000.0 * 1.05
    daily = pd.DataFrame({"close": closes}, index=idx)

    event = _btc_event(ts=t0.isoformat(), direction="up", z=2.0)

    with caplog.at_level("DEBUG", logger="backtest.loader"):
        car = loader.compute_signed_car(
            event, daily, None, None, horizon_minutes=5 * 1440
        )
    assert car is not None
    assert math.isfinite(car)
    # Raw returns path: exactly log(1.05) * 10_000 ≈ 487.9 bps.
    expected_bps = math.log(1.05) * 10_000
    assert abs(car - expected_bps) < 1.0, (
        f"BTC raw-return CAR {car:.2f} bps differs from expected "
        f"log(1.05)*1e4 = {expected_bps:.2f} bps"
    )


# ── Contract: horizon routing ──────────────────────────────────────────────

def test_horizon_routing_intraday_used_for_le_1day():
    """Horizons <= 1440 min should read from intraday; daily must NOT be needed."""
    t0 = pd.Timestamp("2025-05-08T15:00:00", tz="UTC")
    # Intraday series: 5 hours of 1m bars around t0, clean drift up
    intraday = _synthetic_intraday(
        start=(t0 - pd.Timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S"),
        periods=300,
        start_price=50.0,
        drift=0.0001,
    )
    event = _gm_event(ts=t0.isoformat(), direction="up", z=3.0)

    # asset_daily=None -> must still succeed because router picks intraday
    car = loader.compute_signed_car(event, None, intraday, None, horizon_minutes=60)
    assert car is not None
    assert math.isfinite(car)


def test_horizon_routing_daily_used_for_gt_1day():
    """Horizons > 1440 min should read daily, not intraday."""
    t0 = pd.Timestamp("2025-05-08T15:00:00", tz="UTC")
    daily = _synthetic_daily(start="2025-01-01", periods=200, start_price=100.0, drift=0.0)
    mask = daily.index >= t0
    daily.loc[mask, "close"] = daily.loc[mask, "close"] * np.linspace(1.0, 1.01, mask.sum())
    event = _gm_event(ts=t0.isoformat(), direction="up", z=3.0)
    # intraday=None -> must still succeed
    car = loader.compute_signed_car(event, daily, None, None, horizon_minutes=5 * 1440)
    assert car is not None
    assert math.isfinite(car)


def test_no_live_polygon_call_during_car_computation():
    """price_fetch.fetch_polygon_1m must never be invoked from loader paths."""
    t0 = pd.Timestamp("2025-05-08T15:00:00", tz="UTC")
    daily = _synthetic_daily(start="2025-01-01", periods=200)
    intraday = _synthetic_intraday(
        start=(t0 - pd.Timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S"),
        periods=300,
    )
    event = _gm_event(ts=t0.isoformat())

    with mock.patch("backtest.price_fetch.fetch_polygon_1m") as mock_fetch:
        loader.compute_signed_car(event, daily, intraday, None, horizon_minutes=60)
        loader.compute_signed_car(event, daily, intraday, None, horizon_minutes=5 * 1440)
        assert not mock_fetch.called, "loader MUST NOT call Polygon during CAR computation"


# ── Contract: beta window boundary ─────────────────────────────────────────

def test_beta_window_excludes_contamination_zone():
    """Beta window is [t0-70d, t0-10d]. Data in [t0-10d, t0] must NOT shift beta."""
    t0 = pd.Timestamp("2025-05-08", tz="UTC")
    # Build two benchmark series that differ ONLY in the [t0-10d, t0] window.
    # If the beta window correctly excludes that zone, the two estimates must
    # be equal within float tolerance.
    idx = pd.date_range("2025-01-01", periods=200, freq="D", tz="UTC")
    asset = pd.DataFrame(
        {"close": 100.0 * np.exp(np.cumsum(np.full(200, 0.001)))},
        index=idx,
    )
    bench_base = pd.DataFrame(
        {"close": 500.0 * np.exp(np.cumsum(np.full(200, 0.0005)))},
        index=idx,
    )
    bench_contaminated = bench_base.copy()
    contamination_zone = (bench_contaminated.index >= t0 - pd.Timedelta(days=10)) & (
        bench_contaminated.index <= t0
    )
    bench_contaminated.loc[contamination_zone, "close"] *= 1.5  # large perturbation

    beta_clean = loader._estimate_beta(asset, bench_base, t0)
    beta_contam = loader._estimate_beta(asset, bench_contaminated, t0)
    assert math.isclose(beta_clean, beta_contam, rel_tol=1e-9, abs_tol=1e-12), (
        f"beta window leaked into contamination zone: clean={beta_clean}, "
        f"contam={beta_contam}"
    )


def test_beta_window_includes_lookback_zone():
    """Contamination of [t0-70d, t0-10d] MUST change beta — proves window is active."""
    t0 = pd.Timestamp("2025-05-08", tz="UTC")
    idx = pd.date_range("2025-01-01", periods=200, freq="D", tz="UTC")
    asset = pd.DataFrame(
        {"close": 100.0 * np.exp(np.cumsum(np.full(200, 0.001)))},
        index=idx,
    )
    bench_base = pd.DataFrame(
        {"close": 500.0 * np.exp(np.cumsum(np.full(200, 0.0005)))},
        index=idx,
    )
    bench_perturbed = bench_base.copy()
    zone = (bench_perturbed.index >= t0 - pd.Timedelta(days=70)) & (
        bench_perturbed.index < t0 - pd.Timedelta(days=10)
    )
    bench_perturbed.loc[zone, "close"] *= 1.5

    beta_clean = loader._estimate_beta(asset, bench_base, t0)
    beta_perturbed = loader._estimate_beta(asset, bench_perturbed, t0)
    assert not math.isclose(beta_clean, beta_perturbed, rel_tol=1e-3), (
        f"beta window did not pick up lookback perturbation: "
        f"clean={beta_clean}, perturbed={beta_perturbed}"
    )


# ── Integration smoke: GM event end-to-end ─────────────────────────────────

def test_real_gm_event_finite_car():
    """Pick a GM event from the real corpus and verify compute_signed_car
    returns a finite bps value at +1d (daily parquet always available)."""
    events = loader.load_events(min_z=1.5)
    gm_events = events[events["asset_symbol"] == "GM"]
    if gm_events.empty:
        pytest.skip("no GM events in corpus")
    event = gm_events.iloc[0].to_dict()

    daily, intraday, bench = loader.load_sources_for_event(event)
    car = loader.compute_signed_car(event, daily, intraday, bench, horizon_minutes=1440)
    assert car is not None, "GM +1d should have daily-parquet coverage"
    assert math.isfinite(car)
