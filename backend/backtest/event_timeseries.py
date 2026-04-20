"""
backtest/event_timeseries.py — Aggregate mean price-path charts.

**Deprecation notice (Phase 3):** the per-event 4-panel W_t+price mosaic
previously produced by `plot_event` is deprecated. The Phase 3
three-panel design at `scripts/chart_per_event.py` supersedes it. The
4-panel function is preserved in this file for historical reference but
is **no longer invoked by main()**, and its output directory is no
longer populated. See `docs/backtest_methodology.md` for the canonical
per-event chart format.

What this module still produces (and maintains):
  - aggregate_path_{1h,4h,1d,1wk}.png — mean normalised price path
    across the UP vs DOWN shock cohorts, per interval.

Data source:
  - --from-jsonl outputs/benzinga/2025_2026/events/fired_shocks.unique.jsonl
    (current Benzinga primary events — the canonical 2025+ corpus)
  - --events <path>  (legacy CSV path — kept for backward compat, but
    the 2024 GDELT event_registry.csv is stale per Phase 1 pivot)

Usage:
    python backend/backtest/event_timeseries.py --from-jsonl \\
        outputs/benzinga/2025_2026/events/fired_shocks.unique.jsonl

# yfinance: backtesting only. Replace with Polygon.io for production.
"""
from __future__ import annotations

import argparse
import logging
import math
import os
import sys
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backtest.earnings_cal import is_earnings_blackout  # noqa: E402
from features.decay import AssetClass, compute_w_t, LAMBDA  # noqa: E402

_CRYPTO = {"BTC", "ETH", "SOL"}

def _asset_class(asset: str) -> AssetClass:
    return AssetClass.CRYPTO if asset in _CRYPTO else AssetClass.EQUITY

# Bar duration in seconds per interval (for W_t decay curve)
_BAR_SECONDS = {"1h": 3600, "4h": 14400, "1d": 86400, "1wk": 604800}

logger = logging.getLogger("backtest.event_timeseries")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

ASSETS = ["GM", "F", "STLA", "BTC", "ETH", "GLD", "SLV"]
INTERVALS = ["1h", "4h", "1d", "1wk"]

# Context windows: [bars before t0, bars after t0]
WINDOWS = {"1h": (12, 48), "4h": (6, 21), "1d": (5, 20), "1wk": (4, 8)}

# For display labels and aggregate x-axis labels
INTERVAL_LABELS = {"1h": "1-Hour", "4h": "4-Hour", "1d": "Daily", "1wk": "Weekly"}

PRICES_DIR = Path("data/prices")
EVENTS_CSV = Path("outputs/submission/event_registry.csv")
OUTPUT_DIR = Path("outputs/submission/timeseries")


# ── Price loading ────────────────────────────────────────────────────────


def load_prices(asset: str, interval: str) -> pd.DataFrame | None:
    path = PRICES_DIR / f"{asset}_{interval}.parquet"
    if not path.exists():
        return None
    df = pd.read_parquet(path)
    # Normalise index to tz-aware UTC datetime
    if not isinstance(df.index, pd.DatetimeIndex):
        df.index = pd.to_datetime(df.index, utc=True)
    elif df.index.tz is None:
        df.index = df.index.tz_localize("UTC")
    else:
        df.index = df.index.tz_convert("UTC")
    df = df.sort_index()
    return df


def find_shock_bar(prices: pd.DataFrame, shock_date: str) -> int | None:
    """Return integer position of first bar on or after shock_date."""
    target = pd.Timestamp(shock_date, tz="UTC")
    # For equities the daily event maps to the next open
    positions = prices.index.searchsorted(target)
    if positions >= len(prices):
        return None
    return int(positions)


def extract_window(
    prices: pd.DataFrame, pos: int, before: int, after: int
) -> tuple[pd.DatetimeIndex, np.ndarray, int]:
    """
    Return (timestamps, normalised_close, t0_offset_in_returned_array).
    Close is normalised to 100 at the t0 bar.
    """
    start = max(0, pos - before)
    end = min(len(prices), pos + after + 1)
    actual_before = pos - start  # actual bars before t0

    close_col = "Close" if "Close" in prices.columns else "close"
    segment = prices.iloc[start:end]
    closes = segment[close_col].astype(float).values
    t0_val = closes[actual_before]
    if t0_val == 0 or np.isnan(t0_val):
        return segment.index, closes, actual_before
    normed = (closes / t0_val) * 100.0
    return segment.index, normed, actual_before


