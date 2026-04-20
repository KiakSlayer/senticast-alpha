"""
scripts/chart_per_event.py — Phase 3 chart 3: per-event three-panel figures.

One figure per primary event with |Z| >= 2.0. Each figure has:

    [header bar]              asset  entity  ts  |  Z  VIX  model  conf
    [four CAR tiles]          +1h, +4h, +1d, +5d  — green/red/gray by sign
    [panel 1] 5-min bars      +/- 4 hours around shock
    [panel 2] 1-hour bars     +/- 2 days  around shock   (alpha window)
    [panel 3] 1-day bars      +/- 20 days around shock   (drift)

Axis tick conformance (non-negotiable):
    Panel 1 x: FixedLocator([-240,-180,-120,-60,0,60,120,180,240])  minutes
    Panel 2 x: FixedLocator([-48,-36,-24,-12,0,12,24,36,48])        hours
    Panel 3 x: FixedLocator([-20,-15,-10,-5,0,5,10,15,20])          days
    All panels y: normalized to 100 at t0-anchor, MultipleLocator 0.5/1.0

Edge cases:
    - Intraday cache miss: Panel 1 renders 'data unavailable' stub;
      Panels 2 and 3 render normally from continuous parquet.
    - Crypto: Panel 3 subtitle says 'calendar days' (all 7 days/week).

Output:
    outputs/benzinga/2025_2026/charts/events/{asset}_{YYYYMMDD}_Z{z:+.1f}.png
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
from matplotlib.gridspec import GridSpec
from matplotlib.ticker import FixedLocator, MultipleLocator, MaxNLocator, FuncFormatter
import pandas as pd

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "backend"))

from backtest import loader  # noqa: E402
from backtest.paths import benzinga as _bz  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("chart_per_event")

MIN_ABS_Z = 2.0

# CAR-tile horizon columns (label, minutes)
TILE_HORIZONS = [("+1h", 60), ("+4h", 240), ("+1d", 1440), ("+5d", 5 * 1440)]


# ── Data slicers ───────────────────────────────────────────────────────────

def _slice_minutes(series: pd.DataFrame, t0: pd.Timestamp, window_min: int) -> pd.DataFrame:
    start = t0 - pd.Timedelta(minutes=window_min)
    end = t0 + pd.Timedelta(minutes=window_min)
    return series.loc[(series.index >= start) & (series.index <= end)]


def _slice_hours(series: pd.DataFrame, t0: pd.Timestamp, window_h: int) -> pd.DataFrame:
    return _slice_minutes(series, t0, window_h * 60)


def _slice_days(series: pd.DataFrame, t0: pd.Timestamp, window_d: int) -> pd.DataFrame:
    start = t0 - pd.Timedelta(days=window_d)
    end = t0 + pd.Timedelta(days=window_d)
    return series.loc[(series.index >= start) & (series.index <= end)]


def _normalise_to_100(close: pd.Series, t0: pd.Timestamp) -> Optional[pd.Series]:
    """Divide by the close at the bar nearest but <= t0; multiply by 100.

    Returns None if no anchor bar can be located.
    """
    if close.empty:
        return None
    before = close[close.index <= t0]
    if not before.empty:
        anchor = float(before.iloc[-1])
    else:
        anchor = float(close.iloc[0])
    if anchor <= 0:
        return None
    return close / anchor * 100.0


def _minutes_from(t0: pd.Timestamp, index: pd.DatetimeIndex) -> list[float]:
    return [(ts - t0).total_seconds() / 60.0 for ts in index]


def _hours_from(t0: pd.Timestamp, index: pd.DatetimeIndex) -> list[float]:
    return [(ts - t0).total_seconds() / 3600.0 for ts in index]


def _days_from(t0: pd.Timestamp, index: pd.DatetimeIndex) -> list[float]:
    return [(ts - t0).total_seconds() / 86400.0 for ts in index]


# ── Tile formatting ────────────────────────────────────────────────────────

def _tile_color(bps: Optional[float]) -> str:
    if bps is None or not math.isfinite(bps):
        return "#bdbdbd"
    if abs(bps) < 10:
        return "#bdbdbd"
    return "#2e8b57" if bps > 0 else "#b22222"


def _tile_text(bps: Optional[float]) -> str:
    if bps is None or not math.isfinite(bps):
        return "—"
    return f"{bps:+.1f} bps"


# ── Y-axis tick helpers ────────────────────────────────────────────────────

def _set_y_price_normalized(ax, series_list: list[pd.Series], step: float) -> None:
    """Normalized series centered at 100. Range-aware tick spacing so we get
    6 cleanly-spaced ticks regardless of price-path amplitude.

    `step` is the minimum tick interval; actual interval is chosen so the
    visible y-range yields 5-7 ticks. Avoids the Panel-3 flood where a
    fixed 1.0-unit step produces 50+ labels on a wide-range series.
    """
    all_vals = []
    for s in series_list:
        if s is not None and len(s) > 0:
            all_vals.extend(s.values.tolist())
    if not all_vals:
        ax.set_ylim(99, 101)
        ax.yaxis.set_major_locator(MultipleLocator(step))
        return

    data_lo, data_hi = min(all_vals), max(all_vals)
    # Ensure y=100 visible with at least `step` padding either side
    data_lo = min(data_lo, 100 - step)
    data_hi = max(data_hi, 100 + step)
    span = data_hi - data_lo

    # Range-aware interval: target ~6 ticks. Snap to a nice step (0.5, 1,
    # 2, 5, 10, 20, ...) that's >= the minimum requested step.
    nice_steps = [0.5, 1.0, 2.0, 5.0, 10.0, 20.0, 50.0, 100.0, 200.0]
    target_interval = span / 6.0
    interval = next((s for s in nice_steps if s >= target_interval and s >= step), nice_steps[-1])
    if interval < step:
        interval = step

    lo = interval * math.floor(data_lo / interval)
    hi = interval * math.ceil(data_hi / interval)
    ax.set_ylim(lo, hi)
    ax.yaxis.set_major_locator(MaxNLocator(nbins=6, steps=[1, 2, 5, 10]))

    # Integer formatter when interval >= 1, one decimal otherwise
    if interval >= 1.0:
        ax.yaxis.set_major_formatter(FuncFormatter(lambda y, _: f"{y:.0f}"))
    else:
        ax.yaxis.set_major_formatter(FuncFormatter(lambda y, _: f"{y:.1f}"))


# ── Panel renderers ────────────────────────────────────────────────────────

def _render_panel_intraday(ax, event: dict, intraday_1m: Optional[pd.DataFrame]) -> None:
    """Panel 1: +/- 4 hours of 5-min bars (resampled from cached 1m)."""
    ax.set_title("Intraday  -  5-min bars  -  +/-4h around shock", fontsize=10, loc="left")
    t0 = event["ts"]

    # Resample 1m -> 5m inside the +/- 4h window
    if intraday_1m is None or intraday_1m.empty:
        ax.text(
            0.5, 0.5, "intraday cache miss  -  Panel 1 unavailable\n"
            "(Phase 2 prefill would fill this)",
            transform=ax.transAxes, ha="center", va="center",
            fontsize=10, color="#888",
        )
        # Explicit no-ticks: gray 'unavailable' text is the panel content
        ax.set_xticks([])
        ax.set_yticks([])
        ax.set_xlim(-240, 240)
        ax.set_xlabel("minutes from shock")
        for spine in ax.spines.values():
            spine.set_visible(False)
        return

    window = _slice_hours(intraday_1m, t0, 4)
    if window.empty:
        ax.text(
            0.5, 0.5, "no bars in +/-4h window",
            transform=ax.transAxes, ha="center", va="center",
            fontsize=10, color="#888",
        )
        ax.set_xlim(-240, 240)
        ax.set_xlabel("minutes from shock")
        return

    resampled = window.resample("5min").agg({"close": "last"}).dropna()
    if event["asset_symbol"] not in loader.CRYPTO_ASSETS:
        resampled = resampled.dropna()

    normalized = _normalise_to_100(resampled["close"], t0)
    if normalized is None or normalized.empty:
        ax.text(0.5, 0.5, "normalization failed", transform=ax.transAxes, ha="center")
        return

    xs = _minutes_from(t0, normalized.index)
    ax.plot(xs, normalized.values, color="#1f3a93", linewidth=1.2)
    ax.axhline(100, color="#888", linestyle="--", linewidth=0.8)
    ax.axvline(0, color="#c0392b", linestyle="--", linewidth=1.2)
    ax.text(2, ax.get_ylim()[1], "shock t0", color="#c0392b", fontsize=8, va="top")

    ax.set_xlim(-240, 240)
    ax.xaxis.set_major_locator(FixedLocator([-240, -180, -120, -60, 0, 60, 120, 180, 240]))
    ax.xaxis.set_major_formatter(FuncFormatter(lambda x, _: f"{int(x)}"))
    _set_y_price_normalized(ax, [normalized], step=0.5)
    ax.set_xlabel("minutes from shock")
    ax.set_ylabel("price (100 = shock)")
    ax.grid(True, linestyle=":", alpha=0.3)


def _render_panel_alpha(ax, event: dict, hourly: Optional[pd.DataFrame]) -> None:
    """Panel 2: +/- 2 days of 1-hour bars (Granger-validated horizon)."""
    ax.set_title("Alpha window  -  1-hour bars  -  +/-2d around shock", fontsize=10, loc="left")
    t0 = event["ts"]
    if hourly is None or hourly.empty:
        ax.text(0.5, 0.5, "1h parquet unavailable", transform=ax.transAxes, ha="center", fontsize=10)
        ax.set_xlim(-48, 48)
        ax.set_xlabel("hours from shock")
        return

    window = _slice_hours(hourly, t0, 48)
    if window.empty:
        ax.text(0.5, 0.5, "no bars in +/-2d window", transform=ax.transAxes, ha="center")
        ax.set_xlim(-48, 48)
        ax.set_xlabel("hours from shock")
        return

    normalized = _normalise_to_100(window["close"], t0)
    if normalized is None:
        return

    xs = _hours_from(t0, normalized.index)
    ax.plot(xs, normalized.values, color="#1f3a93", linewidth=1.2)
    ax.axhline(100, color="#888", linestyle="--", linewidth=0.8)
    ax.axvline(0, color="#c0392b", linestyle="--", linewidth=1.2)
    ax.text(0.5, ax.get_ylim()[1], "shock t0", color="#c0392b", fontsize=8, va="top")

    ax.set_xlim(-48, 48)
    ax.xaxis.set_major_locator(FixedLocator([-48, -36, -24, -12, 0, 12, 24, 36, 48]))
    ax.xaxis.set_major_formatter(FuncFormatter(lambda x, _: f"{int(x)}"))
    _set_y_price_normalized(ax, [normalized], step=1.0)
    ax.set_xlabel("hours from shock")
    ax.set_ylabel("price (100 = shock)")
    ax.grid(True, linestyle=":", alpha=0.3)


def _render_panel_drift(ax, event: dict, daily: Optional[pd.DataFrame]) -> None:
    """Panel 3: +/- 20 days of 1-day bars."""
    is_crypto = event["asset_symbol"] in loader.CRYPTO_ASSETS
    unit = "calendar days" if is_crypto else "trading days"
    ax.set_title(f"Drift  -  daily bars  -  +/-20d around shock  ({unit})", fontsize=10, loc="left")
    t0 = event["ts"]

    if daily is None or daily.empty:
        ax.text(0.5, 0.5, "1d parquet unavailable", transform=ax.transAxes, ha="center", fontsize=10)
        ax.set_xlim(-20, 20)
        ax.set_xlabel(f"{unit} from shock")
        return

    window = _slice_days(daily, t0, 20)
    if window.empty:
        ax.text(0.5, 0.5, "no bars in +/-20d window", transform=ax.transAxes, ha="center")
        ax.set_xlim(-20, 20)
        ax.set_xlabel(f"{unit} from shock")
        return

    normalized = _normalise_to_100(window["close"], t0)
    if normalized is None:
        return

    xs = _days_from(t0, normalized.index)
    ax.plot(xs, normalized.values, color="#1f3a93", linewidth=1.2, marker="o", markersize=2)
    ax.axhline(100, color="#888", linestyle="--", linewidth=0.8)
    ax.axvline(0, color="#c0392b", linestyle="--", linewidth=1.2)
    ax.text(0.2, ax.get_ylim()[1], "shock t0", color="#c0392b", fontsize=8, va="top")

    ax.set_xlim(-20, 20)
    ax.xaxis.set_major_locator(FixedLocator([-20, -15, -10, -5, 0, 5, 10, 15, 20]))
    ax.xaxis.set_major_formatter(FuncFormatter(lambda x, _: f"{int(x)}"))
    _set_y_price_normalized(ax, [normalized], step=1.0)
    ax.set_xlabel(f"{unit} from shock")
    ax.set_ylabel("price (100 = shock)")
    ax.grid(True, linestyle=":", alpha=0.3)


# ── Header + tile rendering ────────────────────────────────────────────────

def _render_header(ax, event: dict) -> None:
    ax.axis("off")
    t0 = event["ts"]
    arrow = "up" if event["direction"] == "up" else "down"
    z = float(event["s_surprise"])
    vix = event["vix_at_ts"]
    vix_str = f"{vix:.1f}" if (vix is not None and math.isfinite(vix)) else "—"
    model = event.get("model_used", "?")
    conf = event.get("confidence", 0.0)

    left = f"{event['asset_symbol']}  .  {event.get('entity', '?')}  .  {t0.strftime('%Y-%m-%d %H:%M UTC')}"
    right = f"Z {z:+.2f} {arrow}  .  VIX {vix_str}  .  model {model}  .  conf {conf:.2f}"

    ax.text(0.0, 0.5, left, fontsize=11, fontweight="bold", va="center", ha="left")
    ax.text(1.0, 0.5, right, fontsize=10, va="center", ha="right", color="#333")


def _render_tiles(axes, event: dict) -> None:
    daily, intraday, bench = loader.load_sources_for_event(event)
    for ax, (label, horizon_min) in zip(axes, TILE_HORIZONS):
        car = loader.compute_signed_car(event, daily, intraday, bench, horizon_min)
        color = _tile_color(car)
        text = _tile_text(car)

        ax.axis("off")
        ax.set_xlim(0, 1)
        ax.set_ylim(0, 1)
        # Background tile
        ax.add_patch(plt.Rectangle((0.02, 0.05), 0.96, 0.90, facecolor=color, alpha=0.22, edgecolor="#666", linewidth=0.5))
        ax.text(0.5, 0.72, f"signed  {label} CAR", fontsize=10, ha="center", va="center", color="#555")
        ax.text(0.5, 0.32, text, fontsize=20, fontweight="bold", ha="center", va="center",
                color="#1b5e20" if color == "#2e8b57" else ("#7f0000" if color == "#b22222" else "#555"))


# ── Main figure builder ────────────────────────────────────────────────────

def _render_event(event: dict, out_path: Path) -> None:
    fig = plt.figure(figsize=(11.5, 10))
    gs = GridSpec(
        5, 4,
        height_ratios=[0.35, 0.9, 2.0, 2.0, 2.0],
        hspace=0.75,
        wspace=0.15,
    )

    # Row 0: header (spans all columns)
    ax_header = fig.add_subplot(gs[0, :])
    _render_header(ax_header, event)

    # Row 1: four CAR tiles
    tile_axes = [fig.add_subplot(gs[1, i]) for i in range(4)]
    _render_tiles(tile_axes, event)

    # Rows 2-4: three stacked panels (each spans full width)
    ax_p1 = fig.add_subplot(gs[2, :])
    ax_p2 = fig.add_subplot(gs[3, :])
    ax_p3 = fig.add_subplot(gs[4, :])

    # Load data once
    daily, intraday_fallback, _ = loader.load_sources_for_event(event)
    intraday_1m = loader.load_intraday_1m_cache(event)
    hourly = loader._cached_continuous(event["asset_symbol"], "1h")

    _render_panel_intraday(ax_p1, event, intraday_1m)
    _render_panel_alpha(ax_p2, event, hourly)
    _render_panel_drift(ax_p3, event, daily)

    fig.subplots_adjust(left=0.07, right=0.98, top=0.96, bottom=0.05, hspace=0.70)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_path, dpi=130)
    plt.close(fig)


def _slug(event: dict) -> str:
    asset = event["asset_symbol"]
    ts = event["ts"]
    date = ts.strftime("%Y%m%d_%H%M")
    z = float(event["s_surprise"])
    # Z has explicit sign in filename, e.g. Z+3.2 or Z-2.5
    z_str = f"Z{z:+.1f}"
    return f"{asset}_{date}_{z_str}"


def main() -> None:
    events = loader.load_events(min_z=1.5).to_dict(orient="records")
    targets = [e for e in events if abs(float(e["s_surprise"])) >= MIN_ABS_Z]
    log.info("rendering %d events with |Z|>=%.1f", len(targets), MIN_ABS_Z)

    out_dir = _bz.events_chart_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    ok = 0
    for i, ev in enumerate(targets, 1):
        slug = _slug(ev)
        path = out_dir / f"{slug}.png"
        try:
            _render_event(ev, path)
            ok += 1
            if i % 5 == 0 or i == len(targets):
                log.info("[%d/%d] wrote %s", i, len(targets), path.name)
        except Exception as exc:
            log.error("[%d/%d] failed %s: %s", i, len(targets), slug, exc)
    log.info("done: %d/%d events rendered -> %s", ok, len(targets), out_dir)


if __name__ == "__main__":
    main()
