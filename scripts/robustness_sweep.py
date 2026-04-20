"""
scripts/robustness_sweep.py — Ship-gate #2: threshold sensitivity.

Re-runs the cohort CAR computation at |Z| thresholds {1.3, 1.5, 1.7, 2.0}
across the six horizons {+15m, +30m, +1h, +4h, +1d, +5d}. Produces a 24-cell
CSV and a 3-panel chart (one per asset class: equity / metal / crypto).

Interpretation emitted to stdout:
  - sign flip between thresholds at +1h  -> "signal unstable"
  - CAR magnitude at Z>1.7 < 50% of Z>1.5 magnitude -> "threshold overfit risk"
  - one class sign-consistent, others not            -> "class-specific signal,
                                                        underpowered at current n"

Given Phase 1 found no directional signal, we expect mostly overlapping CIs.
Confirming stability of that null is the point of this sweep.

Outputs:
    outputs/benzinga/2025_2026/charts/cohort/06_robustness.csv
    outputs/benzinga/2025_2026/charts/cohort/06_robustness.png
"""
from __future__ import annotations

import csv
import logging
import math
import sys
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import FixedLocator, FixedFormatter, MultipleLocator, FuncFormatter

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "backend"))

from backtest import loader  # noqa: E402
from backtest.paths import benzinga as _bz  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("robustness_sweep")

THRESHOLDS = [1.3, 1.5, 1.7, 2.0]
HORIZONS = [
    ("+15m", 15),
    ("+30m", 30),
    ("+1h", 60),
    ("+4h", 240),
    ("+1d", 1440),
    ("+5d", 5 * 1440),
]
HORIZON_LABELS = [h for h, _ in HORIZONS]
ASSET_CLASSES = ["equity", "metal", "crypto"]
CLASS_COLOR = {"equity": "#1f6fb4", "metal": "#c7a64b", "crypto": "#8e44ad"}
THRESHOLD_COLOR = {1.3: "#7f7f7f", 1.5: "#1f3a93", 1.7: "#c0392b", 2.0: "#2ca02c"}

OUT_CSV = _bz.cohort_dir / "06_robustness.csv"
OUT_PNG = _bz.cohort_dir / "06_robustness.png"


def _asset_class(asset: str) -> str:
    if asset in loader.EQUITY_ASSETS:
        return "equity"
    if asset in loader.METAL_ASSETS:
        return "metal"
    if asset in loader.CRYPTO_ASSETS:
        return "crypto"
    return "other"


def _tstat(xs: list[float]) -> tuple[float, float, float]:
    n = len(xs)
    if n < 2:
        return (xs[0] if xs else 0.0, 0.0, 0.0)
    m = sum(xs) / n
    var = sum((x - m) ** 2 for x in xs) / (n - 1)
    se = (var / n) ** 0.5 if var > 0 else 0.0
    t = m / se if se > 0 else 0.0
    return m, se, t


def _pvalue(t: float, df: int) -> float:
    if df < 1:
        return 1.0
    try:
        from scipy import stats
        return float(2.0 * (1.0 - stats.t.cdf(abs(t), df=df)))
    except ImportError:
        return float(2.0 * (1.0 - 0.5 * (1.0 + math.erf(abs(t) / math.sqrt(2)))))


def _bps_formatter(x, _pos):
    if abs(x) < 1e-9:
        return "0"
    return f"{int(x):+d}"


