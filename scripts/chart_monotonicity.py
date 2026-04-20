"""
scripts/chart_monotonicity.py — Phase 3 chart 5: monotonicity scatter.

Scatter of Z at fire vs signed CAR (bps) at a given horizon. OLS line and
summary box annotate slope, t-stat, R^2, N. Colored by asset class.

This is the single most diagnostic chart. If the slope t-stat is below 2
on both horizons, the signal has no magnitude-proportionality — the chart
tells that story in one image.

Outputs:
    outputs/benzinga/2025_2026/charts/monotonicity/05_monotonicity_1h.png
    outputs/benzinga/2025_2026/charts/monotonicity/05_monotonicity_4h.png
"""
from __future__ import annotations

import logging
import math
import sys
from pathlib import Path
from typing import Optional

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import FixedLocator, MultipleLocator, FuncFormatter

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "backend"))

from backtest import loader  # noqa: E402
from backtest.paths import benzinga as _bz  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("chart_monotonicity")

HORIZONS = [("1h", 60), ("4h", 240)]

CLASS_COLOR = {"equity": "#1f6fb4", "metal": "#c7a64b", "crypto": "#8e44ad"}


def _asset_class(asset: str) -> str:
    if asset in loader.EQUITY_ASSETS:
        return "equity"
    if asset in loader.METAL_ASSETS:
        return "metal"
    if asset in loader.CRYPTO_ASSETS:
        return "crypto"
    return "other"


def _ols_fit(xs: list[float], ys: list[float]) -> Optional[tuple[float, float, float, float]]:
    """OLS y = a + b*x. Returns (slope, intercept, t_slope, r2)."""
    n = len(xs)
    if n < 3:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    if sxx <= 0:
        return None
    slope = sxy / sxx
    intercept = my - slope * mx
    # Residual SSE
    sse = sum((y - (intercept + slope * x)) ** 2 for x, y in zip(xs, ys))
    dof = n - 2
    if dof <= 0:
        return None
    var_res = sse / dof
    var_slope = var_res / sxx
    if var_slope <= 0:
        return slope, intercept, 0.0, 0.0
    se_slope = math.sqrt(var_slope)
    t_slope = slope / se_slope if se_slope > 0 else 0.0
    r2 = 1.0 - (sse / syy) if syy > 0 else 0.0
    return slope, intercept, t_slope, r2


def _bps_formatter(x, _pos):
    if abs(x) < 1e-9:
        return "0"
    return f"{int(x):+d}"


def _build_points(horizon_min: int) -> list[dict]:
    events = loader.load_events(min_z=1.5).to_dict(orient="records")
    points = []
    for ev in events:
        daily, intraday, bench = loader.load_sources_for_event(ev)
        car = loader.compute_signed_car(ev, daily, intraday, bench, horizon_min)
        if car is None or not math.isfinite(car):
            continue
        z = float(ev["s_surprise"])
        points.append({
            "z": z,
            "car_bps": car,
            "asset": ev["asset_symbol"],
            "asset_class": _asset_class(ev["asset_symbol"]),
        })
    return points


