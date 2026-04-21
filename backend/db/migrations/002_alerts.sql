-- Senticast Phase 1 — webhook subscriptions + delivery log
-- Runs automatically on first TimescaleDB container start via
-- /docker-entrypoint-initdb.d/ (lexical order after 001_init.sql).
--
-- Scope: tables consumed by the outbound webhook dispatcher
-- (backend/workers/dispatch_tasks.py — sprint Day 3).
-- Sourced from docs/architecture.md §4.2 "Webhook tables".
--
-- RULE: outbound webhooks are HMAC-SHA256 signed. hmac_secret plaintext is
-- stored in the subscriptions table so the dispatcher can compute HMAC-SHA256
-- over outbound payloads. The plaintext is shown once on POST /subscribe and
-- stored here for signing use only — never returned to the client again.
-- In production this column should be encrypted at rest (Phase 1.1).
-- (CLAUDE.md rule 7)

-- ── shock_events ──────────────────────────────────────────────────────────
-- Forward-declared here because shock_deliveries.event_id FKs to it.
-- The dispatcher workstream extends this table with richer fields; the
-- minimum viable shape is locked in now so the FK compiles and the
-- subscriptions API can be shipped ahead of the dispatcher.

CREATE TABLE IF NOT EXISTS shock_events (
    event_id        UUID            PRIMARY KEY DEFAULT gen_random_uuid(),
    timestamp       TIMESTAMPTZ     NOT NULL,
    asset_symbol    VARCHAR(20)     NOT NULL,
    z_score         FLOAT           NOT NULL,
    direction       VARCHAR(10)     NOT NULL,    -- 'up' | 'down'
    source_url      TEXT            NOT NULL     -- mandatory audit field (rule 5)
);

CREATE INDEX IF NOT EXISTS idx_shock_events_asset_time
    ON shock_events (asset_symbol, timestamp DESC);

-- ── subscriptions ─────────────────────────────────────────────────────────
-- HTTPS enforcement is done in the application layer (Pydantic validator on
-- the POST /v1/alerts/subscribe route) — DB stores plain TEXT.

CREATE TABLE IF NOT EXISTS subscriptions (
    id                UUID            PRIMARY KEY DEFAULT gen_random_uuid(),
    url               TEXT            NOT NULL,
    asset_symbols     TEXT[]          NOT NULL,
    name              TEXT,
    hmac_secret       TEXT            NOT NULL,   -- plaintext; shown once at subscribe, stored for HMAC signing
    created_at        TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
    last_delivery_at  TIMESTAMPTZ,
    failures_count    INT             NOT NULL DEFAULT 0,
    active            BOOLEAN         NOT NULL DEFAULT TRUE
);

CREATE INDEX IF NOT EXISTS idx_subscriptions_active
    ON subscriptions (active);

CREATE INDEX IF NOT EXISTS idx_subscriptions_asset_symbols
    ON subscriptions USING GIN (asset_symbols);

-- ── shock_deliveries ──────────────────────────────────────────────────────
-- One row per delivery attempt. Retry escalation lives in the dispatcher.
-- status is an open enum at the app layer: 'delivered' | 'failed' | 'dead_lettered'

CREATE TABLE IF NOT EXISTS shock_deliveries (
    id               UUID            PRIMARY KEY DEFAULT gen_random_uuid(),
    event_id         UUID            NOT NULL REFERENCES shock_events (event_id),
    subscription_id  UUID            NOT NULL REFERENCES subscriptions (id),
    status           TEXT            NOT NULL,
    http_code        INT,
    attempt          INT             NOT NULL DEFAULT 1,
    ts               TIMESTAMPTZ     NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_shock_deliveries_event_id
    ON shock_deliveries (event_id);

CREATE INDEX IF NOT EXISTS idx_shock_deliveries_subscription_id
    ON shock_deliveries (subscription_id);

-- ── failed_deliveries ─────────────────────────────────────────────────────
-- Dead-letter queue. A subscription lands here after the retry budget is
-- exhausted (see dispatcher retry policy in architecture §3.3).

CREATE TABLE IF NOT EXISTS failed_deliveries (
    id               UUID            PRIMARY KEY DEFAULT gen_random_uuid(),
    event_id         UUID            NOT NULL,
    subscription_id  UUID            NOT NULL,
    final_error      TEXT,
    ts               TIMESTAMPTZ     NOT NULL DEFAULT NOW()
);
