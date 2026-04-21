"""
backend/backtest/price_fetch.py — Polygon.io 1-minute bar fetch + per-event cache.

Lazy-loaded library: chart generators and CAR routines import from here.
This is NOT a one-shot backfill script — call get_intraday_around() or
get_intraday_resampled() from your analysis code.

Free tier: 5 req/min cap → 12s minimum inter-call gap.
Paid tier: set POLYGON_TIER=paid → 50ms gap.
Historical ceiling (free tier): ~2 years back from today (~April 2024 as of April 2026).

# yfinance: backtesting only.
# Replace with Polygon.io for production.
"""
from __future__ import annotations

import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import pandas as pd
import requests

from backtest.symbols import canonical_to_polygon

CACHE_DIR = Path("data/prices/intraday_cache")
# Tests override this to a tmp_path; production leaves it None (uses CACHE_DIR).
_CACHE_DIR_OVERRIDE: Optional[Path] = None

CRYPTO_SYMBOLS = {"BTC", "ETH", "SOL"}
VALID_RESOLUTIONS = {"5min", "15min", "30min", "1h"}

_FREE_TIER_YEARS = 2
_FREE_THROTTLE_SECS = 12.0
_PAID_THROTTLE_SECS = 0.05

# None = no request yet (first call never throttled).
_last_request_time: Optional[float] = None
_throttle_lock = threading.Lock()


def _cache_dir() -> Path:
    return _CACHE_DIR_OVERRIDE if _CACHE_DIR_OVERRIDE is not None else CACHE_DIR


class PriceDataMissingError(Exception):
    """Raised when Polygon returns zero bars or the free-tier ceiling is exceeded."""


def _reset_rate_limiter() -> None:
    """Reset inter-call timer. Use in tests to isolate throttle state between cases."""
    global _last_request_time
    with _throttle_lock:
        _last_request_time = None


def _get_throttle_secs() -> float:
    return (
        _PAID_THROTTLE_SECS
        if os.getenv("POLYGON_TIER", "free").lower() == "paid"
        else _FREE_THROTTLE_SECS
    )


def _throttle() -> None:
    """Enforce minimum inter-call gap based on POLYGON_TIER before each outbound request."""
    global _last_request_time
    with _throttle_lock:
        if _last_request_time is not None:
            throttle = _get_throttle_secs()
            elapsed = time.monotonic() - _last_request_time
            if elapsed < throttle:
                time.sleep(throttle - elapsed)
        _last_request_time = time.monotonic()


def _check_historical_ceiling(start_iso: str) -> None:
    """Raise PriceDataMissingError if start predates the free-tier 2-year ceiling."""
    if os.getenv("POLYGON_TIER", "free").lower() == "paid":
        return
    cutoff = datetime.now(timezone.utc) - timedelta(days=_FREE_TIER_YEARS * 365)
    try:
        start_dt = datetime.fromisoformat(start_iso)
    except ValueError:
        return  # malformed — let Polygon reject it
    if start_dt.tzinfo is None:
        start_dt = start_dt.replace(tzinfo=timezone.utc)
    if start_dt < cutoff:
        raise PriceDataMissingError(
            f"Polygon free tier covers ~{_FREE_TIER_YEARS} years of history. "
            f"Requested start {start_iso!r} predates the free-tier cutoff "
            f"{cutoff.date().isoformat()}. Set POLYGON_TIER=paid to access older data."
        )


def _get_api_key() -> str:
    key = (
        os.getenv("POLYGON_API_KEY")
        or os.getenv("POLYGON_API_KEY_STOCKS")
        or os.getenv("POLYGON_API_KEY_CRYPTO")
    )
    if not key:
        raise EnvironmentError(
            "POLYGON_API_KEY is not set. Configure this environment variable "
            "before calling fetch_polygon_1m. Do not hit the network without a key."
        )
    return key


