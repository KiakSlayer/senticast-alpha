"""
api/routes/related.py — GET /v1/assets/{symbol}/related.

Free-tier endpoint. Returns related assets for the requested symbol,
sourced from the static Asset Relationship Graph in
backend/api/data/relationships.json (seeded from architecture §9).

Each related asset is inlined with its current score from the same
Redis/Timescale lookup chain used by /sentiment. Related assets with
no score yet have score=null and shock_flag=false, not omitted.

Unknown symbol (not in the Phase 1 asset allowlist): 404.
Symbol with no defined relationships: 200 with related=[].

Rate limit: 30 requests per minute per client IP.

# RULE: sentiment extracted relative to named entity only — never ticker symbol broadly.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status

from api.deps import fetch_current_score, get_assets, get_relationships, is_supported
from api.middleware.rate_limit import rate_limit

router = APIRouter(tags=["related"])


async def _inline_score(symbol: str) -> tuple[Any, bool]:
    """Return (score, shock_flag) for a related symbol; score is None when cold."""
    row = await fetch_current_score(symbol)
    if row is None:
        return None, False
    return row.get("raw_score"), bool(row.get("shock_flag", False))


@router.get(
    "/assets/{symbol}/related",
    dependencies=[Depends(rate_limit(limit_per_minute=30, endpoint="related"))],
)
async def get_related(
    symbol: str,
    assets: dict[str, dict[str, str]] = Depends(get_assets),
    relationships: dict[str, list[dict[str, Any]]] = Depends(get_relationships),
) -> dict[str, Any]:
    if not is_supported(symbol, assets):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "asset symbol not supported", "symbol": symbol},
        )

    entries = relationships.get(symbol, [])
    out: list[dict[str, Any]] = []
    for entry in entries:
        related_symbol = entry["symbol"]
        score, shock_flag = await _inline_score(related_symbol)
        out.append({
            "symbol": related_symbol,
            "type": entry["type"],
            "strength": entry["strength"],
            "score": score,
            "shock_flag": shock_flag,
        })

    return {"asset_symbol": symbol, "related": out}
