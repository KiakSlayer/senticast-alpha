"""
backtest/fetch_prices.py — One-shot Polygon.io OHLCV cache runner.

Thin CLI wrapper around the existing ingestors/price_ingestor.fetch_ohlcv.
Populates the ohlcv_prices hypertable with 1h (or 4h) bars for a list of
assets and a date range. This script runs ONCE ahead of replay.py so the
backtest has historical prices to read.

The ohlcv_prices table is created by migration 001_init.sql — this
script does NOT create any tables. Existing rows are preserved via the
ON CONFLICT DO NOTHING in db.timescale.write_ohlcv.

Usage:
    python -m backtest.fetch_prices \\
        --assets GM F SPY BTC VIX \\
        --from 2023-01-01 --to 2024-12-31 --interval 1h

Notes:
  - Polygon rate limits the free tier aggressively. Re-run is idempotent
    (ON CONFLICT DO NOTHING). If the script stalls, interrupt and re-run.
  - Splits the date range into monthly chunks to keep per-request limits
    well under Polygon's 50k-bar cap.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from datetime import date, datetime, timedelta
from typing import Iterable

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ingestors.price_ingestor import fetch_ohlcv

logger = logging.getLogger("backtest.fetch_prices")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="fetch_prices",
        description="One-shot Polygon.io historical OHLCV cache.",
    )
    p.add_argument("--assets", nargs="+", required=True,
                   help="Space-separated ticker list (e.g. GM F SPY BTC VIX)")
    p.add_argument("--from", dest="from_str", required=True,
                   help="Start date YYYY-MM-DD (inclusive)")
    p.add_argument("--to", dest="to_str", required=True,
                   help="End date YYYY-MM-DD (inclusive)")
    p.add_argument("--interval", choices=["1h", "4h"], default="1h",
                   help="Bar interval (default 1h). Schema supports 1h | 4h only.")
    return p.parse_args()


def _monthly_chunks(from_d: date, to_d: date) -> Iterable[tuple[date, date]]:
    """Split [from_d, to_d] into roughly monthly (from, to) chunks."""
    cur = from_d
    while cur <= to_d:
        # next month start
        if cur.month == 12:
            next_start = date(cur.year + 1, 1, 1)
        else:
            next_start = date(cur.year, cur.month + 1, 1)
        chunk_end = min(next_start - timedelta(days=1), to_d)
        yield cur, chunk_end
        cur = chunk_end + timedelta(days=1)


async def run_fetch(
    *,
    assets: list[str],
    from_d: date,
    to_d: date,
    interval: str,
) -> dict:
    summary: dict[str, int] = {}
    for asset in assets:
        total = 0
        for chunk_from, chunk_to in _monthly_chunks(from_d, to_d):
            try:
                n = await fetch_ohlcv(
                    ticker=asset,
                    bar_interval=interval,
                    from_date=chunk_from,
                    to_date=chunk_to,
                )
                total += n
                logger.info(
                    "fetched %d bars | %s %s → %s",
                    n, asset, chunk_from.isoformat(), chunk_to.isoformat(),
                )
            except Exception as exc:
                logger.exception(
                    "fetch failed for %s %s → %s — continuing",
                    asset, chunk_from.isoformat(), chunk_to.isoformat(),
                )
        summary[asset] = total
    logger.info("fetch_prices complete | %s", summary)
    return summary


def main() -> None:
    args = _parse_args()
    from_d = datetime.strptime(args.from_str, "%Y-%m-%d").date()
    to_d = datetime.strptime(args.to_str, "%Y-%m-%d").date()
    asyncio.run(
        run_fetch(
            assets=args.assets,
            from_d=from_d,
            to_d=to_d,
            interval=args.interval,
        )
    )


if __name__ == "__main__":
    main()
