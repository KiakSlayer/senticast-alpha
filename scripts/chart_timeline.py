"""
scripts/chart_timeline.py — Phase 3 chart 4: strategy timeline per (asset, year).

One chart per asset-year combination: daily close line with shock-fire
markers overlaid. Upward green triangles for UP shocks, downward red for
DOWN. Marker area proportional to |Z|^2, clamped at the 95th percentile.

Output:
    outputs/benzinga/2025_2026/charts/timeline/{asset}_{year}.png
"""
from __future__ import annotations

import logging
import math
import sys
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
from matplotlib.ticker import MaxNLocator
import pandas as pd

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "backend"))

from backtest import loader  # noqa: E402
from backtest.paths import benzinga as _bz  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("chart_timeline")


def _marker_size_scale(all_z: list[float]) -> callable:
    """Returns a function mapping |Z| -> marker area. Clamped at p95 of |Z|."""
    abs_z = [abs(z) for z in all_z if z is not None]
    if not abs_z:
        return lambda z: 30.0
    abs_z_sorted = sorted(abs_z)
    p95_idx = int(0.95 * (len(abs_z_sorted) - 1))
    p95 = abs_z_sorted[p95_idx]

    def scale(z: float) -> float:
        z_clamped = min(abs(z), p95)
        # Map 0 -> 25, p95 -> 250
        if p95 <= 0:
            return 25.0
        t = z_clamped / p95
        return 25.0 + 225.0 * (t * t)  # proportional to z^2

    return scale


