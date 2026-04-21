"""
backend/backtest/loader.py — Phase 3 chart bundle data layer.

Single ingress point for the five chart scripts. Imports only from
price_loader — direct parquet / price_fetch access is forbidden. No live
Polygon calls during chart generation: intraday cache misses return None
rather than fetch.

Surface:
    load_events(...)                 -> DataFrame of primary shock events
    get_benchmark(symbol)            -> 'SPY' or 'SELF' (crypto self-bench)
    compute_signed_car(...)          -> signed CAR in bps at horizon (or None)
    compute_unsigned_car(...)        -> raw abnormal return in bps (no sign flip)
    load_sources_for_event(event)    -> (daily, intraday, bench_daily) tuple

Signed CAR convention (CLAUDE.md):
    signed_CAR = shock_sign * abnormal_return
    shock_sign = +1 for 'up', -1 for 'down'
    bps = abnormal_return * 10_000

Horizon routing:
    <= 30 min    -> 1m intraday cache (falls back to 1h continuous)
    <= 1440 min  -> 1h continuous parquet
    >  1440 min  -> 1d continuous parquet

Beta model:
    equities / metals: OLS beta on daily closes in [t0-70d, t0-10d]
                       (MacKinlay 1997 standard, excludes 10d contamination)
    crypto:            raw returns (self-benchmark -> beta = 0 by construction)
    sub-daily:         raw returns (intraday benchmark series not maintained)
"""
from __future__ import annotations

import json
import logging
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import pandas as pd

from backtest import price_loader
from backtest.paths import benzinga as _bz

logger = logging.getLogger("backtest.loader")

EQUITY_ASSETS = {"GM", "F", "STLA"}
METAL_ASSETS = {"GLD", "SLV"}
CRYPTO_ASSETS = {"BTC", "ETH", "SOL"}

EVENT_COLUMNS = [
    "event_id",
    "asset_symbol",
    "entity",
    "ts",
    "s_surprise",
    "z_threshold_used",
    "direction",
    "confidence",
    "model_used",
    "vix_at_ts",
    "source_url",
]


def get_benchmark(asset_symbol: str) -> str:
    """Return the benchmark ticker for an asset.

    Equities & metals: SPY (metals approximation documented; no dedicated
    metals benchmark maintained in the continuous parquet layer).
    Crypto: 'SELF' -> raw returns, zero-beta by construction.
    """
    if asset_symbol in CRYPTO_ASSETS:
        return "SELF"
    if asset_symbol in EQUITY_ASSETS | METAL_ASSETS:
        return "SPY"
    raise ValueError(f"Unknown asset class for symbol: {asset_symbol!r}")


def load_events(
    min_z: float = 1.5,
    start: Optional[str | datetime] = None,
    end: Optional[str | datetime] = None,
    source_type: str = "primary",
    include_suppressed: bool = False,
    path: Optional[Path] = None,
) -> pd.DataFrame:
    """Load primary shock events from the deduped Benzinga corpus.

    Reads fired_shocks.unique.jsonl and normalises to the canonical
    column set. Filters suppressed-by-cooldown rows unless
    include_suppressed=True.

    source_type='primary' is the only supported value for now — the
    backtest emits a single stream. Extended/secondary streams are
    loaded through a separate loader if needed.
    """
    if source_type != "primary":
        raise ValueError(
            f"source_type={source_type!r} not supported; only 'primary'."
        )

    src = path or _bz.fired_shocks_unique
    if not src.exists():
        raise FileNotFoundError(f"fired_shocks file missing: {src}")

    rows: list[dict] = []
    with src.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))

    if not rows:
        return pd.DataFrame(columns=EVENT_COLUMNS)

    df = pd.DataFrame(rows)

    df["ts"] = pd.to_datetime(df["ts"], utc=True)
    df["event_id"] = df.get("cluster_id", df.get("event_id"))
    df["s_surprise"] = df["z_score"].astype(float)
    df["z_threshold_used"] = df.get("threshold_used", 1.5).astype(float)
    df["direction"] = df["s_surprise"].apply(lambda z: "up" if z >= 0 else "down")
    df["confidence"] = df.get("confidence", 0.0).fillna(0.0).astype(float)
    df["model_used"] = df.get("entity_matched_layer", "unknown").fillna("unknown")
    df["entity"] = df.apply(
        lambda r: f"{r.get('source_provider', 'benzinga')}:{r.get('text_source', '?')}",
        axis=1,
    )
    df["vix_at_ts"] = pd.to_numeric(df.get("vix_at_ts"), errors="coerce")

    if not include_suppressed and "suppressed_by_cooldown" in df.columns:
        df = df[~df["suppressed_by_cooldown"].fillna(False).astype(bool)]

    df = df[df["s_surprise"].abs() >= min_z]

    if start is not None:
        df = df[df["ts"] >= pd.Timestamp(start, tz="UTC")]
    if end is not None:
        df = df[df["ts"] <= pd.Timestamp(end, tz="UTC")]

    return df[EVENT_COLUMNS].reset_index(drop=True)


