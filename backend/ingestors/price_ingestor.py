"""
price_ingestor.py — Polygon.io OHLCV fetcher.

Fetches 1h and 4h bars via Polygon.io REST API for a given ticker and date range.
Writes results to TimescaleDB using db.timescale.write_ohlcv().
Implements exponential backoff on HTTP 429 (rate limit), max 5 retries.

yfinance is FULLY DEPRECATED — any reference is a bug. (CLAUDE.md rule 2)
GDELT is FULLY DEPRECATED — any reference is a bug. (CLAUDE.md rule 3)

Polygon.io API endpoint:
  GET https://api.polygon.io/v2/aggs/ticker/{ticker}/range/{multiplier}/{timespan}/{from}/{to}
  Query params: adjusted=true, sort=asc, limit=50000, apiKey={key}

Response shape:
  {"results": [{"t": epoch_ms, "o": open, "h": high, "l": low, "c": close, "v": volume}], ...}
"""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timezone
from typing import Literal

import httpx

from config import get_settings
from db.timescale import write_ohlcv

POLYGON_BASE = "https://api.polygon.io/v2/aggs/ticker"
BarInterval = Literal["1h", "4h"]
MAX_RETRIES = 5
BASE_BACKOFF_SECONDS = 1.0


async def fetch_ohlcv(
    ticker: str,
    bar_interval: BarInterval,
    from_date: date,
    to_date: date,
) -> int:
    """
    Fetch OHLCV bars from Polygon.io and write each bar to TimescaleDB.

    Args:
        ticker:       Asset symbol (e.g. "GM", "BTC")
        bar_interval: "1h" or "4h"
        from_date:    Start date (inclusive)
        to_date:      End date (inclusive)

    Returns:
        Number of bars successfully written to TimescaleDB.

    Raises:
        RuntimeError: If MAX_RETRIES is exhausted on rate-limit responses.
        httpx.HTTPStatusError: For non-429 HTTP errors.
    """
    settings = get_settings()
    multiplier, timespan = ("1", "hour") if bar_interval == "1h" else ("4", "hour")

    url = (
        f"{POLYGON_BASE}/{ticker}/range/{multiplier}/{timespan}"
        f"/{from_date.isoformat()}/{to_date.isoformat()}"
    )
    params = {
        "adjusted": "true",
        "sort": "asc",
        "limit": 50000,
        "apiKey": settings.polygon_api_key,
    }

    response_data: dict = {}
    for attempt in range(MAX_RETRIES):
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.get(url, params=params)

        if resp.status_code == 429:
            backoff = BASE_BACKOFF_SECONDS * (2 ** attempt)
            await asyncio.sleep(backoff)
            continue

        resp.raise_for_status()
        response_data = resp.json()
        break
    else:
        raise RuntimeError(
            f"Polygon.io rate limit exceeded for {ticker} after {MAX_RETRIES} retries"
        )

    bars = response_data.get("results", [])
    for bar in bars:
        ts = datetime.fromtimestamp(bar["t"] / 1000.0, tz=timezone.utc).replace(tzinfo=None)  # epoch_ms → naive UTC datetime
        await write_ohlcv(
            timestamp=ts,
            asset_symbol=ticker,
            open=float(bar["o"]),
            high=float(bar["h"]),
            low=float(bar["l"]),
            close=float(bar["c"]),
            volume=float(bar["v"]),
            bar_interval=bar_interval,
        )

    return len(bars)
