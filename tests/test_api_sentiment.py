"""
tests/test_api_sentiment.py — unit tests for GET /v1/assets/{symbol}/sentiment.

Isolated from real infrastructure:
- Redis is replaced with fakeredis.aioredis.FakeRedis.
- TimescaleDB lookups are stubbed by patching db.timescale.get_latest_score.
  The real DB path is covered by tests/test_smoke_timescale.py.

Run from project root:
    PYTHONPATH=backend python -m pytest tests/test_api_sentiment.py -v
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from fakeredis import aioredis as fake_aioredis
from httpx import ASGITransport, AsyncClient

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

from api import deps as api_deps  # noqa: E402
from api.deps import load_assets, load_relationships  # noqa: E402


# ── Fixtures ─────────────────────────────────────────────────────────────────


@pytest_asyncio.fixture
async def fake_redis():
    """Fresh fakeredis instance per test, injected into api.deps."""
    client = fake_aioredis.FakeRedis(decode_responses=True)
    api_deps.set_redis_for_tests(client)
    try:
        yield client
    finally:
        await client.aclose()
        api_deps._redis = None


@pytest_asyncio.fixture
async def app_client(fake_redis):
    """FastAPI TestClient-equivalent that bypasses the real lifespan startup."""
    from fastapi import FastAPI

    from api.routes import related, sentiment

    app = FastAPI()
    app.state.assets = load_assets()
    app.state.relationships = load_relationships()
    app.include_router(sentiment.router, prefix="/v1")
    app.include_router(related.router, prefix="/v1")

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


def _timescale_row(*, asset: str = "GM", age_seconds: int = 120) -> dict:
    ts = datetime.now(timezone.utc) - timedelta(seconds=age_seconds)
    return {
        "event_id": "00000000-0000-0000-0000-000000000001",
        "timestamp": ts,
        "asset_symbol": asset,
        "source_type": "news",
        "raw_score": -0.42,
        "s_surprise": -1.87,
        "w_t": -1.34,
        "confidence": 0.91,
        "shock_flag": True,
        "model_used": "finbert",
        "source_url": "https://benzinga.com/example",
    }


# ── /sentiment endpoint tests ────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_unknown_symbol_returns_404(app_client):
    r = await app_client.get("/v1/assets/XYZ/sentiment")
    assert r.status_code == 404
    body = r.json()
    assert body["detail"]["error"] == "asset symbol not supported"
    assert body["detail"]["symbol"] == "XYZ"


@pytest.mark.asyncio
async def test_cold_cache_returns_no_data_yet(app_client):
    with patch("api.deps.get_latest_score", AsyncMock(return_value=None)):
        r = await app_client.get("/v1/assets/GM/sentiment")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "no_data_yet"
    assert body["asset_symbol"] == "GM"
    assert body["score"] is None
    assert body["s_surprise"] is None
    assert body["w_t"] is None
    assert body["confidence"] is None
    assert body["shock_flag"] is False
    assert body["signal_age_seconds"] is None
    assert body["source_url"] is None
    assert body["timestamp"] is None


@pytest.mark.asyncio
async def test_timescale_hit_returns_full_shape_and_backfills_redis(
    app_client, fake_redis,
):
    row = _timescale_row(asset="GM", age_seconds=120)
    with patch("api.deps.get_latest_score", AsyncMock(return_value=row)) as mock_ls:
        r = await app_client.get("/v1/assets/GM/sentiment")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["asset_symbol"] == "GM"
    assert body["score"] == pytest.approx(-0.42)
    assert body["s_surprise"] == pytest.approx(-1.87)
    assert body["w_t"] == pytest.approx(-1.34)
    assert body["confidence"] == pytest.approx(0.91)
    assert body["shock_flag"] is True
    assert body["source_type"] == "news"
    assert body["source_url"] == "https://benzinga.com/example"
    assert body["model_used"] == "finbert"
    assert 100 < body["signal_age_seconds"] < 200
    assert body["timestamp"] is not None
    mock_ls.assert_awaited_once_with("GM")

    # Backfill: Redis should now have the row cached at score:GM.
    cached = await fake_redis.hgetall("score:GM")
    assert cached
    assert cached["asset_symbol"] == "GM"
    assert cached["raw_score"] == "-0.42"
    ttl = await fake_redis.ttl("score:GM")
    assert 0 < ttl <= 60


@pytest.mark.asyncio
async def test_redis_hit_skips_timescale(app_client, fake_redis):
    # Pre-populate the cache, then ensure the Timescale fallback is not called.
    row = _timescale_row(asset="F", age_seconds=60)
    flat = {
        "event_id": row["event_id"],
        "timestamp": row["timestamp"].isoformat(),
        "asset_symbol": "F",
        "source_type": "news",
        "raw_score": "-0.42",
        "s_surprise": "-1.87",
        "w_t": "-1.34",
        "confidence": "0.91",
        "shock_flag": "1",
        "model_used": "finbert",
        "source_url": "https://benzinga.com/example",
    }
    await fake_redis.hset("score:F", mapping=flat)
    await fake_redis.expire("score:F", 60)

    with patch("api.deps.get_latest_score", AsyncMock()) as mock_ls:
        r = await app_client.get("/v1/assets/F/sentiment")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"
    assert r.json()["score"] == pytest.approx(-0.42)
    mock_ls.assert_not_called()


@pytest.mark.asyncio
async def test_rate_limit_enforced(app_client):
    # Fire 61 requests from the same IP; 61st should come back as 429.
    with patch("api.deps.get_latest_score", AsyncMock(return_value=None)):
        last = None
        for _ in range(61):
            last = await app_client.get(
                "/v1/assets/GM/sentiment",
                headers={"X-Forwarded-For": "192.0.2.1"},
            )
    assert last.status_code == 429
    assert "Retry-After" in last.headers
    assert last.headers["X-RateLimit-Limit"] == "60"
    assert last.headers["X-RateLimit-Remaining"] == "0"


@pytest.mark.asyncio
async def test_rate_limit_headers_on_ok(app_client):
    with patch("api.deps.get_latest_score", AsyncMock(return_value=None)):
        r = await app_client.get(
            "/v1/assets/GM/sentiment",
            headers={"X-Forwarded-For": "198.51.100.1"},
        )
    assert r.status_code == 200
    assert r.headers["X-RateLimit-Limit"] == "60"
    assert int(r.headers["X-RateLimit-Remaining"]) == 59