def fetch_polygon_1m(
    polygon_symbol: str,
    start_iso: str,
    end_iso: str,
) -> pd.DataFrame:
    """
    Fetch 1-minute OHLCV bars from Polygon.io for a date range.

    Args:
        polygon_symbol: Polygon ticker (e.g. 'GM' or 'X:BTCUSD').
        start_iso:      Start datetime ISO string (YYYY-MM-DD date portion used).
        end_iso:        End datetime ISO string.

    Returns:
        DataFrame with UTC DatetimeIndex (name='ts') and columns
        [open, high, low, close, volume] (all float64).

    Raises:
        EnvironmentError: POLYGON_API_KEY not set.
        PriceDataMissingError: Free-tier ceiling exceeded, server errors exhausted,
                               or zero bars returned.
    """
    api_key = _get_api_key()
    _check_historical_ceiling(start_iso)

    start_date = start_iso[:10]
    end_date = end_iso[:10]

    base_url = (
        f"https://api.polygon.io/v2/aggs/ticker/{polygon_symbol}"
        f"/range/1/minute/{start_date}/{end_date}"
    )
    base_params: dict = {
        "adjusted": "true",
        "sort": "asc",
        "limit": 50000,
        "apiKey": api_key,
    }

    all_bars: list[dict] = []
    current_url: Optional[str] = base_url
    current_params: dict = base_params

    while current_url:
        _throttle()

        retries_429 = 0
        retries_5xx = 0

        while True:  # inner retry loop for the current page
            try:
                resp = requests.get(current_url, params=current_params, timeout=30)
            except requests.RequestException as exc:
                raise PriceDataMissingError(
                    f"Network error fetching {polygon_symbol}: {exc}"
                ) from exc

            if resp.status_code == 429:
                retries_429 += 1
                if retries_429 > 3:
                    raise PriceDataMissingError(
                        f"Polygon rate limit (429) exhausted after 3 retries for {polygon_symbol}."
                    )
                retry_after = int(resp.headers.get("Retry-After", int(_FREE_THROTTLE_SECS)))
                time.sleep(retry_after)
                continue

            if resp.status_code >= 500:
                retries_5xx += 1
                if retries_5xx > 5:
                    raise PriceDataMissingError(
                        f"Polygon server error ({resp.status_code}) exhausted after 5 retries "
                        f"for {polygon_symbol}."
                    )
                delay = min(2.0 * (2 ** (retries_5xx - 1)), 60.0)
                time.sleep(delay)
                continue

            break  # success or non-retriable 4xx

        resp.raise_for_status()
        data = resp.json()

        results = data.get("results") or []
        all_bars.extend(results)

        next_url = data.get("next_url")
        current_url = next_url or None
        current_params = {"apiKey": api_key}  # next_url already has all other params

    if not all_bars:
        raise PriceDataMissingError(
            f"No 1-minute bars returned for {polygon_symbol} "
            f"{start_iso!r} → {end_iso!r}. "
            "Verify the symbol and date range are valid for your Polygon subscription."
        )

    df = pd.DataFrame(all_bars)
    df.index = pd.to_datetime(df["t"], unit="ms", utc=True)
    df.index.name = "ts"
    df = df.rename(columns={"o": "open", "h": "high", "l": "low", "c": "close", "v": "volume"})
    return df[["open", "high", "low", "close", "volume"]].astype(
        {"open": "float64", "high": "float64", "low": "float64", "close": "float64", "volume": "float64"}
    )


def get_intraday_around(
    asset_symbol: str,
    t0: datetime,
    event_id: str,
    window_hours: int = 12,
) -> pd.DataFrame:
    """
    Return ±window_hours of 1-minute bars centred on t0, cached per event_id.

    Cache path: data/prices/intraday_cache/{asset_symbol}_{event_id}.parquet
    Cache hit returns immediately with zero API calls.
    On PriceDataMissingError the cache file is NOT written (no empty-cache).
    """
    cache_path = _cache_dir() / f"{asset_symbol}_{event_id}.parquet"

    if cache_path.exists():
        return pd.read_parquet(cache_path)

    if t0.tzinfo is None:
        t0 = t0.replace(tzinfo=timezone.utc)

    start = (t0 - timedelta(hours=window_hours)).isoformat()
    end = (t0 + timedelta(hours=window_hours)).isoformat()

    polygon_symbol = canonical_to_polygon(asset_symbol)
    df = fetch_polygon_1m(polygon_symbol, start, end)  # raises on error — no partial writes

    _cache_dir().mkdir(parents=True, exist_ok=True)
    df.to_parquet(cache_path)

    return df


def get_intraday_resampled(
    asset_symbol: str,
    t0: datetime,
    event_id: str,
    resolution: str,
) -> pd.DataFrame:
    """
    Return 1-minute data resampled to resolution, sourced from the per-event cache.

    resolution must be in {'5min', '15min', '30min', '1h'}.
    Equity bars with no trades (outside regular hours) are dropped via dropna().
    Crypto symbols keep all bars (24/7 coverage).
    """
    if resolution not in VALID_RESOLUTIONS:
        raise ValueError(
            f"resolution must be one of {sorted(VALID_RESOLUTIONS)!r}, got {resolution!r}"
        )

    df = get_intraday_around(asset_symbol, t0, event_id)

    resampled = df.resample(resolution).agg(
        open=pd.NamedAgg(column="open", aggfunc="first"),
        high=pd.NamedAgg(column="high", aggfunc="max"),
        low=pd.NamedAgg(column="low", aggfunc="min"),
        close=pd.NamedAgg(column="close", aggfunc="last"),
        volume=pd.NamedAgg(column="volume", aggfunc="sum"),
    )

    if asset_symbol not in CRYPTO_SYMBOLS:
        resampled = resampled.dropna(subset=["close"])

    return resampled