def _normalise_index(df: Optional[pd.DataFrame]) -> Optional[pd.DataFrame]:
    """Ensure a UTC DatetimeIndex on the input — no-op for None or empty."""
    if df is None or len(df) == 0:
        return df
    if not isinstance(df.index, pd.DatetimeIndex):
        df = df.copy()
        df.index = pd.to_datetime(df.index)
    if df.index.tz is None:
        df = df.tz_localize("UTC")
    return df


def _forward_log_return(
    series: pd.Series, t0: pd.Timestamp, horizon_minutes: int
) -> Optional[float]:
    """Anchored log return at horizon.

    Start anchor: last bar with index <= t0. If no such bar exists,
                  fall back to the first bar >= t0.
    End anchor:   last bar with index <= t0 + horizon.

    Returns None if start == end bar (horizon too short for the series
    resolution) or either close is non-positive. Matches the anchoring
    convention used by backtest/car.py.
    """
    end_t = t0 + pd.Timedelta(minutes=horizon_minutes)

    before = series[series.index <= t0]
    if not before.empty:
        start_ts = before.index[-1]
        p_start = float(before.iloc[-1])
    else:
        after = series[series.index > t0]
        if after.empty:
            return None
        start_ts = after.index[0]
        p_start = float(after.iloc[0])

    before_end = series[series.index <= end_t]
    if before_end.empty:
        return None
    end_ts = before_end.index[-1]
    p_end = float(before_end.iloc[-1])

    if start_ts == end_ts:
        return None
    if p_start <= 0 or p_end <= 0:
        return None
    return math.log(p_end / p_start)


def _estimate_beta(
    asset_daily: pd.DataFrame,
    benchmark_daily: pd.DataFrame,
    t0: pd.Timestamp,
    lookback_days: int = 60,
    gap_days: int = 10,
) -> float:
    """OLS beta on daily log returns, window [t0-70d, t0-10d].

    The 10-day gap excludes the event-contamination zone per MacKinlay 1997.
    Falls back to beta=1.0 on insufficient data.
    """
    start = t0 - pd.Timedelta(days=lookback_days + gap_days)
    end = t0 - pd.Timedelta(days=gap_days)

    a = _normalise_index(asset_daily)
    b = _normalise_index(benchmark_daily)
    if a is None or b is None:
        return 1.0

    a_w = a[(a.index >= start) & (a.index < end)]
    b_w = b[(b.index >= start) & (b.index < end)]

    if len(a_w) < 10 or len(b_w) < 10:
        return 1.0

    ret_a = a_w["close"].pct_change().dropna().rename("a")
    ret_b = b_w["close"].pct_change().dropna().rename("b")
    merged = pd.concat([ret_a, ret_b], axis=1, join="inner").dropna()
    if len(merged) < 10:
        return 1.0

    var_b = float(merged["b"].var())
    if var_b <= 0:
        return 1.0
    return float(merged["a"].cov(merged["b"]) / var_b)


def _select_series(
    horizon_minutes: int,
    asset_daily: Optional[pd.DataFrame],
    asset_intraday: Optional[pd.DataFrame],
) -> Optional[pd.DataFrame]:
    """Pick the resolution to use. asset_intraday is whichever
    highest-resolution series the caller loaded (1m cache preferred,
    1h continuous fallback is acceptable)."""
    if horizon_minutes > 1440:
        return asset_daily
    if asset_intraday is not None and len(asset_intraday) > 0:
        return asset_intraday
    return asset_daily  # fallback — better than None


