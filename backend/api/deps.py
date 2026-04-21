"""
api/deps.py — shared FastAPI dependencies and lifespan-scoped resources.

Holds:
- Redis async client factory (backs both the hot cache and the rate limiter)
- Asset allowlist loader (from backend/api/data/assets.json)
- Relationship graph loader (from backend/api/data/relationships.json)
- Current-score read-through: Redis first, TimescaleDB fallback, backfill Redis

The Redis client and JSON fixtures are loaded once at startup via the
FastAPI lifespan in backend/main.py and attached to app.state. Routes
access them via the helper dependencies below.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi import Request
from redis.asyncio import Redis, from_url

from config import get_settings
from db.timescale import get_latest_score

API_DATA_DIR = Path(__file__).parent / "data"
ASSETS_PATH = API_DATA_DIR / "assets.json"
RELATIONSHIPS_PATH = API_DATA_DIR / "relationships.json"

REDIS_SCORE_KEY = "score:{symbol}"
REDIS_SCORE_TTL_SECONDS = 60  # per architecture §7.2


# ── Redis client lifecycle ───────────────────────────────────────────────────


_redis: Optional[Redis] = None


async def get_redis() -> Redis:
    """Return a singleton async Redis client. Safe to call from any request."""
    global _redis
    if _redis is None:
        settings = get_settings()
        _redis = from_url(
            settings.redis_url, encoding="utf-8", decode_responses=True,
        )
    return _redis


async def close_redis() -> None:
    global _redis
    if _redis is not None:
        await _redis.aclose()
        _redis = None


def set_redis_for_tests(client: Redis) -> None:
    """Inject a fakeredis client for isolated tests. Do not use in production."""
    global _redis
    _redis = client


# ── Static JSON fixtures (loaded once at startup) ────────────────────────────


def load_assets() -> dict[str, dict[str, str]]:
    data = json.loads(ASSETS_PATH.read_text(encoding="utf-8"))
    return data["assets"]


def load_relationships() -> dict[str, list[dict[str, Any]]]:
    data = json.loads(RELATIONSHIPS_PATH.read_text(encoding="utf-8"))
    return data["relationships"]


# ── Request-scoped dependencies ──────────────────────────────────────────────


def get_assets(request: Request) -> dict[str, dict[str, str]]:
    return request.app.state.assets  # populated by lifespan


def get_relationships(request: Request) -> dict[str, list[dict[str, Any]]]:
    return request.app.state.relationships  # populated by lifespan


def is_supported(symbol: str, assets: dict[str, dict[str, str]]) -> bool:
    return symbol in assets


# ── Current-score read-through ───────────────────────────────────────────────


async def fetch_current_score(symbol: str) -> Optional[dict]:
    """
    Read the current score for an asset, checking Redis first and falling
    back to TimescaleDB. On Timescale hit, backfill Redis with a 60s TTL.

    Returns a dict matching the sentiment_scores row shape (extended by
    get_latest_score), or None when no score exists yet in either store.

    RULE: the audit record is already written BEFORE this path runs —
    sentiment scores only reach Redis/Timescale after the upstream
    ingestion pipeline has persisted the row. This function is read-only.
    """
    redis = await get_redis()
    key = REDIS_SCORE_KEY.format(symbol=symbol)

    cached = await redis.hgetall(key)
    if cached:
        return _decode_cached(cached)

    row = await get_latest_score(symbol)
    if row is None:
        return None

    await _backfill_cache(redis, key, row)
    return row


async def _backfill_cache(redis: Redis, key: str, row: dict) -> None:
    """Write a score row into Redis as a flat hash with a 60s TTL."""
    flat = {k: _encode_value(v) for k, v in row.items()}
    pipe = redis.pipeline()
    pipe.hset(key, mapping=flat)
    pipe.expire(key, REDIS_SCORE_TTL_SECONDS)
    await pipe.execute()


def _encode_value(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, datetime):
        return v.astimezone(timezone.utc).isoformat()
    if isinstance(v, bool):
        return "1" if v else "0"
    return str(v)


def _decode_cached(cached: dict[str, str]) -> dict[str, Any]:
    """Inverse of _encode_value: rebuild a row dict from Redis strings."""
    out: dict[str, Any] = {}
    for k, raw in cached.items():
        if raw == "":
            out[k] = None
            continue
        if k == "timestamp":
            out[k] = datetime.fromisoformat(raw)
        elif k == "shock_flag":
            out[k] = raw in ("1", "True", "true")
        elif k in (
            "raw_score", "s_surprise", "w_t", "confidence", "engagement_wt",
        ):
            try:
                out[k] = float(raw)
            except (TypeError, ValueError):
                out[k] = None
        else:
            out[k] = raw
    return out
