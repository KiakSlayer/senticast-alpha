"""
backtest/granger.py — Granger causality test for sentiment → price.

Tests whether lagged Z-scores Granger-cause forward returns, across:
  7 assets × 3 intervals × 3 lags = 63 tests

Bonferroni correction:
  adjusted_alpha = 0.05 / 63 = 0.00079
  Both raw and corrected p-values reported. (CLAUDE.md rule 18)

ADF stationarity:
  Both Z-score series and return series are tested for stationarity.
  Non-stationary series (ADF p > 0.05) are first-differenced.
  Differencing is documented per-result ("differenced": true).

CLAUDE.md rule 9: rolling Z-score uses only past data (guaranteed by replay.py).
CLAUDE.md rule 18: multiple testing correction is mandatory.

Usage:
    python -m backtest.granger
    python -m backtest.granger --intervals 1h 4h 1d --lags 1 2 4 --assets GM F STLA
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import math
import os
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backtest.paths import gdelt as _g  # noqa: E402
from features.decay import AssetClass, compute_w_t

_CRYPTO = {"BTC", "ETH", "SOL"}

def _asset_class(asset: str) -> AssetClass:
    return AssetClass.CRYPTO if asset in _CRYPTO else AssetClass.EQUITY

# ── Reproducibility ─────────────────────────────────────────────────────
random.seed(42)
np.random.seed(42)

logger = logging.getLogger("backtest.granger")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

DEFAULT_ASSETS    = ["GM", "F", "STLA", "BTC", "ETH", "GLD", "SLV"]
DEFAULT_INTERVALS = ["1h", "4h", "1d"]
DEFAULT_LAGS      = [1, 2, 4]

# Bonferroni denominator = 7 assets × 3 intervals × 3 lags = 63
N_TESTS_TOTAL  = len(DEFAULT_ASSETS) * len(DEFAULT_INTERVALS) * len(DEFAULT_LAGS)
ADJUSTED_ALPHA = 0.05 / N_TESTS_TOTAL  # 0.00079

INTERVAL_HOURS: dict[str, int] = {"1h": 1, "4h": 4, "1d": 24}


# ── Load Z-score series from replay output ──────────────────────────────

def _load_z_series(
    events_path: Path,
    asset: str,
    interval: str,
) -> dict[datetime, float]:
    """
    Build a time-bucketed W_t series from backtest_events.jsonl.

    For each bucket, takes the last event's Z and decays it to the bucket
    start time: W_t = Z × exp(-λ × elapsed_seconds). This means a shock
    that fires at the end of a bucket contributes near-full signal, while
    one that fired hours before the bucket contributes a decayed value.

    Returns {bucket_timestamp: w_t} sorted by timestamp.
    """
    interval_hours = INTERVAL_HOURS.get(interval, 1)
    ac = _asset_class(asset)

    events: list[dict] = []
    with events_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            if row.get("asset_symbol") == asset and row.get("z_score") is not None:
                ts = datetime.fromisoformat(row["ts"])
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
                events.append({"ts": ts, "z": float(row["z_score"])})

    if not events:
        return {}

    events.sort(key=lambda e: e["ts"])

    def _floor(ts: datetime) -> datetime:
        """Floor ts to the canonical bucket boundary matching _load_return_series."""
        if interval == "1h":
            return ts.replace(minute=0, second=0, microsecond=0)
        elif interval == "4h":
            return ts.replace(hour=(ts.hour // 4) * 4, minute=0, second=0, microsecond=0)
        else:  # 1d
            return ts.replace(hour=0, minute=0, second=0, microsecond=0)

    # Single-pass O(n) bucketing — walk sorted events and buckets together.
    # The previous list-comprehension approach was O(n_buckets × n_events),
    # which hangs on assets with 600k+ events (BTC/ETH GDELT corpus).
    out: dict[datetime, float] = {}
    ei = 0
    n = len(events)
    cur = _floor(events[0]["ts"])
    max_ts = _floor(events[-1]["ts"])

    while cur <= max_ts and ei < n:
        next_cur = cur + timedelta(hours=interval_hours)
        last_evt = None
        while ei < n and events[ei]["ts"] < next_cur:
            if events[ei]["ts"] >= cur:
                last_evt = events[ei]
            ei += 1
        if last_evt is not None:
            elapsed = (cur - last_evt["ts"]).total_seconds()
            out[cur] = compute_w_t(last_evt["z"], max(0.0, elapsed), ac)
        cur = next_cur

    return out


# ── Load return series from Parquet cache ────────────────────────────────

def _load_return_series(
    asset: str,
    interval: str,
    from_ts: datetime,
    to_ts: datetime,
) -> dict[datetime, float]:
    """
    Load close-to-close log returns from local Parquet cache.
    Falls back to TimescaleDB if Parquet not available.

    Returns {bar_timestamp: log_return}.
    """
    from pathlib import Path as _Path
    import pandas as pd

    parquet_path = _Path("data/prices") / f"{asset}_{interval}.parquet"
    if parquet_path.exists():
        df = pd.read_parquet(parquet_path, engine="pyarrow")
        # yfinance writes columns as Title-case ("Close", "Open", ...).
        # Normalise to lowercase so downstream lookups are consistent.
        df.columns = [str(c).lower() for c in df.columns]
        # refresh_prices.py merges may leave duplicate "close"/"open" etc.
        # when an older Title-case pull is merged with a newer lowercase one.
        # Drop duplicates, keeping the last (newest) instance.
        df = df.loc[:, ~df.columns.duplicated(keep="last")]
        if df.index.tz is None:
            df.index = df.index.tz_localize("UTC")
        else:
            df.index = df.index.tz_convert("UTC")
        mask = (df.index >= from_ts) & (df.index <= to_ts)
        df = df[mask].sort_index()
    else:
        logger.warning("Parquet not found for %s@%s — cannot compute returns", asset, interval)
        return {}

    if df.empty or "close" not in df.columns:
        return {}

    closes = df["close"].dropna()
    out: dict[datetime, float] = {}
    prev_close: Optional[float] = None
    for ts, close in closes.items():
        close = float(close)
        if prev_close is not None and prev_close > 0 and close > 0:
            # Normalise bar timestamp to the same floor used by _load_z_series
            # so that the set-intersection alignment finds common keys.
            # 1h  → floor to hour   (:30 bars → :00)
            # 4h  → floor to 4h block (12:00,16:00 → 12:00,16:00)
            # 1d  → floor to midnight (05:00 bars → 00:00)
            raw = ts.to_pydatetime()
            if interval == "1h":
                key = raw.replace(minute=0, second=0, microsecond=0)
            elif interval == "4h":
                key = raw.replace(hour=(raw.hour // 4) * 4, minute=0, second=0, microsecond=0)
            else:  # 1d
                key = raw.replace(hour=0, minute=0, second=0, microsecond=0)
            out[key] = math.log(close / prev_close)
        prev_close = close

    return out


# ── ADF stationarity test ────────────────────────────────────────────────

def _is_stationary(series: list[float]) -> tuple[bool, float]:
    """
    ADF test for stationarity.
    Returns (is_stationary, p_value).
    is_stationary=True if ADF p < 0.05.
    """
    try:
        from statsmodels.tsa.stattools import adfuller
        result = adfuller(series, autolag="AIC")
        p_value = float(result[1])
        return p_value < 0.05, p_value
    except Exception as exc:
        logger.warning("ADF test failed: %s", exc)
        return True, 0.0  # assume stationary on failure


def _first_diff(series: list[float]) -> list[float]:
    return [series[i] - series[i - 1] for i in range(1, len(series))]


# ── Granger test for one (asset, interval, lag) combination ─────────────

def _granger_one(
    z_series: list[float],
    r_series: list[float],
    lag: int,
    asset: str,
    interval: str,
) -> dict:
    """
    Run Granger SSR F-test: does z_series Granger-cause r_series at `lag`?

    Returns a result row dict with f_stat, p_raw, p_corrected, significant,
    differenced, n_obs.

    CLAUDE.md rule 18: both raw and corrected p-values reported.
    """
    from statsmodels.tsa.stattools import grangercausalitytests

    differenced = False

    # Stationarity checks
    stat_z, _ = _is_stationary(z_series)
    stat_r, _ = _is_stationary(r_series)

    # First-differencing drops the first element of the differenced series.
    # To preserve temporal pairing with the OTHER series, trim the front of
    # the non-differenced one by the same amount.  Tail-slicing both with
    # [-n:] was a silent bug: it kept the newest n rows from each, which
    # left r_series[0] paired with z_series[0] but those now referred to
    # DIFFERENT buckets because only one side had been shifted.
    if not stat_z:
        z_series = _first_diff(z_series)
        if stat_r:
            # Z differenced, R not — drop R's oldest element to realign.
            r_series = r_series[1:]
        differenced = True
        logger.info("[%s@%s lag%d] Z-series non-stationary — first-differenced", asset, interval, lag)

    if not stat_r:
        r_series = _first_diff(r_series)
        if stat_z:
            # R differenced, Z not — drop Z's oldest element to realign.
            # (The `not stat_z` branch above already handled the both-differenced case.)
            z_series = z_series[1:]
        differenced = True
        logger.info("[%s@%s lag%d] Return series non-stationary — first-differenced", asset, interval, lag)

    # Both series now share the same starting bucket.
    n = min(len(z_series), len(r_series))
    if n < lag + 5:
        logger.warning("[%s@%s lag%d] too few obs after alignment (n=%d) — skipping", asset, interval, lag, n)
        return {
            "asset": asset, "interval": interval, "lag": lag,
            "f_stat": None, "p_raw": None, "p_corrected": None,
            "significant": False, "differenced": differenced, "n_obs": n,
        }

    # Any residual length mismatch (shouldn't happen after realignment) is
    # resolved by trimming from the FRONT so the most recent n rows line up.
    z_arr = z_series[-n:]
    r_arr = r_series[-n:]

    # statsmodels grangercausalitytests expects [y, x] where x → y
    # We test: does z (x) Granger-cause r (y)?
    data = list(zip(r_arr, z_arr))

    try:
        results = grangercausalitytests(data, maxlag=lag, verbose=False)
        # Extract SSR F-test p-value for the requested lag
        f_stat = float(results[lag][0]["ssr_ftest"][0])
        p_raw  = float(results[lag][0]["ssr_ftest"][1])
    except Exception as exc:
        logger.warning("[%s@%s lag%d] Granger test failed: %s", asset, interval, lag, exc)
        return {
            "asset": asset, "interval": interval, "lag": lag,
            "f_stat": None, "p_raw": None, "p_corrected": None,
            "significant": False, "differenced": differenced, "n_obs": n,
        }

    # Bonferroni correction
    p_corrected = min(1.0, p_raw * N_TESTS_TOTAL)
    significant = p_corrected < ADJUSTED_ALPHA

    logger.info(
        "[%s@%s lag%d] F=%.3f p_raw=%.4f p_corr=%.4f significant=%s differenced=%s n=%d",
        asset, interval, lag, f_stat, p_raw, p_corrected, significant, differenced, n,
    )

    return {
        "asset": asset,
        "interval": interval,
        "lag": lag,
        "f_stat": f_stat,
        "p_raw": p_raw,
        "p_corrected": p_corrected,
        "significant": significant,
        "differenced": differenced,
        "n_obs": n,
    }


# ── Main Granger runner ──────────────────────────────────────────────────

def run_granger(
    *,
    events_path: Path,
    output_path: Path,
    assets: list[str],
    intervals: list[str],
    lags: list[int],
    from_ts: Optional[datetime] = None,
    to_ts: Optional[datetime] = None,
) -> dict:
    """
    Run Granger causality tests for all (asset, interval, lag) combinations.

    Bonferroni correction applied across all combinations.
    Writes granger_results.json.

    CLAUDE.md rule 18: n_tests and adjusted_alpha documented in output.

    from_ts / to_ts bound the return-series load. When None, they default
    to the span of backtest_events.jsonl — no more silently-hardcoded 2023-2024.
    """
    # Recompute Bonferroni for the actual test set (may differ from default)
    n_tests = len(assets) * len(intervals) * len(lags)
    adjusted_alpha = 0.05 / n_tests

    logger.info(
        "granger.py | assets=%s intervals=%s lags=%s n_tests=%d adjusted_alpha=%.6f",
        assets, intervals, lags, n_tests, adjusted_alpha,
    )

    # Derive the return-series window from the event stream when not supplied.
    # Silent hardcoded 2023-2024 was a correctness bug — any replay outside
    # that range produced empty return series and skipped every asset.
    if from_ts is None or to_ts is None:
        _span_events: list[datetime] = []
        with events_path.open("r", encoding="utf-8") as _f:
            for _line in _f:
                _line = _line.strip()
                if not _line:
                    continue
                try:
                    _row = json.loads(_line)
                except json.JSONDecodeError:
                    continue
                _ts_str = _row.get("ts")
                if _ts_str:
                    _dt = datetime.fromisoformat(_ts_str)
                    if _dt.tzinfo is None:
                        _dt = _dt.replace(tzinfo=timezone.utc)
                    _span_events.append(_dt)
        if _span_events:
            derived_from = min(_span_events).replace(minute=0, second=0, microsecond=0)
            derived_to   = max(_span_events).replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
        else:
            # Fallback when events file is empty — use 2023-2024 so the rest of
            # the pipeline still runs deterministically rather than crashing.
            derived_from = datetime(2023, 1, 1, tzinfo=timezone.utc)
            derived_to   = datetime(2024, 12, 31, 23, 59, 59, tzinfo=timezone.utc)
        if from_ts is None:
            from_ts = derived_from
        if to_ts is None:
            to_ts = derived_to
        logger.info(
            "granger.py | return-series window derived from events: %s → %s",
            from_ts.isoformat(), to_ts.isoformat(),
        )
    else:
        logger.info(
            "granger.py | return-series window (caller-supplied): %s → %s",
            from_ts.isoformat(), to_ts.isoformat(),
        )

    results: list[dict] = []

    for asset in assets:
        for interval in intervals:
            z_buckets = _load_z_series(events_path, asset, interval)
            r_buckets = _load_return_series(asset, interval, from_ts, to_ts)

            if not z_buckets or not r_buckets:
                logger.warning("skipping %s@%s — missing z or return series", asset, interval)
                continue

            # Align on common timestamps
            common_ts = sorted(set(z_buckets) & set(r_buckets))
            if len(common_ts) < 20:
                logger.warning(
                    "too few common timestamps for %s@%s (n=%d) — skipping",
                    asset, interval, len(common_ts),
                )
                continue

            z_series = [z_buckets[ts] for ts in common_ts]
            r_series = [r_buckets[ts] for ts in common_ts]

            for lag in lags:
                row = _granger_one(z_series, r_series, lag, asset, interval)
                # Recompute p_corrected with actual n_tests (caller may differ from default)
                if row["p_raw"] is not None:
                    row["p_corrected"] = min(1.0, row["p_raw"] * n_tests)
                    row["significant"] = row["p_corrected"] < adjusted_alpha
                results.append(row)

    out = {
        "bonferroni_n_tests": n_tests,
        "bonferroni_adjusted_alpha": adjusted_alpha,
        "bonferroni_formula": "adjusted_alpha = 0.05 / (n_assets × n_intervals × n_lags)",
        "assets": assets,
        "intervals": intervals,
        "lags": lags,
        "results": results,
    }

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(out, indent=2, default=str), encoding="utf-8")

    sig_count = sum(1 for r in results if r.get("significant"))
    logger.info(
        "granger.py complete | total_tests=%d significant=%d adjusted_alpha=%.6f",
        len(results), sig_count, adjusted_alpha,
    )
    return out


def main() -> None:
    parser = argparse.ArgumentParser(prog="backtest.granger")
    parser.add_argument(
        "--assets", nargs="+", default=DEFAULT_ASSETS,
        help="Asset symbols (default: GM F STLA BTC ETH GLD SLV).",
    )
    parser.add_argument(
        "--intervals", nargs="+", default=DEFAULT_INTERVALS,
        choices=["1h", "4h", "1d"],
        help="Price resolutions (default: 1h 4h 1d).",
    )
    parser.add_argument(
        "--lags", nargs="+", type=int, default=DEFAULT_LAGS,
        help="Lag values to test (default: 1 2 4).",
    )
    parser.add_argument(
        "--events", default=str(_g.events_jsonl),
        help="Path to backtest_events.jsonl from replay.py.",
    )
    parser.add_argument(
        "--output", default=str(_g.granger_results),
        help="Output path for granger_results.json.",
    )
    parser.add_argument(
        "--from", dest="from_date", default=None,
        help="Return-series window start YYYY-MM-DD (UTC). "
             "When omitted, derived from backtest_events.jsonl span.",
    )
    parser.add_argument(
        "--to", dest="to_date", default=None,
        help="Return-series window end YYYY-MM-DD (UTC, inclusive). "
             "When omitted, derived from backtest_events.jsonl span.",
    )
    args = parser.parse_args()

    from_ts: Optional[datetime] = None
    to_ts:   Optional[datetime] = None
    if args.from_date:
        from_ts = datetime.strptime(args.from_date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    if args.to_date:
        to_ts = datetime.strptime(args.to_date, "%Y-%m-%d").replace(
            hour=23, minute=59, second=59, tzinfo=timezone.utc
        )

    run_granger(
        events_path=Path(args.events),
        output_path=Path(args.output),
        assets=args.assets,
        intervals=args.intervals,
        lags=args.lags,
        from_ts=from_ts,
        to_ts=to_ts,
    )


if __name__ == "__main__":
    main()