# ── Single-event 4-panel chart ───────────────────────────────────────────


def plot_event(
    event: dict,
    output_dir: Path,
) -> Path | None:
    """DEPRECATED in Phase 3 — use scripts/chart_per_event.py instead.

    This 4-panel (1h/4h/daily/weekly) W_t+price twin-axis mosaic was the
    legacy per-event visualisation. It is not invoked by main() anymore;
    function preserved only for historical reference in archived reports.
    Do not call from new code.
    """
    asset = event["asset"]
    shock_date = event["date"]
    z = float(event["z_score"])
    direction = event["direction"]
    arrow = "▲" if direction == "up" else "▼"
    colour = "#16a34a" if direction == "up" else "#dc2626"  # green / red

    fig, axes = plt.subplots(2, 2, figsize=(14, 9))
    axes_flat = axes.flatten()

    ac = _asset_class(asset)
    bar_secs = _BAR_SECONDS  # alias

    any_plotted = False
    for idx, interval in enumerate(INTERVALS):
        ax = axes_flat[idx]
        prices = load_prices(asset, interval)

        if prices is None:
            ax.text(0.5, 0.5, f"No data for {asset} {interval}",
                    ha="center", va="center", transform=ax.transAxes)
            ax.set_title(f"{INTERVAL_LABELS[interval]} bars")
            continue

        pos = find_shock_bar(prices, shock_date)
        if pos is None:
            ax.text(0.5, 0.5, "Shock outside price range",
                    ha="center", va="center", transform=ax.transAxes)
            ax.set_title(f"{INTERVAL_LABELS[interval]} bars")
            continue

        before, after = WINDOWS[interval]
        timestamps, normed, t0_off = extract_window(prices, pos, before, after)

        if len(timestamps) < 2:
            continue

        t0_ts = timestamps[t0_off]

        # Plot price line
        ax.plot(timestamps, normed, color="#374151", linewidth=1.4, zorder=3)

        # Shade post-shock region in direction colour
        ax.axvspan(t0_ts, timestamps[-1], color=colour, alpha=0.12, zorder=1)

        # Shock vertical line
        ax.axvline(x=t0_ts, color="#ef4444", linestyle="--", linewidth=1.6,
                   alpha=0.9, zorder=4, label="Shock t₀")

        # Baseline at 100
        ax.axhline(y=100, color="#9ca3af", linewidth=0.8, linestyle=":", zorder=2)

        # Mark t0 price dot
        ax.scatter([t0_ts], [100], color="#ef4444", s=50, zorder=5)

        # W_t decay overlay — secondary left axis
        ax_wt = ax.twinx()
        ax_wt.yaxis.set_label_position("left")
        ax_wt.yaxis.tick_left()
        ax.yaxis.set_label_position("right")
        ax.yaxis.tick_right()

        secs_per_bar = bar_secs[interval]
        post_ts = timestamps[t0_off:]
        wt_vals = [
            compute_w_t(z, i * secs_per_bar, ac)
            for i in range(len(post_ts))
        ]
        ax_wt.plot(post_ts, wt_vals, color="#1d4ed8", linewidth=1.5,
                   linestyle="--", alpha=0.7, zorder=6, label="W_t signal")
        ax_wt.axhline(y=0, color="#1d4ed8", linewidth=0.5, alpha=0.3)
        ax_wt.set_ylabel("W_t (signal)", color="#1d4ed8", fontsize=7)
        ax_wt.tick_params(axis="y", labelcolor="#1d4ed8", labelsize=6)

        # Half-life marker
        lam = LAMBDA[ac]
        half_life_secs = math.log(2) / lam
        half_life_bars = half_life_secs / secs_per_bar
        if half_life_bars <= after:
            hl_idx = min(int(half_life_bars), len(post_ts) - 1)
            hl_ts = post_ts[hl_idx]
            ax_wt.axvline(x=hl_ts, color="#1d4ed8", linestyle=":",
                          linewidth=0.8, alpha=0.5)
            hl_label = f"t½={'4h' if ac == AssetClass.EQUITY else '2h'}"
            ax_wt.text(hl_ts, wt_vals[0] * 0.55, hl_label,
                       color="#1d4ed8", fontsize=6, alpha=0.7,
                       ha="left", va="top")

        # Final price annotation
        final_norm = normed[-1]
        delta = final_norm - 100.0
        sign = "+" if delta >= 0 else ""
        ax.annotate(
            f"{sign}{delta:.1f}%",
            xy=(timestamps[-1], final_norm),
            xytext=(-6, 6), textcoords="offset points",
            fontsize=8, color=colour, fontweight="bold",
        )

        # Axis formatting
        ax.set_title(f"{INTERVAL_LABELS[interval]} bars", fontsize=10, fontweight="bold")
        ax.set_ylabel("Price (100 = shock)", fontsize=8)
        ax.yaxis.set_major_formatter(plt.FuncFormatter(lambda v, _: f"{v:.0f}"))

        # Date formatter
        if interval in ("1h", "4h"):
            ax.xaxis.set_major_formatter(mdates.DateFormatter("%m/%d\n%H:%M"))
        elif interval == "1d":
            ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %d"))
        else:
            ax.xaxis.set_major_formatter(mdates.DateFormatter("%b '%y"))
        ax.tick_params(axis="x", labelsize=7)
        fig.autofmt_xdate()
        any_plotted = True

    if not any_plotted:
        plt.close(fig)
        return None

    z_str = f"{z:+.2f}"
    fig.suptitle(
        f"{asset}  ·  Sentiment Shock  ·  {shock_date}  ·  Z = {z_str}  {arrow}",
        fontsize=13, fontweight="bold", y=1.01,
    )
    fig.text(
        0.5, -0.01,
        f"Price normalised to 100 at shock t₀  ·  Direction: {direction.upper()}  ·  "
        f"Shading = post-shock window",
        ha="center", fontsize=8, color="#6b7280",
    )
    fig.tight_layout()

    fname = f"event_{asset}_{shock_date}_Z{z:+.1f}.png"
    out_path = output_dir / fname
    fig.savefig(out_path, dpi=130, bbox_inches="tight")
    plt.close(fig)
    logger.info("wrote %s", out_path)
    return out_path


