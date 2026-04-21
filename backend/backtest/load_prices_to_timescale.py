"""
backtest/load_prices_to_timescale.py — Backfill parquet prices into TimescaleDB.

Reads data/prices/{ASSET}_{interval}.parquet files and inserts any rows not
already in ohlcv_prices (ON CONFLICT DO NOTHING handles duplicates).
Default: loads only rows after 2025-01-01 for 1d interval to fill the gap.

Usage:
    python backend/backtest/load_prices_to_timescale.py
    python backend/backtest/load_prices_to_timescale.py --from 2025-01-01 --interval 1d
    python backend/backtest/load_prices_to_timescale.py --from 2021-01-01 --interval 1d  # full reload
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from db.timescale import get_pool, close_pool

logger = logging.getLogger("load_prices")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

PARQUET_DIR = Path("data/prices")
ASSETS = ["GM", "F", "STLA", "BTC", "ETH", "GLD", "SLV", "SPY", "VIX"]


async def load_asset(pool, asset: str, interval: str, from_dt: datetime) -> int:
    parquet = PARQUET_DIR / f"{asset}_{interval}.parquet"
    if not parquet.exists():
        logger.warning("Missing: %s", parquet)
        return 0

    df = pd.read_parquet(parquet)
    df.index = pd.to_datetime(df.index, utc=True)
    df = df[df.index >= from_dt].copy()

    # yfinance parquets carry BOTH titlecase ('Close', 'Open', ...) and
    # lowercase ('close', 'open') columns — the titlecase side is often
    # empty (NaN). A blind df.columns = [c.lower()] collides them, leaving
    # itertuples to pick the NaN one. Prefer lowercase where present; else
    # fall back to titlecase.
    needed = ["open", "high", "low", "close", "volume"]
    chosen: dict[str, str] = {}
    for col in needed:
        if col in df.columns and df[col].notna().any():
            chosen[col] = col
        elif col.capitalize() in df.columns and df[col.capitalize()].notna().any():
            chosen[col] = col.capitalize()
        else:
            logger.warning("%s %s: no populated %s column — skipping", asset, interval, col)
            return 0
    use = df[[chosen[c] for c in needed]].rename(columns={chosen[c]: c for c in needed})
    use = use.dropna(subset=["close"])  # rows without a real close are useless

    if use.empty:
        logger.info("%s %s: no non-null rows after %s", asset, interval, from_dt.date())
        return 0

    rows = [
        (ts.to_pydatetime(), asset, float(r.open), float(r.high),
         float(r.low), float(r.close), float(r.volume), interval)
        for ts, r in use.iterrows()
    ]

    await pool.executemany(
        """
        INSERT INTO ohlcv_prices
            (timestamp, asset_symbol, open, high, low, close, volume, bar_interval)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
        ON CONFLICT DO NOTHING
        """,
        rows,
    )
    logger.info("%s %s: inserted %d rows (from %s)", asset, interval, len(rows), from_dt.date())
    return len(rows)


async def main(from_str: str, interval: str) -> None:
    from_dt = datetime.fromisoformat(from_str).replace(tzinfo=timezone.utc)
    pool = await get_pool()
    total = 0
    for asset in ASSETS:
        total += await load_asset(pool, asset, interval, from_dt)
    await close_pool()
    logger.info("Done — total rows inserted: %d", total)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--from", dest="from_str", default="2025-01-01")
    p.add_argument("--interval", default="1d")
    args = p.parse_args()
    asyncio.run(main(args.from_str, args.interval))
