"""
Replay gkg_checkpoint.jsonl → MongoDB.

Run once after a failed/partial parse_gkg_bulk run where MongoDB was unreachable.
Idempotent: uses $setOnInsert so re-runs are safe.

Usage:
    PYTHONPATH=backend MONGODB_URI=mongodb://localhost:27017 \
        python backend/backtest/_replay_checkpoint_to_mongo.py
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("replay_checkpoint")

CHECKPOINT_PATH = Path("data/corpus/gkg_checkpoint.jsonl")


async def replay() -> None:
    from db.mongo import get_db
    db = get_db()

    if not CHECKPOINT_PATH.exists():
        logger.error("checkpoint not found: %s", CHECKPOINT_PATH)
        return

    articles: list[dict] = []
    with CHECKPOINT_PATH.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    articles.append(json.loads(line))
                except json.JSONDecodeError:
                    pass

    logger.info("loaded %d articles from checkpoint", len(articles))

    inserted = 0
    skipped = 0
    errors = 0
    BATCH = 200

    for i in range(0, len(articles), BATCH):
        batch = articles[i : i + BATCH]
        for art in batch:
            try:
                result = await db.articles.update_one(
                    {"source_url": art["source_url"]},
                    {"$setOnInsert": art},
                    upsert=True,
                )
                if result.upserted_id:
                    inserted += 1
                else:
                    skipped += 1
            except Exception as exc:
                logger.warning("insert failed for %s: %s", art.get("source_url"), exc)
                errors += 1

        if (i // BATCH) % 10 == 0:
            logger.info(
                "progress: %d/%d | inserted=%d skipped=%d errors=%d",
                min(i + BATCH, len(articles)), len(articles), inserted, skipped, errors,
            )

    logger.info(
        "replay complete | total=%d inserted=%d skipped=%d errors=%d",
        len(articles), inserted, skipped, errors,
    )


if __name__ == "__main__":
    asyncio.run(replay())
