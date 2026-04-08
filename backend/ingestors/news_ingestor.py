"""
news_ingestor.py — Benzinga webhook payload parser and article store.

Receives structured Benzinga payloads, validates required fields,
and writes raw articles to MongoDB via db.mongo.store_article().

source_url is MANDATORY — enforced at Pydantic validation before DB write.
Raises ValidationError if source_url is absent or empty. (CLAUDE.md rule 5)

The audit record (MongoDB) MUST be written BEFORE the article is dispatched
to the NLP pipeline. ingest_article() is the entry point for this flow.

GDELT is FULLY DEPRECATED — any reference is a bug. (CLAUDE.md rule 3)
"""
from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, field_validator

from db.mongo import store_article


class BenzingaPayload(BaseModel):
    """Parsed Benzinga webhook payload."""

    headline: str
    body: str
    published_at: datetime       # mandatory — never dropped (CLAUDE.md rule 4)
    source_url: str              # mandatory audit field (CLAUDE.md rule 5)
    asset_symbol: str            # determined upstream by entity filter

    @field_validator("source_url")
    @classmethod
    def source_url_must_not_be_empty(cls, v: str) -> str:
        """source_url is mandatory — enforce at ingestor layer, not just DB layer."""
        if not v or not v.strip():
            raise ValueError(
                "source_url is mandatory and must not be empty (CLAUDE.md rule 5)"
            )
        return v.strip()

    @field_validator("headline", "body")
    @classmethod
    def text_fields_must_not_be_empty(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("headline and body must not be empty")
        return v.strip()


async def ingest_article(payload: BenzingaPayload) -> str:
    """
    Persist a raw Benzinga article to MongoDB.

    RULE: This function must be called BEFORE the article is dispatched
    to the Celery NLP pipeline. The audit record must exist first.
    (CLAUDE.md rule 5)

    Returns:
        MongoDB document ID string for the inserted article.
    """
    return await store_article(
        source_url=payload.source_url,
        asset_symbol=payload.asset_symbol,
        headline=payload.headline,
        body=payload.body,
        published_at=payload.published_at,
        source="benzinga",
    )
