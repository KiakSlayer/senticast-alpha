-- 003_shock_dedup.sql — Cooldown-based shock deduplication.
--
-- Adds two columns to shock_events so the replay pipeline (and live
-- detect_and_dispatch) can mark bar-level fires that fall inside an
-- asset's cooldown window as suppressed, and cluster consecutive
-- same-direction fires under one cluster_id.
--
-- Cooldown policy lives in backend/features/dedup.py (single source of
-- truth). This migration is purely structural.

ALTER TABLE shock_events
    ADD COLUMN IF NOT EXISTS suppressed_by_cooldown BOOLEAN NOT NULL DEFAULT FALSE;

ALTER TABLE shock_events
    ADD COLUMN IF NOT EXISTS cluster_id UUID;

-- Backfill cluster_id on pre-existing rows so every live shock has a
-- cluster (one cluster per row, pre-dedup). scripts/redup_backfill.py
-- then recomputes cluster_id/suppressed_by_cooldown against the policy.
UPDATE shock_events
SET cluster_id = event_id
WHERE cluster_id IS NULL;

ALTER TABLE shock_events
    ALTER COLUMN cluster_id SET NOT NULL;

CREATE INDEX IF NOT EXISTS idx_shock_events_cluster
    ON shock_events (cluster_id);

CREATE INDEX IF NOT EXISTS idx_shock_events_asset_nonsup_time
    ON shock_events (asset_symbol, timestamp DESC)
    WHERE suppressed_by_cooldown = FALSE;
