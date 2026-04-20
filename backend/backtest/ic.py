"""
backtest/ic.py — Spearman Information Coefficient (multi-resolution).

For every hour t in the replay window, for every asset, at each resolution:
    z_t   = the most recent z_score observed for that asset at time t
            (from backtest_events.jsonl — the point-in-time stream from replay.py)
    r_t   = forward return at t+interval, from ohlcv_prices bars

Computes scipy.stats.spearmanr(z_vec, r_vec) at three resolutions: 1h, 4h, 1d.
Bootstrap 95% CI (1000 resamples, seed=42).
Bonferroni correction across all asset × interval combinations.
Stratified IC by text_source (body vs headline) if field present.

Rules (CLAUDE.md):
  - Drop hours where z_t or r_t is NaN.
  - IC > 0.15 → WARNING, suspicious=True, HALT.
  - IC > 0.10 → note, continue.
  - All timestamps UTC throughout.
  - Bonferroni: report both raw p and corrected p (rule 18).
  - No pandas in per-signal path (rule 6) — use dicts and lists.

Usage:
    python -m backtest.ic
    python -m backtest.ic --intervals 1h 4h 1d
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
from scipy import stats as scipy_stats

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backtest.paths import gdelt as _g  # noqa: E402
from db.timescale import get_ohlcv_in_range
from features.decay import AssetClass, compute_w_t

# ── Reproducibility ─────────────────────────────────────────────────────
random.seed(42)
np.random.seed(42)
_RNG = np.random.default_rng(42)

logger = logging.getLogger("backtest.ic")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

SUSPICIOUS_THRESHOLD = 0.15
NOTE_THRESHOLD       = 0.10
N_BOOTSTRAP          = 1000

# Interval → hours (for forward-return lookups)
INTERVAL_HOURS: dict[str, int] = {
    "1h": 1,
    "4h": 4,
    "1d": 24,
}

_CRYPTO = {"BTC", "ETH", "SOL"}

def _asset_class(asset: str) -> AssetClass:
    return AssetClass.CRYPTO if asset in _CRYPTO else AssetClass.EQUITY


# ── Load events from replay output ──────────────────────────────────────

def _load_events(events_path: Path) -> list[dict]:
    if not events_path.exists():
        raise FileNotFoundError(
            f"backtest_events.jsonl not found at {events_path} — run replay.py first"
        )
    # Only keep fields IC actually uses — critical for multi-million-event files
    # to avoid MemoryError on load.
    KEEP = ("ts", "asset_symbol", "z_score", "shock_flag", "text_source", "raw_score")
    events: list[dict] = []
    with events_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            e = json.loads(line)
            events.append({k: e.get(k) for k in KEEP if k in e})
    return events


def _event_ts(e: dict) -> datetime:
    dt = datetime.fromisoformat(e["ts"])
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


# ── Hourly Z series — W_t(elapsed) as predictor ─────────────────────────

def _build_hourly_z(
    events: list[dict],
    asset: str,
    from_h: datetime,
    to_h: datetime,
) -> dict[datetime, tuple[float, str | None]]:
    """
    For each hour in [from_h, to_h), return (W_t, text_source) for the asset.

    W_t = Z × exp(-λ × elapsed_seconds) where elapsed is the time since the
    last event fired. This makes the predictor decay as the signal ages —
    more honest than using raw Z regardless of staleness.

    Only hours within STALENESS_HOURS of the last event are included;
    the decay ensures W_t ≈ 0 well before the staleness cutoff anyway.
    """
    STALENESS_HOURS = 4
    ac = _asset_class(asset)

    asset_events = sorted(
        [e for e in events if e["asset_symbol"] == asset and e.get("z_score") is not None],
        key=_event_ts,
    )
    out: dict[datetime, tuple[float, str | None]] = {}
    if not asset_events:
        return out

    idx = 0
    cur = from_h
    last_z: Optional[float] = None
    last_ts: Optional[datetime] = None
    last_text_source: Optional[str] = None

    while cur < to_h:
        while idx < len(asset_events) and _event_ts(asset_events[idx]) <= cur:
            last_ts = _event_ts(asset_events[idx])
            last_z = float(asset_events[idx]["z_score"])
            last_text_source = asset_events[idx].get("text_source")
            idx += 1
        if last_z is not None and last_ts is not None:
            if (cur - last_ts) <= timedelta(hours=STALENESS_HOURS):
                elapsed = (cur - last_ts).total_seconds()
                w_t = compute_w_t(last_z, elapsed, ac)
                out[cur] = (w_t, last_text_source)
        cur = cur + timedelta(hours=1)

    return out


# ── Forward returns from ohlcv_prices ───────────────────────────────────

async def _forward_returns(
    asset: str,
    from_dt: datetime,
    to_dt: datetime,
    interval_hours: int,
) -> dict[datetime, float]:
    """
    Return {bar_timestamp: forward_log_return} for the given interval.

    For 1h: forward return uses close[t+1h] / close[t].
    For 4h/1d: bars are fetched at the native resolution and forward return
      uses close[t+interval] / close[t] — if bar is missing, skip (no fill).

    POINT-IN-TIME: z_t is computed from data strictly before t (guaranteed
    by replay_ts in replay.py). This function pairs z_t with r_t = return
    starting AT t (not before t). No lookahead bias.
    """
    bar_interval = {1: "1h", 4: "4h", 24: "1d"}.get(interval_hours, "1h")
    extra = to_dt + timedelta(hours=interval_hours * 2)
    bars = await get_ohlcv_in_range(asset, from_dt, extra, bar_interval=bar_interval)

    out: dict[datetime, float] = {}
    # Build timestamp → close map
    close_map: dict[datetime, float] = {}
    for bar in bars:
        t = bar["timestamp"]
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
        close_map[t] = float(bar["close"])

    for t, c_t in close_map.items():
        t_fwd = t + timedelta(hours=interval_hours)
        c_fwd = close_map.get(t_fwd)
        if c_t > 0 and c_fwd is not None and c_fwd > 0:
            out[t] = math.log(c_fwd / c_t)

    return out


# ── Bootstrap CI ────────────────────────────────────────────────────────

def _bootstrap_ci(
    z_vec: list[float],
    r_vec: list[float],
    n: int = N_BOOTSTRAP,
) -> tuple[float, float]:
    """Return (ci_low, ci_high) for Spearman IC using bootstrap resampling."""
    arr = np.array(list(zip(z_vec, r_vec)))
    ics: list[float] = []
    for _ in range(n):
        idx = _RNG.integers(0, len(arr), size=len(arr))
        sample = arr[idx]
        res = scipy_stats.spearmanr(sample[:, 0], sample[:, 1])
        ic_val = float(
            res.correlation if hasattr(res, "correlation") else res.statistic
        )
        if not math.isnan(ic_val):
            ics.append(ic_val)
    if not ics:
        return (float("nan"), float("nan"))
    return (float(np.percentile(ics, 2.5)), float(np.percentile(ics, 97.5)))


# ── Single-asset, single-interval IC computation ─────────────────────────

async def _compute_ic(
    events: list[dict],
    asset: str,
    from_h: datetime,
    to_h: datetime,
    interval: str,
    n_assets: int,
    n_intervals: int,
    n_lags: int = 1,
) -> dict:
    """
    Compute Spearman IC for one asset at one resolution.
    Returns a result dict with IC, CI, t-stat, Bonferroni p, suspicious flag.

    Bonferroni denominator n_assets × n_intervals × n_lags matches rule 18
    and granger.py so the two reports use the same corrected alpha.
    IC itself is not lag-indexed, but the unified denominator prevents the
    two tables from disagreeing on which cells are Bonferroni-significant.
    """
    interval_hours = INTERVAL_HOURS[interval]
    z_by_h = _build_hourly_z(events, asset, from_h, to_h)
    if not z_by_h:
        return {"ic": None, "n_obs": 0, "suspicious": False}

    fr_by_h = await _forward_returns(asset, from_h, to_h, interval_hours)
    if not fr_by_h:
        logger.warning("no ohlcv for %s@%s — skipping", asset, interval)
        return {"ic": None, "n_obs": 0, "suspicious": False}

    z_vec: list[float] = []
    r_vec: list[float] = []
    z_body: list[float] = []
    r_body: list[float] = []
    z_headline: list[float] = []
    r_headline: list[float] = []

    for h, (z, ts_label) in z_by_h.items():
        if h in fr_by_h:
            z_vec.append(z)
            r_vec.append(fr_by_h[h])
            if ts_label == "body":
                z_body.append(z); r_body.append(fr_by_h[h])
            elif ts_label == "headline":
                z_headline.append(z); r_headline.append(fr_by_h[h])

    n = len(z_vec)
    if n < 10:
        logger.warning("too few paired obs for IC | %s@%s n=%d", asset, interval, n)
        return {"ic": None, "n_obs": n, "suspicious": False}

    ic_res = scipy_stats.spearmanr(z_vec, r_vec)
    ic = float(
        ic_res.correlation if hasattr(ic_res, "correlation") else ic_res.statistic
    )
    if math.isnan(ic):
        ic = 0.0

    std_err = 1.0 / math.sqrt(n - 1) if n > 1 else None
    t_stat = (ic / std_err) if std_err else None

    # Two-sided p-value from t-distribution
    if t_stat is not None and n > 2:
        p_raw = float(2 * scipy_stats.t.sf(abs(t_stat), df=n - 2))
    else:
        p_raw = float("nan")

    # Bonferroni correction: n_tests = n_assets × n_intervals × n_lags (rule 18)
    n_tests = n_assets * n_intervals * n_lags
    adjusted_alpha = 0.05 / n_tests
    p_corrected = min(1.0, p_raw * n_tests) if not math.isnan(p_raw) else float("nan")

    ci_low, ci_high = _bootstrap_ci(z_vec, r_vec)

    suspicious = abs(ic) > SUSPICIOUS_THRESHOLD
    if suspicious:
        logger.warning(
            "IC=%.4f EXCEEDS SUSPICIOUS THRESHOLD %.2f at %s@%s — "
            "INVESTIGATE LOOKAHEAD CONTAMINATION BEFORE PROCEEDING. "
            "Do not present these results without investigation.",
            ic, SUSPICIOUS_THRESHOLD, asset, interval,
        )
    elif abs(ic) > NOTE_THRESHOLD:
        logger.info("IC=%.4f > NOTE_THRESHOLD %.2f at %s@%s — note logged",
                    ic, NOTE_THRESHOLD, asset, interval)

    # Stratified IC
    def _strat_ic(zv: list[float], rv: list[float]) -> Optional[float]:
        if len(zv) < 5:
            return None
        res = scipy_stats.spearmanr(zv, rv)
        val = float(res.correlation if hasattr(res, "correlation") else res.statistic)
        return None if math.isnan(val) else val

    return {
        "ic": ic,
        "ci_low": ci_low,
        "ci_high": ci_high,
        "t_stat": t_stat,
        "p_raw": p_raw,
        "p_corrected": p_corrected,
        "bonferroni_significant": p_corrected < adjusted_alpha if not math.isnan(p_corrected) else False,
        "n_obs": n,
        "ic_body_only": _strat_ic(z_body, r_body),
        "ic_headline_only": _strat_ic(z_headline, r_headline),
        "suspicious": suspicious,
    }


# ── Main IC runner ────────────────────────────────────────────────────────

async def run_ic(
    *,
    events_path: Path,
    output_path: Path,
    intervals: list[str] | None = None,
    n_lags: int = 3,
) -> dict:
    """
    Compute multi-resolution IC across all assets and intervals.
    Writes ic_results.json. Returns the results dict.

    Bonferroni correction applied across n_assets × n_intervals × n_lags
    so the denominator matches granger.py (CLAUDE.md rule 18). Default
    n_lags=3 mirrors granger's default lag set [1, 2, 4].
    """
    if intervals is None:
        intervals = ["1h", "4h", "1d"]

    events = _load_events(events_path)
    if not events:
        logger.warning("no events to analyse")
        return {"ic": None, "n_obs": 0}

    assets = sorted({e["asset_symbol"] for e in events})
    first_ts = min(_event_ts(e) for e in events)
    last_ts  = max(_event_ts(e) for e in events)

    from_h = first_ts.replace(minute=0, second=0, microsecond=0)
    to_h   = last_ts.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)

    n_assets    = len(assets)
    n_intervals = len(intervals)
    n_tests     = n_assets * n_intervals * n_lags
    adjusted_alpha = 0.05 / n_tests

    logger.info(
        "ic.py | assets=%s intervals=%s n_lags=%d n_tests=%d adjusted_alpha=%.6f",
        assets, intervals, n_lags, n_tests, adjusted_alpha,
    )

    result: dict = {
        "bonferroni_n_tests": n_tests,
        "bonferroni_adjusted_alpha": adjusted_alpha,
        "bonferroni_formula": "adjusted_alpha = 0.05 / (n_assets × n_intervals × n_lags)",
        "n_assets": n_assets,
        "n_intervals": n_intervals,
        "n_lags": n_lags,
    }

    any_suspicious = False

    for interval in intervals:
        interval_results: dict[str, dict] = {}
        agg_z: list[float] = []
        agg_r: list[float] = []
        agg_t_stats: list[float] = []
        agg_n = 0

        for asset in assets:
            asset_result = await _compute_ic(
                events, asset, from_h, to_h, interval,
                n_assets, n_intervals, n_lags,
            )
            interval_results[asset] = asset_result
            if asset_result.get("ic") is not None:
                agg_n += asset_result["n_obs"]
                if asset_result.get("t_stat") is not None:
                    agg_t_stats.append(asset_result["t_stat"])
            if asset_result.get("suspicious"):
                any_suspicious = True

        # Aggregate row (cross-asset mean)
        valid_ics = [v["ic"] for v in interval_results.values() if v.get("ic") is not None]
        agg_ic = float(np.mean(valid_ics)) if valid_ics else None
        agg_t  = float(np.mean(agg_t_stats)) if agg_t_stats else None
        agg_p_raw = None
        if agg_t is not None and agg_n > 2:
            agg_p_raw = float(2 * scipy_stats.t.sf(abs(agg_t), df=agg_n - 2))

        interval_results["aggregate"] = {
            "ic": agg_ic,
            "t_stat": agg_t,
            "p_raw": agg_p_raw,
            "n_obs": agg_n,
        }
        result[interval] = interval_results

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(result, indent=2, default=str), encoding="utf-8"
    )

    if any_suspicious:
        logger.warning(
            "ic.py HALTING — at least one IC value exceeded the suspicious threshold %.2f. "
            "Investigate lookahead contamination before proceeding to submission. "
            "Results written for reference: %s",
            SUSPICIOUS_THRESHOLD, output_path,
        )
    else:
        logger.info("ic.py complete | results written to %s", output_path)

    return result


def main() -> None:
    parser = argparse.ArgumentParser(prog="backtest.ic")
    parser.add_argument(
        "--intervals", nargs="+", default=["1h", "4h", "1d"],
        choices=["1h", "4h", "1d"],
        help="Resolutions to compute IC at (default: 1h 4h 1d).",
    )
    parser.add_argument(
        "--events", default=str(_g.events_jsonl),
        help="Path to backtest_events.jsonl from replay.py.",
    )
    parser.add_argument(
        "--output", default=str(_g.ic_results),
        help="Output path for ic_results.json.",
    )
    parser.add_argument(
        "--n-lags", type=int, default=3,
        help="Lag count for Bonferroni denominator — must match granger.py "
             "(default: 3, matching granger's [1, 2, 4] lag set). Rule 18.",
    )
    args = parser.parse_args()
    asyncio.run(
        run_ic(
            events_path=Path(args.events),
            output_path=Path(args.output),
            intervals=args.intervals,
            n_lags=args.n_lags,
        )
    )


if __name__ == "__main__":
    main()
