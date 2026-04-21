"""
permutation_test_asset_class.py — Asset-level permutation test of the
asset-class-conditional CAR pattern.

Null hypothesis: asset class is unrelated to signed-CAR sign. Under that
null, any (3, 2, 2) partition of the 7 assets into equity/metal/crypto
buckets is exchangeable and the observed configuration
    (GM, F, STLA) = equity
    (GLD, SLV)    = metal
    (BTC, ETH)    = crypto
is just one of C(7,3) * C(4,2) * C(2,2) = 35 * 6 * 1 = 210 possibilities.

Small enough to ENUMERATE (not sample), per reviewer instruction.

Shuffling unit = asset (not event). Event-level shuffling destroys
within-asset autocorrelation and inflates power artificially.

Test statistic: minimum class-level t-stat across the three classes
at a given horizon. Asks "how often does at least one class in a
random partition show a t-stat this extreme (or more extreme) on the
inverse side?" — i.e. how surprising is metal=t=-2.28 if asset class
is unrelated to sign.

Inputs:
    outputs/backtest/benzinga/car_results.csv  (per-event signed_CAR)
    fired_shocks.unique.jsonl is not needed here — asset symbol is in
    the CAR row.

Output: stdout report + outputs/audit/permutation_asset_class.json
"""
from __future__ import annotations

import argparse
import itertools
import json
import math
from pathlib import Path
from typing import Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
import sys as _sys; _sys.path.insert(0, str(REPO_ROOT / "backend"))
from backtest.paths import benzinga as _b, shared as _s  # noqa: E402

ASSETS_7 = ["GM", "F", "STLA", "GLD", "SLV", "BTC", "ETH"]
OBSERVED_MAP = {
    "GM": "equity", "F": "equity", "STLA": "equity",
    "GLD": "metal", "SLV": "metal",
    "BTC": "crypto", "ETH": "crypto",
}
CLASS_SIZES = (3, 2, 2)   # equity, metal, crypto


