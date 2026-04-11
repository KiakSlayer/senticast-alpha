"""
api/routes/alerts.py — Subscriptions CRUD + delivery log.

Endpoints:
  POST   /v1/alerts/subscribe             create subscription, return secret once
  DELETE /v1/alerts/subscribe/{id}        deactivate (soft delete)
  GET    /v1/alerts/{id}/deliveries       last 50 delivery attempts

Rules:
- url must be HTTPS — enforced at the Pydantic layer, not the DB.
- asset_symbols must be non-empty and every symbol must appear in
  ALLOWED_SYMBOLS. Unknown symbols return 422.
- hmac_secret is generated via secrets.token_hex(32), returned ONCE in the
  POST response, and stored as a SHA-256 hash. Plaintext is never persisted
  and never retrievable. (CLAUDE.md rule 7)
- Unknown subscription ids return 404 (never 403) so that existence is not
  leaked to unauthenticated callers.
- All timestamps returned in UTC ISO-8601.

Rate limits:
- POST /v1/alerts/subscribe: 10/min per client IP (Redis fixed window)
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import datetime, timezone
from typing import Any, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, field_validator

from api.middleware.rate_limit import rate_limit
from db.alerts import (
    deactivate_subscription,
    get_recent_deliveries,
    get_subscription,
    insert_subscription,
)

router = APIRouter(tags=["alerts"])

# Explicit allowlist for the webhook product. This is intentionally
# separate from the free-tier /sentiment asset allowlist in
# backend/api/data/assets.json — the webhook set reflects the symbols the
# dispatcher is configured to generate shock events for.
ALLOWED_SYMBOLS: frozenset[str] = frozenset({
    "GM", "F", "STLA", "TSLA", "MSFT", "AAPL", "AMZN", "GOOGL",
    "META", "NVDA", "BTC", "ETH", "SOL", "MSTR", "GLD", "SLV",
})


# ── Request / response models ────────────────────────────────────────────


class SubscribeRequest(BaseModel):
    url: str
    asset_symbols: list[str]
    name: Optional[str] = None

    @field_validator("url")
    @classmethod
    def url_must_be_https(cls, v: str) -> str:
        if not v or not v.startswith("https://"):
            raise ValueError("url must be https")
        return v

    @field_validator("asset_symbols")
    @classmethod
    def asset_symbols_must_be_allowed(cls, v: list[str]) -> list[str]:
        if not v:
            raise ValueError("asset_symbols must not be empty")
        unknown = [s for s in v if s not in ALLOWED_SYMBOLS]
        if unknown:
            raise ValueError(f"unsupported asset_symbols: {unknown}")
        return v


# ── Helpers ──────────────────────────────────────────────────────────────


def _hash_secret(plaintext: str) -> str:
    """SHA-256 hex digest of the plaintext webhook secret."""
    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


def _iso_utc(ts: Any) -> Optional[str]:
    if not isinstance(ts, datetime):
        return ts
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(timezone.utc).isoformat()


# ── Routes ───────────────────────────────────────────────────────────────


@router.post(
    "/alerts/subscribe",
    status_code=status.HTTP_201_CREATED,
    dependencies=[
        Depends(rate_limit(limit_per_minute=10, endpoint="alerts_subscribe"))
    ],
)
async def create_subscription(payload: SubscribeRequest) -> dict[str, Any]:
    """
    Create a new webhook subscription.

    The returned `hmac_secret` is shown exactly once — the caller is
    responsible for storing it. The server keeps only the SHA-256 hash and
    has no way to recover the plaintext.
    """
    hmac_secret = secrets.token_hex(32)
    secret_hash = _hash_secret(hmac_secret)

    row = await insert_subscription(
        url=payload.url,
        asset_symbols=payload.asset_symbols,
        hmac_secret_hash=secret_hash,
        name=payload.name,
    )

    return {
        "id": str(row["id"]),
        "url": row["url"],
        "asset_symbols": list(row["asset_symbols"]),
        "name": row.get("name"),
        "hmac_secret": hmac_secret,          # shown ONCE — never retrievable again
        "created_at": _iso_utc(row.get("created_at")),
        "active": bool(row.get("active", True)),
    }


@router.delete(
    "/alerts/subscribe/{subscription_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def cancel_subscription(subscription_id: UUID) -> Response:
    """
    Soft-delete a subscription. Returns 204 on success, 404 if unknown.

    In-flight deliveries may still complete — the dispatcher checks the
    `active` flag on the next dequeue rather than racing to cancel.
    """
    ok = await deactivate_subscription(subscription_id)
    if not ok:
        # 404 (not 403) — don't leak which ids exist.
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "subscription not found"},
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/alerts/{subscription_id}/deliveries")
async def list_deliveries(subscription_id: UUID) -> dict[str, Any]:
    """Return the last 50 delivery attempts for a subscription."""
    sub = await get_subscription(subscription_id)
    if sub is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"error": "subscription not found"},
        )

    rows = await get_recent_deliveries(subscription_id, limit=50)
    return {
        "subscription_id": str(subscription_id),
        "deliveries": [
            {
                "id": str(r["id"]),
                "event_id": str(r["event_id"]),
                "status": r.get("status"),
                "http_code": r.get("http_code"),
                "attempt": r.get("attempt"),
                "ts": _iso_utc(r.get("ts")),
            }
            for r in rows
        ],
    }
