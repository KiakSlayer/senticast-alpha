"""
MongoDB connection and article storage helpers.

MongoDB stores raw news + social post text (schema-free).
TimescaleDB stores the computed scores — do not mix these concerns.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase

from config import get_settings

_client: Optional[AsyncIOMotorClient] = None


def get_client() -> AsyncIOMotorClient:
    global _client
    if _client is None:
        settings = get_settings()
        _client = AsyncIOMotorClient(settings.mongodb_uri)
    return _client


def get_db() -> AsyncIOMotorDatabase:
    settings = get_settings()
    return get_client()[settings.mongodb_db]


async def close_client() -> None:
    global _client
    if _client is not None:
        _client.close()
        _client = None


# ── Articles (Benzinga news) ──────────────────────────────────────────────


async def store_article(
    *,
    source_url: str,         # mandatory — never null (CLAUDE.md rule 5)
    asset_symbol: str,
    headline: str,
    body: str,
    published_at: datetime,  # mandatory — never dropped (CLAUDE.md rule 4)
    source: str = "benzinga",
) -> str:
    """
    Persist a raw news article. Returns the inserted MongoDB document ID.

    RULE: store_article must be called BEFORE the article is dispatched
    to the NLP pipeline. The audit trail must exist before scoring begins.
    """
    db = get_db()
    doc = {
        "source_url": source_url,
        "asset_symbol": asset_symbol,
        "headline": headline,
        "body": body,
        "published_at": published_at,
        "source": source,
        "ingested_at": datetime.utcnow(),
        "scored": False,
    }
    result = await db.articles.insert_one(doc)
    return str(result.inserted_id)


async def mark_article_scored(mongo_id: str, event_id: str) -> None:
    """Link a raw article to its computed score event_id in TimescaleDB."""
    from bson import ObjectId

    db = get_db()
    await db.articles.update_one(
        {"_id": ObjectId(mongo_id)},
        {"$set": {"scored": True, "score_event_id": event_id}},
    )


async def get_recent_articles(
    asset_symbol: str,
    limit: int = 20,
    unscored_only: bool = False,
) -> list[dict]:
    """Return recent articles for an asset, newest first."""
    db = get_db()
    query: dict = {"asset_symbol": asset_symbol}
    if unscored_only:
        query["scored"] = False
    cursor = db.articles.find(
        query,
        sort=[("published_at", -1)],
        limit=limit,
    )
    return [doc async for doc in cursor]