def compute_sweep() -> list[dict]:
    """Return one row per (threshold, horizon[, class]) cell.

    Emits both aggregate cells (class='all') and per-class cells for the
    per-panel chart. CSV on disk gets the 24 aggregate rows; per-class is
    held in memory for plotting only.
    """
    # Load largest-threshold superset once, filter per sweep iteration in memory.
    events_all = loader.load_events(min_z=min(THRESHOLDS)).to_dict(orient="records")
    log.info("loaded %d events at min_z=%.1f", len(events_all), min(THRESHOLDS))

    # Pre-compute CAR for every (event, horizon) pair — thresholds only filter rows.
    cached: dict[tuple[str, int], float] = {}
    for ev in events_all:
        daily, intraday, bench = loader.load_sources_for_event(ev)
        for _, hm in HORIZONS:
            car = loader.compute_signed_car(ev, daily, intraday, bench, hm)
            if car is not None and math.isfinite(car):
                cached[(ev["event_id"], hm)] = car
    log.info("pre-computed %d (event, horizon) CAR cells", len(cached))

    rows: list[dict] = []
    for thr in THRESHOLDS:
        subset = [e for e in events_all if abs(float(e["s_surprise"])) >= thr]
        log.info("|Z| >= %.1f -> %d events", thr, len(subset))
        for horizon_label, hm in HORIZONS:
            # Aggregate
            vals_all = [cached[(e["event_id"], hm)] for e in subset
                        if (e["event_id"], hm) in cached]
            mean, se, t = _tstat(vals_all)
            p = _pvalue(t, df=max(len(vals_all) - 1, 1))
            rows.append({
                "threshold": thr,
                "horizon": horizon_label,
                "horizon_minutes": hm,
                "asset_class": "all",
                "n": len(vals_all),
                "mean_bps": mean,
                "se_bps": se,
                "t_stat": t,
                "p_value": p,
            })
            # Per class
            for cls in ASSET_CLASSES:
                vals_cls = [
                    cached[(e["event_id"], hm)] for e in subset
                    if (e["event_id"], hm) in cached and _asset_class(e["asset_symbol"]) == cls
                ]
                m2, se2, t2 = _tstat(vals_cls)
                p2 = _pvalue(t2, df=max(len(vals_cls) - 1, 1))
                rows.append({
                    "threshold": thr,
                    "horizon": horizon_label,
                    "horizon_minutes": hm,
                    "asset_class": cls,
                    "n": len(vals_cls),
                    "mean_bps": m2,
                    "se_bps": se2,
                    "t_stat": t2,
                    "p_value": p2,
                })
    return rows


def write_csv(rows: list[dict]) -> None:
    OUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    # The requested 24 rows = 4 thresholds × 6 horizons × {class=all}.
    agg = [r for r in rows if r["asset_class"] == "all"]
    fields = ["threshold", "horizon", "horizon_minutes", "n",
              "mean_bps", "se_bps", "t_stat", "p_value"]
    with OUT_CSV.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for r in agg:
            writer.writerow({k: r[k] for k in fields})
    log.info("wrote %s (%d rows)", OUT_CSV, len(agg))


def plot_sweep(rows: list[dict]) -> None:
    OUT_PNG.parent.mkdir(parents=True, exist_ok=True)

    fig, axes = plt.subplots(1, 3, figsize=(15.5, 5.0), sharey=True)

    # Compute global y range across all class panels for shared y-axis
    all_means = [r["mean_bps"] for r in rows if r["asset_class"] in ASSET_CLASSES]
    if all_means:
        y_max = max(abs(min(all_means)), abs(max(all_means)))
        step = 50 if y_max < 300 else 100 if y_max < 800 else 200
        y_extent = step * math.ceil(y_max / step) + step
    else:
        step, y_extent = 50, 100

    x_positions = list(range(len(HORIZON_LABELS)))

    for ax, cls in zip(axes, ASSET_CLASSES):
        for thr in THRESHOLDS:
            series = [
                r for r in rows
                if r["asset_class"] == cls and r["threshold"] == thr
            ]
            # Order by horizon index
            series = sorted(series, key=lambda r: HORIZON_LABELS.index(r["horizon"]))
            ys = [r["mean_bps"] for r in series]
            ax.plot(
                x_positions, ys,
                color=THRESHOLD_COLOR[thr],
                marker="o",
                markersize=5,
                linewidth=1.5,
                label=f"|Z| >= {thr}",
            )

        ax.axhline(0, color="black", linewidth=1.6, zorder=1, linestyle="--")
        ax.set_xlim(-0.5, len(HORIZON_LABELS) - 0.5)
        ax.xaxis.set_major_locator(FixedLocator(x_positions))
        ax.xaxis.set_major_formatter(FixedFormatter(HORIZON_LABELS))
        ax.set_ylim(-y_extent, y_extent)
        ax.yaxis.set_major_locator(MultipleLocator(step))
        ax.yaxis.set_major_formatter(FuncFormatter(_bps_formatter))
        ax.grid(True, linestyle=":", alpha=0.4)
        ax.set_title(f"{cls} (signed CAR across thresholds)")
        ax.set_xlabel("horizon")
        if cls == ASSET_CLASSES[0]:
            ax.set_ylabel("signed CAR (bps)")
        ax.legend(loc="upper left", fontsize=8, frameon=True)

    fig.suptitle("Robustness sweep — signed CAR vs horizon, by |Z| threshold", fontsize=13)
    fig.text(
        0.5, 0.02,
        "One panel per asset class. Zero line bold dashed. Explicit horizon ticks.",
        ha="center", fontsize=8, color="#444",
    )
    fig.tight_layout(rect=(0, 0.04, 1, 0.94))
    fig.savefig(OUT_PNG, dpi=140)
    plt.close(fig)
    log.info("wrote %s", OUT_PNG)


