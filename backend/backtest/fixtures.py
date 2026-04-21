"""
backtest/fixtures.py — Synthetic market fixture for offline backtest replay.

Used at Phase 1 when MongoDB has no historical article corpus yet (pre-launch)
and TimescaleDB has no backfilled OHLCV. Generates a reproducible 60-day GM
shock scenario that exercises the full replay → CAR → IC → charts pipeline
without Docker, without Mongo, and without Timescale.

Seed posture: all randomness is sourced from LOCAL generators
(`np.random.default_rng(42)` and `random.Random(42)`). Module-level state is
never mutated, so tests and production code that also touch `random` /
`np.random` are unaffected.

# RULE: sentiment extracted relative to entity name, never ticker symbol
# broadly. (CLAUDE.md rule 1) — each fixture article carries a precomputed
# raw_score so the replay loop can skip NLP entirely; the entity_filter /
# FinBERT path is exercised by the live production pipeline, not here.

Scenario: GM negative shock on 2024-01-31 10:00 UTC.
  - Days 1-30:  benign drift (raw_scores ~ N(0.10, 0.15)), GM ~ $45, SPY ~ $475.
  - Day 31 10:00 UTC: recall article fires, raw_score = -0.80 → |Z| >> 1.5.
  - Day 31 10:00 UTC (same bar): GM floored at $45 × (1 - 0.018) ≈ $44.19
    to guarantee a clean ~1.8% 1h drop vs the prior bar.
  - Days 32-60: recovery random walk from the shifted level.

VIX held at 16.5 pre-shock / 18.0 post-shock — both inside the risk-on band,
so `get_shock_threshold(vix) == 1.5` throughout.

β(GM, SPY) is enforced by construction: GM hourly log-returns are generated
as `r_GM = 1.1 * r_SPY + ε` with ε ~ N(0, σ_idio). OLS on the pre-event
window recovers β ≈ 1.1 regardless of draw.
"""
from __future__ import annotations

import math
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

import numpy as np
import pandas as pd

# ── Constants ────────────────────────────────────────────────────────────

FIXTURE_SEED: int = 42

TIMELINE_START: datetime = datetime(2024, 1, 1, 0, 0, tzinfo=timezone.utc)
TIMELINE_DAYS: int = 60
BARS_PER_DAY: int = 24  # hourly
TOTAL_BARS: int = TIMELINE_DAYS * BARS_PER_DAY  # 1440

# Shock scheduling — 1-indexed day for human legibility.
SHOCK_DAY: int = 31
SHOCK_HOUR: int = 10
SHOCK_RAW_SCORE: float = -0.80
SHOCK_PRICE_DROP: float = 0.018  # 1.8% floor at fire-time bar

# Starting prices.
GM_START_PRICE: float = 45.00
SPY_START_PRICE: float = 475.00

# Hourly innovations — daily vols scaled by 1/sqrt(24).
SPY_DAILY_VOL: float = 0.005        # 0.5%/day → realistic SPY
SPY_DAILY_DRIFT: float = 0.0001     # +0.01%/day
GM_IDIOSYNC_DAILY_VOL: float = 0.005  # tuned so GM total σ ≈ 0.74%/day
GM_BETA_TO_SPY: float = 1.1

# VIX regimes (both risk-on, threshold = 1.5).
VIX_PRE_SHOCK: float = 16.5
VIX_POST_SHOCK: float = 18.0

# Benign baseline raw-score distribution.
BASELINE_RAW_MEAN: float = 0.10
BASELINE_RAW_STD: float = 0.15


def _hourly_vol(daily_vol: float) -> float:
    return daily_vol / math.sqrt(BARS_PER_DAY)


def _hour_grid() -> pd.DatetimeIndex:
    stamps = [TIMELINE_START + timedelta(hours=i) for i in range(TOTAL_BARS)]
    return pd.DatetimeIndex(stamps, name="timestamp")


def _compound_path(returns: np.ndarray, start_price: float) -> np.ndarray:
    log_start = math.log(start_price)
    log_path = log_start + np.cumsum(returns)
    return np.exp(log_path)


def _generate_spy(
    rng: np.random.Generator, grid: pd.DatetimeIndex
) -> tuple[pd.DataFrame, np.ndarray]:
    hourly_drift = SPY_DAILY_DRIFT / BARS_PER_DAY
    hourly_vol = _hourly_vol(SPY_DAILY_VOL)
    rets = rng.normal(loc=hourly_drift, scale=hourly_vol, size=TOTAL_BARS)
    closes = _compound_path(rets, SPY_START_PRICE)
    df = pd.DataFrame(
        {
            "close": closes,
            "asset_symbol": "SPY",
            "bar_interval": "1h",
        },
        index=grid,
    )
    return df, rets


