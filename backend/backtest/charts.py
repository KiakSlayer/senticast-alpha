"""
backtest/charts.py — Matplotlib charts for the backtest slide deck.

Chart 1 — one Z-vs-price chart per fired shock:
    Dual-axis: left = Z-score (blue), right = asset price (gray).
    X window: [t0 - 2h, t0 + 6h]. Red dashed vertical line at t0.
    Green shaded region: [t0, t0 + 1h] (alpha window).
    Caption: Z, threshold, signed 1h CAR.
    Save: outputs/backtest/chart_{asset}_{date}.png

Chart 2 — aggregate signed-CAR bar chart:
    Bars at +1h, +4h, +1d. Error bars = ±1.96 · std_err. Line at y=0.
    Title includes N events. Save: chart_aggregate_car.png

Rules:
  - No GUI — Agg backend only (matplotlib.use("Agg") before pyplot import).
  - If outputs/backtest/*.jsonl or car_results.csv missing, log error
    and exit cleanly without raising.

Usage:
    python -m backtest.charts
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import logging
import math
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backtest.paths import gdelt as _g  # noqa: E402
import matplotlib
matplotlib.use("Agg")  # headless — no GUI
import matplotlib.pyplot as plt
import matplotlib.dates as mdates

from db.timescale import get_ohlcv_in_range

PriceFetcher = Callable[..., Awaitable[list[dict[str, Any]]]]

logger = logging.getLogger("backtest.charts")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


# ── Chart 1 — per-event Z vs price ──────────────────────────────────────


async def _chart_event(
    *,
    event: dict,
    car_row: Optional[dict],
    output_dir: Path,
    price_fetcher: Optional[PriceFetcher] = None,
    footer_text: Optional[str] = None,
) -> Optional[Path]:
    fetch: PriceFetcher = price_fetcher or get_ohlcv_in_range
    asset = event["asset_symbol"]
    t0 = datetime.fromisoformat(event["ts"])
    if t0.tzinfo is None:
        t0 = t0.replace(tzinfo=timezone.utc)

    z = event.get("z_score")
    threshold = event.get("threshold_used")
    direction = event.get("direction") or ("up" if (z or 0) > 0 else "down")

    # Window: [t0 - 2h, t0 + 6h]
    win_from = t0 - timedelta(hours=2)
    win_to = t0 + timedelta(hours=6)

    bars = await fetch(asset, win_from, win_to)
    if not bars:
        logger.warning("chart_event: no bars for %s@%s — skipping", asset, t0.isoformat())
        return None

    bar_ts = [
        b["timestamp"].replace(tzinfo=timezone.utc)
        if b["timestamp"].tzinfo is None else b["timestamp"]
        for b in bars
    ]
    bar_close = [float(b["close"]) for b in bars]

    # Z-score line: just the single event point — we don't have
    # sub-hour Z history in the replay output. Draw it as a horizontal
    # marker line at z over the [t0, t0+1h] region.
    fig, ax_price = plt.subplots(figsize=(10, 5))

    # Price series on the right axis (gray)
    ax_price.plot(bar_ts, bar_close, color="#888888", linewidth=1.4, label=f"{asset} price")
    ax_price.set_ylabel(f"{asset} price", color="#444444")
    ax_price.tick_params(axis="y", labelcolor="#444444")
    ax_price.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M"))

    # Z marker line on the left axis (blue)
    ax_z = ax_price.twinx()
    # Put ax_z on the LEFT per the plan (left = Z). Swap the spine.
    ax_price.yaxis.set_label_position("right")
    ax_price.yaxis.tick_right()
    ax_z.yaxis.set_label_position("left")
    ax_z.yaxis.tick_left()
    ax_z.spines["left"].set_position(("outward", 0))

    if z is not None:
        ax_z.axhline(y=z, xmin=0.25, xmax=0.375, color="#1f77b4", linewidth=2.5)
        ax_z.scatter([t0], [z], color="#1f77b4", s=50, zorder=5, label="Z at t0")
    ax_z.set_ylabel("Z-score (S_surprise)", color="#1f77b4")
    ax_z.tick_params(axis="y", labelcolor="#1f77b4")

    # Threshold line if present
    if threshold is not None:
        ax_z.axhline(y=threshold, color="#bbbbbb", linestyle=":", linewidth=1, label="threshold")
        ax_z.axhline(y=-threshold, color="#bbbbbb", linestyle=":", linewidth=1)

    # Vertical red dashed line at t0 (fire time)
    ax_price.axvline(x=t0, color="red", linestyle="--", linewidth=1.5, alpha=0.8, label="t0 (fire)")

    # Green shaded alpha window [t0, t0+1h]
    ax_price.axvspan(t0, t0 + timedelta(hours=1), color="green", alpha=0.15, label="alpha window")

    # Title + caption
    ax_price.set_title(
        f"Senticast fired {direction} shock on {asset} at {t0.strftime('%Y-%m-%d %H:%M UTC')}"
    )

    signed_car_1h = None
    if car_row is not None:
        signed_car_1h = car_row.get("signed_CAR_1h")

    caption_parts = []
    if z is not None:
        caption_parts.append(f"Z={z:.2f}")
    if threshold is not None:
        caption_parts.append(f"threshold={threshold:.2f}")
    if signed_car_1h is not None and signed_car_1h != "":
        try:
            caption_parts.append(f"signed 1h CAR={float(signed_car_1h):.2%}")
        except (TypeError, ValueError):
            pass
    caption = " · ".join(caption_parts)
    if caption:
        fig.text(0.5, 0.045, caption, ha="center", fontsize=9, color="#555555")
    if footer_text:
        fig.text(0.5, 0.01, footer_text, ha="center", fontsize=8, color="#888888", style="italic")

    fig.autofmt_xdate()
    fig.tight_layout(rect=(0, 0.07 if footer_text else 0.04, 1, 1))

    asset_dir = output_dir / asset
    asset_dir.mkdir(parents=True, exist_ok=True)
    out_path = asset_dir / f"chart_{asset}_{t0.strftime('%Y%m%d_%H%M')}.png"
    fig.savefig(out_path, dpi=120)
    plt.close(fig)
    logger.info("wrote %s", out_path)
    return out_path


# ── Chart 2 — aggregate signed CAR bar chart ────────────────────────────


def _parse_aggregate_from_csv(car_path: Path) -> Optional[dict]:
    """
    Parse the aggregate footer written by car.py.
    Returns {horizon: {mean, std_err, n}} or None if not present.
    """
    if not car_path.exists():
        return None
    text = car_path.read_text(encoding="utf-8")
    if "# aggregate statistics" not in text:
        return None
    lines = text.splitlines()
    try:
        agg_idx = lines.index("# aggregate statistics")
    except ValueError:
        return None

    out: dict[str, dict] = {}
    # header at agg_idx+1, data rows follow
    for line in lines[agg_idx + 2:]:
        if not line.strip():
            continue
        parts = line.split(",")
        if len(parts) < 5:
            continue
        horizon = parts[0]

        def _f(x: str) -> Optional[float]:
            x = x.strip()
            if x in ("", "None"):
                return None
            try:
                return float(x)
            except ValueError:
                return None

        out[horizon] = {
            "mean": _f(parts[1]),
            "std_err": _f(parts[2]),
            "t_stat": _f(parts[3]),
            "n": _f(parts[4]),
        }
    return out


def _chart_aggregate(agg: dict, output_dir: Path) -> Optional[Path]:
    horizons = ["signed_CAR_1h", "signed_CAR_4h", "signed_CAR_1d"]
    labels = ["+1h", "+4h", "+1d"]
    means = [agg.get(h, {}).get("mean") or 0.0 for h in horizons]
    errs = [(agg.get(h, {}).get("std_err") or 0.0) * 1.96 for h in horizons]
    n_max = max(int(agg.get(h, {}).get("n") or 0) for h in horizons)

    fig, ax = plt.subplots(figsize=(7, 5))
    x = list(range(len(horizons)))
    bars = ax.bar(
        x,
        means,
        yerr=errs,
        capsize=8,
        color=["#1f77b4", "#2ca02c", "#9467bd"],
        edgecolor="#333333",
    )
    ax.axhline(y=0, color="black", linewidth=0.8)
    ax.set_xticks(x)
    ax.set_xticklabels(labels)
    ax.set_ylabel("Signed CAR (log-return units)")
    ax.set_title(f"Mean Signed CAR across {n_max} shock events (95% CI)")
    fig.tight_layout()

    out_path = output_dir / "chart_aggregate_car.png"
    fig.savefig(out_path, dpi=120)
    plt.close(fig)
    logger.info("wrote %s", out_path)
    return out_path


# ── Driver ──────────────────────────────────────────────────────────────


async def run_charts(
    *,
    fired_path: Path,
    car_path: Path,
    output_dir: Path,
    price_fetcher: Optional[PriceFetcher] = None,
    footer_text: Optional[str] = None,
) -> dict:
    if not fired_path.exists():
        logger.error("fired_shocks.jsonl not found at %s", fired_path)
        return {"per_event": 0, "aggregate": False}

    output_dir.mkdir(parents=True, exist_ok=True)

    # Load fired events
    events: list[dict] = []
    with fired_path.open("r", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                events.append(json.loads(line))

    # Load CAR rows for captions (may be missing)
    car_rows: dict[tuple[str, str], dict] = {}
    if car_path.exists():
        with car_path.open("r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                if not row or not row.get("asset"):
                    break  # aggregate footer reached
                car_rows[(row["asset"], row["t0"])] = row

    per_event_count = 0
    for event in events:
        asset = event["asset_symbol"]
        t0_iso = event["ts"]
        car_row = car_rows.get((asset, t0_iso))
        result = await _chart_event(
            event=event,
            car_row=car_row,
            output_dir=output_dir,
            price_fetcher=price_fetcher,
            footer_text=footer_text,
        )
        if result is not None:
            per_event_count += 1

    agg = _parse_aggregate_from_csv(car_path)
    aggregate_written = False
    if agg:
        _chart_aggregate(agg, output_dir)
        aggregate_written = True
    else:
        logger.warning(
            "no aggregate footer in car_results.csv — skipping aggregate chart"
        )

    summary = {"per_event": per_event_count, "aggregate": aggregate_written}
    logger.info("charts.py complete | %s", summary)
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(prog="backtest.charts")
    parser.add_argument(
        "--fixture", action="store_true",
        help="Read price data from outputs/backtest/fixture_market.parquet "
             "instead of TimescaleDB. Pair with `python backend/replay.py --fixture`.",
    )
    args = parser.parse_args()

    fired_path = _g.fired_shocks
    car_path = _g.car_results
    output_dir = _g.charts_dir

    price_fetcher: Optional[PriceFetcher] = None
    footer_text: Optional[str] = None
    if args.fixture:
        from backtest.fixtures import load_market_parquet_fetcher
        parquet_path = _g.fixture_parquet
        if not parquet_path.exists():
            logger.error(
                "fixture parquet not found at %s — run `python backend/replay.py --fixture` first",
                parquet_path,
            )
            return
        price_fetcher = load_market_parquet_fetcher(parquet_path)
        footer_text = (
            "Synthetic validation fixture — Phase 1 GM event (illustrative). "
            "Real corpus ingestion via Benzinga is Phase 1.1."
        )

    asyncio.run(
        run_charts(
            fired_path=fired_path,
            car_path=car_path,
            output_dir=output_dir,
            price_fetcher=price_fetcher,
            footer_text=footer_text,
        )
    )


if __name__ == "__main__":
    main()
