"""
scripts/chart_per_asset.py — Phase 3 chart 2: per-asset forest small multiples.

One subplot per asset with n >= 15 primary events. Same horizon axis as
Chart A. Shared x-axis across subplots so magnitudes are visually comparable.
Sorted descending by |+1h CAR|.

Output:
    outputs/benzinga/2025_2026/charts/cohort/02_per_asset_forest.png
"""
from __future__ import annotations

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
log = logging.getLogger("chart_per_asset")

HORIZONS = [
    ("+15m", 15),
    ("+30m", 30),
    ("+1h", 60),
    ("+4h", 240),
    ("+1d", 1440),
    ("+5d", 5 * 1440),
]

MIN_EVENTS_PER_ASSET = 15


def _cohort_stats(values: list[float]) -> tuple[int, float, float, float, float]:
    n = len(values)
    if n < 2:
        return n, (values[0] if values else 0.0), 0.0, 0.0, 0.0
    m = sum(values) / n
    var = sum((x - m) ** 2 for x in values) / (n - 1)
    se = (var / n) ** 0.5 if var > 0 else 0.0
    ci_half = 1.96 * se
    return n, m, se, m - ci_half, m + ci_half


def _bps_formatter(x, _pos):
    if abs(x) < 1e-9:
        return "0"
    return f"{int(x):+d}"


def compute_per_asset() -> dict[str, list[dict]]:
    """Return dict: asset -> [{horizon, n, mean, se, lo, hi}] for each horizon."""
    events = loader.load_events(min_z=1.5).to_dict(orient="records")
    assets = sorted({e["asset_symbol"] for e in events})

    # Pre-compute CAR per event per horizon to avoid redundant source loads
    cached: dict[tuple[str, int], float] = {}
    for ev in events:
        daily, intraday, bench = loader.load_sources_for_event(ev)
        for _, horizon_min in HORIZONS:
            car = loader.compute_signed_car(ev, daily, intraday, bench, horizon_min)
            if car is not None and math.isfinite(car):
                cached[(ev["event_id"], horizon_min)] = car

    out: dict[str, list[dict]] = {}
    for asset in assets:
        asset_events = [e for e in events if e["asset_symbol"] == asset]
        rows = []
        for horizon_label, horizon_min in HORIZONS:
            values = [
                cached[(e["event_id"], horizon_min)]
                for e in asset_events
                if (e["event_id"], horizon_min) in cached
            ]
            n, mean, se, lo, hi = _cohort_stats(values)
            rows.append({
                "horizon": horizon_label,
                "n": n,
                "mean_bps": mean,
                "se_bps": se,
                "ci_low_bps": lo,
                "ci_high_bps": hi,
                "total_events": len(asset_events),
            })
        out[asset] = rows
        log.info(
            "%s n_total=%d  +1h: n=%d mean=%+.2f",
            asset, len(asset_events), rows[2]["n"], rows[2]["mean_bps"],
        )
    return out