def _generate_gm(
    rng: np.random.Generator,
    grid: pd.DatetimeIndex,
    spy_rets: np.ndarray,
    shock_bar_index: int,
) -> pd.DataFrame:
    """Generate GM hourly closes from `r_GM = β·r_SPY + ε`, then guarantee a
    clean −SHOCK_PRICE_DROP log-return at the shock bar regardless of where
    the random walk drifted.

    The fix-up is a MULTIPLICATIVE rescaling of bars `[shock_bar_index, …]`:
      target_shock_close = pre_shock_close × (1 - SHOCK_PRICE_DROP)
      multiplier         = target_shock_close / natural_shock_close
      closes[shock_bar_index:] *= multiplier
    Because the multiplier is constant across the post-shock segment, every
    log-return inside that segment is preserved exactly. Only the return AT
    `shock_bar_index` carries the discontinuity, and it equals
    `log(1 - SHOCK_PRICE_DROP) ≈ −0.01816` by construction. The pre-event
    window used by OLS β-estimation is untouched.
    """
    idio_vol = _hourly_vol(GM_IDIOSYNC_DAILY_VOL)
    idio = rng.normal(loc=0.0, scale=idio_vol, size=TOTAL_BARS)
    rets = GM_BETA_TO_SPY * spy_rets + idio
    closes = _compound_path(rets, GM_START_PRICE)

    pre_shock_close = closes[shock_bar_index - 1]
    natural_shock_close = closes[shock_bar_index]
    target_shock_close = pre_shock_close * (1.0 - SHOCK_PRICE_DROP)
    multiplier = target_shock_close / natural_shock_close
    closes[shock_bar_index:] = closes[shock_bar_index:] * multiplier

    return pd.DataFrame(
        {
            "close": closes,
            "asset_symbol": "GM",
            "bar_interval": "1h",
        },
        index=grid,
    )


def _generate_vix(
    grid: pd.DatetimeIndex, fire_bar_index: int
) -> pd.DataFrame:
    closes = np.full(TOTAL_BARS, VIX_PRE_SHOCK, dtype=float)
    closes[fire_bar_index:] = VIX_POST_SHOCK
    return pd.DataFrame(
        {
            "close": closes,
            "asset_symbol": "VIX",
            "bar_interval": "1h",
        },
        index=grid,
    )


def _generate_articles(
    py_rng: random.Random,
    rng: np.random.Generator,
    shock_ts: datetime,
) -> list[dict[str, Any]]:
    """Generate 1-3 GM articles per day with Gaussian raw_scores, plus the
    single shock article at `shock_ts`. Returned list is sorted ASC by
    `published_at` to match `db.mongo.get_articles_in_range` contract.
    """
    articles: list[dict[str, Any]] = []

    for day in range(TIMELINE_DAYS):
        day_start = TIMELINE_START + timedelta(days=day)
        is_shock_day = day == (SHOCK_DAY - 1)

        n_articles = py_rng.randint(1, 3)
        # Avoid the fire hour on shock day so we don't double-publish there.
        candidate_hours = [h for h in range(24) if not (is_shock_day and h == SHOCK_HOUR)]
        hours = py_rng.sample(candidate_hours, min(n_articles, len(candidate_hours)))

        for hour in sorted(hours):
            ts = day_start.replace(hour=hour, minute=0, second=0, microsecond=0)
            raw_score = float(rng.normal(loc=BASELINE_RAW_MEAN, scale=BASELINE_RAW_STD))
            articles.append(
                {
                    "published_at": ts,
                    "asset_symbol": "GM",
                    "headline": f"GM operating update day {day + 1:02d} h{hour:02d}",
                    "body": (
                        "Mary Barra discussed General Motors' EV transition plans "
                        "and ongoing investor outreach."
                    ),
                    "source_url": f"https://www.benzinga.com/test/gm-d{day + 1:02d}-h{hour:02d}",
                    "raw_score": raw_score,
                }
            )

        if is_shock_day:
            articles.append(
                {
                    "published_at": shock_ts,
                    "asset_symbol": "GM",
                    "headline": "GM recalls 1.2M vehicles over ignition switch defect",
                    "body": (
                        "General Motors CEO Mary Barra confirmed a 1.2-million-vehicle "
                        "recall tied to a faulty ignition switch. Preliminary remediation "
                        "costs are estimated in the hundreds of millions of dollars."
                    ),
                    "source_url": "https://www.benzinga.com/test/gm-recall-2024-01-31",
                    "raw_score": SHOCK_RAW_SCORE,
                }
            )

    articles.sort(key=lambda a: a["published_at"])
    return articles


