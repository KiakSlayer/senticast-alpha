"""
workers/nlp_tasks.py — Celery tasks for NLP inference.

Phase 1: score_article_task — runs FinBERT on a news article.
Phase 2: score_social_task — will run RoBERTa-fin on social text.

RULE: sentiment extracted relative to named entity only — never ticker symbol broadly.
      entity_filter.filter_for_entity() is called before FinBERT inference.
      (CLAUDE.md rule 1)

RULE: TimescaleDB write happens BEFORE the score is returned to any consumer.
      (CLAUDE.md rule 5)
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

from workers.celery_app import celery_app

logger = logging.getLogger(__name__)


@celery_app.task(
    name="workers.nlp_tasks.score_article_task",
    bind=True,
    max_retries=3,
    default_retry_delay=30,
)
def score_article_task(
    self,
    *,
    mongo_id: str,
    headline: str,
    body: str,
    asset_symbol: str,
    source_url: str,
    published_at: str,          # ISO-format datetime string
    ceo_entity: str | None = None,
) -> dict | None:
    """
    Celery task: run FinBERT on a Benzinga article and write the score to TimescaleDB.

    Flow:
      1. Confirm CEO / asset entity present via spaCy NER
      2. Run FinBERT on entity-filtered sentences
      3. Write score to TimescaleDB (audit write before surfacing)
      4. Mark article as scored in MongoDB

    Returns the event_id UUID string, or None if the article is discarded.

    # RULE: sentiment extracted relative to named entity only — never ticker symbol broadly.
    """
    try:
        from nlp.entity_filter import filter_for_entity
        from nlp.finbert import score_text
        from features.s_surprise import compute_s_surprise
        from features.decay import compute_w_t, AssetClass
        from features.shock_detector import is_shock

        full_text = f"{headline}\n\n{body}"

        # Step 1 — entity filtering
        # RULE: sentiment extracted relative to named entity only — never ticker symbol broadly.
        entity = ceo_entity or asset_symbol
        filtered = filter_for_entity(full_text, entity)
        if not filtered:
            logger.info(
                "score_article_task: no entity sentences for %s in article %s — discarding",
                entity,
                mongo_id,
            )
            return None

        # Step 2 — FinBERT inference
        result = score_text(filtered)
        if result is None:
            logger.info(
                "score_article_task: FinBERT confidence below threshold for %s — discarding",
                mongo_id,
            )
            return None

        ts = datetime.fromisoformat(published_at).replace(tzinfo=timezone.utc)

        # S_surprise and W_t require a 30-day history series — at Phase 1 the
        # rolling baseline comes from TimescaleDB (see features/s_surprise.py).
        # For now we store raw_score and defer Z-score to the batch job.
        # Shock gate runs on raw score as a best-effort flag.
        shock = is_shock(result.score)

        asset_cls = (
            AssetClass.CRYPTO if asset_symbol in {"BTC", "ETH", "SOL"}
            else AssetClass.EQUITY
        )
        w_t = compute_w_t(result.score, 0.0, asset_cls)  # t=0 at ingest time

        # Step 3 — write to TimescaleDB (BEFORE any response is returned)
        # RULE: audit record must be written before score is surfaced. (CLAUDE.md rule 5)
        event_id = asyncio.run(_write_score(
            timestamp=ts,
            asset_symbol=asset_symbol,
            raw_score=result.score,
            s_surprise=result.score,   # placeholder; batch job computes real Z
            w_t=w_t,
            confidence=result.confidence,
            shock_flag=shock,
            source_url=source_url,
        ))

        # Step 4 — mark article scored in MongoDB
        asyncio.run(_mark_scored(mongo_id, str(event_id)))

        return {"event_id": str(event_id), "score": result.score}

    except Exception as exc:
        logger.exception("score_article_task failed: %s", exc)
        raise self.retry(exc=exc)


async def _write_score(
    *,
    timestamp: datetime,
    asset_symbol: str,
    raw_score: float,
    s_surprise: float,
    w_t: float,
    confidence: float,
    shock_flag: bool,
    source_url: str,
):
    from db.timescale import write_score
    return await write_score(
        timestamp=timestamp,
        asset_symbol=asset_symbol,
        source_type="news",
        raw_score=raw_score,
        s_surprise=s_surprise,
        w_t=w_t,
        confidence=confidence,
        shock_flag=shock_flag,
        model_used="finbert",
        source_url=source_url,
    )


async def _mark_scored(mongo_id: str, event_id: str) -> None:
    from db.mongo import mark_article_scored
    await mark_article_scored(mongo_id, event_id)
