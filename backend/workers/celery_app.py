"""
workers/celery_app.py — Celery application definition.

Broker and result backend are both Redis (configured via REDIS_URL).
NLP tasks are defined in workers/nlp_tasks.py and registered via autodiscover.

Phase 1: only news NLP tasks (FinBERT).
Phase 2: add social NLP tasks (RoBERTa-fin) and Kafka integration.
"""
from __future__ import annotations

from celery import Celery

from config import get_settings

settings = get_settings()

celery_app = Celery(
    "senticast",
    broker=settings.redis_url,
    backend=settings.redis_url,
    include=["workers.nlp_tasks", "workers.dispatch_tasks"],
)

celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    enable_utc=True,
    # Retry failed tasks with exponential back-off
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
)