def generate_gm_event_fixture() -> dict[str, Any]:
    """Build the synthetic 60-day GM shock bundle.

    Returns:
      {
        "articles": list[dict]  — ASC by published_at, each carries
                     precomputed `raw_score` so replay.py can bypass NLP.
        "prices":   pd.DataFrame — GM 1h closes, indexed by UTC timestamp.
        "spy":      pd.DataFrame — SPY 1h closes, indexed by UTC timestamp.
        "vix":      pd.DataFrame — VIX 1h closes, indexed by UTC timestamp.
        "shock_ts": datetime     — the single shock article's published_at.
      }
    """
    rng = np.random.default_rng(FIXTURE_SEED)
    py_rng = random.Random(FIXTURE_SEED)

    grid = _hour_grid()
    fire_bar_index = (SHOCK_DAY - 1) * BARS_PER_DAY + SHOCK_HOUR
    shock_ts = TIMELINE_START + timedelta(days=SHOCK_DAY - 1, hours=SHOCK_HOUR)

    spy_df, spy_rets = _generate_spy(rng, grid)
    gm_df = _generate_gm(rng, grid, spy_rets, fire_bar_index)
    vix_df = _generate_vix(grid, fire_bar_index)

    articles = _generate_articles(py_rng, rng, shock_ts)

    return {
        "articles": articles,
        "prices": gm_df,
        "spy": spy_df,
        "vix": vix_df,
        "shock_ts": shock_ts,
    }


def write_market_parquet(fixture: dict[str, Any], out_path: Path) -> None:
    """Concatenate GM + SPY + VIX into one long-form parquet consumed by
    `car.py` and `charts.py` under `--fixture` mode.

    Schema: [timestamp (UTC), asset_symbol, close, bar_interval]
    """
    frames: list[pd.DataFrame] = []
    for key in ("prices", "spy", "vix"):
        df = fixture[key].copy().reset_index()
        frames.append(df)
    long_df = pd.concat(frames, ignore_index=True)
    long_df["timestamp"] = pd.to_datetime(long_df["timestamp"], utc=True)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    long_df.to_parquet(out_path, index=False)


# ── Fetcher factory consumed by car.py / charts.py in fixture mode ──────

PriceFetcher = Callable[..., Awaitable[list[dict[str, Any]]]]


def load_market_parquet_fetcher(parquet_path: Path) -> PriceFetcher:
    """Return an async callable that mimics `db.timescale.get_ohlcv_in_range`
    but reads from the fixture parquet instead of TimescaleDB.

    The returned coroutine signature matches the real function:
        await fetch(asset_symbol, from_ts, to_ts, bar_interval="1h")
    and returns a list of dicts `{"timestamp": datetime, "close": float}`
    sorted ASC — the exact shape `backtest.car` and `backtest.charts`
    already consume.
    """
    df = pd.read_parquet(parquet_path)
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)

    async def _fetch(
        asset_symbol: str,
        from_ts: datetime,
        to_ts: datetime,
        bar_interval: str = "1h",
    ) -> list[dict[str, Any]]:
        from_stamp = pd.Timestamp(from_ts)
        if from_stamp.tzinfo is None:
            from_stamp = from_stamp.tz_localize("UTC")
        to_stamp = pd.Timestamp(to_ts)
        if to_stamp.tzinfo is None:
            to_stamp = to_stamp.tz_localize("UTC")

        mask = (
            (df["asset_symbol"] == asset_symbol)
            & (df["bar_interval"] == bar_interval)
            & (df["timestamp"] >= from_stamp)
            & (df["timestamp"] <= to_stamp)
        )
        sub = df.loc[mask].sort_values("timestamp")
        return [
            {
                "timestamp": row_ts.to_pydatetime(),
                "close": float(row_close),
            }
            for row_ts, row_close in zip(sub["timestamp"], sub["close"])
        ]

    return _fetch


def load_vix_provider(parquet_path: Path) -> Callable[[datetime], Awaitable[Optional[float]]]:
    """Return an async callable that mimics `db.timescale.get_vix_at` but
    reads the VIX frame from the fixture parquet.

    Returns the nearest past VIX close at or before `ts`, or None if `ts`
    precedes the timeline start.
    """
    df = pd.read_parquet(parquet_path)
    df = df[df["asset_symbol"] == "VIX"].copy()
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
    df = df.sort_values("timestamp").reset_index(drop=True)
    # Strip tz to numpy datetime64[ns] for fast bisect — comparisons need to
    # be tz-naive on both sides.
    stamps_naive = df["timestamp"].dt.tz_convert("UTC").dt.tz_localize(None).to_numpy()
    closes = df["close"].to_numpy(dtype=float)

    async def _vix_at(ts: datetime) -> Optional[float]:
        stamp = pd.Timestamp(ts)
        if stamp.tzinfo is None:
            stamp = stamp.tz_localize("UTC")
        stamp_naive = stamp.tz_convert("UTC").tz_localize(None).to_datetime64()
        idx = int(np.searchsorted(stamps_naive, stamp_naive, side="right")) - 1
        if idx < 0:
            return None
        return float(closes[idx])

    return _vix_at