def _plot_one(asset: str, year: int, events_year: list[dict], png_path: Path) -> None:
    try:
        daily = loader.price_loader.load_continuous(asset, "1d")
    except FileNotFoundError:
        log.warning("skip %s %d: no daily parquet", asset, year)
        return

    # Normalise index
    if not isinstance(daily.index, pd.DatetimeIndex):
        daily.index = pd.to_datetime(daily.index)
    if daily.index.tz is None:
        daily.index = daily.index.tz_localize("UTC")
    daily = daily.sort_index()

    year_start = pd.Timestamp(f"{year}-01-01", tz="UTC")
    year_end = pd.Timestamp(f"{year}-12-31", tz="UTC")
    window = daily[(daily.index >= year_start) & (daily.index <= year_end)]
    if window.empty:
        log.warning("skip %s %d: no bars in year", asset, year)
        return

    close_col = "close" if "close" in window.columns else "Close"
    closes = window[close_col]

    fig, ax = plt.subplots(figsize=(11.5, 5.5))
    ax.plot(closes.index, closes.values, color="#1f3a93", linewidth=1.0)

    # Marker sizes
    all_z = [float(e["s_surprise"]) for e in events_year]
    size_scale = _marker_size_scale(all_z)

    # Plot shock markers at daily-close price on event day
    up_x, up_y, up_sizes = [], [], []
    down_x, down_y, down_sizes = [], [], []
    for ev in events_year:
        ts = ev["ts"]
        day = pd.Timestamp(ts.date(), tz="UTC")
        if day not in closes.index:
            # Fall back to nearest prior bar
            before = closes[closes.index <= day]
            if before.empty:
                continue
            day = before.index[-1]
        y = float(closes.loc[day])
        size = size_scale(float(ev["s_surprise"]))
        if ev["direction"] == "up":
            up_x.append(day)
            up_y.append(y)
            up_sizes.append(size)
        else:
            down_x.append(day)
            down_y.append(y)
            down_sizes.append(size)

    if up_x:
        ax.scatter(up_x, up_y, s=up_sizes, marker="^", color="#2e8b57", alpha=0.75,
                   edgecolors="white", linewidths=0.6, label="UP shock", zorder=3)
    if down_x:
        ax.scatter(down_x, down_y, s=down_sizes, marker="v", color="#b22222", alpha=0.75,
                   edgecolors="white", linewidths=0.6, label="DOWN shock", zorder=3)

    # Annotate EVERY shock with at least a minimal "MMM DD" date label.
    # Top 3 by |Z| get the fuller label including Z value.
    if events_year:
        top3_ids = {
            id(e) for e in sorted(events_year, key=lambda e: -abs(float(e["s_surprise"])))[:3]
        }

        # Group events within 3 calendar days to avoid stacking (combine labels).
        by_day: dict[pd.Timestamp, list[dict]] = {}
        for ev in events_year:
            ts = ev["ts"]
            day = pd.Timestamp(ts.date(), tz="UTC")
            before = closes[closes.index <= day]
            if before.empty:
                continue
            day_snap = before.index[-1]
            by_day.setdefault(day_snap, []).append(ev)

        sorted_days = sorted(by_day.keys())
        merged_groups: list[tuple[pd.Timestamp, list[dict]]] = []
        for day in sorted_days:
            evs = by_day[day]
            if merged_groups and (day - merged_groups[-1][0]).days <= 3:
                merged_groups[-1] = (merged_groups[-1][0], merged_groups[-1][1] + evs)
            else:
                merged_groups.append((day, evs))

        # Staggered offsets — odd groups go above marker, even groups below
        for i, (day, group_events) in enumerate(merged_groups):
            y = float(closes.loc[day])
            dates_str = "/".join(ev["ts"].strftime("%b %d") for ev in group_events)
            has_top3 = any(id(ev) in top3_ids for ev in group_events)
            if has_top3 or len(group_events) > 1:
                zs_str = "/".join(f"{float(ev['s_surprise']):+.1f}" for ev in group_events)
                label = f"{dates_str}\nZ={zs_str}"
                font = 9
            else:
                label = dates_str
                font = 8

            # Alternate above / below marker to reduce collisions
            y_off = 24 if (i % 2 == 0) else -30
            x_off = 8
            ax.annotate(
                label,
                xy=(day, y),
                xytext=(x_off, y_off),
                textcoords="offset points",
                fontsize=font,
                ha="left",
                arrowprops=dict(arrowstyle="-", color="#888", linewidth=0.5, alpha=0.7),
                bbox=dict(boxstyle="round,pad=0.18", facecolor="white",
                          edgecolor="#aaa", alpha=0.85, linewidth=0.5),
            )

    # X-axis: explicit month locator + formatter
    ax.xaxis.set_major_locator(mdates.MonthLocator())
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %Y"))
    ax.set_xlim(year_start, year_end)
    for lbl in ax.get_xticklabels():
        lbl.set_rotation(30)
        lbl.set_horizontalalignment("right")

    # Y-axis: nice round ticks
    ax.yaxis.set_major_locator(MaxNLocator(nbins=8, steps=[1, 2, 5, 10]))
    ax.set_ylabel(f"{asset} price (USD)")
    ax.set_title(f"{asset}  .  {year}  .  {len(events_year)} shocks fired", fontsize=12)
    ax.grid(True, linestyle=":", alpha=0.4)
    if up_x or down_x:
        ax.legend(loc="upper left", fontsize=9, frameon=True)

    fig.text(
        0.5, 0.01,
        "Continuous intraday not shown - daily close line is sufficient context for fire density.",
        ha="center", fontsize=8, color="#555",
    )

    fig.tight_layout(rect=(0, 0.03, 1, 1))
    png_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(png_path, dpi=130)
    plt.close(fig)
    log.info("wrote %s", png_path.name)


def main() -> None:
    events = loader.load_events(min_z=1.5).to_dict(orient="records")
    by_asset_year: dict[tuple[str, int], list[dict]] = {}
    for ev in events:
        key = (ev["asset_symbol"], ev["ts"].year)
        by_asset_year.setdefault(key, []).append(ev)

    out_dir = _bz.timeline_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    log.info("rendering timeline charts for %d (asset, year) pairs", len(by_asset_year))

    count = 0
    for (asset, year), evs in sorted(by_asset_year.items()):
        png = out_dir / f"{asset}_{year}.png"
        try:
            _plot_one(asset, year, evs, png)
            count += 1
        except Exception as exc:
            log.error("failed %s %d: %s", asset, year, exc)

    log.info("done: %d timeline charts -> %s", count, out_dir)


if __name__ == "__main__":
    main()
