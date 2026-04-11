"""
backtest/ic.py — Spearman Information Coefficient.

For every hour t in the replay window, for every asset:
    z_t = the most recent z_score observed for that asset at time t
          (from outputs/backtest/backtest_events.jsonl — the point-in-time
           stream produced by replay.py)
    r_t = forward 1h return starting at t, from ohlcv_prices 1h bars

Compute scipy.stats.spearmanr(z_vec, r_vec). Report:
    ic       — the correlation scalar
    std_err  — 1 / sqrt(N - 1) (standard Spearman SE under H0)
    t_stat   — ic / std_err
    n_obs    — number of paired (z, r) samples
    suspicious — True if |ic| > 0.15 (advisor review required)

Rules:
  - Drop hours where z_t or r_t is NaN.
  - Log a WARNING if |ic| > 0.15 and set suspicious=True.
  - All timestamps UTC throughout.

Usage:
    python -m backtest.ic
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from scipy import stats as scipy_stats

from db.timescale import get_ohlcv_in_range

logger = logging.getLogger("backtest.ic")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


SUSPICIOUS_THRESHOLD = 0.15


# ── Load events from the replay output ─────────────────────────────────


def _load_events(events_path: Path) -> list[dict]:
    if not events_path.exists():
        raise FileNotFoundError(
            f"backtest_events.jsonl not found at {events_path} — run replay.py first"
        )
    events: list[dict] = []
    with events_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                events.append(json.loads(line))
    return events


def _event_ts(e: dict) -> datetime:
    dt = datetime.fromisoformat(e["ts"])
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


# ── Build hourly Z series per asset (last-known-value forward fill) ────


def _build_hourly_z(
    events: list[dict], asset: str, from_h: datetime, to_h: datetime,
) -> dict[datetime, float]:
    """
    For each hour in [from_h, to_h), return the last observed z_score for
    the asset at or before that hour. Only hours that have a z_score
    within the past 4 hours are included (a stale signal is not a
    live signal).
    """
    STALENESS_HOURS = 4

    asset_events = sorted(
        [e for e in events if e["asset_symbol"] == asset and e.get("z_score") is not None],
        key=_event_ts,
    )
    out: dict[datetime, float] = {}
    if not asset_events:
        return out

    idx = 0
    cur = from_h
    last_z: Optional[float] = None
    last_ts: Optional[datetime] = None

    while cur < to_h:
        # Advance through events whose ts ≤ cur
        while idx < len(asset_events) and _event_ts(asset_events[idx]) <= cur:
            last_ts = _event_ts(asset_events[idx])
            last_z = float(asset_events[idx]["z_score"])
            idx += 1
        if last_z is not None and last_ts is not None:
            if (cur - last_ts) <= timedelta(hours=STALENESS_HOURS):
                out[cur] = last_z
        cur = cur + timedelta(hours=1)

    return out


# ── Forward 1h returns from ohlcv_prices ────────────────────────────────


async def _forward_returns(
    asset: str, from_dt: datetime, to_dt: datetime,
) -> dict[datetime, float]:
    """
    Return { bar_timestamp : forward_1h_log_return } for each 1h bar in
    the window. The forward return from bar at time t uses the close of
    the next bar (at t+1h).
    """
    # Extend the fetch to cover +1 extra bar for the last forward return.
    bars = await get_ohlcv_in_range(asset, from_dt, to_dt + timedelta(hours=1))
    out: dict[datetime, float] = {}
    for i in range(len(bars) - 1):
        t = bars[i]["timestamp"]
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
        c_t = float(bars[i]["close"])
        c_next = float(bars[i + 1]["close"])
        if c_t > 0 and c_next > 0:
            out[t] = math.log(c_next / c_t)
    return out


# ── Pair up (z, forward return) vectors and compute Spearman ────────────


async def run_ic(
    *,
    events_path: Path,
    output_path: Path,
) -> dict:
    events = _load_events(events_path)
    if not events:
        logger.warning("no events to analyse")
        return {"ic": None, "n_obs": 0}

    assets = sorted({e["asset_symbol"] for e in events})
    first_ts = min(_event_ts(e) for e in events)
    last_ts = max(_event_ts(e) for e in events)

    # Round the replay window down to hour boundaries for hourly sampling
    from_h = first_ts.replace(minute=0, second=0, microsecond=0)
    to_h = last_ts.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)

    z_vec: list[float] = []
    r_vec: list[float] = []

    for asset in assets:
        z_by_h = _build_hourly_z(events, asset, from_h, to_h)
        if not z_by_h:
            continue
        fr_by_h = await _forward_returns(asset, from_h, to_h)
        if not fr_by_h:
            logger.warning("no ohlcv for %s — skipping", asset)
            continue
        for h, z in z_by_h.items():
            if h in fr_by_h:
                z_vec.append(z)
                r_vec.append(fr_by_h[h])

    n = len(z_vec)
    if n < 10:
        logger.warning("too few paired obs for IC (n=%d)", n)
        result = {
            "ic": None, "std_err": None, "t_stat": None, "n_obs": n,
            "suspicious": False,
        }
    else:
        ic_res = scipy_stats.spearmanr(z_vec, r_vec)
        ic = float(ic_res.correlation if hasattr(ic_res, "correlation") else ic_res.statistic)
        if math.isnan(ic):
            ic = 0.0
        std_err = 1.0 / math.sqrt(n - 1)
        t_stat = ic / std_err if std_err > 0 else None
        suspicious = abs(ic) > SUSPICIOUS_THRESHOLD
        if suspicious:
            logger.warning(
                "IC=%.4f exceeds suspicious threshold %.2f — advisor review required",
                ic, SUSPICIOUS_THRESHOLD,
            )
        result = {
            "ic": ic,
            "std_err": std_err,
            "t_stat": t_stat,
            "n_obs": n,
            "suspicious": suspicious,
        }

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(result, indent=2, default=str), encoding="utf-8"
    )
    logger.info("ic.py complete | %s", result)
    return result


def main() -> None:
    events_path = Path("outputs/backtest/backtest_events.jsonl")
    output_path = Path("outputs/backtest/ic_results.json")
    asyncio.run(run_ic(events_path=events_path, output_path=output_path))


if __name__ == "__main__":
    main()
