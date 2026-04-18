"""
Driver for the full 7-asset × 2-year gdelt_tone replay.

Why this exists: `replay.py --source gdelt` defaults to hitting TimescaleDB
for VIX on every article. On 2M articles that is ~100 minutes of DB time
on the happy path (and hours of wall-clock after overhead). This driver
loads VIX once from data/prices/VIX_1h.parquet into an in-memory bisect
provider, then calls run_replay() directly — the entire replay then runs
without a single VIX DB call.

MongoDB is still queried once up-front to stream articles via the usual
get_articles_in_range path.

Usage:
    python backend/run_full_replay.py
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Awaitable, Callable, Optional

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from replay import run_replay  # noqa: E402

logger = logging.getLogger("run_full_replay")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

# 1d VIX parquet covers 2021-01 → 2026-04 (full corpus span).
# 1h VIX only starts 2024-03-25 (yfinance 730-day sub-hourly limit) — too
# narrow for the 2023-2024 replay window. Daily granularity is adequate
# for the VIX regime gate which uses VIX < 20 (risk-on) / > 30 (risk-off)
# thresholds — intraday VIX volatility rarely flips the regime.
VIX_PARQUET = Path("data/prices/VIX_1d.parquet")


def _build_vix_provider(parquet_path: Path) -> Callable[[datetime], Awaitable[Optional[float]]]:
    """
    Load VIX hourly closes once and serve point-in-time lookups via numpy
    bisect — no DB calls, O(log n) per query.

    Parquet schema (yfinance-normalised): DatetimeIndex (UTC) + 'close' col.
    """
    df = pd.read_parquet(parquet_path)
    df.columns = [str(c).lower() for c in df.columns]
    if df.index.tz is None:
        df.index = df.index.tz_localize("UTC")
    else:
        df.index = df.index.tz_convert("UTC")
    df = df.sort_index()
    stamps = df.index.tz_convert("UTC").tz_localize(None).to_numpy()
    closes = df["close"].to_numpy(dtype=float)
    logger.info(
        "vix provider: %d bars from %s to %s",
        len(df), df.index.min(), df.index.max(),
    )

    async def _vix_at(ts: datetime) -> Optional[float]:
        stamp = pd.Timestamp(ts)
        if stamp.tzinfo is None:
            stamp = stamp.tz_localize("UTC")
        stamp_naive = stamp.tz_convert("UTC").tz_localize(None).to_datetime64()
        idx = int(np.searchsorted(stamps, stamp_naive, side="right")) - 1
        if idx < 0:
            return None
        return float(closes[idx])

    return _vix_at


async def _main() -> None:
    # 7-asset × full 2024 window — the right overlap of the GDELT corpus
    # (2023-01→2024-12) and the yfinance 1h/4h price data (Apr 2024 onwards
    # from today's pull). 2024 gives a full year for 1d analysis and an
    # 8-9 month overlap for 1h/4h, while keeping the replay tractable on
    # the O(n²) pandas concat path (the 2023 half of the corpus takes the
    # bulk of wall-clock time and yields no 1h/4h forward returns anyway).
    assets = ["GM", "F", "STLA", "BTC", "ETH", "GLD", "SLV"]
    from_dt = datetime(2024, 1, 1, tzinfo=timezone.utc)
    to_dt   = datetime(2024, 12, 31, 23, 59, 59, tzinfo=timezone.utc)
    output_dir = Path("outputs/backtest")

    if not VIX_PARQUET.exists():
        raise SystemExit(
            f"VIX parquet missing at {VIX_PARQUET.resolve()} — run "
            "`python backend/backtest/fetch_prices_yfinance.py --assets VIX --intervals 1h` first."
        )

    vix_provider = _build_vix_provider(VIX_PARQUET)

    summary = await run_replay(
        assets=assets,
        from_dt=from_dt,
        to_dt=to_dt,
        output_dir=output_dir,
        threshold_override=None,
        warmup_days=30,
        vix_provider=vix_provider,
        sentiment_source="gdelt_tone",
    )
    logger.info("run_replay summary: %s", summary)


if __name__ == "__main__":
    asyncio.run(_main())
