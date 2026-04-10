"""
api/routes/sentiment.py — GET /v1/assets/{symbol}/sentiment.

Free-tier endpoint. Returns the current sentiment score for a single asset,
with full numeric payload (score, s_surprise, w_t, confidence, shock_flag,
signal_age_seconds, model_used, source_type, source_url, timestamp).

Lookup chain:
  1. Redis hot cache (score:{symbol}, TTL 60s)
  2. TimescaleDB sentiment_scores table (ORDER BY timestamp DESC LIMIT 1)
  3. If both miss: 200 with status="no_data_yet" and null numeric fields

Unknown symbol (not in the Phase 1 asset allowlist): 404.

Rate limit: 60 requests per minute per client IP.

# RULE: sentiment extracted relative to named entity only — never ticker symbol broadly.
# The entity-isolation rule is enforced upstream by entity_filter +
# finbert.score_text; this endpoint is a read-only surface over already-
# written scores.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, status

from api.deps import fetch_current_score, get_assets, is_supported
from api.middleware.rate_limit import rate_limit

router = APIRouter(tags=["sentiment"])


def _signal_age_seconds(ts: Optional[datetime]) -> Optional[int]:
    if ts is None:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    delta = datetime.now(timezone.utc) - ts
    return max(int(delta.total_seconds()), 0)


def _no_data_response(symbol: str) -> dict[str, Any]:
    return {
        "asset_symbol": symbol,
        "timestamp": None,
        "status": "no_data_yet",
        "score": None,
        "s_surprise": None,
        "w_t": None,
        "confidence": None,
        "shock_flag": False,
        "signal_age_seconds": None,
        "model_used": None,
        "source_type": None,
        "source_url": None,
    }


def _ok_response(symbol: str, row: dict) -> dict[str, Any]:
    ts = row.get("timestamp")
    return {
        "asset_symbol": symbol,
        "timestamp": (
            ts.astimezone(timezone.utc).isoformat() if isinstance(ts, datetime) else ts
        ),
        "status": "ok",
        "score": row.get("raw_score"),
        "s_surprise": row.get("s_surprise"),
        "w_t": row.get("w_t"),
        "confidence": row.get("confidence"),
        "shock_flag": bool(row.get("shock_flag", False)),
        "signal_age_seconds": _signal_age_seconds(ts if isinstance(ts, datetime) else None),
        "model_used": row.get("model_used"),
        "source_type": row.get("source_type"),
        "source_url": row.get("source_url"),
    }


@router.get(
    "/assets/{symbol}/sentiment",
    dependencies=[Depends(rate_limit(limit_per_minute=60, endpoint="sentiment"))],
)
async def get_sentiment(
    symbol: str,
    assets: dict[str, dict[str, str]] = Depends(get_assets),
) -> dict[str, Any]:
    if not is_supported(symbol, assets):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "asset symbol not supported", "symbol": symbol},
        )

    row = await fetch_current_score(symbol)
    if row is None:
        return _no_data_response(symbol)
    return _ok_response(symbol, row)
