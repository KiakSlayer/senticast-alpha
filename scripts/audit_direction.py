"""
audit_direction.py — Stratified direction audit for high-|Z| shocks.

Per reviewer feedback: n=6 over the full universe can't decide whether
a signal works — it pools populations with opposite expected behavior
(equities track sentiment, safe-havens invert in risk-on regimes).
Expanded to:

    - default --top 50 (was 10) so each stratum has enough rows
    - stratify by asset_class: equity (GM/F/STLA), metal (GLD/SLV),
      crypto (BTC/ETH)
    - stratify by vix_regime: risk-on (VIX<20), mid (20-30),
      risk-off (>30)
    - report agreement + median signed forward return per stratum,
      not aggregate
    - also report aggregate so aggregate-vs-stratified gap is visible

signed_ret_bps is the directional return in basis points:
    signed_ret_bps = 10,000 * shock_sign * log_return
    where shock_sign = +1 if direction=='up' else -1.

A stratum with agreement ~50% but median signed_ret_bps > 0 AND a
t-stat > 2 on signed_ret_bps is economically real: noisy direction
call, but positive expected value. Direction agreement alone is NOT
the verdict — signed CAR magnitude is.

raw_vs_dir_mismatches remains reported: if nonzero, direction
assignment (Z-sign convention) has decoupled from raw_score sign — a
code bug to investigate. Benzinga's FinBERT scores are in [-1,+1] with
tight baselines, so mismatches can occur when raw_score is positive
but below a tighter positive baseline (Z negative → direction down).
That is semantically correct, not a bug, but worth flagging.

Output: outputs/audit/direction_audit.csv + per-stratum summary
printed to stdout.

Prices: data/prices/{asset}_{interval}.parquet (1h first, daily
fallback). yfinance is the data source for that cache per the project
stack — we don't hit the network.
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

# Asset class map — drives stratification.
ASSET_CLASS: dict[str, str] = {
    "GM":   "equity",
    "F":    "equity",
    "STLA": "equity",
    "GLD":  "metal",
    "SLV":  "metal",
    "BTC":  "crypto",
    "ETH":  "crypto",
}


def _vix_regime(vix: Optional[float]) -> str:
    """CLAUDE.md thresholds: <20 risk-on, 20-30 mid, >30 risk-off. None → unknown."""
    if vix is None:
        return "unknown"
    if vix < 20:
        return "risk_on"
    if vix > 30:
        return "risk_off"
    return "mid"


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


def _median(xs: list[float]) -> Optional[float]:
    if not xs:
        return None
    s = sorted(xs)
    n = len(s)
    if n % 2:
        return s[n // 2]
    return 0.5 * (s[n // 2 - 1] + s[n // 2])


def _tstat(xs: list[float]) -> Optional[float]:
    """One-sample t-stat vs zero. None if n<2 or variance=0."""
    n = len(xs)
    if n < 2:
        return None
    mean = sum(xs) / n
    var = sum((x - mean) ** 2 for x in xs) / (n - 1)
    if var <= 0:
        return None
    se = (var / n) ** 0.5
    return mean / se if se > 0 else None


def _print_stratum_table(rows: list[dict], groupings: list[tuple[str, list[str]]]) -> None:
    """Print a per-stratum table: n, agree_rate, median_signed_bps, t_stat."""
    print("\n" + "=" * 94)
    print(f"{'stratum':<32}  {'n':>4}  {'n_valid':>7}  {'agree%':>7}  "
          f"{'median_bps':>11}  {'mean_bps':>9}  {'t_stat':>7}")
    print("-" * 94)

    def _row(label: str, group_rows: list[dict]) -> None:
        n = len(group_rows)
        valid = [r for r in group_rows if r.get("ret_fwd") is not None]
        n_valid = len(valid)
        agrees = [r for r in valid if r["agrees"]]
        agree_rate = (len(agrees) / n_valid * 100.0) if n_valid else 0.0
        bps = [10_000.0 * _signed_log(r) for r in valid]
        med = _median(bps)
        mean = sum(bps) / len(bps) if bps else None
        t = _tstat(bps)
        print(
            f"{label:<32}  {n:>4}  {n_valid:>7}  "
            f"{agree_rate:>6.1f}%  "
            f"{(f'{med:+.1f}' if med is not None else '—'):>11}  "
            f"{(f'{mean:+.1f}' if mean is not None else '—'):>9}  "
            f"{(f'{t:+.2f}' if t is not None else '—'):>7}"
        )

    _row("ALL", rows)
    print("-" * 94)
    for axis_name, axis_values in groupings:
        for v in axis_values:
            subset = [r for r in rows if r.get(axis_name) == v]
            if subset:
                _row(f"{axis_name}={v}", subset)
    print("=" * 94)


def _signed_log(row: dict) -> float:
    """signed_log_return = shock_sign * log_return. Zero if missing."""
    ret = row.get("ret_fwd")
    if ret is None:
        return 0.0
    sign = 1.0 if row.get("shock_direction") == "up" else -1.0
    return sign * float(ret)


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

        vix = r.get("vix_at_ts")
        regime = _vix_regime(vix if vix is None else float(vix))
        asset_class = ASSET_CLASS.get(asset, "unknown")

        out_rows.append({
            "event_id": r.get("cluster_id") or r.get("source_url"),
            "asset": asset,
            "asset_class": asset_class,
            "vix_at_ts": vix,
            "vix_regime": regime,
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
                "event_id", "asset", "asset_class", "vix_at_ts", "vix_regime",
                "ts", "Z", "raw_score", "finbert_score",
                "shock_direction", "expected_direction",
                "ret_fwd", "ret_resolution", "ret_direction",
                "agrees", "source_url",
            ],
        )
        writer.writeheader()
        for row in out_rows:
            writer.writerow(row)

    # Stratified summary tables — this is the real verdict instrument.
    _print_stratum_table(
        out_rows,
        groupings=[
            ("asset_class", ["equity", "metal", "crypto"]),
            ("vix_regime", ["risk_on", "mid", "risk_off", "unknown"]),
        ],
    )

    # Cross-stratum cells: asset_class × vix_regime (only if we have enough rows).
    print("\nCross-strata (asset_class × vix_regime):")
    print(f"{'asset_class':<12} {'regime':<10} {'n':>4} {'agree%':>7} "
          f"{'median_bps':>11} {'t_stat':>7}")
    print("-" * 54)
    for ac in ("equity", "metal", "crypto"):
        for vr in ("risk_on", "mid", "risk_off"):
            subset = [r for r in out_rows if r["asset_class"] == ac and r["vix_regime"] == vr]
            if not subset:
                continue
            valid = [r for r in subset if r.get("ret_fwd") is not None]
            n_valid = len(valid)
            agree_rate = (sum(1 for r in valid if r["agrees"]) / n_valid * 100.0) if n_valid else 0.0
            bps = [10_000.0 * _signed_log(r) for r in valid]
            med = _median(bps)
            t = _tstat(bps)
            print(
                f"{ac:<12} {vr:<10} {len(subset):>4} "
                f"{(f'{agree_rate:.1f}%' if n_valid else '—'):>7} "
                f"{(f'{med:+.1f}' if med is not None else '—'):>11} "
                f"{(f'{t:+.2f}' if t is not None else '—'):>7}"
            )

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
    parser.add_argument("--top", type=int, default=50,
                        help="Top N events by |Z| to audit (default 50 for statistical power).")
    args = parser.parse_args()
    summary = audit(Path(args.events), top_n=args.top)
    print(json.dumps(summary, indent=2, default=str))


if __name__ == "__main__":
    main()
