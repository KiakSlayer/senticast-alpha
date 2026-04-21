-- 004_latency_timestamps.sql
-- Adds millisecond-precision latency columns to shock_events.
-- All nullable: preserves the existing backfilled events without modification.
--
-- These columns instrument the five pipeline stages:
--   t_source_published  — when the source article was published (from Benzinga "created")
--   t_ingested          — when the article arrived at news_ingestor.ingest_article()
--   t_scored            — when FinBERT returned a result in score_article_task
--   t_shock_detected    — when detect_and_dispatch() decided to fire a shock row
--   t_webhook_fired     — when dispatch_tasks._do_deliver() issued the outbound POST
--
-- Deriving latency metrics:
--   source_to_ingest   = t_ingested        - t_source_published
--   ingest_to_scored   = t_scored          - t_ingested
--   scored_to_detected = t_shock_detected  - t_scored
--   detected_to_fired  = t_webhook_fired   - t_shock_detected
--   source_to_fired    = t_webhook_fired   - t_source_published  (end-to-end)
--
-- Percentile stats exposed at GET /v1/stats/latency (backend/api/routes/stats.py).

ALTER TABLE shock_events
    ADD COLUMN IF NOT EXISTS t_source_published  TIMESTAMPTZ(3),
    ADD COLUMN IF NOT EXISTS t_ingested          TIMESTAMPTZ(3),
    ADD COLUMN IF NOT EXISTS t_scored            TIMESTAMPTZ(3),
    ADD COLUMN IF NOT EXISTS t_shock_detected    TIMESTAMPTZ(3),
    ADD COLUMN IF NOT EXISTS t_webhook_fired     TIMESTAMPTZ(3);
