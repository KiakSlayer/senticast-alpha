"""
audit_direction.py — Sign-inversion audit for high-|Z| shocks.

The bug hypothesis: for events with very large |Z| (e.g. GLD Z=-5.90,
GM Z=-7.60), signed_CAR is coming out negative at 1h/4h/1d — i.e.
prices move AGAINST the stored shock direction. That either means:

  (a) The direction label is inverted (raw_score sign → direction sign
      path has a bug in s_surprise.py or shock_detector.py), OR
  (b) The signal genuinely doesn't work on extreme-Z events (reversion),
      in which case no code fix is warranted.

This script distinguishes the two empirically.

For the top 10 non-suppressed events by |Z|:
    raw_score           (GDELT V2Tone or FinBERT — whichever the replay used)
    shock_direction     (the label persisted in fired_shocks.jsonl)
    expected_direction  (sign of raw_score: raw>0 → 'up', else 'down')
    ret_1h              (close/close log return over +1h window, or
                         +1d if 1h bars unavailable — spec allows for 2023)
    agrees              (shock_direction matches sign(ret) — did the
                         signal correctly predict the price move)

Output: outputs/audit/direction_audit.csv

If overall agreement < 80% → prints a halt banner naming the likely
inversion site so the caller knows where to look before patching.

Prices are read from data/prices/{asset}_{interval}.parquet (1h first,
falls back to 1d). yfinance is the data source for that cache per the
project stack — we don't hit the network from this script. Assets:
GM, F, STLA, GLD, SLV, BTC, ETH.
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
import math
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "backend"))

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("audit_direction")

PRICES_DIR = REPO_ROOT / "data" / "prices"
OUT_DIR = REPO_ROOT / "outputs" / "audit"
OUT_PATH = OUT_DIR / "direction_audit.csv"

ASSETS = {"GM", "F", "STLA", "GLD", "SLV", "BTC", "ETH"}


def _load_prices(asset: str, interval: str) -> Optional[pd.DataFrame]:
    path = PRICES_DIR / f"{asset}_{interval}.parquet"
    if not path.exists():
        return None
    df = pd.read_parquet(path)
    close_col = next((c for c in ("close", "Close") if c in df.columns), None)
    if close_col is None:
        return None
    df = df[[close_col]].rename(columns={close_col: "close"}).dropna()
    if not isinstance(df.index, pd.DatetimeIndex):
        df.index = pd.to_datetime(df.index)
    if df.index.tz is None:
        df.index = df.index.tz_localize("UTC")
    df = df.sort_index()
    return df


def _forward_return(
    df: pd.DataFrame, t0: pd.Timestamp, horizon: timedelta
) -> Optional[float]:
    """
    Log return from the first bar >= t0 to the last bar <= t0+horizon.
    Returns None if the window doesn't contain at least two bars.
    """
    t1 = t0 + horizon
    window = df.loc[(df.index >= t0) & (df.index <= t1)]
    if len(window) < 2:
        return None
    first = float(window["close"].iloc[0])
    last = float(window["close"].iloc[-1])
    if first <= 0 or last <= 0:
        return None
    return math.log(last / first)


def _ret_for_event(asset: str, ts: datetime) -> tuple[Optional[float], str]:
    """
    Return (forward_return, resolution_used). Prefer 1h bars when the
    event falls inside the 1h cache range; else fall back to 1d.
    """
    t0 = pd.Timestamp(ts).tz_convert("UTC")

    df_1h = _load_prices(asset, "1h")
    if df_1h is not None and len(df_1h):
        lo, hi = df_1h.index.min(), df_1h.index.max()
        if lo <= t0 <= hi:
            r = _forward_return(df_1h, t0, timedelta(hours=1))
            if r is not None:
                return r, "1h"

    df_1d = _load_prices(asset, "1d")
    if df_1d is not None and len(df_1d):
        # For daily: t0 -> t0 + 1 trading day window.
        r = _forward_return(df_1d, t0, timedelta(days=2))
        if r is not None:
            return r, "1d"

    return None, "unavailable"


def _direction_of(value: float) -> str:
    return "up" if value > 0 else "down"


def audit(events_path: Path, top_n: int = 10) -> dict:
    if not events_path.exists():
        raise SystemExit(
            f"unique-events file not found: {events_path}\n"
            f"Run: python scripts/redup_backfill.py first."
        )

    rows: list[dict] = []
    with events_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))

    # Filter to tradeable shock assets (exclude any accidental VIX rows).
    rows = [r for r in rows if r.get("asset_symbol") in ASSETS]

    # Top N by |Z| — only non-suppressed (fired_shocks.unique.jsonl already is,
    # but we defend anyway for callers that pass .dedup.jsonl).
    rows = [r for r in rows if not r.get("suppressed_by_cooldown", False)]
    rows.sort(key=lambda r: abs(float(r.get("z_score") or 0.0)), reverse=True)
    top = rows[:top_n]

    out_rows: list[dict] = []
    agrees_n = 0
    valid_n = 0

    for r in top:
        asset = r["asset_symbol"]
        ts = datetime.fromisoformat(r["ts"])
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)

        z = float(r["z_score"])
        raw = float(r.get("raw_score") or 0.0)
        shock_dir = r.get("direction") or _direction_of(z)
        expected_dir = _direction_of(raw)

        ret, res = _ret_for_event(asset, ts)
        ret_dir = _direction_of(ret) if (ret is not None and ret != 0.0) else None
        agrees = (ret_dir is not None) and (shock_dir == ret_dir)
        if ret_dir is not None:
            valid_n += 1
            if agrees:
                agrees_n += 1

        out_rows.append({
            "event_id": r.get("cluster_id") or r.get("source_url"),
            "asset": asset,
            "ts": ts.isoformat(),
            "Z": z,
            "raw_score": raw,
            "finbert_score": raw,  # gdelt_tone path uses tone as raw_score;
                                   # finbert path uses finbert score as raw_score.
            "shock_direction": shock_dir,
            "expected_direction": expected_dir,
            "ret_fwd": ret,
            "ret_resolution": res,
            "ret_direction": ret_dir,
            "agrees": agrees,
            "source_url": r.get("source_url", ""),
        })

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    with OUT_PATH.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=[
                "event_id", "asset", "ts", "Z", "raw_score", "finbert_score",
                "shock_direction", "expected_direction",
                "ret_fwd", "ret_resolution", "ret_direction",
                "agrees", "source_url",
            ],
        )
        writer.writeheader()
        for row in out_rows:
            writer.writerow(row)

    agreement = (agrees_n / valid_n) if valid_n else 0.0
    logger.info(
        "audit complete | n=%d valid_ret=%d agrees=%d agreement=%.1f%%",
        len(out_rows), valid_n, agrees_n, agreement * 100,
    )

    # Consistency check: does raw_score sign match shock_direction for
    # every row? If not, the inversion is between raw_score and
    # direction assignment. If yes but forward-return disagrees, the
    # signal is either wrong or reversion-driven — not a sign bug.
    raw_vs_dir_mismatches = sum(
        1 for r in out_rows
        if r["shock_direction"] != r["expected_direction"]
    )

    summary = {
        "n": len(out_rows),
        "valid_with_ret": valid_n,
        "agrees": agrees_n,
        "agreement": agreement,
        "raw_vs_dir_mismatches": raw_vs_dir_mismatches,
        "out_path": str(OUT_PATH),
    }

    if valid_n > 0 and agreement < 0.8:
        banner = [
            "=" * 70,
            "HALT — direction agreement below 80% threshold.",
            f"    agreement = {agreement:.1%} over {valid_n} events with price data.",
            "",
            "Likely inversion sites to check:",
            "    backend/features/s_surprise.py   (Z computation sign)",
            "    backend/features/shock_detector.py   (direction assignment)",
            "    backend/backtest/car.py   (signed_CAR sign multiplier)",
            "",
            f"    raw_score vs shock_direction mismatches: {raw_vs_dir_mismatches}",
            "        (nonzero => inversion is in direction assignment)",
            "        (zero    => direction flows cleanly from raw_score;",
            "                    the failure is empirical, not a sign bug)",
            "",
            f"Audit CSV: {OUT_PATH}",
            "Do NOT patch blindly — inspect the mismatched events first.",
            "=" * 70,
        ]
        print("\n".join(banner))

    return summary


def main() -> None:
    parser = argparse.ArgumentParser(prog="audit_direction")
    parser.add_argument(
        "--events",
        default=str(REPO_ROOT / "outputs" / "backtest" / "fired_shocks.unique.jsonl"),
        help="Path to the deduped unique-events JSONL.",
    )
    parser.add_argument("--top", type=int, default=10)
    args = parser.parse_args()
    summary = audit(Path(args.events), top_n=args.top)
    print(json.dumps(summary, indent=2, default=str))


if __name__ == "__main__":
    main()
