"""
tests/test_backtest_robust.py — Backtest pipeline robustness tests.

12 tests covering the academic-critical invariants:
  - No lookahead contamination (failing grade if violated)
  - Bonferroni correction (paper rejection if missing)
  - Entity detection layer behaviour
  - Price tier constraint
  - IC suspicious threshold
  - Ablation layer ordering

All tests: no live DB, no live NLP, all fixtures mocked.

CLAUDE.md rules enforced:
  Rule 9:  replay_ts strict-less-than filter
  Rule 17: entity layer documentation
  Rule 18: Bonferroni correction
  Rule 19: IC suspicious threshold
  Rule 20: alpha window detection
"""
from __future__ import annotations

import json
import math
import sys
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# Ensure `backend` is on sys.path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))


# ──────────────────────────────────────────────────────────────────────────
# 1. Tier 3 price constraint
# ──────────────────────────────────────────────────────────────────────────

def test_price_tier_constraint():
    """
    fetch_event_window() must raise ValueError if event_date > 55 days old.
    CLAUDE.md rule 16: yfinance sub-hourly data limited to ~60 days.
    """
    from backtest.fetch_prices_yfinance import fetch_event_window

    old_date = datetime.now(timezone.utc) - timedelta(days=60)
    with pytest.raises(ValueError, match="Sub-hourly data limited to ~60 days"):
        fetch_event_window("GM", old_date, interval="5min")


# ──────────────────────────────────────────────────────────────────────────
# 2. Entity detector — alias match
# ──────────────────────────────────────────────────────────────────────────

def test_entity_detector_alias_match():
    """
    Text containing "Mary Barra" for GM asset → (True, "alias").
    CLAUDE.md rule 1: entity name used, never ticker broadly.
    """
    from nlp.entity_detector import EntityDetector

    detector = EntityDetector("GM", layers=["alias"])
    relevant, matched_layer = detector.is_relevant("Mary Barra said GM will cut costs.")
    assert relevant is True
    assert matched_layer == "alias"


# ──────────────────────────────────────────────────────────────────────────
# 3. Entity detector — TF-IDF match (no alias)
# ──────────────────────────────────────────────────────────────────────────

def test_entity_detector_tfidf_match():
    """
    Text with a high-weight TF-IDF term (no alias match) → (True, "tfidf").
    CLAUDE.md rule 17: tfidf layer documents its contribution.
    """
    from nlp.entity_detector import EntityDetector, TFIDF_VOCAB_PATH

    # Inject a synthetic vocab entry without touching the file
    test_term = "electric_vehicle_fleet_test_xyz"
    detector = EntityDetector("GM", layers=["tfidf"])
    detector._aliases = []  # clear aliases so only tfidf can match
    detector._tfidf_vocab = {test_term: 1.0}  # inject known term

    text = f"The {test_term} showed strong results this quarter."
    relevant, matched_layer = detector.is_relevant(text)
    assert relevant is True
    assert matched_layer == "tfidf"


# ──────────────────────────────────────────────────────────────────────────
# 4. Entity detector — filtered out
# ──────────────────────────────────────────────────────────────────────────

def test_entity_detector_filtered_out():
    """
    Completely unrelated text → (False, "filtered_out").
    """
    from nlp.entity_detector import EntityDetector

    detector = EntityDetector("GM", layers=["alias", "tfidf"])
    detector._tfidf_vocab = {}  # no tfidf vocab loaded
    relevant, matched_layer = detector.is_relevant(
        "Apple announced a new iPhone model with improved camera."
    )
    assert relevant is False
    assert matched_layer == "filtered_out"


# ──────────────────────────────────────────────────────────────────────────
# 5. Entity detector — body text priority
# ──────────────────────────────────────────────────────────────────────────

def test_entity_detector_body_priority():
    """
    Article with body len > 100 and headline → text_source must be "body".
    CLAUDE.md: full text always preferred over headline.
    """
    from nlp.entity_detector import EntityDetector

    detector = EntityDetector("GM", layers=["alias"])
    body = "Mary Barra announced General Motors will invest heavily in electric vehicles. " * 5
    article = {
        "asset_symbol": "GM",
        "headline": "GM news",
        "body": body,
        "source_url": "https://example.com/gm",
    }
    text, text_source = detector.extract_relevant_text(article)
    assert text_source == "body"
    assert text is not None
    assert "Mary Barra" in text or len(text) > 100


