"""
backtest/refresh_prices.py — Incremental OHLCV gap-filler.

# yfinance: backtesting only.
# Replace with Polygon.io for production.

Loads each existing parquet, detects the last date, fetches only the missing
bars (last_date+1 → today), merges, deduplicates, and overwrites the parquet.
Handles Tier 1 (1d, 1wk) and Tier 2 (1h, 4h) separately.

4h is always re-derived from the refreshed 1h file — never fetched directly.

Usage:
    python backend/backtest/refresh_prices.py
    python backend/backtest/refresh_prices.py --assets GM F --tiers 1,2
    python backend/backtest/refresh_prices.py --tiers 2          # 1h/4h only
"""
from __future__ import annotations

import argparse
import logging
import sys
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import yfinance as yf  # yfinance: backtesting only. Replace with Polygon.io for production.

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

logger = logging.getLogger("backtest.refresh_prices")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

PARQUET_DIR = Path("data/prices")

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

OHLCV_AGG: dict[str, str] = {
    "open":   "first",
    "high":   "max",
    "low":    "min",
    "close":  "last",
    "volume": "sum",
}

ALL_ASSETS = list(TICKERS.keys())
TIER1_INTERVALS = ["1d", "1wk"]
YF_INTERVAL_MAP = {"1d": "1d", "1wk": "1wk", "1h": "1h"}


def _parquet_path(asset: str, interval: str) -> Path:
    return PARQUET_DIR / f"{asset}_{interval}.parquet"


def _load_existing(asset: str, interval: str) -> pd.DataFrame | None:
    p = _parquet_path(asset, interval)
    if not p.exists() or p.stat().st_size == 0:
        return None
    df = pd.read_parquet(p, engine="pyarrow")
    if not isinstance(df.index, pd.DatetimeIndex):
        df.index = pd.to_datetime(df.index)
    if df.index.tz is None:
        df.index = df.index.tz_localize("UTC")
    else:
        df.index = df.index.tz_convert("UTC")
    df.index.name = "timestamp"
    return df


def _normalize(df: pd.DataFrame, interval: str) -> pd.DataFrame:
    df = df.copy()
    df.columns = [c.lower() for c in df.columns]
    if df.index.tz is None:
        df.index = df.index.tz_localize("UTC")
    else:
        df.index = df.index.tz_convert("UTC")
    df.index.name = "timestamp"
    df["bar_interval"] = interval
    return df


def _download_yf(yf_ticker: str, yf_interval: str, start: str, end: str) -> pd.DataFrame | None:
    """Download OHLCV from yfinance. Returns None on failure/empty."""
    try:
        raw = yf.Ticker(yf_ticker).history(
            interval=yf_interval, start=start, end=end,
            auto_adjust=True, prepost=False,
        )
        if raw is None or raw.empty:
            logger.warning("yfinance empty: %s@%s %s→%s", yf_ticker, yf_interval, start, end)
            return None
        return raw
    except Exception as exc:
        logger.error("yfinance failed: %s@%s — %s", yf_ticker, yf_interval, exc)
        return None


def _merge_and_save(existing: pd.DataFrame | None, new: pd.DataFrame, asset: str, interval: str) -> int:
    """Concat existing + new, dedup by index, sort, overwrite parquet. Returns new rows added."""
    if existing is not None and not existing.empty:
        combined = pd.concat([existing, new])
        combined = combined[~combined.index.duplicated(keep="last")]
        combined = combined.sort_index()
        added = len(combined) - len(existing)
    else:
        combined = new.sort_index()
        added = len(combined)

    combined.to_parquet(_parquet_path(asset, interval), engine="pyarrow", index=True)
    return added


def refresh_tier1(assets: list[str]) -> list[dict]:
    """Refresh 1d and 1wk bars: extend from last cached date to today."""
    today = datetime.now(timezone.utc).date()
    results = []

    for asset in assets:
        yf_ticker = TICKERS.get(asset)
        if not yf_ticker:
            continue

        for interval in TIER1_INTERVALS:
            existing = _load_existing(asset, interval)
            if existing is not None and not existing.empty:
                last_date = existing.index.max().date()
                gap_start = last_date + timedelta(days=1)
            else:
                gap_start = datetime.strptime("2021-01-01", "%Y-%m-%d").date()
                logger.warning("%s@%s: no existing file — downloading full history", asset, interval)

            if gap_start >= today:
                logger.info("%s@%s: already current (%s)", asset, interval, last_date)
                results.append({"asset": asset, "interval": interval, "added": 0, "end": last_date, "status": "current"})
                continue

            logger.info("%s@%s: fetching %s → %s", asset, interval, gap_start, today)
            raw = _download_yf(yf_ticker, interval, str(gap_start), str(today))
            if raw is None:
                results.append({"asset": asset, "interval": interval, "added": 0, "end": None, "status": "fetch_error"})
                continue

            new_df = _normalize(raw, interval)
            added = _merge_and_save(existing, new_df, asset, interval)
            final = _load_existing(asset, interval)
            end_date = final.index.max().date() if final is not None else None
            logger.info("%s@%s: +%d rows → end=%s", asset, interval, added, end_date)
            results.append({"asset": asset, "interval": interval, "added": added, "end": end_date, "status": "updated"})

    return results


