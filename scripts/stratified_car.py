"""
stratified_car.py — Partition CAR results by asset class + VIX regime.

Aggregate signed-CAR t-stats pool opposite populations together (e.g.
equities-track-sentiment + metals-invert-in-risk-on). Per reviewer:
"equities-in-risk-on might clear 65%+ while metals-in-risk-off sits at
30%." Stratification reveals whether the signal is real in specific
segments.

Reads:
    outputs/backtest/benzinga/car_results.csv  (per-event CAR)
    outputs/backtest/benzinga/fired_shocks.unique.jsonl  (for vix_at_ts)

Prints a table:
    (asset_class, vix_regime) -> n, mean_bps, t_stat, hit_rate at each horizon.
"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
from typing import Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
import sys as _sys; _sys.path.insert(0, str(REPO_ROOT / "backend"))
from backtest.paths import benzinga as _b  # noqa: E402

ASSET_CLASS = {
    "GM": "equity", "F": "equity", "STLA": "equity",
    "GLD": "metal", "SLV": "metal",
    "BTC": "crypto", "ETH": "crypto",
}


def _vix_regime(vix: Optional[float]) -> str:
    if vix is None:
        return "unknown"
    if vix < 20:
        return "risk_on"
    if vix > 30:
        return "risk_off"
    return "mid"


def _mean(xs: list[float]) -> Optional[float]:
    return sum(xs) / len(xs) if xs else None


def _tstat(xs: list[float]) -> Optional[float]:
    n = len(xs)
    if n < 2:
        return None
    m = sum(xs) / n
    var = sum((x - m) ** 2 for x in xs) / (n - 1)
    if var <= 0:
        return None
    se = (var / n) ** 0.5
    return m / se


def _hit_rate(xs: list[float]) -> Optional[float]:
    if not xs:
        return None
    return sum(1 for x in xs if x > 0) / len(xs)


def load_events_vix(events_path: Path) -> dict[str, Optional[float]]:
    """Map source_url -> vix_at_ts for regime lookup."""
    out: dict[str, Optional[float]] = {}
    if not events_path.exists():
        return out
    with events_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            v = row.get("vix_at_ts")
            out[row.get("source_url", "")] = float(v) if v is not None else None
    return out


def load_car_rows(car_path: Path) -> list[dict]:
    rows: list[dict] = []
    with car_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\n")
            if not line or line.startswith("#"):
                continue
            if line.startswith("event_id,"):
                header = line.split(",")
                continue
            if line.startswith("horizon,") or line.startswith("signed_CAR"):
                break
            vals = line.split(",")
            if len(vals) < 12:
                continue
            row = dict(zip(header, vals))
            rows.append(row)
    return rows


def _fnum(s: str) -> Optional[float]:
    if s in ("", "None"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def stratify(car_rows: list[dict], vix_map: dict) -> list[dict]:
    out: list[dict] = []
    for r in car_rows:
        asset = r.get("asset", "")
        ac = ASSET_CLASS.get(asset, "unknown")
        url = r.get("event_id", "")
        vix = vix_map.get(url)
        regime = _vix_regime(vix)
        out.append({
            "asset": asset,
            "asset_class": ac,
            "vix": vix,
            "vix_regime": regime,
            "signed_CAR_1h": _fnum(r.get("signed_CAR_1h", "")),
            "signed_CAR_4h": _fnum(r.get("signed_CAR_4h", "")),
            "signed_CAR_1d": _fnum(r.get("signed_CAR_1d", "")),
        })
    return out


def _print_group(label: str, rows: list[dict]) -> None:
    n = len(rows)
    for horizon in ("signed_CAR_1h", "signed_CAR_4h", "signed_CAR_1d"):
        xs = [r[horizon] for r in rows if r[horizon] is not None]
        mean = _mean(xs)
        t = _tstat(xs)
        hr = _hit_rate(xs)
        n_valid = len(xs)
        mean_bps = f"{mean*10000:+.1f}" if mean is not None else "—"
        t_str = f"{t:+.2f}" if t is not None else "—"
        hr_str = f"{hr*100:.0f}%" if hr is not None else "—"
        print(
            f"{label:<32}  {horizon:<14}  n={n:>3}  n_val={n_valid:>3}  "
            f"mean={mean_bps:>8}bps  t={t_str:>6}  hit_rate={hr_str:>4}"
        )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--car", default=str(_b.car_results))
    parser.add_argument("--events", default=str(_b.fired_shocks_unique))
    args = parser.parse_args()

    car_rows = load_car_rows(Path(args.car))
    vix_map = load_events_vix(Path(args.events))
    rows = stratify(car_rows, vix_map)

    print(f"Loaded {len(rows)} CAR-annotated events.\n")
    print("=" * 104)
    _print_group("ALL", rows)
    print("-" * 104)
    for ac in ("equity", "metal", "crypto"):
        subset = [r for r in rows if r["asset_class"] == ac]
        if subset:
            _print_group(f"asset_class={ac}", subset)
    print("-" * 104)
    for vr in ("risk_on", "mid", "risk_off"):
        subset = [r for r in rows if r["vix_regime"] == vr]
        if subset:
            _print_group(f"vix_regime={vr}", subset)
    print("-" * 104)
    print("CROSS STRATA:")
    for ac in ("equity", "metal", "crypto"):
        for vr in ("risk_on", "mid", "risk_off"):
            subset = [r for r in rows if r["asset_class"] == ac and r["vix_regime"] == vr]
            if subset:
                _print_group(f"{ac} × {vr}", subset)
    print("=" * 104)


if __name__ == "__main__":
    main()
