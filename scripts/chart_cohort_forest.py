"""
scripts/chart_cohort_forest.py — Phase 3 chart 1: cohort forest plot.

Shows aggregate signed CAR (bps) across all primary events at six horizons,
with 95% CI whiskers and a ±20bps round-trip-cost reference line.

Honest reporting per CLAUDE.md rule 19 and the Phase 1 audit: near-zero
aggregate CAR at +1h is expected. The chart is a methodology demo, not an
alpha pitch — do not clean the numbers.

Outputs:
    outputs/benzinga/2025_2026/charts/cohort/01_cohort_forest.png
    outputs/benzinga/2025_2026/charts/cohort/01_cohort_forest.csv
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
from matplotlib.ticker import FixedLocator, FixedFormatter, FuncFormatter, MultipleLocator

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "backend"))

from backtest import loader  # noqa: E402
from backtest.paths import benzinga as _bz  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("chart_cohort_forest")

# Horizon labels and minute values. Order is plotted bottom->top; we reverse
# for display so shortest horizons sit at top.
HORIZONS: list[tuple[str, int]] = [
    ("+15m", 15),
    ("+30m", 30),
    ("+1h", 60),
    ("+4h", 240),
    ("+1d", 1440),
    ("+5d", 5 * 1440),
]


def _tstat(xs: list[float]) -> tuple[float, float, float]:
    """Return (mean, se, t_stat). Degenerate cases return (mean,0,0)."""
    n = len(xs)
    if n < 2:
        return (xs[0] if xs else 0.0, 0.0, 0.0)
    m = sum(xs) / n
    var = sum((x - m) ** 2 for x in xs) / (n - 1)
    se = (var / n) ** 0.5 if var > 0 else 0.0
    t = m / se if se > 0 else 0.0
    return m, se, t


def _pvalue_two_sided(t: float, df: int) -> float:
    """Two-sided p-value via scipy if available; fall back to normal approx."""
    if df < 1:
        return 1.0
    try:
        from scipy import stats
        return float(2.0 * (1.0 - stats.t.cdf(abs(t), df=df)))
    except ImportError:
        # Normal approximation — coarse but fine for df >= 30
        return float(2.0 * (1.0 - 0.5 * (1.0 + math.erf(abs(t) / math.sqrt(2)))))


def _hit_rate(xs: list[float]) -> float:
    if not xs:
        return 0.0
    return sum(1 for x in xs if x > 0) / len(xs)


def _median(xs: list[float]) -> float:
    if not xs:
        return 0.0
    s = sorted(xs)
    n = len(s)
    return s[n // 2] if n % 2 else 0.5 * (s[n // 2 - 1] + s[n // 2])


def compute_cohort() -> list[dict]:
    """Iterate events and compute signed CAR at each horizon."""
    events = loader.load_events(min_z=1.5).to_dict(orient="records")
    log.info("loaded %d primary events", len(events))

    rows: list[dict] = []

    for horizon_label, horizon_min in HORIZONS:
        values: list[float] = []
        for ev in events:
            daily, intraday, bench = loader.load_sources_for_event(ev)
            car = loader.compute_signed_car(ev, daily, intraday, bench, horizon_min)
            if car is not None and math.isfinite(car):
                values.append(car)

        n = len(values)
        mean, se, t = _tstat(values)
        p = _pvalue_two_sided(t, df=max(n - 1, 1))
        hit = _hit_rate(values)
        med = _median(values)
        ci_half = 1.96 * se
        rows.append({
            "horizon": horizon_label,
            "horizon_minutes": horizon_min,
            "n": n,
            "mean_bps": mean,
            "se_bps": se,
            "ci_low_bps": mean - ci_half,
            "ci_high_bps": mean + ci_half,
            "t_stat": t,
            "p_value": p,
            "hit_rate": hit,
            "median_bps": med,
        })
        log.info(
            "%s n=%d mean=%+7.2f se=%6.2f t=%+5.2f p=%.3f hit=%4.1f%% med=%+7.2f",
            horizon_label, n, mean, se, t, p, hit * 100, med,
        )

    return rows


def _bps_formatter(x, _pos):
    """Format bps ticks with explicit sign. 0 -> '0', +/- otherwise."""
    if abs(x) < 1e-9:
        return "0"
    return f"{int(x):+d}"


def plot_cohort(rows: list[dict], png_path: Path) -> None:
    png_path.parent.mkdir(parents=True, exist_ok=True)

    # Bottom->top: same order as HORIZONS list. matplotlib y axis grows up, so
    # first horizon is at y=0 (bottom). We'll flip so +15m is at top instead.
    rows_disp = list(reversed(rows))
    y_positions = list(range(len(rows_disp)))
    labels = [r["horizon"] for r in rows_disp]
    means = [r["mean_bps"] for r in rows_disp]
    los = [r["mean_bps"] - r["ci_low_bps"] for r in rows_disp]   # error = half-width
    his = [r["ci_high_bps"] - r["mean_bps"] for r in rows_disp]
    ns = [r["n"] for r in rows_disp]
    ps = [r["p_value"] for r in rows_disp]
    total_n = max(ns) if ns else 0

    fig, ax = plt.subplots(figsize=(9, 5))

    ax.errorbar(
        means,
        y_positions,
        xerr=[los, his],
        fmt="o",
        color="#1f3a93",
        ecolor="#1f3a93",
        elinewidth=2.0,
        capsize=4,
        markersize=7,
    )

    # Zero line — bold
    ax.axvline(0, color="black", linewidth=1.8, zorder=1)
    # Transaction-cost reference at +/- 20 bps
    for x in (-20, 20):
        ax.axvline(x, color="#c0392b", linestyle="--", linewidth=1.0, alpha=0.7, zorder=1)

    # Y axis: horizon labels at fixed positions
    ax.yaxis.set_major_locator(FixedLocator(y_positions))
    ax.yaxis.set_major_formatter(FixedFormatter(labels))
    ax.set_ylim(-0.6, len(rows_disp) - 0.4)

    # X axis: ticks every 10 bps, padded around data
    if means:
        lo = min(means + [m - h for m, h in zip(means, los)] + [-30])
        hi = max(means + [m + h for m, h in zip(means, his)] + [30])
        lo = 10 * math.floor(lo / 10) - 10
        hi = 10 * math.ceil(hi / 10) + 10
    else:
        lo, hi = -50, 50
    ax.set_xlim(lo, hi)
    ax.xaxis.set_major_locator(MultipleLocator(10))
    ax.xaxis.set_major_formatter(FuncFormatter(_bps_formatter))

    ax.set_xlabel("signed CAR (bps)")
    ax.set_title(
        f"Cohort signed CAR — N={total_n} primary events, Benzinga 2025+"
    )

    # Significance asterisks + n annotations on the right margin
    for y, mean, hi_err, n, p in zip(y_positions, means, his, ns, ps):
        stars = "*" if p < 0.05 else ""
        ax.text(
            ax.get_xlim()[1] - 2,
            y,
            f"n={n}{stars}",
            va="center",
            ha="right",
            fontsize=9,
            color="#555",
        )

    ax.grid(axis="x", linestyle=":", alpha=0.4, zorder=0)
    ax.set_axisbelow(True)

    fig.text(
        0.5,
        0.02,
        "H0: mean signed CAR = 0; rejection at p<0.05 indicated with *.  "
        "Red dashed lines = +/- 20 bps round-trip cost reference.",
        ha="center",
        fontsize=8,
        color="#444",
    )

    plt.tight_layout(rect=(0, 0.05, 1, 1))
    fig.savefig(png_path, dpi=140)
    plt.close(fig)
    log.info("wrote %s", png_path)


def write_csv(rows: list[dict], csv_path: Path) -> None:
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "horizon", "n", "mean_bps", "se_bps", "ci_low_bps", "ci_high_bps",
        "t_stat", "p_value", "hit_rate", "median_bps",
    ]
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row[k] for k in fields})
    log.info("wrote %s", csv_path)


def main() -> None:
    rows = compute_cohort()
    write_csv(rows, _bz.cohort_forest_csv)
    plot_cohort(rows, _bz.cohort_forest_png)


if __name__ == "__main__":
    main()