def compute_signed_car(
    event: dict,
    asset_daily: Optional[pd.DataFrame],
    asset_intraday: Optional[pd.DataFrame],
    benchmark_daily: Optional[pd.DataFrame],
    horizon_minutes: int,
) -> Optional[float]:
    """Signed abnormal return at horizon, in basis points.

    Returns None on data miss at this horizon. Sign is flipped by
    event['direction'] so that a positive value = price moved in the
    predicted direction.
    """
    t0 = pd.Timestamp(event["ts"], tz="UTC") if not isinstance(
        event["ts"], pd.Timestamp
    ) else event["ts"]
    direction = str(event["direction"]).lower()
    sign = 1.0 if direction == "up" else -1.0

    asset_symbol = event["asset_symbol"]
    is_crypto = asset_symbol in CRYPTO_ASSETS

    asset_daily = _normalise_index(asset_daily)
    asset_intraday = _normalise_index(asset_intraday)
    benchmark_daily = _normalise_index(benchmark_daily)

    series = _select_series(horizon_minutes, asset_daily, asset_intraday)
    if series is None or len(series) == 0 or "close" not in series.columns:
        return None

    ret_asset = _forward_log_return(series["close"], t0, horizon_minutes)
    if ret_asset is None:
        return None

    # Beta adjustment only at daily+ horizons for equities/metals.
    # Intraday bench series are not maintained; crypto self-benchmark is zero by construction.
    use_market_model = (
        horizon_minutes >= 1440
        and not is_crypto
        and benchmark_daily is not None
        and len(benchmark_daily) > 0
    )
    if not use_market_model:
        if is_crypto:
            logger.debug(
                "crypto event %s %s: raw returns (self-benchmark, beta=0 convention)",
                asset_symbol,
                t0.isoformat(),
            )
        abnormal = ret_asset
    else:
        ret_bench = _forward_log_return(benchmark_daily["close"], t0, horizon_minutes)
        if ret_bench is None:
            abnormal = ret_asset
        else:
            beta = _estimate_beta(asset_daily, benchmark_daily, t0)
            abnormal = ret_asset - beta * ret_bench

    return sign * abnormal * 10_000.0


def compute_unsigned_car(
    event: dict,
    asset_daily: Optional[pd.DataFrame],
    asset_intraday: Optional[pd.DataFrame],
    benchmark_daily: Optional[pd.DataFrame],
    horizon_minutes: int,
) -> Optional[float]:
    """Raw abnormal return in bps — for symmetry / null-event tests.

    Same computation as compute_signed_car but without the direction flip.
    """
    signed = compute_signed_car(
        event, asset_daily, asset_intraday, benchmark_daily, horizon_minutes
    )
    if signed is None:
        return None
    direction = str(event["direction"]).lower()
    sign = 1.0 if direction == "up" else -1.0
    return signed / sign


# ── Convenience loaders for chart scripts ──────────────────────────────────

_DAILY_CACHE: dict[str, pd.DataFrame] = {}
_HOURLY_CACHE: dict[str, pd.DataFrame] = {}


def _cached_continuous(asset: str, resolution: str) -> Optional[pd.DataFrame]:
    cache = _DAILY_CACHE if resolution == "1d" else _HOURLY_CACHE
    if asset in cache:
        return cache[asset]
    try:
        df = price_loader.load_continuous(asset, resolution)
    except FileNotFoundError:
        logger.warning("continuous parquet missing: %s %s", asset, resolution)
        cache[asset] = None  # type: ignore[assignment]
        return None
    df = _normalise_index(df)
    cache[asset] = df
    return df


def load_sources_for_event(
    event: dict,
    *,
    allow_intraday_cache: bool = True,
) -> tuple[Optional[pd.DataFrame], Optional[pd.DataFrame], Optional[pd.DataFrame]]:
    """Return (asset_daily, asset_intraday, benchmark_daily) for an event.

    asset_intraday preference:
        1. 1m per-event cache if present (Polygon-backed) — never triggers a fetch
        2. 1h continuous parquet slice around event
        3. None

    allow_intraday_cache=False forces the 1h-parquet fallback even when a
    per-event cache file exists; used for unit tests that must not touch
    the cache directory.
    """
    asset = event["asset_symbol"]
    asset_daily = _cached_continuous(asset, "1d")
    asset_hourly = _cached_continuous(asset, "1h")

    intraday: Optional[pd.DataFrame] = None
    if allow_intraday_cache:
        cache_dir = Path("data/prices/intraday_cache")
        cache_path = cache_dir / f"{asset}_{event['event_id']}.parquet"
        if cache_path.exists():
            try:
                intraday = pd.read_parquet(cache_path)
                intraday = _normalise_index(intraday)
            except Exception as exc:
                logger.warning("intraday cache read failed %s: %s", cache_path, exc)
                intraday = None

    if intraday is None or len(intraday) == 0:
        intraday = asset_hourly  # continuous fallback

    benchmark_ticker = get_benchmark(asset)
    if benchmark_ticker == "SELF":
        bench_daily: Optional[pd.DataFrame] = None
    else:
        bench_daily = _cached_continuous(benchmark_ticker, "1d")

    return asset_daily, intraday, bench_daily


def load_intraday_1m_cache(event: dict) -> Optional[pd.DataFrame]:
    """Return 1m cached bars for an event, or None on cache miss.

    Never triggers a Polygon fetch — chart generation stays offline.
    """
    asset = event["asset_symbol"]
    cache_dir = Path("data/prices/intraday_cache")
    cache_path = cache_dir / f"{asset}_{event['event_id']}.parquet"
    if not cache_path.exists():
        return None
    try:
        df = pd.read_parquet(cache_path)
        return _normalise_index(df)
    except Exception as exc:
        logger.warning("intraday cache read failed %s: %s", cache_path, exc)
        return None
