"""
backtest/car.py — Event-study Cumulative Abnormal Return.

For each fired shock in outputs/backtest/fired_shocks.jsonl:
  1. Fetch asset 1h OHLCV in [t0 - 72h, t0 + 26h]
  2. Fetch benchmark 1h OHLCV for the same window
     Equity/metals/macro → SPY
     Crypto (non-BTC)    → BTC
     BTC                 → ETH
  3. Estimate β via OLS on pre-event window [t0 - 70d, t0 - 10d]
     (MacKinlay 1997 — 10-day gap prevents contamination from event leakage)
     Market model: r_asset = α + β · r_bench + ε
  4. AR_i = r_asset_i − (α + β · r_bench_i) for each 1h interval in
     the event window
  5. CAR(h) = Σ AR from t0 through t0+h for h ∈ {1h, 4h, 1d}
  6. signed_CAR(h) = CAR(h) × (+1 if direction=='up' else −1)
     Positive signed CAR means "the signal worked".
  7. Append row to car_results.csv

Rules:
  - If either asset or benchmark bars are empty for the event window,
    log a WARNING and SKIP the event. NEVER fabricate prices.
  - All timestamps UTC throughout.
  - Hardcoded 1h bars — see plan D1.

Usage:
    python -m backtest.car
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import logging
import math
import os
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

# Ensure `backend` is on sys.path when invoked as `python -m backtest.car`
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import json as _json  # avoid name shadowing in loops

from backtest.earnings_cal import is_earnings_blackout
from backtest.entities import benchmark_for
from db.timescale import get_ohlcv_in_range

PriceFetcher = Callable[..., Awaitable[list[dict[str, Any]]]]

logger = logging.getLogger("backtest.car")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


# ── Asset class lookup ──────────────────────────────────────────────────

# Read from backend/api/data/assets.json so benchmark selection is
# data-driven, not code-duplicated.
_ASSETS_JSON = Path(__file__).resolve().parents[1] / "api" / "data" / "assets.json"


def _load_asset_class(asset_symbol: str) -> str:
    """Return the asset_class string from assets.json, default 'equity'."""
    try:
        data = _json.loads(_ASSETS_JSON.read_text(encoding="utf-8"))
        return data["assets"].get(asset_symbol, {}).get("asset_class", "equity")
    except Exception:
        return "equity"


# ── Market-model beta estimation ────────────────────────────────────────


@dataclass
class BetaFit:
    alpha: float
    beta: float
    n_obs: int


def _returns_from_bars(bars: list[dict]) -> list[tuple[datetime, float]]:
    """
    Compute close-to-close log returns from ascending 1h OHLCV bars.

    Returns a list of (timestamp, return) tuples, one per bar except
    the first (which has no prior close). Uses log returns for additivity.
    """
    out: list[tuple[datetime, float]] = []
    prev_close: Optional[float] = None
    for bar in bars:
        close = float(bar["close"])
        if prev_close is not None and prev_close > 0 and close > 0:
            r = math.log(close / prev_close)
            out.append((bar["timestamp"], r))
        prev_close = close
    return out


def _align_returns(
    asset_rets: list[tuple[datetime, float]],
    bench_rets: list[tuple[datetime, float]],
) -> tuple[list[float], list[float]]:
    """Align by timestamp, return paired (asset, bench) return vectors."""
    bench_map = {ts: r for ts, r in bench_rets}
    asset_vec: list[float] = []
    bench_vec: list[float] = []
    for ts, r_a in asset_rets:
        if ts in bench_map:
            asset_vec.append(r_a)
            bench_vec.append(bench_map[ts])
    return asset_vec, bench_vec


def _ols_market_model(
    asset_vec: list[float], bench_vec: list[float]
) -> Optional[BetaFit]:
    """
    Simple OLS: r_asset = α + β · r_bench + ε.

    Returns None if N < 20 (too few obs for a meaningful fit) or if the
    benchmark has zero variance.
    """
    n = len(asset_vec)
    if n < 20:
        return None

    mean_a = sum(asset_vec) / n
    mean_b = sum(bench_vec) / n

    cov = sum((a - mean_a) * (b - mean_b) for a, b in zip(asset_vec, bench_vec)) / n
    var_b = sum((b - mean_b) ** 2 for b in bench_vec) / n

    if var_b == 0.0:
        return None

    beta = cov / var_b
    alpha = mean_a - beta * mean_b
    return BetaFit(alpha=alpha, beta=beta, n_obs=n)


# ── CAR computation ─────────────────────────────────────────────────────


def _car_for_event(
    *,
    t0: datetime,
    direction: str,
    event_asset_rets: list[tuple[datetime, float]],
    event_bench_rets: list[tuple[datetime, float]],
    fit: BetaFit,
) -> dict:
    """
    Compute CAR at +1h, +4h, +1d and their signed variants.

    "Anchor" bar = first bar whose timestamp ≥ t0. CAR(h) sums abnormal
    returns from the anchor through the bar whose timestamp is closest
    to (but not after) t0 + h.
    """
    # Align event-window returns
    asset_vec, bench_vec = [], []
    asset_ts: list[datetime] = []
    bench_map = {ts: r for ts, r in event_bench_rets}
    for ts, r_a in event_asset_rets:
        if ts in bench_map:
            asset_ts.append(ts)
            asset_vec.append(r_a)
            bench_vec.append(bench_map[ts])

    if not asset_ts:
        return {
            "CAR_1h": None, "CAR_4h": None, "CAR_1d": None,
            "signed_CAR_1h": None, "signed_CAR_4h": None, "signed_CAR_1d": None,
        }

    # Find anchor index — first bar ≥ t0
    anchor_idx = None
    for i, ts in enumerate(asset_ts):
        if ts >= t0:
            anchor_idx = i
            break
    if anchor_idx is None:
        return {
            "CAR_1h": None, "CAR_4h": None, "CAR_1d": None,
            "signed_CAR_1h": None, "signed_CAR_4h": None, "signed_CAR_1d": None,
        }

    # Abnormal returns: AR = r_asset - (alpha + beta * r_bench)
    abn: list[float] = [
        asset_vec[i] - (fit.alpha + fit.beta * bench_vec[i])
        for i in range(len(asset_vec))
    ]

    def _car_through(hours: int) -> Optional[float]:
        deadline = t0 + timedelta(hours=hours)
        total = 0.0
        touched = False
        for i in range(anchor_idx, len(asset_ts)):
            if asset_ts[i] > deadline:
                break
            total += abn[i]
            touched = True
        return total if touched else None

    car_1h = _car_through(1)
    car_4h = _car_through(4)
    car_1d = _car_through(24)

    sign = 1.0 if direction == "up" else -1.0

    def _signed(car: Optional[float]) -> Optional[float]:
        return car * sign if car is not None else None

    return {
        "CAR_1h": car_1h,
        "CAR_4h": car_4h,
        "CAR_1d": car_1d,
        "signed_CAR_1h": _signed(car_1h),
        "signed_CAR_4h": _signed(car_4h),
        "signed_CAR_1d": _signed(car_1d),
    }


# ── Driver ──────────────────────────────────────────────────────────────


async def _process_event(
    event: dict, *, price_fetcher: Optional[PriceFetcher] = None
) -> Optional[dict]:
    """Fetch bars, estimate beta, compute CAR. Returns a row dict or None.

    `price_fetcher` defaults to `db.timescale.get_ohlcv_in_range`. Fixture
    mode swaps in `backtest.fixtures.load_market_parquet_fetcher` so the
    pipeline runs without TimescaleDB.
    """
    fetch: PriceFetcher = price_fetcher or get_ohlcv_in_range
    asset = event["asset_symbol"]
    t0 = datetime.fromisoformat(event["ts"])
    if t0.tzinfo is None:
        t0 = t0.replace(tzinfo=timezone.utc)
    # Prefer 'direction' if present (shock_events schema), else derive from z_score
    direction = event.get("direction")
    if direction is None:
        z = event.get("z_score") or 0.0
        direction = "up" if z > 0 else "down"
    z_score = float(event.get("z_score") or 0.0)

    asset_class = _load_asset_class(asset)
    bench = benchmark_for(asset, asset_class)

    # Event window: [t0-72h, t0+26h]
    event_from = t0 - timedelta(hours=72)
    event_to = t0 + timedelta(hours=26)

    # Pre-event beta window: [t0-70d, t0-10d]
    pre_from = t0 - timedelta(days=70)
    pre_to = t0 - timedelta(days=10)

    asset_event_bars = await fetch(asset, event_from, event_to)
    bench_event_bars = await fetch(bench, event_from, event_to)
    if not asset_event_bars or not bench_event_bars:
        logger.warning(
            "skipping event %s@%s — missing OHLCV (asset_bars=%d, bench_bars=%d)",
            asset, t0.isoformat(), len(asset_event_bars), len(bench_event_bars),
        )
        return None

    asset_pre_bars = await fetch(asset, pre_from, pre_to)
    bench_pre_bars = await fetch(bench, pre_from, pre_to)
    if not asset_pre_bars or not bench_pre_bars:
        logger.warning(
            "skipping event %s@%s — missing pre-event OHLCV for beta fit",
            asset, t0.isoformat(),
        )
        return None

    asset_pre_rets = _returns_from_bars(asset_pre_bars)
    bench_pre_rets = _returns_from_bars(bench_pre_bars)
    asset_vec, bench_vec = _align_returns(asset_pre_rets, bench_pre_rets)

    fit = _ols_market_model(asset_vec, bench_vec)
    if fit is None:
        logger.warning(
            "skipping event %s@%s — beta fit failed (n=%d, var_b may be zero)",
            asset, t0.isoformat(), len(asset_vec),
        )
        return None

    asset_event_rets = _returns_from_bars(asset_event_bars)
    bench_event_rets = _returns_from_bars(bench_event_bars)

    car = _car_for_event(
        t0=t0,
        direction=direction,
        event_asset_rets=asset_event_rets,
        event_bench_rets=bench_event_rets,
        fit=fit,
    )

    return {
        "event_id": event.get("event_id") or event.get("source_url", ""),
        "asset": asset,
        "t0": t0.isoformat(),
        "direction": direction,
        "z_score": z_score,
        "beta": fit.beta,
        **car,
    }


def _aggregate(rows: list[dict]) -> dict:
    """Compute mean / std_err / t-stat / hit_rate over signed_CAR_1h."""
    vals_1h = [r["signed_CAR_1h"] for r in rows if r.get("signed_CAR_1h") is not None]
    vals_4h = [r["signed_CAR_4h"] for r in rows if r.get("signed_CAR_4h") is not None]
    vals_1d = [r["signed_CAR_1d"] for r in rows if r.get("signed_CAR_1d") is not None]

    def _stats(vals: list[float]) -> dict:
        n = len(vals)
        if n == 0:
            return {"mean": None, "std_err": None, "t_stat": None, "n": 0}
        mean = sum(vals) / n
        if n < 2:
            return {"mean": mean, "std_err": None, "t_stat": None, "n": n}
        var = sum((v - mean) ** 2 for v in vals) / (n - 1)
        std_err = math.sqrt(var / n) if var > 0 else 0.0
        t_stat = (mean / std_err) if std_err > 0 else None
        return {"mean": mean, "std_err": std_err, "t_stat": t_stat, "n": n}

    hits = sum(1 for v in vals_1h if v > 0)
    hit_rate = hits / len(vals_1h) if vals_1h else None

    return {
        "signed_CAR_1h": _stats(vals_1h),
        "signed_CAR_4h": _stats(vals_4h),
        "signed_CAR_1d": _stats(vals_1d),
        "hit_rate_1h": hit_rate,
    }


def select_best_events(
    rows: list[dict],
    n: int = 3,
) -> list[dict]:
    """
    Auto-select the top N events by abs(signed_CAR_1h) where signed_CAR_1h > 0.

    "Best" means: signal fired in the correct direction AND produced the
    largest cumulative abnormal return at the 1h horizon.

    Selection is entirely algorithmic — NOT manually chosen. This prevents
    cherry-picking. The criterion is documented in every output file that
    uses these events. (CLAUDE.md rule 20 / §6.4 Tier 2.)
    """
    positive = [r for r in rows if r.get("signed_CAR_1h") is not None and r["signed_CAR_1h"] > 0]
    sorted_rows = sorted(positive, key=lambda r: abs(r["signed_CAR_1h"]), reverse=True)
    return sorted_rows[:n]


async def run_car(
    *,
    fired_path: Path,
    output_path: Path,
    price_fetcher: Optional[PriceFetcher] = None,
    best_events_path: Optional[Path] = None,
    earnings_blackout_days: int = 0,
) -> dict:
    """Process every fired shock and write per-event CAR + aggregate footer.

    Auto-selects best events for price discovery after writing CSV.
    Best events are written to best_events_path (default: outputs/backtest/best_events.json).
    Selection criterion: top 3 shocks by abs(signed_CAR_1h) where signed_CAR_1h > 0.
    This is algorithmic — never manually chosen. (CLAUDE.md rule 20)
    """
    if not fired_path.exists():
        logger.error("fired_shocks.jsonl not found at %s — run replay.py first", fired_path)
        return {"rows": 0}

    events: list[dict] = []
    with fired_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                events.append(json.loads(line))

    if earnings_blackout_days > 0:
        pre = len(events)
        events = [
            e for e in events
            if not is_earnings_blackout(
                e.get("asset_symbol", ""),
                (e.get("ts") or "")[:10],
                window_days=earnings_blackout_days,
            )
        ]
        logger.info(
            "earnings blackout (%d days) excluded %d events → %d remaining",
            earnings_blackout_days, pre - len(events), len(events),
        )

    logger.info("processing %d fired shocks", len(events))

    rows: list[dict] = []
    for event in events:
        row = await _process_event(event, price_fetcher=price_fetcher)
        if row is not None:
            rows.append(row)

    agg = _aggregate(rows)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "event_id", "asset", "t0", "direction", "z_score",
        "CAR_1h", "CAR_4h", "CAR_1d",
        "signed_CAR_1h", "signed_CAR_4h", "signed_CAR_1d", "beta",
    ]
    with output_path.open("w", newline="", encoding="utf-8") as f:
        # Header comment documenting auto-selection criterion
        f.write(
            "# Senticast CAR results — auto-selected by signed_CAR_1h magnitude. "
            "Not manually chosen. (CLAUDE.md rule 20)\n"
        )
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)

        # Aggregate footer — one row per horizon
        f.write("\n")
        f.write("# aggregate statistics\n")
        f.write(
            "horizon,mean,std_err,t_stat,n,hit_rate_1h\n"
        )
        for horizon in ("signed_CAR_1h", "signed_CAR_4h", "signed_CAR_1d"):
            s = agg[horizon]
            f.write(
                f"{horizon},{s['mean']},{s['std_err']},{s['t_stat']},{s['n']},"
                f"{agg['hit_rate_1h'] if horizon == 'signed_CAR_1h' else ''}\n"
            )

    # Write best_events.json for price_discovery.py
    best = select_best_events(rows, n=3)
    be_path = best_events_path or (output_path.parent / "best_events.json")
    be_path.write_text(
        json.dumps(best, indent=2, default=str), encoding="utf-8"
    )
    logger.info(
        "best_events.json written | n=%d | criterion=signed_CAR_1h>0 desc | %s",
        len(best), be_path,
    )

    logger.info("car.py complete | rows=%d | aggregate=%s", len(rows), agg)
    return {"rows": len(rows), "aggregate": agg, "best_events": best}


def main() -> None:
    parser = argparse.ArgumentParser(prog="backtest.car")
    parser.add_argument(
        "--fixture", action="store_true",
        help="Read price/benchmark data from outputs/backtest/fixture_market.parquet "
             "instead of TimescaleDB. Pair with `python backend/replay.py --fixture`.",
    )
    parser.add_argument(
        "--earnings-blackout", type=int, default=0, metavar="DAYS",
        help="Exclude events within DAYS of a quarterly earnings date (equities only). "
             "0 = disabled (default). Recommended: 5-7.",
    )
    args = parser.parse_args()

    fired_path = Path("outputs/backtest/fired_shocks.jsonl")
    output_path = Path("outputs/backtest/car_results.csv")

    price_fetcher: Optional[PriceFetcher] = None
    if args.fixture:
        from backtest.fixtures import load_market_parquet_fetcher
        parquet_path = Path("outputs/backtest/fixture_market.parquet")
        if not parquet_path.exists():
            logger.error(
                "fixture parquet not found at %s — run `python backend/replay.py --fixture` first",
                parquet_path,
            )
            return
        price_fetcher = load_market_parquet_fetcher(parquet_path)

    asyncio.run(
        run_car(
            fired_path=fired_path,
            output_path=output_path,
            price_fetcher=price_fetcher,
            earnings_blackout_days=args.earnings_blackout,
        )
    )


if __name__ == "__main__":
    main()