# ── Aggregate mean price path ────────────────────────────────────────────


def plot_aggregate(events_df: pd.DataFrame, output_dir: Path, corpus_label: str = "") -> None:
    """
    For each interval, collect normalised price paths of all events,
    split by direction, and plot mean ± 1 std band.

    Reader-facing framing: if the signal works, UP cohort drifts above
    100 post-t0 and DOWN cohort drifts below 100. Tangled cohorts around
    100 = no separation = consistent with the Phase 1 null. Footnote is
    computed from the observed mean at the last bar so the caption
    always matches what the chart actually shows.
    """
    from matplotlib.ticker import MultipleLocator, FixedLocator, FuncFormatter

    for interval in INTERVALS:
        before, after = WINDOWS[interval]
        n_bars = before + after + 1
        paths_up: list[np.ndarray] = []
        paths_down: list[np.ndarray] = []

        for _, row in events_df.iterrows():
            prices = load_prices(row["asset"], interval)
            if prices is None:
                continue
            pos = find_shock_bar(prices, row["date"])
            if pos is None:
                continue
            _, normed, _ = extract_window(prices, pos, before, after)
            if len(normed) < n_bars * 0.7:
                continue  # skip truncated series
            # Pad / truncate to exact length
            if len(normed) < n_bars:
                normed = np.pad(normed, (0, n_bars - len(normed)),
                                mode="edge")
            else:
                normed = normed[:n_bars]
            if row["direction"] == "up":
                paths_up.append(normed)
            else:
                paths_down.append(normed)

        if not paths_up and not paths_down:
            continue

        x = np.arange(-before, after + 1)
        fig, ax = plt.subplots(figsize=(10, 5))

        def _plot_band(paths: list[np.ndarray], colour: str, label: str) -> None:
            if not paths:
                return
            arr = np.array(paths)
            mean = arr.mean(axis=0)
            std = arr.std(axis=0)
            ax.plot(x, mean, color=colour, linewidth=2, label=f"{label} (n={len(paths)})")
            ax.fill_between(x, mean - std, mean + std, color=colour, alpha=0.15)

        _plot_band(paths_up, "#16a34a", "UP shocks")
        _plot_band(paths_down, "#dc2626", "DOWN shocks")

        ax.axvline(x=0, color="#ef4444", linestyle="--", linewidth=1.6,
                   alpha=0.9, label="Shock t₀")
        ax.axhline(y=100, color="#9ca3af", linewidth=1.2, linestyle="--")

        # Axis clarity: tell the reader what a "bar" is in wall-clock terms.
        bar_human = INTERVAL_LABELS[interval].lower()
        ax.set_xlabel(f"bars from shock (each bar = {bar_human})", fontsize=10)
        ax.set_ylabel("price (100 = shock)", fontsize=10)

        n_up = len(paths_up)
        n_down = len(paths_down)
        # Title upgrade: frame + corpus + n
        corpus_tag = f"  .  {corpus_label}" if corpus_label else ""
        ax.set_title(
            f"Aggregate price path around shocks — UP vs DOWN cohorts{corpus_tag}\n"
            f"If signal works: UP cohort drifts above 100 post-t0, DOWN below.  "
            f"n_UP={n_up}  n_DOWN={n_down}  ({INTERVAL_LABELS[interval]} bars)",
            fontsize=10.5, fontweight="bold", loc="left",
        )
        ax.legend(fontsize=9, loc="upper left")

        # Explicit x-axis: one tick every 5 bars (or 2 for wider-panels),
        # Y-axis: round values every 2 units around 100.
        x_span = after + before
        x_step = 2 if x_span <= 12 else 5 if x_span <= 30 else 10
        ax.xaxis.set_major_locator(MultipleLocator(x_step))
        ax.xaxis.set_major_formatter(FuncFormatter(lambda x, _: f"{int(x):+d}" if x else "0"))
        # Y: 5-8 ticks over full visible range; nice step chosen by range.
        data_lo_hi = []
        for paths in (paths_up, paths_down):
            if paths:
                arr = np.array(paths)
                data_lo_hi.append(float((arr - arr.std(axis=0)).min()))
                data_lo_hi.append(float((arr + arr.std(axis=0)).max()))
        if data_lo_hi:
            span = max(data_lo_hi) - min(data_lo_hi)
            y_step = next((s for s in (0.5, 1, 2, 5, 10) if s >= span / 8), 10)
            ax.yaxis.set_major_locator(MultipleLocator(y_step))
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:.1f}"))
        ax.grid(True, linestyle=":", alpha=0.4)

        # Interpretive footer computed from observed data at last bar
        def _tail_mean(paths):
            if not paths:
                return None
            arr = np.array(paths)
            tail = arr[:, -1]
            tail = tail[~np.isnan(tail)]
            if len(tail) == 0:
                return None
            return float(tail.mean())

        tail_up = _tail_mean(paths_up)
        tail_down = _tail_mean(paths_down)
        if tail_up is not None and tail_down is not None and math.isfinite(tail_up) and math.isfinite(tail_down):
            up_bps = int(round((tail_up - 100) * 100))
            down_bps = int(round((tail_down - 100) * 100))
            if tail_up > 100.05 and tail_down < 99.95:
                verdict = (f"Cohorts diverge as hypothesized — "
                           f"UP mean {up_bps:+d} bps at bar {after}, "
                           f"DOWN mean {down_bps:+d} bps.")
            elif abs(tail_up - 100) < 0.15 and abs(tail_down - 100) < 0.15:
                verdict = ("Cohorts do not separate post-t0, consistent with Phase 1 null result.")
            elif (tail_up - 100) * (tail_down - 100) > 0:
                verdict = ("Both cohorts move same direction — see audit doc section 11.")
            else:
                verdict = (f"Weak separation: UP {up_bps:+d} bps, DOWN {down_bps:+d} bps at bar {after}. "
                           f"Underpowered at current n.")
        else:
            verdict = "Insufficient cohort size for interpretation."

        fig.text(0.5, 0.015, verdict, ha="center", fontsize=9, color="#333",
                 style="italic")

        fig.tight_layout(rect=(0, 0.04, 1, 1))

        out_path = output_dir / f"aggregate_path_{interval}.png"
        fig.savefig(out_path, dpi=130, bbox_inches="tight")
        plt.close(fig)
        logger.info("wrote %s", out_path)