def refresh_tier2(assets: list[str]) -> list[dict]:
    """Refresh 1h bars: extend from last cached date to today. Re-derive 4h from refreshed 1h."""
    today = datetime.now(timezone.utc).date()
    # yfinance 1h limit: max 730 days back from today
    earliest_1h = today - timedelta(days=729)
    results = []

    for asset in assets:
        yf_ticker = TICKERS.get(asset)
        if not yf_ticker:
            continue

        # ── 1h refresh ──────────────────────────────────────────────────
        existing_1h = _load_existing(asset, "1h")
        if existing_1h is not None and not existing_1h.empty:
            last_1h = existing_1h.index.max().date()
            gap_start = max(last_1h + timedelta(days=1), earliest_1h)
            if gap_start <= last_1h:
                # existing data is older than the 730-day window; trim old rows
                existing_1h = existing_1h[existing_1h.index.date >= earliest_1h]
        else:
            gap_start = max(datetime.strptime("2023-01-01", "%Y-%m-%d").date(), earliest_1h)
            logger.warning("%s@1h: no existing file — downloading from %s", asset, gap_start)

        if gap_start >= today:
            logger.info("%s@1h: already current (%s)", asset, gap_start - timedelta(days=1))
            results.append({"asset": asset, "interval": "1h", "added": 0, "end": gap_start - timedelta(days=1), "status": "current"})
        else:
            logger.info("%s@1h: fetching %s → %s", asset, gap_start, today)
            raw = _download_yf(yf_ticker, "1h", str(gap_start), str(today))
            if raw is None:
                results.append({"asset": asset, "interval": "1h", "added": 0, "end": None, "status": "fetch_error"})
            else:
                new_df = _normalize(raw, "1h")
                added = _merge_and_save(existing_1h, new_df, asset, "1h")
                existing_1h = _load_existing(asset, "1h")
                end_1h = existing_1h.index.max().date() if existing_1h is not None else None
                logger.info("%s@1h: +%d rows → end=%s", asset, added, end_1h)
                results.append({"asset": asset, "interval": "1h", "added": added, "end": end_1h, "status": "updated"})

        # ── 4h re-derive from refreshed 1h ──────────────────────────────
        df_1h = _load_existing(asset, "1h")
        if df_1h is None or df_1h.empty:
            results.append({"asset": asset, "interval": "4h", "added": 0, "end": None, "status": "no_1h_source"})
            continue

        df_1h_clean = df_1h.drop(columns=["bar_interval"], errors="ignore")
        df_4h = df_1h_clean.resample("4h").agg(OHLCV_AGG).dropna()
        df_4h = _normalize(df_4h, "4h")
        df_4h.to_parquet(_parquet_path(asset, "4h"), engine="pyarrow", index=True)
        end_4h = df_4h.index.max().date()
        logger.info("%s@4h: rebuilt %d rows → end=%s", asset, len(df_4h), end_4h)
        results.append({"asset": asset, "interval": "4h", "added": len(df_4h), "end": end_4h, "status": "rebuilt"})

    return results


def _print_report(results: list[dict]) -> None:
    print(f"\n{'Asset':<8} {'Interval':<10} {'Status':<14} {'Added':>7}  {'New End'}")
    print("-" * 55)
    for r in sorted(results, key=lambda x: (x["asset"], x["interval"])):
        print(f"{r['asset']:<8} {r['interval']:<10} {r['status']:<14} {r.get('added',0):>7}  {r.get('end','')}")
    print()


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="refresh_prices",
        description="Incremental OHLCV gap-filler (yfinance, backtest only).",
    )
    parser.add_argument("--assets", nargs="+", default=ALL_ASSETS)
    parser.add_argument("--tiers", default="1,2",
                        help="Comma-separated: 1=1d/1wk, 2=1h/4h")
    args = parser.parse_args()

    tiers = [int(t.strip()) for t in args.tiers.split(",")]
    assets = args.assets

    logger.info("refresh_prices starting | assets=%s tiers=%s", assets, tiers)

    all_results: list[dict] = []
    if 1 in tiers:
        logger.info("=== Tier 1: 1d + 1wk ===")
        all_results.extend(refresh_tier1(assets))
    if 2 in tiers:
        logger.info("=== Tier 2: 1h + 4h ===")
        all_results.extend(refresh_tier2(assets))

    _print_report(all_results)
    total_added = sum(r.get("added", 0) for r in all_results)
    logger.info("refresh_prices complete | total bars added/rebuilt: %d", total_added)


if __name__ == "__main__":
    main()
