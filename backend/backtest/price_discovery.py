"""
backtest/price_discovery.py — 5-minute price discovery curve.

For the top events selected by car.py (best_events.json), computes the
Cumulative Abnormal Return (CAR) at 5-minute resolution from t-60min
to t+180min after the Senticast signal fires.

Alpha window is auto-detected algorithmically — NOT manually selected.
(CLAUDE.md rule 20 / §6.4 Tier 2)

Data strategy:
  1. Try to fetch real 5min bars via fetch_event_window() from yfinance.
     # yfinance: backtesting only. Replace with Polygon.io for production.
  2. If the event is older than yfinance's ~60-day sub-hourly limit,
     try the cached 1h parquet under data/prices/{asset}_1h.parquet.
  3. If still no real data: SKIP the chart (log a warning). Never
     fabricate prices — live paths must not touch synthetic data.

Usage:
    python -m backtest.price_discovery
    python -m backtest.price_discovery --interval 5min
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import os
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import matplotlib
matplotlib.use("Agg")  # headless rendering — no display required
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backtest.fetch_prices_yfinance import fetch_event_window, TICKERS

# ── Reproducibility ─────────────────────────────────────────────────────
random.seed(42)
np.random.seed(42)

logger = logging.getLogger("backtest.price_discovery")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

BEST_EVENTS_PATH = Path("outputs/backtest/best_events.json")
OUTPUT_DIR       = Path("outputs/submission")

# Pre-event beta estimation window: 70 days before, stopping 10 days before event
BETA_DAYS_BEFORE = 70
BETA_GAP_DAYS    = 10


# ── Load best events ─────────────────────────────────────────────────────

def _load_best_events(path: Path) -> list[dict]:
    if not path.exists():
        raise FileNotFoundError(
            f"best_events.json not found at {path} — run `python -m backtest.car` first"
        )
    return json.loads(path.read_text(encoding="utf-8"))


# ── Price data helpers ───────────────────────────────────────────────────


def _load_1h_cache(
    asset: str, t0: datetime, pre_minutes: int, post_minutes: int
) -> pd.DataFrame:
    """
    Fallback when yfinance sub-hourly is unavailable (event > 60 days old).
    Returns a pd.DataFrame with a UTC DatetimeIndex and a single 'close'
    column covering roughly [t0 - pre_minutes, t0 + post_minutes].

    Reads data/prices/{asset}_1h.parquet — written by
    fetch_prices_yfinance.py. Never returns synthetic data: if the parquet
    doesn't cover the requested window, returns an empty DataFrame and
    the caller skips the chart.
    """
    path = Path("data/prices") / f"{asset}_1h.parquet"
    if not path.exists():
        return pd.DataFrame()
    df = pd.read_parquet(path, engine="pyarrow")
    close_col = next((c for c in ("close", "Close") if c in df.columns), None)
    if close_col is None:
        return pd.DataFrame()
    df = df[[close_col]].rename(columns={close_col: "close"}).dropna()
    if not isinstance(df.index, pd.DatetimeIndex):
        df.index = pd.to_datetime(df.index)
    if df.index.tz is None:
        df.index = df.index.tz_localize("UTC")
    else:
        df.index = df.index.tz_convert("UTC")

    lo = pd.Timestamp(t0) - timedelta(minutes=pre_minutes + 60)
    hi = pd.Timestamp(t0) + timedelta(minutes=post_minutes + 60)
    out = df.loc[(df.index >= lo) & (df.index <= hi)].sort_index()
    return out


def _load_daily_returns(
    asset: str,
    from_date: datetime,
    to_date: datetime,
    benchmark: str = "SPY",
) -> tuple[dict[datetime, float], dict[datetime, float]]:
    """
    Load daily log returns for asset and benchmark from Parquet cache.
    Used for OLS beta estimation on pre-event window.

    # yfinance: backtesting only. Replace with Polygon.io for production.
    """
    def _read_parquet(sym: str) -> pd.DataFrame:
        p = Path("data/prices") / f"{sym}_1d.parquet"
        if not p.exists():
            return pd.DataFrame()
        df = pd.read_parquet(p, engine="pyarrow")
        if df.index.tz is None:
            df.index = df.index.tz_localize("UTC")
        else:
            df.index = df.index.tz_convert("UTC")
        return df

    def _returns(df: pd.DataFrame, from_d: datetime, to_d: datetime) -> dict[datetime, float]:
        if df.empty or "close" not in df.columns:
            return {}
        mask = (df.index >= from_d) & (df.index <= to_d)
        sub = df[mask].sort_index()
        closes = sub["close"].dropna()
        out: dict[datetime, float] = {}
        prev: Optional[float] = None
        for ts, c in closes.items():
            c = float(c)
            if prev and prev > 0 and c > 0:
                out[ts.to_pydatetime()] = math.log(c / prev)
            prev = c
        return out

    asset_df  = _read_parquet(TICKERS.get(asset, asset).replace("-USD", "").replace("^", ""))
    bench_df  = _read_parquet(benchmark)
    # Fallback: try the exact asset key
    if asset_df.empty:
        asset_df = _read_parquet(asset)

    ar = _returns(asset_df, from_date, to_date)
    br = _returns(bench_df, from_date, to_date)
    return ar, br


def _ols_beta(
    asset_rets: dict[datetime, float],
    bench_rets: dict[datetime, float],
) -> tuple[float, float]:
    """Simple OLS: r_asset = alpha + beta * r_bench. Returns (alpha, beta)."""
    common = sorted(set(asset_rets) & set(bench_rets))
    if len(common) < 20:
        return 0.0, 1.0  # fallback: beta=1, alpha=0
    av = [asset_rets[t] for t in common]
    bv = [bench_rets[t] for t in common]
    n = len(av)
    mean_a = sum(av) / n
    mean_b = sum(bv) / n
    cov = sum((a - mean_a) * (b - mean_b) for a, b in zip(av, bv)) / n
    var_b = sum((b - mean_b) ** 2 for b in bv) / n
    if var_b == 0:
        return 0.0, 1.0
    beta = cov / var_b
    alpha = mean_a - beta * mean_b
    return alpha, beta


# ── CAR computation at 5min resolution ──────────────────────────────────

def _compute_car_5min(
    asset_df: pd.DataFrame,
    bench_df: pd.DataFrame,
    t0: datetime,
    alpha: float,
    beta: float,
    pre_minutes: int = 60,
    post_minutes: int = 180,
) -> tuple[list[float], list[float], list[int]]:
    """
    Compute 5-minute CAR from t0-pre_minutes to t0+post_minutes.

    Returns (car_values, bar_closes, minutes_rel_to_t0).
    """
    window_start = t0 - timedelta(minutes=pre_minutes)
    window_end   = t0 + timedelta(minutes=post_minutes)

    def _extract_range(df: pd.DataFrame) -> pd.DataFrame:
        if df.index.tz is None:
            df.index = df.index.tz_localize("UTC")
        else:
            df.index = df.index.tz_convert("UTC")
        return df[(df.index >= window_start) & (df.index <= window_end)].sort_index()

    asset_w = _extract_range(asset_df)
    bench_w = _extract_range(bench_df)

    if asset_w.empty or bench_w.empty:
        return [], [], []

    # Align timestamps
    common_ts = sorted(set(asset_w.index) & set(bench_w.index))
    if not common_ts:
        return [], [], []

    # Build returns in window
    asset_c = [float(asset_w.loc[ts, "close"]) for ts in common_ts if "close" in asset_w.columns]
    bench_c = [float(bench_w.loc[ts, "close"]) for ts in common_ts if "close" in bench_w.columns]

    if not asset_c or not bench_c:
        return [], [], []

    # Log returns
    ar: list[float] = []
    br: list[float] = []
    ts_used: list[datetime] = []
    for i in range(1, len(asset_c)):
        if asset_c[i - 1] > 0 and asset_c[i] > 0 and bench_c[i - 1] > 0 and bench_c[i] > 0:
            ar.append(math.log(asset_c[i] / asset_c[i - 1]))
            br.append(math.log(bench_c[i] / bench_c[i - 1]))
            ts_used.append(common_ts[i])

    # Abnormal returns
    abn = [a - (alpha + beta * b) for a, b in zip(ar, br)]

    # Find t0 index
    t0_idx = None
    for i, ts in enumerate(ts_used):
        if ts >= t0:
            t0_idx = i
            break
    if t0_idx is None:
        t0_idx = len(ts_used)

    # Zero-reset CAR at t=0: pre-event bars plot at 0 by event-study
    # convention so the post-event curve reads 0 → CAR_peak directly.
    # (Previously cumsum'd from window start, which bled pre-event
    # abnormal returns into the post-event discovery curve.)
    car: list[float] = []
    cumsum = 0.0
    for i, a in enumerate(abn):
        if i < t0_idx:
            car.append(0.0)
        else:
            cumsum += a
            car.append(cumsum)

    # Minutes relative to t0
    minutes_rel = [
        int((ts - t0).total_seconds() / 60)
        for ts in ts_used
    ]

    return car, [float(c) for c in asset_c[1:]], minutes_rel


# ── Alpha window auto-detection ──────────────────────────────────────────

def _detect_alpha_window(
    car: list[float],
    minutes: list[int],
) -> dict:
    """
    Auto-detect alpha window boundaries and key metrics.
    Selection is entirely algorithmic. (CLAUDE.md rule 20)

    Returns dict with: alpha_open, alpha_close, half_life, speed_bps_per_min, car_peak.
    """
    if not car:
        return {"alpha_open": None, "alpha_close": None, "half_life": None,
                "speed_bps_per_min": None, "car_peak": None}

    # Only look at post-t0 bars (minutes >= 0)
    post_idx = [i for i, m in enumerate(minutes) if m >= 0]
    if not post_idx:
        return {"alpha_open": None, "alpha_close": None, "half_life": None,
                "speed_bps_per_min": None, "car_peak": None}

    post_car = [car[i] for i in post_idx]
    post_min = [minutes[i] for i in post_idx]

    car_peak = max(post_car, key=abs) if post_car else 0.0
    peak_idx = post_car.index(car_peak)

    # alpha_open: first bar where CAR > 0.3 * CAR_peak (magnitude)
    threshold = 0.3 * abs(car_peak)
    alpha_open = None
    for i, (c, m) in enumerate(zip(post_car, post_min)):
        if abs(c) >= threshold:
            alpha_open = m
            break

    # alpha_close: first bar after peak where last 3 bars change < 0.05% abs
    alpha_close = None
    if peak_idx < len(post_car) - 3:
        for i in range(peak_idx + 1, len(post_car)):
            if i >= 2:
                recent = [abs(post_car[j] - post_car[j - 1]) for j in range(i - 2, i + 1)]
                if max(recent) < 0.0005:  # 0.05%
                    alpha_close = post_min[i]
                    break

    # Half-life: minutes to CAR = 0.5 * CAR_peak
    half_life = None
    half_target = 0.5 * abs(car_peak)
    for i, (c, m) in enumerate(zip(post_car, post_min)):
        if abs(c) >= half_target:
            half_life = m
            break

    # Speed: bps/min to alpha_close
    speed = None
    if alpha_close is not None and alpha_close > 0:
        speed = (abs(car_peak) * 10000) / alpha_close  # bps/min

    return {
        "alpha_open":      alpha_open,
        "alpha_close":     alpha_close,
        "half_life":       half_life,
        "speed_bps_per_min": speed,
        "car_peak":        car_peak,
    }


# ── Chart generation ─────────────────────────────────────────────────────

def _make_chart(
    car: list[float],
    minutes: list[int],
    event: dict,
    alpha_info: dict,
    data_label: str,
    output_path: Path,
    pre_minutes: int = 60,
    post_minutes: int = 180,
    bar_interval_label: str = "5min bars",
) -> None:
    """
    Generate price discovery chart at 150 DPI.

    Chart spec:
      X-axis: minutes relative to t=0 (signal fires)
      Y-axis: Cumulative Abnormal Return (%)
      Blue line: CAR curve
      Red dashed vertical: t=0 (Senticast fires)
      Green shaded: alpha_open to alpha_close
      Gray dashed horizontal: CAR_peak
    """
    fig, ax = plt.subplots(figsize=(10, 6))

    car_pct = [c * 100 for c in car]

    # Anchor the curve at (0, 0) by event-study convention so the visual
    # reads "0% → CAR_peak%" directly, regardless of whether the log-return
    # computation retained any pre-event bars. Only prepend if the first
    # plotted point is strictly post-event.
    if minutes and minutes[0] > 0:
        plot_minutes = [0] + list(minutes)
        plot_car_pct = [0.0] + car_pct
    else:
        plot_minutes = minutes
        plot_car_pct = car_pct

    ax.plot(plot_minutes, plot_car_pct, color="steelblue", linewidth=2, label="CAR", zorder=3)
    ax.axvline(x=0, color="red", linestyle="--", linewidth=1.5,
               label="Senticast fires", zorder=4)

    car_peak = alpha_info.get("car_peak")
    if car_peak is not None:
        ax.axhline(y=car_peak * 100, color="gray", linestyle="--", linewidth=1,
                   alpha=0.7, label=f"CAR peak ({car_peak*100:.2f}%)", zorder=2)

    # Alpha window shading
    ao = alpha_info.get("alpha_open")
    ac = alpha_info.get("alpha_close")
    if ao is not None and ac is not None and ac > ao:
        ax.axvspan(ao, ac, alpha=0.15, color="green", label=f"Alpha window ({ao:.0f}–{ac:.0f} min)")

    # Annotations
    if ao is not None and ac is not None:
        ax.annotate(
            f"Alpha window\n{ao:.0f}–{ac:.0f} min",
            xy=((ao + ac) / 2, car_peak * 100 * 0.7 if car_peak else 0),
            fontsize=9, ha="center", color="darkgreen",
        )
    hl = alpha_info.get("half_life")
    sp = alpha_info.get("speed_bps_per_min")
    if hl is not None:
        ax.annotate(f"Half-life: {hl:.0f} min", xy=(0.02, 0.85),
                    xycoords="axes fraction", fontsize=9)
    if sp is not None:
        ax.annotate(f"Speed: {sp:.1f} bps/min", xy=(0.02, 0.78),
                    xycoords="axes fraction", fontsize=9)
    ax.annotate("Signal fires", xy=(0, ax.get_ylim()[1] * 0.95 if ax.get_ylim()[1] != 0 else 0),
                color="red", fontsize=9, ha="left")

    asset  = event.get("asset", "")
    t0_str = event.get("t0", "")[:10]
    z      = event.get("z_score", 0.0)
    direction = event.get("direction", "")
    scar_1h   = event.get("signed_CAR_1h", 0.0) or 0.0

    ax.set_xlabel("Minutes relative to shock detection (t=0)", fontsize=11)
    ax.set_ylabel("Cumulative Abnormal Return (%)", fontsize=11)
    ax.set_title(
        f"Price Discovery — {asset} {direction} shock {t0_str}",
        fontsize=13, fontweight="bold",
    )
    # Always show the full requested window so t=0 (Senticast fires) is
    # visible even when data is sparse (e.g. 1h fallback = 3-4 bars).
    ax.set_xlim(-pre_minutes - 5, post_minutes + 5)
    ax.axhline(y=0, color="black", linewidth=0.5, alpha=0.4)
    ax.legend(fontsize=9, loc="upper left")
    ax.grid(True, alpha=0.3)

    # Subtitle and footer
    fig.text(
        0.5, 0.93,
        f"Z={z:.2f}  signed 1h CAR={scar_1h:.2%}",
        ha="center", fontsize=10, style="italic",
    )
    fig.text(
        0.5, 0.01,
        f"{bar_interval_label}. Beta on daily [t0-70d, t0-10d]. {data_label}. "
        "yfinance: backtest only. (CLAUDE.md rule 16)",
        ha="center", fontsize=8, color="gray",
    )

    plt.tight_layout(rect=[0, 0.04, 1, 0.92])
    output_path.parent.mkdir(parents=True, exist_ok=True)
    plt.savefig(output_path, dpi=150, bbox_inches="tight")
    plt.close(fig)
    logger.info("price discovery chart saved → %s", output_path)


# ── Main runner ──────────────────────────────────────────────────────────

def run_price_discovery(
    *,
    best_events_path: Path = BEST_EVENTS_PATH,
    output_dir: Path = OUTPUT_DIR,
    interval: str = "5min",
    rank_start: Optional[int] = None,
) -> list[dict]:
    """
    Generate price discovery curves for top events from car.py.

    For each event:
      1. Try real 5min data via fetch_event_window() (yfinance — backtest only).
      2. On ValueError (event too old for sub-hourly yfinance): fall back
         to the cached 1h parquet under data/prices/{asset}_1h.parquet.
      3. If still no real data: SKIP the event (never fabricate prices).
      4. Estimate OLS beta on daily bars [t0-70d, t0-10d].
      5. Compute CAR at 5min from t-60min to t+180min.
      6. Auto-detect alpha window.
      7. Save chart.

    # yfinance: backtesting only. Replace with Polygon.io for production.
    # See CLAUDE.md rule 16.
    """
    best_events = _load_best_events(best_events_path)
    if not best_events:
        logger.warning("best_events.json is empty — run `python -m backtest.car` first")
        return []

    results: list[dict] = []

    # When rank_start is None (default) → emit the original
    # {asset}_{date_HHMM} pattern matching architecture.md §6.6.
    # When rank_start is an int → emit {rank:02d}_{asset}_{date} where
    # rank increments from rank_start. Caller chooses a non-overlapping
    # start per corpus (e.g. Benzinga --rank-start 1, GDELT --rank-start 4)
    # to avoid cross-corpus collisions since best_events is per-corpus.
    ranked = rank_start is not None
    for i, event in enumerate(best_events):
        rank = (rank_start + i) if ranked else None
        asset = event.get("asset", "")
        t0_str = event.get("t0", "")
        try:
            t0 = datetime.fromisoformat(t0_str)
            if t0.tzinfo is None:
                t0 = t0.replace(tzinfo=timezone.utc)
        except (ValueError, TypeError):
            logger.warning("invalid t0 in best_events: %s", t0_str)
            continue

        date_str = t0.strftime("%Y%m%d") if ranked else t0.strftime("%Y%m%d_%H%M")
        bench = "ETH" if asset == "BTC" else ("BTC" if asset == "ETH" else "SPY")

        # Try real data — in order: live yfinance sub-hourly, then cached
        # 1h parquet. If neither has coverage for this event, skip the
        # chart entirely rather than fabricate prices. (Live paths must
        # never touch synthetic data — /debugger Fix #3.)
        data_label = "live data (yfinance)"
        asset_df_5min = pd.DataFrame()
        bench_df_5min = pd.DataFrame()

        try:
            asset_df_5min = fetch_event_window(asset, t0, interval=interval)
            bench_df_5min = fetch_event_window(bench, t0, interval=interval)
            if asset_df_5min.empty or bench_df_5min.empty:
                raise ValueError("empty data from yfinance")
        except ValueError as exc:
            logger.info(
                "[%s] sub-hourly unavailable (%s) — falling back to 1h parquet cache",
                asset, exc,
            )
            asset_df_5min = _load_1h_cache(asset, t0, pre_minutes=60, post_minutes=180)
            bench_df_5min = _load_1h_cache(bench, t0, pre_minutes=60, post_minutes=180)
            if asset_df_5min.empty or bench_df_5min.empty:
                logger.warning(
                    "[%s] no real price data for t0=%s — SKIPPING (no synthetic fallback)",
                    asset, t0.isoformat(),
                )
                continue
            data_label = "yfinance 1h cache"

        # Beta estimation from daily returns
        beta_from = t0 - timedelta(days=BETA_DAYS_BEFORE)
        beta_to   = t0 - timedelta(days=BETA_GAP_DAYS)
        ar_daily, br_daily = _load_daily_returns(asset, beta_from, beta_to, benchmark=bench)
        ols_alpha, ols_beta = _ols_beta(ar_daily, br_daily)
        logger.info("[%s] OLS beta=%.3f alpha=%.4f (n=%d daily obs)",
                    asset, ols_beta, ols_alpha, len(set(ar_daily) & set(br_daily)))

        # CAR at 5min
        car, _, minutes = _compute_car_5min(
            asset_df_5min, bench_df_5min, t0, ols_alpha, ols_beta,
            pre_minutes=60, post_minutes=180,
        )
        if not car:
            logger.warning("[%s] no 5min CAR computed — skipping chart", asset)
            continue

        alpha_info = _detect_alpha_window(car, minutes)

        # Bar-interval label must match the actual data source, not the
        # requested `--interval`. When 1h parquet fallback kicks in for
        # events > 60 days old, the footer must say so — a "5min bars"
        # claim on 3-point curves would mislead reviewers.
        bar_interval_label = (
            "1h bars (5min unavailable — event > 60d old)"
            if "1h cache" in data_label
            else f"{interval} bars"
        )

        output_path = output_dir / (
            f"chart_discovery_{rank:02d}_{asset}_{date_str}.png"
            if ranked
            else f"chart_discovery_{asset}_{date_str}.png"
        )
        _make_chart(
            car, minutes, event, alpha_info, data_label, output_path,
            pre_minutes=60, post_minutes=180,
            bar_interval_label=bar_interval_label,
        )

        result = {
            "asset": asset,
            "t0": t0.isoformat(),
            "data_label": data_label,
            "chart_path": str(output_path),
            **alpha_info,
        }
        results.append(result)
        logger.info("[%s] price discovery complete | %s", asset, alpha_info)

    return results


def main() -> None:
    parser = argparse.ArgumentParser(prog="backtest.price_discovery")
    parser.add_argument(
        "--interval", default="5min", choices=["5min", "15min", "30min"],
        help="Sub-hourly bar interval (default: 5min).",
    )
    parser.add_argument(
        "--best-events", default=str(BEST_EVENTS_PATH),
        help="Path to best_events.json from car.py.",
    )
    parser.add_argument(
        "--output-dir", default=str(OUTPUT_DIR),
        help="Output directory for discovery charts.",
    )
    parser.add_argument(
        "--rank-start", type=int, default=None, metavar="N",
        help="If set, emit filenames as chart_discovery_NN_ASSET_DATE.png "
             "where NN increments from N (01 padded). Useful for curating "
             "ranked Figure 2 / supplementary ordering across corpora "
             "without collisions (e.g. Benzinga --rank-start 1 produces "
             "01..03; GDELT --rank-start 4 produces 04..06). Default (None) "
             "keeps the original {asset}_{date}_{HHMM}.png pattern.",
    )
    args = parser.parse_args()

    results = run_price_discovery(
        best_events_path=Path(args.best_events),
        output_dir=Path(args.output_dir),
        interval=args.interval,
        rank_start=args.rank_start,
    )
    logger.info("price_discovery complete | %d charts generated", len(results))


if __name__ == "__main__":
    main()
