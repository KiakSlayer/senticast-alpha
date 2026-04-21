-- Senticast Phase 1 — initial schema
-- Runs automatically on first TimescaleDB container start via
-- /docker-entrypoint-initdb.d/ mount in docker-compose.yml
--
-- TimescaleDB extension is pre-installed in the timescale/timescaledb image.

-- ── Sentiment scores (primary signal table) ───────────────────────────────
-- Schema sourced from docs/architecture.md §7.2.
-- source_url is NOT NULL — mandatory per CLAUDE.md rule 5.
-- timestamp is the hypertable partition key.

CREATE TABLE IF NOT EXISTS sentiment_scores (
    event_id        UUID            PRIMARY KEY DEFAULT gen_random_uuid(),
    timestamp       TIMESTAMPTZ     NOT NULL,
    asset_symbol    VARCHAR(20)     NOT NULL,
    source_type     VARCHAR(20),                -- news|twitter|reddit|propagated
    raw_score       FLOAT,                      -- model output [-1, 1]
    s_surprise      FLOAT,                      -- Z-score vs 30-day baseline
    w_t             FLOAT,                      -- time-decayed signal weight
    confidence      FLOAT,                      -- model confidence [0, 1]
    engagement_wt   FLOAT,                      -- log-scaled engagement weight
    shock_flag      BOOLEAN         NOT NULL DEFAULT FALSE,
    model_used      VARCHAR(30),                -- finbert|roberta-fin|vader
    source_url      TEXT            NOT NULL    -- mandatory audit field
);

SELECT create_hypertable('sentiment_scores', 'timestamp');

CREATE INDEX IF NOT EXISTS idx_sentiment_asset_time
    ON sentiment_scores (asset_symbol, timestamp DESC);

-- ── OHLCV price bars (Polygon.io) ─────────────────────────────────────────
-- Stores 1h and 4h bars for the full Phase 1 asset universe.
-- bar_interval: '1h' | '4h'

CREATE TABLE IF NOT EXISTS ohlcv_prices (
    id              BIGSERIAL,
    timestamp       TIMESTAMPTZ     NOT NULL,
    asset_symbol    VARCHAR(20)     NOT NULL,
    open            FLOAT           NOT NULL,
    high            FLOAT           NOT NULL,
    low             FLOAT           NOT NULL,
    close           FLOAT           NOT NULL,
    volume          FLOAT           NOT NULL,
    bar_interval    VARCHAR(10)     NOT NULL,
    UNIQUE (timestamp, asset_symbol, bar_interval)
);

SELECT create_hypertable('ohlcv_prices', 'timestamp');

CREATE INDEX IF NOT EXISTS idx_ohlcv_asset_time
    ON ohlcv_prices (asset_symbol, timestamp DESC);