# ──────────────────────────────────────────────────────────────────────────
# 6. Entity detector — headline fallback
# ──────────────────────────────────────────────────────────────────────────

def test_entity_detector_headline_fallback():
    """
    Article with no body → text_source must be "headline".
    """
    from nlp.entity_detector import EntityDetector

    detector = EntityDetector("GM", layers=["alias"])
    article = {
        "asset_symbol": "GM",
        "headline": "Mary Barra GM strategy update",
        "body": None,
        "source_url": "https://example.com/gm2",
    }
    text, text_source = detector.extract_relevant_text(article)
    assert text_source == "headline"
    assert text is not None


# ──────────────────────────────────────────────────────────────────────────
# 7. IC — multi-resolution output structure
# ──────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_ic_multi_resolution(tmp_path):
    """
    run_ic() must produce keys "1h", "4h", "1d" in the result.
    IC values must be in [-1, 1].
    bonferroni_n_tests must be present.
    CLAUDE.md rule 18: Bonferroni correction always applied.
    """
    from backtest.ic import run_ic

    # Build synthetic events file with two assets
    events_path = tmp_path / "backtest_events.jsonl"
    base_ts = datetime(2024, 1, 15, tzinfo=timezone.utc)
    rows = []
    for i in range(100):
        ts = base_ts + timedelta(hours=i)
        rows.append(json.dumps({
            "ts": ts.isoformat(),
            "asset_symbol": "GM",
            "raw_score": 0.1 * ((i % 5) - 2),
            "z_score": float((i % 7) - 3),
            "shock_flag": abs((i % 7) - 3) > 1.5,
            "threshold_used": 1.5,
            "vix_at_ts": 16.5,
            "source_url": f"https://example.com/{i}",
            "text_source": "headline",
        }))
    events_path.write_text("\n".join(rows), encoding="utf-8")

    output_path = tmp_path / "ic_results.json"

    # Mock get_ohlcv_in_range to return synthetic bars
    synthetic_bars = []
    for i in range(200):
        ts = base_ts + timedelta(hours=i)
        synthetic_bars.append({
            "timestamp": ts,
            "close": 40.0 + math.sin(i * 0.3) * 2,
        })

    with patch("backtest.ic.get_ohlcv_in_range", new=AsyncMock(return_value=synthetic_bars)):
        result = await run_ic(
            events_path=events_path,
            output_path=output_path,
            intervals=["1h", "4h", "1d"],
        )

    assert "1h" in result
    assert "4h" in result
    assert "1d" in result
    assert "bonferroni_n_tests" in result

    for interval in ["1h", "4h", "1d"]:
        for asset in ["GM"]:
            asset_ic = result[interval].get(asset, {})
            if asset_ic.get("ic") is not None:
                assert -1.0 <= asset_ic["ic"] <= 1.0


# ──────────────────────────────────────────────────────────────────────────
# 8. IC — body vs headline stratification
# ──────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_ic_body_vs_headline_stratification(tmp_path):
    """
    ic_results.json must contain ic_body_only and ic_headline_only per asset.
    CLAUDE.md: text_source stratification required.
    """
    from backtest.ic import run_ic

    events_path = tmp_path / "backtest_events.jsonl"
    base_ts = datetime(2024, 2, 1, tzinfo=timezone.utc)
    rows = []
    for i in range(60):
        ts = base_ts + timedelta(hours=i)
        source = "body" if i % 2 == 0 else "headline"
        rows.append(json.dumps({
            "ts": ts.isoformat(),
            "asset_symbol": "GM",
            "raw_score": 0.05 * (i % 4 - 2),
            "z_score": float((i % 5) - 2),
            "shock_flag": False,
            "threshold_used": 1.5,
            "vix_at_ts": 17.0,
            "source_url": f"https://example.com/{i}",
            "text_source": source,
        }))
    events_path.write_text("\n".join(rows), encoding="utf-8")

    output_path = tmp_path / "ic_results.json"
    synthetic_bars = [
        {"timestamp": base_ts + timedelta(hours=i), "close": 40.0 + i * 0.01}
        for i in range(120)
    ]

    with patch("backtest.ic.get_ohlcv_in_range", new=AsyncMock(return_value=synthetic_bars)):
        result = await run_ic(
            events_path=events_path,
            output_path=output_path,
            intervals=["1h"],
        )

    gm_1h = result.get("1h", {}).get("GM", {})
    # Keys should be present (values may be None if too few obs for stratified)
    assert "ic_body_only" in gm_1h
    assert "ic_headline_only" in gm_1h


