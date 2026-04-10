"""
tests/test_api_related.py — unit tests for GET /v1/assets/{symbol}/related.

Isolated from real infrastructure:
- Redis is replaced with fakeredis.aioredis.FakeRedis.
- TimescaleDB lookups are stubbed by patching db.timescale.get_latest_score.

Run from project root:
    PYTHONPATH=backend python -m pytest tests/test_api_related.py -v
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from fakeredis import aioredis as fake_aioredis
from httpx import ASGITransport, AsyncClient

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

from api import deps as api_deps  # noqa: E402
from api.deps import load_assets, load_relationships  # noqa: E402


@pytest_asyncio.fixture
async def fake_redis():
    client = fake_aioredis.FakeRedis(decode_responses=True)
    api_deps.set_redis_for_tests(client)
    try:
        yield client
    finally:
        await client.aclose()
        api_deps._redis = None


@pytest_asyncio.fixture
async def app_client(fake_redis):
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


def _row_for(symbol: str, score: float) -> dict:
    return {
        "event_id": "00000000-0000-0000-0000-000000000002",
        "timestamp": datetime.now(timezone.utc),
        "asset_symbol": symbol,
        "source_type": "news",
        "raw_score": score,
        "s_surprise": score * 2,
        "w_t": score * 1.5,
        "confidence": 0.9,
        "shock_flag": False,
        "model_used": "finbert",
        "source_url": "https://benzinga.com/example",
    }


# ── /related endpoint tests ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_unknown_symbol_returns_404(app_client):
    r = await app_client.get("/v1/assets/XYZ/related")
    assert r.status_code == 404
    assert r.json()["detail"]["error"] == "asset symbol not supported"


@pytest.mark.asyncio
async def test_known_symbol_with_relationships(app_client):
    # GM has F and STLA as sector peers (per relationships.json seed).
    scores = {"F": -0.18, "STLA": 0.04}

    async def fake_get_latest(symbol):
        if symbol in scores:
            return _row_for(symbol, scores[symbol])
        return None

    with patch("api.deps.get_latest_score", AsyncMock(side_effect=fake_get_latest)):
        r = await app_client.get("/v1/assets/GM/related")
    assert r.status_code == 200
    body = r.json()
    assert body["asset_symbol"] == "GM"
    related = {entry["symbol"]: entry for entry in body["related"]}
    assert set(related.keys()) == {"F", "STLA"}
    assert related["F"]["type"] == "sector_peer"
    assert related["F"]["strength"] == 3
    assert related["F"]["score"] == pytest.approx(-0.18)
    assert related["F"]["shock_flag"] is False
    assert related["STLA"]["score"] == pytest.approx(0.04)


@pytest.mark.asyncio
async def test_related_with_cold_data_returns_null_score(app_client):
    # GM's related assets both have no score yet — scores must be null,
    # not omitted, and shock_flag must default to False.
    with patch("api.deps.get_latest_score", AsyncMock(return_value=None)):
        r = await app_client.get("/v1/assets/GM/related")
    assert r.status_code == 200
    body = r.json()
    assert len(body["related"]) == 2
    for entry in body["related"]:
        assert entry["score"] is None
        assert entry["shock_flag"] is False
        assert entry["type"] == "sector_peer"


@pytest.mark.asyncio
async def test_symbol_with_no_relationships_returns_empty_list(app_client):
    # DXY has no defined relationships in the seed fixture.
    with patch("api.deps.get_latest_score", AsyncMock(return_value=None)):
        r = await app_client.get("/v1/assets/DXY/related")
    assert r.status_code == 200
    body = r.json()
    assert body["asset_symbol"] == "DXY"
    assert body["related"] == []


@pytest.mark.asyncio
async def test_rate_limit_enforced(app_client):
    # /related is 30/min. 31st request from the same IP returns 429.
    with patch("api.deps.get_latest_score", AsyncMock(return_value=None)):
        last = None
        for _ in range(31):
            last = await app_client.get(
                "/v1/assets/GM/related",
                headers={"X-Forwarded-For": "203.0.113.1"},
            )
    assert last.status_code == 429
    assert last.headers["Retry-After"]
    assert last.headers["X-RateLimit-Limit"] == "30"
    assert last.headers["X-RateLimit-Remaining"] == "0"


@pytest.mark.asyncio
async def test_rate_limit_headers_on_ok(app_client):
    with patch("api.deps.get_latest_score", AsyncMock(return_value=None)):
        r = await app_client.get(
            "/v1/assets/GM/related",
            headers={"X-Forwarded-For": "203.0.113.2"},
        )
    assert r.status_code == 200
    assert r.headers["X-RateLimit-Limit"] == "30"
    assert int(r.headers["X-RateLimit-Remaining"]) == 29