# ── Driver ───────────────────────────────────────────────────────────────


def _load_events_from_jsonl(path: Path) -> pd.DataFrame:
    """Read fired_shocks.unique.jsonl and project to the column set that
    plot_aggregate expects: date (YYYY-MM-DD), asset, direction, z_score."""
    import json
    rows = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            r = json.loads(line)
            ts = pd.to_datetime(r["ts"], utc=True)
            z = float(r["z_score"])
            rows.append({
                "date": ts.strftime("%Y-%m-%d"),
                "asset": r["asset_symbol"],
                "direction": "up" if z >= 0 else "down",
                "z_score": z,
            })
    return pd.DataFrame(rows)


def main() -> None:
    parser = argparse.ArgumentParser(prog="backtest.event_timeseries")
    parser.add_argument("--top-n", type=int, default=0,
                        help="Top-N events per asset by |z_score| when using CSV input "
                             "(default 0 = all). Ignored when using --from-jsonl.")
    parser.add_argument("--assets", nargs="+", default=ASSETS,
                        help="Asset subset (default: all 7)")
    parser.add_argument(
        "--events", type=Path, default=EVENTS_CSV,
        help="Path to event_registry.csv (legacy CSV input).",
    )
    parser.add_argument(
        "--from-jsonl", type=Path, default=None,
        help="Read events from a fired_shocks.unique.jsonl file instead of the "
             "legacy CSV. This is the canonical Phase 1+ input path.",
    )
    parser.add_argument("--output", type=Path, default=OUTPUT_DIR,
                        help="Output directory for aggregate_path_*.png")
    parser.add_argument(
        "--earnings-blackout", type=int, default=0, metavar="DAYS",
        help="Exclude events within DAYS of a quarterly earnings date (equities only). "
             "0 = disabled (default). Recommended: 5-7.",
    )
    parser.add_argument(
        "--corpus-label", default="",
        help="Free-text corpus label embedded in chart titles (e.g. 'Benzinga 2025+').",
    )
    args = parser.parse_args()

    args.output.mkdir(parents=True, exist_ok=True)

    if args.from_jsonl is not None:
        if not args.from_jsonl.exists():
            logger.error("--from-jsonl path not found: %s", args.from_jsonl)
            sys.exit(1)
        df = _load_events_from_jsonl(args.from_jsonl)
        corpus_label = args.corpus_label or "Benzinga 2025+ primary events"
        logger.info("Loaded %d events from %s", len(df), args.from_jsonl)
    else:
        if not args.events.exists():
            logger.error("event_registry.csv not found at %s", args.events)
            sys.exit(1)
        df = pd.read_csv(args.events, dtype=str)
        df = df[df["asset"].isin(args.assets)].copy()
        df["z_score"] = pd.to_numeric(df["z_score"], errors="coerce")
        df = df.dropna(subset=["z_score", "date"])
        corpus_label = args.corpus_label or "GDELT 2024 (legacy)"

    df["abs_z"] = df["z_score"].abs()

    if args.top_n and args.top_n > 0:
        # Top-N per asset (only meaningful for CSV input where we want to
        # cherry-pick the strongest; jsonl input is already the deduped set).
        top_frames = []
        for asset in args.assets:
            sub = df[df["asset"] == asset].sort_values("abs_z", ascending=False).head(
                args.top_n
            )
            top_frames.append(sub)
        top_events = pd.concat(top_frames).drop_duplicates(subset=["date", "asset", "z_score"])
    else:
        top_events = df.copy()

    if args.earnings_blackout > 0:
        pre = len(top_events)
        mask = top_events.apply(
            lambda r: not is_earnings_blackout(r["asset"], r["date"], args.earnings_blackout),
            axis=1,
        )
        top_events = top_events[mask]
        logger.info(
            "Earnings blackout (%d days) excluded %d events -> %d remaining",
            args.earnings_blackout, pre - len(top_events), len(top_events),
        )

    logger.info(
        "Aggregate sample: %d shock events across %d assets (corpus: %s)",
        len(top_events), top_events["asset"].nunique(), corpus_label,
    )

    # Phase 3: per-event 4-panel plot_event is deprecated — three-panel
    # scripts/chart_per_event.py is the canonical per-event chart now.
    # Only the aggregate mean-path charts are produced by this module.
    logger.info("Generating aggregate mean-path charts ...")
    plot_aggregate(top_events, args.output, corpus_label=corpus_label)

    logger.info("event_timeseries.py complete — output: %s", args.output)


if __name__ == "__main__":
    main()