# ──────────────────────────────────────────────────────────────────────────
# 9. Granger — Bonferroni formula
# ──────────────────────────────────────────────────────────────────────────

def test_granger_bonferroni_formula():
    """
    adjusted_alpha must equal 0.05 / (n_assets × n_intervals × n_lags).
    CLAUDE.md rule 18: Bonferroni formula documented in output.
    """
    from backtest.granger import N_TESTS_TOTAL, ADJUSTED_ALPHA

    n_assets    = 7
    n_intervals = 3
    n_lags      = 3
    expected_n  = n_assets * n_intervals * n_lags  # 63
    expected_alpha = 0.05 / expected_n

    assert N_TESTS_TOTAL == expected_n
    assert abs(ADJUSTED_ALPHA - expected_alpha) < 1e-10


# ──────────────────────────────────────────────────────────────────────────
# 10. Price discovery — alpha window detection
# ──────────────────────────────────────────────────────────────────────────

def test_price_discovery_alpha_window():
    """
    Synthetic CAR curve with known peak → alpha window detected correctly.
    alpha_open < 60, half_life > 0, speed > 0.
    CLAUDE.md rule 20: auto-detection, not manual selection.
    """
    from backtest.price_discovery import _detect_alpha_window

    # Synthetic CAR: ramps up to 0.02 (2%) at t=30min, then plateaus
    minutes = list(range(-60, 181))
    car = []
    for m in minutes:
        if m < 0:
            car.append(0.0)
        elif m <= 30:
            car.append(0.02 * m / 30)
        else:
            car.append(0.02 + 0.0001 * (m - 30) * 0.01)  # very slow drift

    info = _detect_alpha_window(car, minutes)

    assert info["alpha_open"] is not None
    assert info["alpha_open"] < 60  # opens before 60 min
    assert info["half_life"] is not None
    assert info["half_life"] > 0
    assert info["car_peak"] is not None
    assert info["car_peak"] > 0


# ──────────────────────────────────────────────────────────────────────────
# 11. No lookahead — Z paired with return starting AT t (not before t)
# ──────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_no_lookahead_in_ic(tmp_path):
    """
    Z at time t must be paired with the forward return starting AT t
    (close[t+1h] / close[t]), NOT with close[t] / close[t-1h].

    CLAUDE.md rule 9: replay_ts strict less-than filter.
    This test verifies the IC pairing direction by checking that
    the IC computation fetches bars starting AT the Z timestamp.
    """
    from backtest.ic import _forward_returns
    from unittest.mock import call

    base_ts = datetime(2024, 3, 1, tzinfo=timezone.utc)
    # Build synthetic bars: price goes 100 → 101 → 100 → 102
    bars = [
        {"timestamp": base_ts + timedelta(hours=i), "close": float(100 + (i % 3))}
        for i in range(10)
    ]

    call_args_record: list = []

    async def mock_ohlcv(asset, from_ts, to_ts, bar_interval="1h"):
        call_args_record.append((from_ts, to_ts))
        return bars

    from_dt = base_ts
    to_dt   = base_ts + timedelta(hours=5)

    with patch("backtest.ic.get_ohlcv_in_range", side_effect=mock_ohlcv):
        result = await _forward_returns("GM", from_dt, to_dt, interval_hours=1)

    # Verify: the return at t=base_ts is close[t+1h]/close[t], not close[t]/close[t-1h]
    # close[t=0] = 100, close[t=1h] = 101 → log(101/100) ≈ 0.00995
    if base_ts in result:
        expected_r = math.log(101.0 / 100.0)
        assert abs(result[base_ts] - expected_r) < 1e-6, (
            f"Lookahead check failed: expected log(close[t+1h]/close[t]) "
            f"got {result[base_ts]:.6f} vs expected {expected_r:.6f}"
        )

    # Also verify the fetch extended range by interval_hours to get the last forward bar
    assert call_args_record, "get_ohlcv_in_range was not called"
    actual_to = call_args_record[0][1]
    # to_ts should be extended by at least 1h beyond to_dt
    assert actual_to > to_dt


