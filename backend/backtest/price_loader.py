"""
backend/backtest/price_loader.py — Unified price read layer.

All chart generators, CAR routines, and analysis notebooks must import from
here. Direct imports of price_fetch or raw parquet reads in chart/analysis code
are forbidden — this module is the single ingress point for all price data.

Two surface areas:
  load_continuous()       — existing daily/weekly/1h/4h parquet files under data/prices/
  load_intraday_around()  — per-event 1m cache via Polygon (lazy-loaded + cached)
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pandas as pd

PRICES_DIR = Path("data/prices")
VALID_CONTINUOUS = {"1wk", "1d", "4h", "1h"}
VALID_INTRADAY = {"5min", "15min", "30min", "1h"}


def load_continuous(asset_symbol: str, resolution: str) -> pd.DataFrame:
    """
    Load a continuous OHLCV series from data/prices/{asset_symbol}_{resolution}.parquet.

    resolution must be in {'1wk', '1d', '4h', '1h'}.
    These files are the yfinance-derived parquet files — do not overwrite them.

    # yfinance: backtesting only.
    # Replace with Polygon.io for production.
    """
    if resolution not in VALID_CONTINUOUS:
        raise ValueError(
            f"resolution must be one of {sorted(VALID_CONTINUOUS)!r}, got {resolution!r}"
        )
    path = PRICES_DIR / f"{asset_symbol}_{resolution}.parquet"
    if not path.exists():
        raise FileNotFoundError(
            f"No continuous price data for {asset_symbol!r} at {resolution!r}: {path}"
        )
    return pd.read_parquet(path)


def load_intraday_around(
    asset_symbol: str,
    t0: datetime,
    event_id: str,
    resolution: str = "1m",
) -> pd.DataFrame:
    """
    Lazy-load per-event intraday bars via the Polygon cache.

    resolution in {'5min', '15min', '30min', '1h'} → resampled from cached 1m.
    resolution == '1m' → returns raw 1-minute bars (no resampling).
    """
    from backtest.price_fetch import get_intraday_around, get_intraday_resampled

    if resolution == "1m":
        return get_intraday_around(asset_symbol, t0, event_id)

    if resolution not in VALID_INTRADAY:
        raise ValueError(
            f"resolution must be '1m' or one of {sorted(VALID_INTRADAY)!r}, got {resolution!r}"
        )
    return get_intraday_resampled(asset_symbol, t0, event_id, resolution)
