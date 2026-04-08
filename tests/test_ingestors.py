"""tests/test_ingestors.py — Unit tests for data vendor ingestors."""
import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'backend'))

import asyncio
import pytest
from datetime import date, datetime
from unittest.mock import AsyncMock, MagicMock, patch

from pydantic import ValidationError


# ── price_ingestor ───────────────────────────────────────────────────────────

MOCK_POLYGON_RESPONSE = {
    "results": [
        {"t": 1_700_000_000_000, "o": 100.0, "h": 105.0, "l": 99.0, "c": 103.0, "v": 1_000_000.0},
        {"t": 1_700_003_600_000, "o": 103.0, "h": 107.0, "l": 102.0, "c": 106.0, "v": 900_000.0},
        {"t": 1_700_007_200_000, "o": 106.0, "h": 108.0, "l": 104.0, "c": 107.0, "v": 1_100_000.0},
    ]
}


def make_mock_response(status_code: int, json_data: dict):
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = json_data
    resp.raise_for_status = MagicMock()
    return resp


@pytest.mark.asyncio
async def test_fetch_ohlcv_success():
    """Successful Polygon response: 3 bars written to TimescaleDB."""
    mock_resp = make_mock_response(200, MOCK_POLYGON_RESPONSE)

    with patch("ingestors.price_ingestor.write_ohlcv", new_callable=AsyncMock) as mock_write, \
         patch("httpx.AsyncClient") as mock_client_class:
        mock_client = AsyncMock()
        mock_client.get = AsyncMock(return_value=mock_resp)
        mock_client_class.return_value.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client_class.return_value.__aexit__ = AsyncMock(return_value=False)

        from ingestors.price_ingestor import fetch_ohlcv
        count = await fetch_ohlcv("GM", "1h", date(2024, 1, 1), date(2024, 1, 31))

    assert count == 3
    assert mock_write.call_count == 3


@pytest.mark.asyncio
async def test_fetch_ohlcv_rate_limit_retry():
    """HTTP 429 followed by 200: retry succeeds."""
    rate_limit_resp = make_mock_response(429, {})
    rate_limit_resp.raise_for_status = MagicMock()
    success_resp = make_mock_response(200, MOCK_POLYGON_RESPONSE)

    responses = [rate_limit_resp, success_resp]
    call_count = {"n": 0}

    async def mock_get(*args, **kwargs):
        r = responses[min(call_count["n"], len(responses) - 1)]
        call_count["n"] += 1
        return r

    with patch("ingestors.price_ingestor.write_ohlcv", new_callable=AsyncMock), \
         patch("ingestors.price_ingestor.asyncio.sleep", new_callable=AsyncMock), \
         patch("httpx.AsyncClient") as mock_client_class:
        mock_client = AsyncMock()
        mock_client.get = mock_get
        mock_client_class.return_value.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client_class.return_value.__aexit__ = AsyncMock(return_value=False)

        from ingestors import price_ingestor
        # Reload to get fresh state
        import importlib
        importlib.reload(price_ingestor)

        count = await price_ingestor.fetch_ohlcv("GM", "1h", date(2024, 1, 1), date(2024, 1, 31))

    assert count == 3
    assert call_count["n"] == 2  # 1 retry + 1 success


@pytest.mark.asyncio
async def test_fetch_ohlcv_max_retries_exceeded():
    """5 consecutive 429s: RuntimeError raised."""
    rate_limit_resp = make_mock_response(429, {})

    with patch("ingestors.price_ingestor.write_ohlcv", new_callable=AsyncMock), \
         patch("ingestors.price_ingestor.asyncio.sleep", new_callable=AsyncMock), \
         patch("httpx.AsyncClient") as mock_client_class:
        mock_client = AsyncMock()
        mock_client.get = AsyncMock(return_value=rate_limit_resp)
        mock_client_class.return_value.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client_class.return_value.__aexit__ = AsyncMock(return_value=False)

        from ingestors.price_ingestor import fetch_ohlcv, MAX_RETRIES
        with pytest.raises(RuntimeError, match="rate limit exceeded"):
            await fetch_ohlcv("GM", "1h", date(2024, 1, 1), date(2024, 1, 31))


# ── news_ingestor ─────────────────────────────────────────────────────────────

VALID_PAYLOAD_DATA = {
    "headline": "Mary Barra announces record Q4 results for GM",
    "body": "General Motors CEO Mary Barra announced strong quarterly results today.",
    "published_at": datetime(2024, 1, 15, 10, 30, 0),
    "source_url": "https://www.benzinga.com/news/24/01/example",
    "asset_symbol": "GM",
}


@pytest.mark.asyncio
async def test_ingest_article_success():
    """Valid payload: store_article called with correct arguments."""
    with patch("ingestors.news_ingestor.store_article", new_callable=AsyncMock) as mock_store:
        mock_store.return_value = "507f1f77bcf86cd799439011"

        from ingestors.news_ingestor import ingest_article, BenzingaPayload
        payload = BenzingaPayload(**VALID_PAYLOAD_DATA)
        doc_id = await ingest_article(payload)

    assert doc_id == "507f1f77bcf86cd799439011"
    mock_store.assert_called_once_with(
        source_url=VALID_PAYLOAD_DATA["source_url"],
        asset_symbol=VALID_PAYLOAD_DATA["asset_symbol"],
        headline=VALID_PAYLOAD_DATA["headline"],
        body=VALID_PAYLOAD_DATA["body"],
        published_at=VALID_PAYLOAD_DATA["published_at"],
        source="benzinga",
    )


def test_ingest_article_empty_source_url():
    """Empty source_url raises ValidationError at Pydantic level."""
    from ingestors.news_ingestor import BenzingaPayload
    data = {**VALID_PAYLOAD_DATA, "source_url": ""}
    with pytest.raises(ValidationError):
        BenzingaPayload(**data)


def test_ingest_article_whitespace_source_url():
    """Whitespace-only source_url raises ValidationError."""
    from ingestors.news_ingestor import BenzingaPayload
    data = {**VALID_PAYLOAD_DATA, "source_url": "   "}
    with pytest.raises(ValidationError):
        BenzingaPayload(**data)


def test_ingest_article_missing_source_url():
    """Missing source_url field raises ValidationError."""
    from ingestors.news_ingestor import BenzingaPayload
    data = {k: v for k, v in VALID_PAYLOAD_DATA.items() if k != "source_url"}
    with pytest.raises(ValidationError):
        BenzingaPayload(**data)


def test_benzinga_payload_valid():
    """Valid payload constructs without error."""
    from ingestors.news_ingestor import BenzingaPayload
    payload = BenzingaPayload(**VALID_PAYLOAD_DATA)
    assert payload.source_url == VALID_PAYLOAD_DATA["source_url"]
    assert payload.asset_symbol == "GM"