def _fnum(s: str) -> Optional[float]:
    if s in ("", "None"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def load_car(path: Path, horizon: str) -> list[tuple[str, float]]:
    """Returns list of (asset, signed_CAR_x) pairs, None-values dropped."""
    col_name = f"signed_CAR_{horizon}"
    out: list[tuple[str, float]] = []
    with path.open("r", encoding="utf-8") as f:
        header = None
        for line in f:
            line = line.rstrip("\n")
            if not line or line.startswith("#"):
                continue
            if header is None and line.startswith("event_id,"):
                header = line.split(",")
                continue
            if line.startswith("horizon,") or line.startswith("signed_CAR"):
                break
            vals = line.split(",")
            if not header or len(vals) < len(header):
                continue
            row = dict(zip(header, vals))
            asset = row.get("asset", "")
            if asset not in ASSETS_7:
                continue
            val = _fnum(row.get(col_name, ""))
            if val is None:
                continue
            out.append((asset, val))
    return out


def _tstat(xs: list[float]) -> Optional[float]:
    n = len(xs)
    if n < 2:
        return None
    m = sum(xs) / n
    var = sum((x - m) ** 2 for x in xs) / (n - 1)
    if var <= 0:
        return None
    se = (var / n) ** 0.5
    return m / se if se > 0 else None


def _partitions_3_2_2(items: list[str]):
    """Yield all (3, 2, 2) partitions of 7 items as (equity, metal, crypto)
    tuples, treating the two 2-groups as UNORDERED so we don't double-count
    symmetric cases. 35 × 6 = 210 partitions total."""
    for eq in itertools.combinations(items, 3):
        rest = [x for x in items if x not in eq]
        for metal in itertools.combinations(rest, 2):
            crypto = tuple(x for x in rest if x not in metal)
            # Tag the 2-groups so metal vs crypto aren't double-counted —
            # we treat them as DISTINCT labels (metal inverse vs crypto
            # null is a meaningful distinction), so keep both orderings.
            yield set(eq), set(metal), set(crypto)


def class_stats(
    events: list[tuple[str, float]],
    class_map: dict[str, str],
) -> dict[str, Optional[float]]:
    """Return per-class t-stat given an asset → class map."""
    buckets: dict[str, list[float]] = {"equity": [], "metal": [], "crypto": []}
    for asset, val in events:
        cls = class_map.get(asset)
        if cls is not None:
            buckets[cls].append(val)
    return {cls: _tstat(vals) for cls, vals in buckets.items()}


def test_stat(class_tstats: dict[str, Optional[float]]) -> float:
    """Minimum class t-stat (most negative). None values treated as 0."""
    return min(
        (t if t is not None else 0.0) for t in class_tstats.values()
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--car", default=str(_b.car_results))
    parser.add_argument("--horizon", choices=["1h", "4h", "1d"], default="1h")
    parser.add_argument("--out", default=str(_s.permutation_result))
    args = parser.parse_args()

    events = load_car(Path(args.car), args.horizon)
    n_events = len(events)
    counts_by_asset: dict[str, int] = {}
    for a, _ in events:
        counts_by_asset[a] = counts_by_asset.get(a, 0) + 1
    print(f"Loaded {n_events} events with signed_CAR_{args.horizon}. Per-asset counts: {counts_by_asset}")

    # Observed
    observed_tstats = class_stats(events, OBSERVED_MAP)
    observed_stat = test_stat(observed_tstats)
    print("\nObserved class t-stats:")
    for cls, t in observed_tstats.items():
        print(f"  {cls:<8} t = {t if t is None else f'{t:+.3f}'}")
    print(f"  observed min t = {observed_stat:+.3f}")

    # Enumerate all 210 partitions
    null_stats: list[float] = []
    observed_partition_key = (
        frozenset(k for k, v in OBSERVED_MAP.items() if v == "equity"),
        frozenset(k for k, v in OBSERVED_MAP.items() if v == "metal"),
        frozenset(k for k, v in OBSERVED_MAP.items() if v == "crypto"),
    )
    n_partitions = 0
    rank = 0  # count of partitions with min_t <= observed_stat
    details: list[dict] = []

    for eq, metal, crypto in _partitions_3_2_2(ASSETS_7):
        n_partitions += 1
        cmap = {**{a: "equity" for a in eq},
                **{a: "metal" for a in metal},
                **{a: "crypto" for a in crypto}}
        ts = class_stats(events, cmap)
        stat = test_stat(ts)
        null_stats.append(stat)
        if stat <= observed_stat + 1e-12:
            rank += 1
        details.append({
            "equity": sorted(eq), "metal": sorted(metal), "crypto": sorted(crypto),
            "t_eq": ts["equity"], "t_metal": ts["metal"], "t_crypto": ts["crypto"],
            "min_t": stat,
        })

    print(f"\nEnumerated {n_partitions} partitions (expected 210).")
    print(f"Observed min_t = {observed_stat:+.3f}")
    print(f"Partitions with min_t <= observed: {rank} / {n_partitions} "
          f"=> one-sided p = {rank/n_partitions:.4f}")

    # Distribution summary
    null_stats.sort()
    def pct(p: float) -> float:
        idx = max(0, min(len(null_stats) - 1, int(round((p / 100.0) * (len(null_stats) - 1)))))
        return null_stats[idx]

    print(f"\nNull distribution of min_t:")
    print(f"  p5  = {pct(5):+.3f}")
    print(f"  p10 = {pct(10):+.3f}")
    print(f"  p50 = {pct(50):+.3f}  (median)")
    print(f"  p90 = {pct(90):+.3f}")
    print(f"  p95 = {pct(95):+.3f}")
    print(f"  observed percentile = {rank/n_partitions*100:.1f}th")

    # Also show top 5 most-extreme partitions for sanity
    print("\nTop 5 most extreme partitions (by min_t):")
    top = sorted(details, key=lambda d: d["min_t"])[:5]
    for d in top:
        print(f"  eq={d['equity']} metal={d['metal']} crypto={d['crypto']}  min_t={d['min_t']:+.3f}")

    out = {
        "horizon": args.horizon,
        "n_events": n_events,
        "per_asset_counts": counts_by_asset,
        "observed_partition": {
            "equity": sorted(OBSERVED_MAP.keys() & set(e for e, v in OBSERVED_MAP.items() if v == "equity")),
            "metal": sorted(e for e, v in OBSERVED_MAP.items() if v == "metal"),
            "crypto": sorted(e for e, v in OBSERVED_MAP.items() if v == "crypto"),
            "t_equity": observed_tstats["equity"],
            "t_metal": observed_tstats["metal"],
            "t_crypto": observed_tstats["crypto"],
            "min_t": observed_stat,
        },
        "permutation_test": {
            "statistic": "min class t-stat (most negative); None treated as 0",
            "shuffling_unit": "asset (7 assets; enumerate all 210 partitions of sizes 3-2-2)",
            "n_partitions": n_partitions,
            "rank_at_or_below_observed": rank,
            "one_sided_p_value": rank / n_partitions,
            "null_quantiles": {
                "p5": pct(5), "p10": pct(10), "p50": pct(50),
                "p90": pct(90), "p95": pct(95),
            },
        },
    }
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, indent=2, default=str), encoding="utf-8")
    print(f"\nSaved: {out_path}")


if __name__ == "__main__":
    main()