def plot_monotonicity(horizon_label: str, horizon_min: int, png_path: Path) -> dict:
    points = _build_points(horizon_min)
    n = len(points)
    if n < 3:
        log.warning("monotonicity %s: too few points (%d)", horizon_label, n)
        return {"horizon": horizon_label, "n": n, "slope": None, "t_stat": None, "r2": None}

    xs = [p["z"] for p in points]
    ys = [p["car_bps"] for p in points]
    fit = _ols_fit(xs, ys)
    slope, intercept, t_slope, r2 = fit if fit else (0.0, 0.0, 0.0, 0.0)

    fig, ax = plt.subplots(figsize=(10, 6))
    # Scatter by class
    for cls in ("equity", "metal", "crypto"):
        sub = [p for p in points if p["asset_class"] == cls]
        if not sub:
            continue
        ax.scatter(
            [p["z"] for p in sub],
            [p["car_bps"] for p in sub],
            c=CLASS_COLOR[cls],
            s=45,
            alpha=0.75,
            edgecolors="white",
            linewidths=0.6,
            label=f"{cls} (n={len(sub)})",
        )

    # OLS line
    z_min, z_max = min(xs), max(xs)
    line_x = [z_min, z_max]
    line_y = [intercept + slope * x for x in line_x]
    ax.plot(line_x, line_y, color="#333", linewidth=1.5, linestyle="-", label="OLS fit")

    # Zero lines (bold)
    ax.axhline(0, color="black", linewidth=1.6, zorder=1)
    ax.axvline(0, color="black", linewidth=1.6, zorder=1)

    # X-axis: integer Z ticks, clipped to data range
    z_abs_max = max(abs(z_min), abs(z_max))
    tick_extent = 2 * math.ceil(z_abs_max / 2)
    tick_extent = min(max(tick_extent, 2), 8)
    x_ticks = list(range(-tick_extent, tick_extent + 1, 2))
    ax.set_xlim(-tick_extent - 1, tick_extent + 1)
    ax.xaxis.set_major_locator(FixedLocator(x_ticks))
    ax.xaxis.set_major_formatter(FuncFormatter(lambda x, _: f"{int(x):+d}" if x else "0"))

    # Y-axis: 50-bps or 100-bps steps depending on spread
    y_abs_max = max(abs(min(ys)), abs(max(ys))) if ys else 100
    step = 50 if y_abs_max < 400 else 100
    y_extent = step * math.ceil(y_abs_max / step) + step
    ax.set_ylim(-y_extent, y_extent)
    ax.yaxis.set_major_locator(MultipleLocator(step))
    ax.yaxis.set_major_formatter(FuncFormatter(_bps_formatter))

    ax.set_xlabel("Z at fire (s_surprise)")
    ax.set_ylabel(f"signed CAR at +{horizon_label} (bps)")
    ax.set_title(f"Monotonicity test - signed CAR vs Z at +{horizon_label}")
    ax.grid(True, linestyle=":", alpha=0.4)
    ax.set_axisbelow(True)

    # Summary box, top-right
    summary = (
        f"slope  = {slope:+.2f} bps / Z\n"
        f"t-stat = {t_slope:+.2f}\n"
        f"R^2    = {r2:.3f}\n"
        f"N      = {n}"
    )
    ax.text(
        0.98, 0.96, summary,
        transform=ax.transAxes, fontsize=10, family="monospace",
        va="top", ha="right",
        bbox=dict(boxstyle="round,pad=0.4", facecolor="white", edgecolor="#888", alpha=0.9),
    )

    # Caption
    fig.text(
        0.5, 0.02,
        "H0: slope = 0 (Z magnitude does not predict return magnitude). "
        "|t| < 2 means the signal has no magnitude-proportionality at this horizon.",
        ha="center", fontsize=8, color="#444",
    )
    ax.legend(loc="upper left", fontsize=9, frameon=True)

    fig.tight_layout(rect=(0, 0.04, 1, 1))
    png_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(png_path, dpi=140)
    plt.close(fig)

    log.info(
        "monotonicity %s: n=%d slope=%+.2f bps/Z t=%+.2f R2=%.3f -> %s",
        horizon_label, n, slope, t_slope, r2, png_path.name,
    )
    return {"horizon": horizon_label, "n": n, "slope": slope, "t_stat": t_slope, "r2": r2}


def main() -> list[dict]:
    results = []
    for horizon_label, horizon_min in HORIZONS:
        png = _bz.monotonicity_png(horizon_label)
        results.append(plot_monotonicity(horizon_label, horizon_min, png))
    # Print compact summary to stdout
    print("\nmonotonicity summary:")
    for r in results:
        t_str = f"{r['t_stat']:+.2f}" if r["t_stat"] is not None else "—"
        slope_str = f"{r['slope']:+.2f}" if r["slope"] is not None else "—"
        r2_str = f"{r['r2']:.3f}" if r["r2"] is not None else "—"
        print(f"  +{r['horizon']:>3}: n={r['n']:>3}  slope={slope_str} bps/Z  t={t_str}  R2={r2_str}")
    return results


if __name__ == "__main__":
    main()
