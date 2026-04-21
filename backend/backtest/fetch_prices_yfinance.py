"""
backtest/fetch_prices_yfinance.py — Multi-resolution OHLCV downloader.

# yfinance: backtesting only.
# Replace with Polygon.io for production.
# See CLAUDE.md rule 16.

Downloads price data at three resolution tiers:
  Tier 1 — 1d, 1wk: full history 2021-01-01 → 2024-12-31
  Tier 2 — 1h (resampled → 4h): up to 730 days back
  Tier 3 — 5min, 15min, 30min: on-demand only via fetch_event_window()
            NOT bulk downloaded — call fetch_event_window() at analysis time.

Storage strategy:
  1. Local Parquet cache: data/prices/{ticker}_{interval}.parquet
     (checked first; skipped if fresh — ON_CONFLICT DO NOTHING semantics)
  2. TimescaleDB via write_ohlcv() — idempotent (ON CONFLICT DO NOTHING)

Usage:
    python backend/backtest/fetch_prices_yfinance.py \\
        --assets GM F STLA BTC ETH GLD SLV SPY VIX \\
        --tiers 1,2

Architecture reference: CLAUDE.md §6 Price Resolution Tiers.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd
import yfinance as yf  # yfinance: backtesting only. Replace with Polygon.io for production.

# Ensure `backend` is on sys.path when run as a script
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db.timescale import write_ohlcv

# ── Reproducibility ─────────────────────────────────────────────────────
random.seed(42)
np.random.seed(42)

logger = logging.getLogger("backtest.fetch_prices_yfinance")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

# ── Constants ────────────────────────────────────────────────────────────

# yfinance ticker symbols per Senticast asset symbol
TICKERS: dict[str, str] = {
    "GM":   "GM",
    "F":    "F",
    "STLA": "STLA",
    "BTC":  "BTC-USD",
    "ETH":  "ETH-USD",
    "GLD":  "GLD",
    "SLV":  "SLV",
    "SPY":  "SPY",
    "VIX":  "^VIX",
}

# OHLCV resampling aggregation (used 1h → 4h)
OHLCV_AGG: dict[str, str] = {
    "open":   "first",
    "high":   "max",
    "low":    "min",
    "close":  "last",
    "volume": "sum",
}

PARQUET_DIR = Path("data/prices")

# Tier 1 fixed range
TIER1_FROM = "2021-01-01"
TIER1_TO   = "2024-12-31"


# ── Helpers ──────────────────────────────────────────────────────────────

def _parquet_path(ticker: str, interval: str) -> Path:
    return PARQUET_DIR / f"{ticker}_{interval}.parquet"


def _is_cached(ticker: str, interval: str) -> bool:
    p = _parquet_path(ticker, interval)
    return p.exists() and p.stat().st_size > 0


def _save_parquet(df: pd.DataFrame, ticker: str, interval: str) -> None:
    PARQUET_DIR.mkdir(parents=True, exist_ok=True)
    p = _parquet_path(ticker, interval)
    df.to_parquet(p, engine="pyarrow", index=True)
    logger.debug("saved parquet → %s (%d rows)", p, len(df))


def _load_parquet(ticker: str, interval: str) -> pd.DataFrame:
    return pd.read_parquet(_parquet_path(ticker, interval), engine="pyarrow")


def _normalize_df(df: pd.DataFrame, interval: str) -> pd.DataFrame:
    """Normalize column names, ensure UTC-aware DatetimeIndex."""
    df.columns = [c.lower() for c in df.columns]
    if df.index.tz is None:
        df.index = df.index.tz_localize("UTC")
    else:
        df.index = df.index.tz_convert("UTC")
    df.index.name = "timestamp"
    df["bar_interval"] = interval
    return df


def _download_yf(
    yf_ticker: str,
    interval: str,
    start: str,
    end: str,
) -> Optional[pd.DataFrame]:
    """
    Download OHLCV from yfinance. Returns None on failure or empty result.

    # yfinance: backtesting only. Replace with Polygon.io for production.
    """
    try:
        ticker_obj = yf.Ticker(yf_ticker)
        raw = ticker_obj.history(
            interval=interval,
            start=start,
            end=end,
            auto_adjust=True,
            prepost=False,
        )
        if raw is None or raw.empty:
            logger.warning("yfinance returned empty for %s@%s", yf_ticker, interval)
            return None
        return raw
    except Exception as exc:
        logger.error("yfinance download failed for %s@%s: %s", yf_ticker, interval, exc)
        return None


# ── TimescaleDB writer ───────────────────────────────────────────────────

async def _write_to_timescale(df: pd.DataFrame, asset: str, interval: str) -> int:
    """Write each bar to TimescaleDB. Returns number of rows attempted."""
    count = 0
    for ts, row in df.iterrows():
        # ts is a pd.Timestamp (UTC-aware after normalization)
        dt: datetime = ts.to_pydatetime()
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        try:
            await write_ohlcv(
                timestamp=dt,
                asset_symbol=asset,
                open=float(row.get("open") or 0.0),
                high=float(row.get("high") or 0.0),
                low=float(row.get("low") or 0.0),
                close=float(row.get("close") or 0.0),
                volume=float(row.get("volume") or 0.0),
                bar_interval=interval,
            )
        except Exception as exc:
            logger.debug("write_ohlcv skipped for %s@%s %s: %s", asset, interval, dt, exc)
        count += 1
    return count


# ── Tier 1 — daily + weekly, full history ───────────────────────────────

async def _fetch_tier1(asset: str) -> list[dict]:
    """
    Download 1d and 1wk bars for 2021-01-01 → 2024-12-31.
    Reads from local cache if already present.

    # yfinance: backtesting only. Replace with Polygon.io for production.
    """
    yf_ticker = TICKERS.get(asset)
    if not yf_ticker:
        logger.warning("no yfinance ticker for asset %s", asset)
        return []

    results = []
    for interval, yf_interval in [("1d", "1d"), ("1wk", "1wk")]:
        if _is_cached(asset, interval):
            df = _load_parquet(asset, interval)
            rows = len(df)
            from_date = df.index.min().date() if not df.empty else None
            to_date   = df.index.max().date() if not df.empty else None
            results.append({
                "ticker": asset, "interval": interval, "rows": rows,
                "start": from_date, "end": to_date,
                "cached": True, "source": "parquet",
            })
            logger.info("tier1 cache hit | %s@%s rows=%d", asset, interval, rows)
            continue

        raw = _download_yf(yf_ticker, yf_interval, TIER1_FROM, TIER1_TO)
        if raw is None or raw.empty:
            results.append({
                "ticker": asset, "interval": interval, "rows": 0,
                "start": None, "end": None, "cached": False, "source": "yfinance",
            })
            continue

        df = _normalize_df(raw.copy(), interval)
        _save_parquet(df, asset, interval)
        await _write_to_timescale(df, asset, interval)

        rows = len(df)
        results.append({
            "ticker": asset, "interval": interval, "rows": rows,
            "start": df.index.min().date() if rows else None,
            "end":   df.index.max().date() if rows else None,
            "cached": False, "source": "yfinance",
        })
        logger.info("tier1 download | %s@%s rows=%d", asset, interval, rows)

    return results


# ── Tier 2 — 1h bars, resampled to 4h ───────────────────────────────────

async def _fetch_tier2(asset: str) -> list[dict]:
    """
    Download 1h bars for max(2023-01-01, today-729d) → today.
    Resample to 4h via OHLCV_AGG. Store both resolutions.

    # yfinance: backtesting only. Replace with Polygon.io for production.
    """
    yf_ticker = TICKERS.get(asset)
    if not yf_ticker:
        logger.warning("no yfinance ticker for asset %s", asset)
        return []

    today = datetime.now(timezone.utc).date()
    earliest = datetime.now(timezone.utc).date() - timedelta(days=729)
    corpus_start = max(datetime.strptime("2023-01-01", "%Y-%m-%d").date(), earliest)
    effective_start = corpus_start.strftime("%Y-%m-%d")
    effective_end   = today.strftime("%Y-%m-%d")

    logger.info("tier2 effective range | %s 1h: %s → %s", asset, effective_start, effective_end)

    results = []
    for interval, resample_interval in [("1h", None), ("4h", "4h")]:
        if _is_cached(asset, interval):
            df = _load_parquet(asset, interval)
            rows = len(df)
            results.append({
                "ticker": asset, "interval": interval, "rows": rows,
                "start": df.index.min().date() if rows else None,
                "end":   df.index.max().date() if rows else None,
                "cached": True, "source": "parquet",
            })
            logger.info("tier2 cache hit | %s@%s rows=%d", asset, interval, rows)
            continue

        if resample_interval is None:
            # Download 1h directly
            raw = _download_yf(yf_ticker, "1h", effective_start, effective_end)
            if raw is None or raw.empty:
                results.append({
                    "ticker": asset, "interval": interval, "rows": 0,
                    "start": None, "end": None, "cached": False, "source": "yfinance",
                })
                continue
            df = _normalize_df(raw.copy(), "1h")
            df_1h = df  # keep reference for 4h resample
        else:
            # 4h is derived from 1h — load 1h parquet (already written in first iteration)
            if not _is_cached(asset, "1h"):
                logger.warning("1h parquet not found for %s — cannot produce 4h", asset)
                continue
            df_1h = _load_parquet(asset, "1h")
            # Resample 1h → 4h
            df_1h_copy = df_1h.drop(columns=["bar_interval"], errors="ignore")
            df = df_1h_copy.resample("4h").agg(OHLCV_AGG).dropna()
            df = _normalize_df(df.reset_index().rename(columns={"index": "timestamp"}).set_index("timestamp")
                               if "timestamp" in df.reset_index().columns
                               else df, "4h")
            df["bar_interval"] = "4h"

        _save_parquet(df, asset, interval)
        await _write_to_timescale(df, asset, interval)

        rows = len(df)
        results.append({
            "ticker": asset, "interval": interval, "rows": rows,
            "start": df.index.min().date() if rows else None,
            "end":   df.index.max().date() if rows else None,
            "cached": False, "source": "yfinance" if resample_interval is None else "resampled_1h",
        })
        logger.info("tier2 | %s@%s rows=%d", asset, interval, rows)

    return results


# ── Tier 3 — on-demand event window (5min/15min/30min) ──────────────────

def fetch_event_window(
    ticker: str,
    event_date: datetime,
    days_before: int = 1,
    days_after: int = 2,
    interval: str = "5min",
) -> pd.DataFrame:
    """
    Fetch sub-hourly bars around a specific event for price discovery analysis.

    # yfinance: backtesting only. Replace with Polygon.io for production.
    # See CLAUDE.md rule 16.

    Args:
        ticker: Senticast asset symbol (e.g. "GM") or yfinance ticker (e.g. "BTC-USD").
        event_date: The event timestamp (UTC-aware). Must be within ~60 days of today.
        days_before: Days of pre-event bars to include.
        days_after: Days of post-event bars to include.
        interval: One of "5min", "15min", "30min".

    Returns:
        pd.DataFrame with UTC-aware DatetimeIndex and OHLCV columns.

    Raises:
        ValueError: If event_date is older than 55 days (yfinance sub-hourly limit).
    """
    # Resolve ticker: accept both Senticast symbols and raw yfinance tickers
    yf_ticker = TICKERS.get(ticker, ticker)

    now_utc = datetime.now(timezone.utc)
    if event_date.tzinfo is None:
        event_date = event_date.replace(tzinfo=timezone.utc)

    if event_date < now_utc - timedelta(days=55):
        raise ValueError(
            f"Sub-hourly data limited to ~60 days by yfinance. "
            f"Event too old for {interval} analysis. "
            f"event_date={event_date.date()}, "
            f"cutoff={(now_utc - timedelta(days=55)).date()}. "
            "Use synthetic fixture (fixtures.py) or pick a more recent event."
        )

    # yfinance interval format: "5m", "15m", "30m"
    yf_interval_map = {"5min": "5m", "15min": "15m", "30min": "30m"}
    yf_interval = yf_interval_map.get(interval, interval)

    start = (event_date - timedelta(days=days_before)).strftime("%Y-%m-%d")
    end   = (event_date + timedelta(days=days_after + 1)).strftime("%Y-%m-%d")

    raw = _download_yf(yf_ticker, yf_interval, start, end)
    if raw is None or raw.empty:
        return pd.DataFrame()

    df = _normalize_df(raw.copy(), interval)
    return df


# ── Main runner ──────────────────────────────────────────────────────────

async def run_fetch(assets: list[str], tiers: list[int]) -> list[dict]:
    """
    Download price data for all assets across requested tiers.

    # yfinance: backtesting only. Replace with Polygon.io for production.
    """
    all_results: list[dict] = []
    for asset in assets:
        if 1 in tiers:
            r1 = await _fetch_tier1(asset)
            all_results.extend(r1)
        if 2 in tiers:
            r2 = await _fetch_tier2(asset)
            all_results.extend(r2)
    return all_results


def _print_summary(results: list[dict]) -> None:
    """Print a summary table of all downloaded intervals."""
    header = f"{'Ticker':<8} {'Interval':<10} {'Rows':>7} {'Start':<12} {'End':<12} {'Cached':<8} {'Source'}"
    print("\n" + header)
    print("-" * len(header))
    for r in results:
        cached_str = "YES" if r.get("cached") else "NO"
        print(
            f"{r['ticker']:<8} {r['interval']:<10} {r.get('rows', 0):>7} "
            f"{str(r.get('start', '')):<12} {str(r.get('end', '')):<12} "
            f"{cached_str:<8} {r.get('source', '')}"
        )
    print()


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="fetch_prices_yfinance",
        description="Download multi-resolution OHLCV via yfinance (backtesting only).",
    )
    parser.add_argument(
        "--assets", nargs="+", required=True,
        help="Space-separated Senticast asset symbols (e.g. GM F STLA BTC ETH GLD SLV SPY VIX).",
    )
    parser.add_argument(
        "--tiers", default="1,2",
        help="Comma-separated tier numbers to download (1=daily/weekly, 2=1h/4h). "
             "Tier 3 is on-demand only via fetch_event_window(). Default: 1,2.",
    )
    args = parser.parse_args()

    tier_list = [int(t.strip()) for t in args.tiers.split(",")]
    invalid = [t for t in tier_list if t not in (1, 2)]
    if invalid:
        parser.error(f"Invalid tiers: {invalid}. Tier 3 is on-demand only — not a CLI option.")

    logger.info(
        "fetch_prices_yfinance starting | assets=%s tiers=%s",
        args.assets, tier_list,
    )
    results = asyncio.run(run_fetch(args.assets, tier_list))
    _print_summary(results)
    logger.info("fetch_prices_yfinance complete | %d rows fetched", sum(r.get("rows", 0) for r in results))


if __name__ == "__main__":
    main()
