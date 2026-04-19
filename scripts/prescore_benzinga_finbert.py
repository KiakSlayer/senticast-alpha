"""
prescore_benzinga_finbert.py — Batch FinBERT scoring for Benzinga corpus.

Runs FinBERT once per article up-front (batched, ~3-8× faster than
per-call) and persists raw_score + finbert_confidence into Mongo. The
replay path then consumes those precomputed fields via the existing
`article.get("raw_score")` shortcut (replay.py:232) — no model loading
cost inside the point-in-time loop.

Text selection matches replay.py's Benzinga branch:
    body if len(body.strip()) > 100, else headline.

Scope:
    {source_provider: "benzinga", raw_score: {$exists: false}}

Idempotent: re-running only scores articles that don't yet carry a
raw_score. Use --rescore to force regenerate (e.g. after model upgrade).

Usage:
    MONGODB_URI=mongodb://localhost:27017 python scripts/prescore_benzinga_finbert.py
    MONGODB_URI=mongodb://localhost:27017 python scripts/prescore_benzinga_finbert.py \
        --batch-size 16 --limit 10000
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys
import time
from pathlib import Path
from typing import Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "backend"))

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("prescore_benzinga_finbert")


def _select_text(doc: dict) -> Optional[str]:
    body = (doc.get("body") or "").strip()
    headline = (doc.get("headline") or "").strip()
    if body and len(body) > 100:
        return body
    if headline:
        return headline
    return None


async def main_async(args) -> int:
    from db.mongo import get_db, close_client
    from nlp.finbert import score_batch, _load_model

    db = get_db()

    # Benzinga free tier's tickers[] filter isn't truly narrow — every
    # asset query returns the same ~19.4k unique URLs. Each URL ends up
    # stored 7× in Mongo (once per asset_symbol). Scoring URL-by-URL
    # instead of doc-by-doc is 7× cheaper.
    match_stage: dict = {"source_provider": "benzinga"}
    if not args.rescore:
        match_stage["raw_score"] = {"$exists": False}

    # Group by source_url, pick one representative doc per URL. The text
    # only depends on body/headline which are identical across asset
    # dupes, so any representative is fine.
    pipe = [
        {"$match": match_stage},
        {"$group": {
            "_id": "$source_url",
            "doc": {"$first": "$$ROOT"},
        }},
    ]
    if args.limit > 0:
        pipe.append({"$limit": args.limit})

    logger.info("enumerating unique Benzinga URLs (may take ~30s w/o index)…")
    unique_docs: list[dict] = []
    async for row in db.articles.aggregate(pipe, allowDiskUse=True):
        unique_docs.append(row["doc"])
    logger.info("unique URLs to score: %d", len(unique_docs))
    if not unique_docs:
        logger.info("nothing to do")
        await close_client()
        return 0

    logger.info("warming FinBERT model (CPU)…")
    _load_model()
    logger.info("FinBERT ready — starting batched scoring")

    processed = 0
    skipped_no_text = 0
    skipped_low_conf = 0
    scored = 0
    total_broadcast_writes = 0
    t0 = time.time()

    buffer_docs: list[dict] = []
    buffer_texts: list[str] = []

    async def flush():
        nonlocal scored, skipped_low_conf, total_broadcast_writes
        if not buffer_texts:
            return
        results = score_batch(buffer_texts, batch_size=args.batch_size)
        from pymongo import UpdateMany
        ops = []
        for doc, r in zip(buffer_docs, results):
            url = doc["source_url"]
            if r is None:
                ops.append(UpdateMany(
                    {"source_provider": "benzinga", "source_url": url},
                    {"$set": {
                        "raw_score": None,
                        "finbert_confidence": None,
                        "finbert_label": None,
                        "finbert_skipped_low_conf": True,
                    }},
                ))
                skipped_low_conf += 1
            else:
                ops.append(UpdateMany(
                    {"source_provider": "benzinga", "source_url": url},
                    {"$set": {
                        "raw_score": float(r.score),
                        "finbert_confidence": float(r.confidence),
                        "finbert_label": r.label,
                        "finbert_skipped_low_conf": False,
                    }},
                ))
                scored += 1
        if ops:
            result = await db.articles.bulk_write(ops, ordered=False)
            total_broadcast_writes += result.modified_count
        buffer_docs.clear()
        buffer_texts.clear()

    for doc in unique_docs:
        processed += 1
        text = _select_text(doc)
        if text is None:
            skipped_no_text += 1
            continue
        buffer_docs.append(doc)
        buffer_texts.append(text[:4000])

        if len(buffer_texts) >= args.batch_size * 4:
            await flush()
            if processed % (args.batch_size * 16) == 0:
                elapsed = time.time() - t0
                rate = processed / elapsed if elapsed else 0
                eta = (len(unique_docs) - processed) / rate if rate else 0
                logger.info(
                    "processed=%d scored=%d low_conf=%d no_text=%d "
                    "rate=%.1f/s eta=%.0fs broadcast_writes=%d",
                    processed, scored, skipped_low_conf, skipped_no_text,
                    rate, eta, total_broadcast_writes,
                )

    await flush()
    elapsed = time.time() - t0
    logger.info(
        "DONE unique_urls=%d scored=%d low_conf=%d no_text=%d "
        "elapsed=%.1fs (%.2fs/url) broadcast_writes=%d",
        processed, scored, skipped_low_conf, skipped_no_text,
        elapsed, elapsed / processed if processed else 0,
        total_broadcast_writes,
    )
    await close_client()
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(prog="prescore_benzinga_finbert")
    parser.add_argument("--batch-size", type=int, default=16,
                        help="FinBERT batch size (default 16; bump to 32 on 16GB+ RAM).")
    parser.add_argument("--limit", type=int, default=0,
                        help="Process at most N articles (0 = unlimited).")
    parser.add_argument("--rescore", action="store_true",
                        help="Recompute scores for articles that already have raw_score.")
    args = parser.parse_args()
    sys.exit(asyncio.run(main_async(args)))


if __name__ == "__main__":
    main()