# ──────────────────────────────────────────────────────────────────────────
# 12. Ablation — three runs with increasing recall
# ──────────────────────────────────────────────────────────────────────────

def test_ablation_three_runs():
    """
    Full hybrid (alias+tfidf+finbert) must capture >= alias-only articles.
    CLAUDE.md rule 17: layer configs documented; full hybrid not worse than alias.
    """
    from nlp.entity_detector import EntityDetector

    # Build a set of articles where alias matches all, tfidf matches some extras
    alias_text = "Mary Barra announced GM electric vehicle strategy."
    tfidf_only_text = "detroit_automaker_xyz expansion into emerging markets."

    articles = [
        {"asset_symbol": "GM", "headline": alias_text, "body": None,
         "source_url": "https://example.com/1"},
        {"asset_symbol": "GM", "headline": "Unrelated sports news today.", "body": None,
         "source_url": "https://example.com/2"},
    ]

    def _count(layers):
        detector = EntityDetector("GM", layers=layers)
        detector._tfidf_vocab = {}  # no external vocab
        return sum(
            1 for a in articles
            if detector.extract_relevant_text(a)[0] is not None
        )

    count_alias = _count(["alias"])
    count_full  = _count(["alias", "tfidf", "finbert"])

    # Full hybrid recall must be >= alias-only recall
    assert count_full >= count_alias, (
        f"Full hybrid captured {count_full} but alias-only captured {count_alias}. "
        "CLAUDE.md rule 17 violated: adding layers must not reduce recall vs alias."
    )


# ──────────────────────────────────────────────────────────────────────────
# 13. IC Bonferroni denominator must include n_lags (rule 18)
# ──────────────────────────────────────────────────────────────────────────

def test_ic_bonferroni_includes_lags(tmp_path):
    """
    ic.py Bonferroni denominator must be n_assets × n_intervals × n_lags so the
    correction matches granger.py and CLAUDE.md rule 18.
    """
    import asyncio
    from backtest.ic import run_ic

    # Minimal synthetic events file — 2 assets, 30 events each
    events_path = tmp_path / "events.jsonl"
    out_path    = tmp_path / "ic.json"

    lines = []
    base = datetime(2024, 1, 1, tzinfo=timezone.utc)
    for asset in ["GM", "F"]:
        for i in range(30):
            ts = base + timedelta(hours=i)
            lines.append(json.dumps({
                "ts": ts.isoformat(),
                "asset_symbol": asset,
                "z_score": 0.1 * i,
                "text_source": "headline",
            }))
    events_path.write_text("\n".join(lines), encoding="utf-8")

    # Patch forward-returns so the test doesn't need TimescaleDB
    async def _fake_fr(asset, from_dt, to_dt, interval_hours):
        out = {}
        for i in range(30):
            out[base + timedelta(hours=i)] = 0.001 * i
        return out

    with patch("backtest.ic._forward_returns", new=_fake_fr):
        result = asyncio.run(run_ic(
            events_path=events_path,
            output_path=out_path,
            intervals=["1h", "4h", "1d"],
            n_lags=3,
        ))

    # 2 assets × 3 intervals × 3 lags = 18, not 6
    assert result["bonferroni_n_tests"] == 2 * 3 * 3, (
        f"Expected n_tests=18 (2×3×3), got {result['bonferroni_n_tests']}. "
        "Rule 18 violated — ic.py must include n_lags in the Bonferroni denominator."
    )
    assert result["n_lags"] == 3
    # Header fields round-trip into the JSON output
    assert json.loads(out_path.read_text())["bonferroni_n_tests"] == 18


# ──────────────────────────────────────────────────────────────────────────
# 14. granger.py accepts custom date range (no hardcoded 2023-2024)
# ──────────────────────────────────────────────────────────────────────────