def interpret(rows: list[dict]) -> None:
    print("\n" + "=" * 72)
    print("  Robustness interpretation")
    print("=" * 72)

    # Aggregate 1h across thresholds
    agg_1h = {r["threshold"]: r for r in rows
              if r["asset_class"] == "all" and r["horizon"] == "+1h"}
    signs = {t: math.copysign(1, agg_1h[t]["mean_bps"]) for t in THRESHOLDS if t in agg_1h}
    magnitudes = {t: abs(agg_1h[t]["mean_bps"]) for t in THRESHOLDS if t in agg_1h}

    print("  aggregate +1h CAR across thresholds:")
    for t in sorted(agg_1h):
        r = agg_1h[t]
        print(f"     |Z|>={t:.1f}  n={r['n']:>3}  mean={r['mean_bps']:+7.2f} bps  t={r['t_stat']:+5.2f}")

    flip = len(set(signs.values())) > 1
    if flip:
        print("\n  WARNING: +1h sign flips across thresholds -> signal UNSTABLE at this horizon.")
    else:
        print("\n  +1h sign is consistent across thresholds.")

    if 1.5 in magnitudes and 1.7 in magnitudes and magnitudes[1.5] > 0:
        ratio = magnitudes[1.7] / magnitudes[1.5]
        if ratio < 0.5:
            print(f"  WARNING: Z>1.7 magnitude = {ratio*100:.0f}% of Z>1.5 -> threshold overfit risk.")
        else:
            print(f"  Z>1.7 magnitude = {ratio*100:.0f}% of Z>1.5 (> 50% -> stable-ish).")

    # Per-class at +1h
    print("\n  per-class +1h CAR:")
    class_signs: dict[str, set[float]] = {c: set() for c in ASSET_CLASSES}
    for thr in THRESHOLDS:
        for cls in ASSET_CLASSES:
            r = next(
                (r for r in rows if r["threshold"] == thr and r["horizon"] == "+1h" and r["asset_class"] == cls),
                None,
            )
            if r and r["n"] > 0:
                sign = math.copysign(1, r["mean_bps"])
                class_signs[cls].add(sign)
                print(f"     |Z|>={thr:.1f}  {cls:<7} n={r['n']:>3}  mean={r['mean_bps']:+7.2f} bps")

    consistent_classes = [c for c, s in class_signs.items() if len(s) == 1]
    noisy_classes = [c for c, s in class_signs.items() if len(s) > 1]
    if len(consistent_classes) == 1 and noisy_classes:
        print(f"\n  Signal may be CLASS-SPECIFIC: {consistent_classes[0]} sign-consistent; "
              f"{noisy_classes} noisy. Likely underpowered at current n.")
    elif consistent_classes and not noisy_classes:
        print(f"\n  All classes sign-consistent across thresholds: "
              f"{', '.join(consistent_classes)}.")
    else:
        print("\n  Multiple classes flip sign across thresholds -> no stable directional effect.")

    print("=" * 72)


def main() -> int:
    rows = compute_sweep()
    write_csv(rows)
    plot_sweep(rows)
    interpret(rows)
    return 0


if __name__ == "__main__":
    sys.exit(main())