def plot_per_asset(per_asset: dict[str, list[dict]], png_path: Path) -> None:
    # Filter to assets meeting threshold
    qualifying = {
        a: rows for a, rows in per_asset.items()
        if rows and rows[0]["total_events"] >= MIN_EVENTS_PER_ASSET
    }
    under_threshold = {
        a: rows[0]["total_events"] for a, rows in per_asset.items()
        if a not in qualifying
    }

    if not qualifying:
        log.warning("no assets meet n>=%d threshold; chart will be empty", MIN_EVENTS_PER_ASSET)

    # Sort descending by |+1h CAR| (index 2 in HORIZONS)
    def sort_key(item):
        rows = item[1]
        return -abs(rows[2]["mean_bps"])

    sorted_assets = sorted(qualifying.items(), key=sort_key)
    asset_names = [a for a, _ in sorted_assets]
    n_assets = len(asset_names)
    if n_assets == 0:
        return

    # Shared x-range across all subplots
    all_means, all_errs = [], []
    for _, rows in sorted_assets:
        for r in rows:
            all_means.append(r["mean_bps"])
            all_errs.append(r["ci_high_bps"] - r["mean_bps"])
    if all_means:
        x_lo_data = min(m - abs(e) for m, e in zip(all_means, all_errs) if math.isfinite(m))
        x_hi_data = max(m + abs(e) for m, e in zip(all_means, all_errs) if math.isfinite(m))
    else:
        x_lo_data, x_hi_data = -100, 100

    # Tick strategy: explicit FixedLocator at canonical bps stops, clipped
    # to the widest value that fits the data. Avoids matplotlib cramming.
    CANONICAL_TICKS = [-200, -100, -50, 0, 50, 100, 200]
    x_limit = max(abs(x_lo_data), abs(x_hi_data))
    # Keep only ticks within ~1.2x of the data extent (so they show up
    # inside the clipped subplot viewport, not off the edges).
    x_ticks = [t for t in CANONICAL_TICKS if abs(t) <= max(x_limit * 1.2, 50)]
    if 0 not in x_ticks:
        x_ticks = sorted(x_ticks + [0])
    x_lo = x_ticks[0] - 10
    x_hi = x_ticks[-1] + 10

    # Layout: single row if <=3, else 2-column grid
    if n_assets <= 3:
        nrows, ncols = 1, n_assets
    else:
        ncols = 2
        nrows = (n_assets + 1) // 2
    # Keep sharex=True so limits align; we restore tick labels per subplot.
    fig, axes = plt.subplots(
        nrows, ncols,
        figsize=(5.8 * ncols, 2.6 * nrows + 1.2),
        sharex=True,
    )
    if n_assets == 1:
        axes = [axes]
    else:
        axes = list(axes.flat) if hasattr(axes, "flat") else list(axes)

    horizon_labels = [h for h, _ in HORIZONS]
    y_positions = list(range(len(horizon_labels)))

    for idx, (asset, rows) in enumerate(sorted_assets):
        ax = axes[idx]
        rows_disp = list(reversed(rows))
        means = [r["mean_bps"] for r in rows_disp]
        los = [r["mean_bps"] - r["ci_low_bps"] for r in rows_disp]
        his = [r["ci_high_bps"] - r["mean_bps"] for r in rows_disp]

        ax.errorbar(
            means, y_positions,
            xerr=[los, his],
            fmt="o",
            color="#1f3a93",
            ecolor="#1f3a93",
            elinewidth=1.5,
            capsize=3,
            markersize=5,
        )
        # Zero line bold
        ax.axvline(0, color="black", linewidth=1.8, zorder=1)
        # Cost reference
        for xcost in (-20, 20):
            ax.axvline(xcost, color="#c0392b", linestyle="--", linewidth=0.8, alpha=0.5, zorder=1)

        ax.set_title(f"{asset} (n={rows[0]['total_events']})", fontsize=11)
        ax.yaxis.set_major_locator(FixedLocator(y_positions))
        ax.yaxis.set_major_formatter(FixedFormatter(list(reversed(horizon_labels))))
        ax.set_ylim(-0.5, len(horizon_labels) - 0.5)
        ax.set_xlim(x_lo, x_hi)
        ax.xaxis.set_major_locator(FixedLocator(x_ticks))
        ax.xaxis.set_major_formatter(FuncFormatter(_bps_formatter))
        # Show x-axis tick labels on every subplot (sharex hides them by default)
        ax.tick_params(axis="x", labelbottom=True, labelsize=9, rotation=30)
        for lbl in ax.get_xticklabels():
            lbl.set_horizontalalignment("right")
        ax.set_xlabel("signed CAR (bps)", fontsize=9)
        ax.grid(axis="x", linestyle=":", alpha=0.4, zorder=0)
        ax.set_axisbelow(True)

    # Hide unused axes
    for j in range(len(sorted_assets), len(axes)):
        axes[j].axis("off")

    fig.suptitle(
        f"Per-asset signed CAR — {n_assets} assets with n>={MIN_EVENTS_PER_ASSET} primary events",
        fontsize=13,
    )

    footer_parts = []
    if under_threshold:
        footer_parts.append("Excluded (n < 15): " + ", ".join(
            f"{a} (n={n})" for a, n in sorted(under_threshold.items())
        ))
    footer_parts.append(
        "Sorted descending by |+1h CAR|. Shared x-axis. Red dashes = +/-20 bps cost reference."
    )
    fig.text(0.5, 0.02, "  |  ".join(footer_parts), ha="center", fontsize=8, color="#444")

    plt.tight_layout(rect=(0, 0.05, 1, 0.95))
    png_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(png_path, dpi=140)
    plt.close(fig)
    log.info("wrote %s (%d assets rendered)", png_path, n_assets)


def main() -> None:
    per_asset = compute_per_asset()
    plot_per_asset(per_asset, _bz.per_asset_forest_png)


if __name__ == "__main__":
    main()