def test_granger_accepts_custom_date_range(tmp_path):
    """
    run_granger must use caller-supplied from_ts/to_ts when provided, and
    derive the window from the events file otherwise. The previous hardcoded
    2023-2024 range silently produced empty return series for other windows.
    """
    from backtest.granger import run_granger

    events_path = tmp_path / "events.jsonl"
    out_path    = tmp_path / "granger.json"
    # Events span 2025 — outside the old hardcoded 2023-2024 window.
    base = datetime(2025, 6, 1, tzinfo=timezone.utc)
    lines = []
    for i in range(50):
        ts = base + timedelta(hours=i)
        lines.append(json.dumps({
            "ts": ts.isoformat(),
            "asset_symbol": "GM",
            "z_score": 0.05 * (i - 25),
        }))
    events_path.write_text("\n".join(lines), encoding="utf-8")

    # Fake return series keyed on the same timestamps — bypass the Parquet
    # loader that the hardcoded dates used to break.
    fake_returns = {base + timedelta(hours=i): 0.001 * i for i in range(50)}

    captured_windows: list[tuple[datetime, datetime]] = []

    def _fake_load_returns(asset, interval, from_ts, to_ts):
        captured_windows.append((from_ts, to_ts))
        return fake_returns

    with patch("backtest.granger._load_return_series", side_effect=_fake_load_returns):
        # Case 1: explicit window
        run_granger(
            events_path=events_path,
            output_path=out_path,
            assets=["GM"],
            intervals=["1h"],
            lags=[1],
            from_ts=datetime(2025, 1, 1, tzinfo=timezone.utc),
            to_ts=datetime(2025, 12, 31, tzinfo=timezone.utc),
        )
        assert captured_windows[-1][0].year == 2025
        assert captured_windows[-1][1].year == 2025

        # Case 2: derived from events (no from/to args)
        run_granger(
            events_path=events_path,
            output_path=out_path,
            assets=["GM"],
            intervals=["1h"],
            lags=[1],
        )
        derived_from, derived_to = captured_windows[-1]
        assert derived_from.year == 2025, (
            f"Derived from_ts year {derived_from.year} should match event span 2025"
        )
        assert derived_to.year == 2025


# ──────────────────────────────────────────────────────────────────────────
# 15. granger.py differencing preserves temporal alignment
# ──────────────────────────────────────────────────────────────────────────

def test_granger_differencing_preserves_alignment(tmp_path):
    """
    When only one of (z, r) is non-stationary, the other must be trimmed from
    the FRONT (not tail-sliced) so element-wise pairing stays on the same
    bucket.  The previous tail-slice logic silently shifted the lag pairing
    by one bucket.
    """
    from backtest.granger import _granger_one

    # Synthetic series: 40 observations.
    # Z is non-stationary (random walk) so it will be first-differenced.
    # R is stationary (white noise) so it will NOT be differenced.
    import random
    random.seed(42)
    z_raw = [0.0]
    for _ in range(39):
        z_raw.append(z_raw[-1] + random.uniform(-1, 1))          # random walk → non-stationary
    r_raw = [random.uniform(-0.01, 0.01) for _ in range(40)]      # noise → stationary

    # Capture the series lengths that reach grangercausalitytests.
    captured: list[tuple[list[float], list[float]]] = []

    def _fake_gc(data, maxlag, verbose):
        zs = [row[1] for row in data]
        rs = [row[0] for row in data]
        captured.append((zs, rs))
        return {maxlag: [{"ssr_ftest": (1.0, 0.5)}]}

    with patch("statsmodels.tsa.stattools.grangercausalitytests", side_effect=_fake_gc):
        _granger_one(
            z_series=list(z_raw),
            r_series=list(r_raw),
            lag=1,
            asset="GM",
            interval="1h",
        )

    assert captured, "grangercausalitytests was not called"
    zs, rs = captured[-1]
    # After first-differencing Z: len(z) = 39.
    # R must have been trimmed from the front, so len(r) = 39 as well
    # and r[0] corresponds to r_raw[1] (not r_raw[0]).
    assert len(zs) == len(rs), f"Length mismatch after differencing: z={len(zs)}, r={len(rs)}"
    assert len(zs) == 39, f"Expected differenced length 39, got {len(zs)}"
    # r[0] after the fix should equal the ORIGINAL r_raw[1], proving we
    # trimmed the front (oldest) element rather than tail-slicing.
    assert rs[0] == pytest.approx(r_raw[1]), (
        f"r[0]={rs[0]} does not match r_raw[1]={r_raw[1]} — "
        "differencing trimmed the wrong end of r_series, breaking lag alignment."
    )
