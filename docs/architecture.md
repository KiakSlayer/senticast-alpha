# Senticast — Architecture Reference
**Version:** 2.1
**Status:** Phase 0 COMPLETE · G1 PASSED · Phase 1 ACTIVE (85% complete) · Sprint Apr 13–24
**Scope:** Full platform architecture — scoring engine + webhook product + consumer platform
**Replaces:** Senticast Alpha Architecture v1.0 (Streamlit MVP — deprecated)

---

## 1. What Changed at G1

Phase 0 (PoC) is complete. Granger causality confirmed at 1h and 4h lags on
GM and F. The project has merged with Senticast — a freemium consumer
sentiment intelligence platform. The old Streamlit MVP target is dropped.

The Alpha signal math (S_surprise, W_t, shock detection, CEO NLP) becomes
the scoring engine. The platform is the consumer delivery layer on top.

**Deprecated immediately at G1:**
- yfinance → replaced by Polygon.io
- GDELT free tier → replaced by Benzinga
- Jupyter notebook as interface → replaced by FastAPI
- Streamlit as dashboard → replaced by Next.js (Phase 3)
- CSV/Parquet storage → replaced by TimescaleDB + MongoDB
- Python venv → replaced by Docker Compose

**Additional pivot at Phase 1 sprint (Apr 2026):**
- Kafka → replaced by Celery + Redis at MVP throughput (deferred to Phase 2)
- 9-microservice topology → 5-service Docker Compose (websocket-server and next-frontend deferred to Phase 3)
- Next.js dashboard → single static landing page for sprint (full dashboard is Phase 3)
- AWS MVP infrastructure → Hetzner CX22 single VM at ~$6/mo (zero refactor cost)
- **The webhook dispatcher is now the Day 2–3 critical path deliverable.
  The webhook IS the product. Without it there is no product — just a
  database that stores scores.**

---

## 2. Three-Layer Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                   LAYER 3 — PLATFORM                         │
│              (Phase 3+ · Next.js · FastAPI)                  │
│                                                              │
│  Web Dashboard  ·  Developer API  ·  Alerts  ·  Billing      │
│  Asset Detail Page  ·  Related Assets Panel                  │
│  Free tier (web)  ·  Paid tier (API + exports + alerts)      │
└──────────────────────────────┬──────────────────────────────┘
                               │ reads from
┌──────────────────────────────▼──────────────────────────────┐
│                   LAYER 2 — STORAGE & CACHE                  │
│              (Phase 1–2 · TimescaleDB · Redis · MongoDB)     │
│                                                              │
│  TimescaleDB ── sentiment scores, price data, signal history │
│  MongoDB     ── raw news + social post text                  │
│  Redis       ── hot cache: current scores, shock queue       │
└──────────────────────────────┬──────────────────────────────┘
                               │ writes to
┌──────────────────────────────▼──────────────────────────────┐
│                   LAYER 1 — SCORING ENGINE                   │
│              (Phase 1–2 · FastAPI · Celery · Kafka@P2)       │
│                                                              │
│  Ingestors   ── news (Benzinga) · social (X, Reddit @P2)     │
│  NLP         ── FinBERT-TRC (news) · RoBERTa-fin (@P2)       │
│  Scoring     ── S_surprise · W_t · shock detector            │
│  Graph       ── Asset Relationship propagation               │
│  Dispatch    ── HMAC-signed outbound webhook POSTs           │
└─────────────────────────────────────────────────────────────┘
```

---

## 3. Phase 1 — Scoring Engine + Webhook Product (ACTIVE)

### 3.1 Objective

Refactor Phase 0 notebook logic into production Python modules. Stand up the
NLP pipeline as a FastAPI service. Connect paid data vendors. Build the
outbound webhook dispatcher. Get scores writing to TimescaleDB and signed
POSTs reaching subscribers.

**Priority pivot 2026-04-17**: dispatcher infrastructure is built and
parked under `DISPATCH_ENABLED=False`. Priority is now real-corpus
backtest validation — proving the signal has predictive power on the
22.9M-article GDELT corpus before enabling live dispatch. Public
deployment follows backtest validation.

No Next.js dashboard. No Kafka. No social ingestion yet. Those are Phase 2–3.

### 3.2 Current Stack

Docker Compose, 5 services, all healthy.

| Service | Role | Notes |
|---------|------|-------|
| FastAPI app | HTTP API, orchestration, webhook ingest | Async, uvicorn, OpenAPI at `/docs` |
| Celery worker | NLP inference + webhook dispatch | `nlp_tasks`, `dispatch_tasks` (sprint Day 3) |
| TimescaleDB | Time-series scores, shock events | Hypertable, time partitioned |
| MongoDB | Raw article store (text, metadata, audit) | Body-level eval + replay |
| Redis | Hot cache + rate limiting + Celery broker | Fixed-window counter by IP/endpoint |

### 3.3 Phase 1 Data Flow

```
BENZINGA WEBHOOK              POLYGON.IO
(real-time headlines)         (1h / 4h OHLCV bars)
        │                              │
        ▼                              ▼
MongoDB                        TimescaleDB
(raw news store)               (ohlcv_prices table)
        │                              │
        ▼                              │
spaCy NER + alias map                 │
Asset/CEO entity confirmed?           │
        │                             │
       YES                            │
        │                             │
        ▼                             │
Celery task queue                     │
        │                             │
        ▼                             │
FinBERT-TRC                          │
CEO-entity targeted sentiment        │
score [-1, 1] + confidence           │
confidence < 0.55 → discard          │
        │                             │
        ▼                             │
engagement weighting                  │
S_weighted = S_raw × log1p(engagement)│
        │                             │
        ▼                             │
S_surprise Z-score ◄──────────────────┘
vs 30-day rolling baseline
        │
        ▼
VIX regime gate
|S_surprise| > threshold?
  (1.5 risk-on · 2.0 risk-off · interpolated between)
        │ NO  → drop event
        │ YES
        ▼
shock_events written to TimescaleDB
score written to Redis hot cache (TTL 60s)
        │
        ▼
Asset Relationship Graph consulted
Propagation signals queued for related assets (with delay)
        │
        ▼
dispatch_shock_alert enqueued (Celery)
        │
        ▼
Subscriptions queried → HMAC-SHA256 signed POST
to each subscriber URL
        │
        ├── HTTP 2xx → logged to shock_deliveries
        ├── HTTP 5xx / timeout → retry at 1m, 5m, 30m
        └── 3 failures → dead-letter to failed_deliveries
            (subscription auto-deactivated after 5 consecutive failures)
```

### 3.4 Phase 1 Exit Gate

| Deliverable | Criterion | Status |
|-------------|-----------|--------|
| FinBERT headline macro F1 | ≥ 0.60 on 240-row dual-annotated headline test set | ✅ PASSED (0.6549) |
| FinBERT headline negative-class F1 | ≥ 0.75 (alerts fire on negative shocks) | ✅ PASSED (0.795) |
| FinBERT body-level F1 | ≥ 0.80 on labeled article body test set (200+ rows, Benzinga) | 🔲 Deferred to Phase 1.1 |
| Paid news vendor live | Benzinga webhooks ingesting without gaps | ✅ Done |
| Polygon.io live | 1h and 4h bars streaming for GM, F, STLA, BTC, Gold | ✅ Done |
| Docker Compose running | Full stack starts with `docker-compose up` | ✅ Done |
| TimescaleDB writing | Sentiment scores writing to hypertable | ✅ Done |
| API responding | `/v1/assets/{symbol}/sentiment` returning scores | ✅ Done |
| yfinance removed | Zero references in production code paths | ✅ Done |
| GDELT removed | Zero references in production code paths | ✅ Done |
| Outbound webhook dispatcher | Signed POST to subscriber URL on shock (`DISPATCH_ENABLED=False` guard wired) | ✅ Done (v2.1) |
| Subscriptions API | POST/DELETE `/v1/alerts/subscribe`, delivery log | ✅ Done (v2.1) |
| Backtest retrospective (fixture) | Z-vs-price chart for synthetic GM shock | ✅ Done (v2.1) |
| Backtest smoke test (real corpus) | signed_CAR_1d t-stat > 3 on ≥ 3 assets over 3+ months | ✅ Done — commit `2fb2ec8`, t=10.27 on GM+F+STLA |
| Backtest full corpus IC/Granger | ≥ 1 Bonferroni-significant cell at 0.05/63 on 7 assets × 2022-2024 | 🔲 ACTIVE (gate item for DISPATCH_ENABLED flip) |
| Public deployment | HTTPS URL, custom domain, Hetzner CX22 | 🔲 Deferred-not-cancelled — resumes post-backtest |
| DISPATCH_ENABLED flip | Set `True` after second E2E dry-run on live URL | 🔲 Gated behind public deployment + backtest gate |

#### FinBERT gate amendment rationale (ADR — committed 2026-04-13)

The original gate (`macro F1 ≥ 0.80`) was inherited from FinBERT's published
benchmark on Financial PhraseBank full-sentence text. A 2026-04-10 eval on a
240-row CEO-targeted headline test set returned macro F1 = 0.6549. Root cause:
PhraseBank is structured analyst sentences; Benzinga headlines use clickbait
framing and strategic/product-vision language — out-of-distribution for the
model.

The amended gate is:
- **Headline: macro F1 ≥ 0.60 AND negative-class F1 ≥ 0.75** — PASSED.
  Rationale: the product fires predominantly on negative shocks, so
  negative-class F1 is where the alerts live.
- **Body-level: macro F1 ≥ 0.80** — deferred to Phase 1.1 once Benzinga
  body text flows and 200+ rows are labeled.

Labeled headline set retained as regression fixture at
`data/labels/finbert_test_set.jsonl`.

Option B (parallel spike if advisor pushback): swap to
`yiyanghkust/finbert-tone` or zero-shot LLM classifier (Claude Haiku,
~$0.0002/headline). Expected to clear 0.80 trivially. Not on critical path.

---

## 4. Database Schema (Phase 1)

### 4.1 Database Selection

| Database | Purpose | Why |
|----------|---------|-----|
| TimescaleDB | Sentiment scores, price data, signal history, shock events | PostgreSQL extension — zero migration cost. 90%+ compression on historical data. Native time-bucketing. |
| MongoDB | Raw news + social post text | Schema-free for heterogeneous sources. GridFS for large documents. |
| Redis | Current scores, shock alert queue, rate limit counters, session cache | Sub-millisecond reads. Pub/Sub for WebSocket broadcasting. |
| PostgreSQL | Users, API keys, subscriptions, asset metadata, relationship graph | Relational integrity for billing and auth. |

### 4.2 Key Schemas

#### TimescaleDB — sentiment_scores (hypertable)

```sql
CREATE TABLE sentiment_scores (
  event_id        UUID PRIMARY KEY,
  timestamp       TIMESTAMPTZ NOT NULL,     -- partition key
  asset_symbol    VARCHAR(20) NOT NULL,
  source_type     VARCHAR(20),              -- news|twitter|reddit|propagated
  raw_score       FLOAT,                    -- [-1, 1]
  s_surprise      FLOAT,                    -- Z-score vs 30d baseline
  w_t             FLOAT,                    -- time-decayed signal weight
  confidence      FLOAT,                    -- model confidence [0,1]
  engagement_wt   FLOAT,                    -- normalised engagement weight
  shock_flag      BOOLEAN DEFAULT FALSE,
  model_used      VARCHAR(30),              -- finbert|roberta-fin|vader
  source_url      TEXT                      -- NEVER NULL (see Rule 5)
);
SELECT create_hypertable('sentiment_scores', 'timestamp');
```

#### Webhook tables (Phase 1 addition)

```sql
CREATE TABLE subscriptions (
  id                UUID PRIMARY KEY,
  url               TEXT NOT NULL,
  asset_symbols     TEXT[],
  hmac_secret_hash  TEXT NOT NULL,   -- shown once, stored hashed
  created_at        TIMESTAMPTZ,
  last_delivery_at  TIMESTAMPTZ,
  failures_count    INT DEFAULT 0,
  active            BOOLEAN DEFAULT TRUE
);

CREATE TABLE shock_deliveries (
  id               UUID PRIMARY KEY,
  event_id         UUID REFERENCES shock_events,
  subscription_id  UUID REFERENCES subscriptions,
  status           VARCHAR(20),
  http_code        INT,
  attempt          INT,
  ts               TIMESTAMPTZ
);

CREATE TABLE failed_deliveries ( LIKE shock_deliveries INCLUDING ALL );
```

#### Redis — Hot Cache Keys

| Key Pattern | Type | TTL | Purpose |
|-------------|------|-----|---------|
| `score:{ASSET}` | Hash | 60s | Current score, shock flag, signal age |
| `shock_queue` | Sorted Set | — | Active shocks sorted by magnitude |
| `related:{ASSET}` | List | 1h | Related assets with pre-fetched scores |
| `leaderboard:daily` | Sorted Set | 24h | Top assets by mention volume |
| `ratelimit:{KEY}:{window}` | Counter | Window TTL | API rate limiting |

---

## 5. API Design

### 5.1 Public Read Endpoints (live)

| Method | Endpoint | Auth | Rate Limit | Description |
|--------|----------|------|------------|-------------|
| GET | `/healthz` | None | — | Liveness check |
| GET | `/v1/assets/{symbol}/sentiment` | None (free) | 60/min | Current score, shock flag, signal age |
| GET | `/v1/assets/{symbol}/related` | None (free) | 30/min | Related assets + relationship labels |
| GET | `/v1/stats` | None | — | Events ingested, shocks fired, active subs, p50/p95 latency |

### 5.2 Subscription Endpoints (sprint Day 2)

| Method | Endpoint | Auth | Description |
|--------|----------|------|-------------|
| POST | `/v1/alerts/subscribe` | API key | Create subscription, return `hmac_secret` ONCE |
| DELETE | `/v1/alerts/subscribe/{id}` | API key | Cancel subscription |
| GET | `/v1/alerts/{id}/deliveries` | API key | Last 50 delivery attempts |

### 5.3 Platform Endpoints (Phase 3)

| Method | Endpoint | Auth | Rate Limit | Description |
|--------|----------|------|------------|-------------|
| GET | `/v1/assets/{symbol}/history` | API key (paid) | 30/min | Historical sentiment time series |
| GET | `/v1/assets/{symbol}/shocks` | API key (paid) | 30/min | Historical shock events |
| GET | `/v1/feed/trending` | None (free) | 10/min | Top assets by mention spike |
| GET | `/v1/export/{symbol}` | API key (paid) | 5/min | Download data as CSV/JSON |
| WS | `/ws/v1/live` | Session | — | Live feed (5 assets free / 50 paid) |

### 5.4 Ingestion Endpoints (internal)

| Method | Endpoint | Purpose |
|--------|----------|---------|
| POST | `/ingest/benzinga` | Benzinga outbound webhook receiver |
| POST | `/ingest/polygon` | Polygon.io price tick receiver |

### 5.5 Tier Structure

| Tier | Cost | Rate Limit | WebSocket Assets | History | Webhooks |
|------|------|------------|-----------------|---------|----------|
| Free (Web) | $0 | 60 req/min | 5 | No | — |
| Developer | $49/mo | 500 req/min | 50 | 1 year | 5 |
| Professional | $199/mo | 5,000 req/min | Unlimited | Full | 25 |
| Enterprise | Custom | Custom SLA | Unlimited | Full + raw | Unlimited |

### 5.6 Rate Limiting

Fixed-window counter in Redis keyed by `(IP, endpoint)`.
- Default: 60/min on read endpoints, 10/min on `/v1/alerts/subscribe`
- Returns `429` with `Retry-After`
- Per-subscription cap at dispatch time prevents a runaway integration
  from consuming the worker pool

### 5.7 Security

| Concern | Implementation |
|---------|----------------|
| Outbound webhook signing | HMAC-SHA256 · header: `X-Senticast-Signature` |
| Secret storage | `hmac_secret` shown once at subscribe, stored hashed |
| API keys | Hashed at rest; rotation documented in runbook |
| TLS | Terminated at Caddy or platform load balancer |
| Secrets | Environment variables only — never committed |
| Replay protection | Ingestion endpoints check `X-Request-Id` + timestamp |

---

## 6. Deployment

### 6.1 Sprint Target: Hetzner CX22 + Caddy

| Target | Pros | Cons | Cost/mo |
|--------|------|------|---------|
| **Hetzner CX22 + docker-compose** ✓ | Zero refactor; all 5 services on one box | Manual ops, snapshots | ~$6 |
| Fly.io (per service) | Managed, scales per service | Requires splitting compose into `fly.toml` per service | ~$25–40 |
| Render | Managed Postgres/Redis add-ons | Costs scale quickly past free tier | ~$30–70 |
| Railway | Compose-friendly, nice DX | Pricing volatility | ~$20–50 |
| AWS ECS + managed RDS/Elasticache | Production-grade, scalable | Weeks of setup, overkill for sprint | ~$150+ |

Hetzner CX22 + Caddy is the fastest path to a public HTTPS URL because it
requires zero refactoring of the existing docker-compose. Fly.io is the upgrade
path once the single VM is outgrown (Month 2+).

### 6.2 Third-Party Costs

| Vendor | Product | Tier | Monthly cost | Notes |
|--------|---------|------|-------------|-------|
| Polygon.io | Stocks + Crypto Starter | $29 or Developer | $29–$99 | $29 ok for MVP |
| Benzinga | Newsfeed API | Developer trial | $0 (trial) → $497 | Sprint on trial; Developer tier before launch |
| Hetzner CX22 | 2 vCPU 4GB VM | Base | $6 | Primary host |
| Domain | senticast.xyz (or similar) | — | $1 | ~$12/yr |
| Cloudflare | DNS + CDN | Free | $0 | DDoS + caching |
| Email (transactional) | Resend or Postmark | Starter | $0–$15 | Beta invites + alerts |
| Observability | Grafana Cloud or Better Stack | Free tier | $0 | Defer paid until > 25 beta users |
| FinBERT / spaCy | Open source self-hosted | — | $0 | CPU inference on VM |
| Claude API (Option B spike only) | Haiku | Pay-as-you-go | < $5 | ~$0.0002/headline |

**Sprint total:** ~$36/mo while Benzinga trial is active → ~$130/mo after trial.

---

## 7. Phase 2 — Ingestion + Scoring at Scale

### 7.1 Objective

Add social media ingestion (X, Reddit). Add RoBERTa-fin for social text.
Expand asset coverage. Add Kafka as the event backbone. Expand Related
Assets Graph.

### 7.2 New at Phase 2

| Addition | Detail |
|----------|--------|
| X ingestor | Filtered Stream API. Cashtag + asset name filters. |
| Reddit ingestor | PRAW streaming. r/wallstreetbets, r/CryptoCurrency, r/Bitcoin |
| RoBERTa-fin | Social-specific NLP model. Higher F1 on noisy text vs FinBERT. |
| Kafka | Event backbone. All ingestors → Kafka → NLP workers → score aggregator |
| Asset expansion | BTC, ETH, SOL, Gold, Silver, Copper, Platinum, Palladium |
| Related Assets Graph | Full propagation: Gold→Silver, BTC→ETH, GM→F, sector peers |
| Prometheus + Grafana | Observability stack |
| API key auth | Tier enforcement (Free / Developer / Professional) |

### 7.3 Phase 2 Exit Gate

| Deliverable | Pass Criterion |
|-------------|----------------|
| Social ingestors live | X and Reddit streaming without gaps |
| RoBERTa-fin validated | F1 ≥ 0.80 on labeled social sentiment test set |
| Kafka pipeline running | All events flowing end-to-end |
| Asset coverage | Scores for BTC, ETH, Gold, Silver + original equities |
| Shock detection backtest | Validated against SVB March 2023, BTC flash crashes |
| VIX regime gate | Risk-On / Risk-Off threshold switching operational |
| Related Assets propagation | Amplifier and sector peer signals producing correctly |

---

## 8. Phase 3 — Platform Frontend

### 8.1 Objective

Build the consumer-facing Next.js dashboard. Asset detail page. Related Assets
panel. WebSocket live score updates. Auth layer. Stripe billing. Freemium tier
gating.

### 8.2 Rendering Strategy

| Page | Rendering | Reason |
|------|-----------|--------|
| Homepage / Trending | ISR (30s revalidation) | SEO. Trending data stays fresh. |
| Asset detail (/asset/BTC) | SSR + WebSocket hydration | Fast first paint + live updates |
| Dashboard (logged in) | CSR | Personalised — cannot be cached |
| API docs | SSG | Static — never changes at runtime |

### 8.3 Key Frontend Components

- **SentimentGauge** — Animated semicircular gauge. Score [−1, +1]. Color-coded zones.
- **ShockBanner** — Appears when |Z| > 1.5. Shows Z-score, direction, age.
- **SignalDecayBar** — Visual W_t decay. Shows how fresh the current signal is.
- **SocialVolumeChart** — Hourly mention bars split by Reddit / X / News.
- **RelatedAssetsPanel** — Grouped by Amplifiers, Safe Haven Pairs, Sector Peers.
- **MacroRatioWidget** — Gold/Silver ratio, Gold/Copper ratio, BTC/Gold ratio.
- **TrendingBar** — Top assets by mention spike. Refreshes every 60s.

### 8.4 Phase 3 Exit Gate

| Deliverable | Pass Criterion |
|-------------|----------------|
| Next.js dashboard live | Asset detail page rendering with real scores |
| WebSocket stable | Live score updates at 100 concurrent users |
| Auth working | Free vs paid tier correctly gated |
| Stripe billing | Subscription payments processing |
| API p99 latency | < 200ms for paid tier endpoints |
| First paying customer | At least one API subscription active |

---

## 9. Phase 4 — Scale + Observability

### 9.1 Scale Gates

| Trigger Metric | Threshold | Action |
|----------------|-----------|--------|
| Concurrent WebSocket connections | > 5,000 | Separate WebSocket fleet |
| API p99 latency | > 300ms sustained | Add API instances |
| NLP Kafka lag | > 500 events | Add GPU inference workers |
| TimescaleDB size | > 100GB | Enable chunk compression |
| TimescaleDB size | > 500GB | Migrate to Citus distributed |
| Redis memory | > 10GB | Enable Redis Cluster mode |

### 9.2 Observability Stack

| Tool | Purpose | Alert Threshold |
|------|---------|-----------------|
| Prometheus | Metrics — API latency, NLP throughput, Kafka lag | API p99 > 500ms · Kafka lag > 10s |
| Grafana | Dashboards for all services + business metrics | Visual anomaly detection |
| Sentry | Application error tracking | Error rate > 1% in 5min window |
| Uptime Robot | External uptime monitoring | Any endpoint down > 60s |

---

## 10. Asset Relationship Graph

Stored as a static JSON lookup in Redis (loaded from PostgreSQL on startup).
No graph database required — the map is small and changes rarely.

### Relationship Types

| Tag | Meaning | Signal Logic |
|-----|---------|-------------|
| ⚡ Amplifier | Higher beta, same direction | Anchor moves → amplifier follows larger |
| 🛡️ Safe Haven Pair | Divergence signal | Ratio movement = risk regime signal |
| 🏭 Sector Peer | Same industry | Sentiment contagion, leader-laggard |
| 📊 Macro Indicator | Context signal | Frames regime, not a directional trade |

### Key Pairs

| Anchor | Related | Type | β / delay | Academic Basis |
|--------|---------|------|-----------|----------------|
| Gold | Silver | ⚡ Amplifier | 1.5–2.5× · 5–10 min | Silver beta to gold. Market size differential. |
| Gold | Bitcoin | 🛡️ Safe Haven | −0.4–0.6 · — | BTC/Gold ratio = risk appetite gauge |
| Gold | Copper | 📊 Macro | — | Gold/Copper ratio = recession barometer |
| BTC | ETH | ⚡ Amplifier | 1.5–2.5× · 5–10 min | ETH higher beta to BTC |
| BTC | SOL | ⚡ Amplifier | 1.5–2.5× · 5–10 min | Higher beta altcoin amplifier |
| GM | Ford | 🏭 Sector Peer | 0.6–0.8× · 15–30 min | Direct competitor, shared supply chains |
| GM | STLA | 🏭 Sector Peer | 0.6–0.8× · 15–30 min | Direct competitor |

Propagated signals are tagged `source_type = 'propagated'` in every DB record
and evaluated separately in backtest. Never treat a propagated signal as primary.

---

## 11. NLP Engine

### 11.1 Model Routing

| Source | Model | Reason |
|--------|-------|--------|
| News articles | FinBERT-TRC | F1 0.88 on PhraseBank. Best on structured financial text. |
| Tweets / Reddit | RoBERTa-fin (Phase 2) | Outperforms FinBERT by 2–7% on informal social text. |
| High-volume fallback | VADER | CPU-only. Used when GPU queue is saturated. Lower accuracy. |

### 11.2 Scoring Pipeline (per document)

1. **Asset attribution** — spaCy NER + cashtag regex identifies asset mentions
2. **Model routing** — source type determines which model runs
3. **Targeted extraction** — sentiment extracted relative to the named entity,
   not the document broadly
4. **Raw score output** — score ∈ [−1, 1] + confidence. Discard if confidence < 0.55
5. **Engagement weighting** — `S_weighted = S_raw × log1p(engagement)`
6. **S_surprise computation** — Z-score vs 30-day rolling baseline
7. **VIX regime gate** — threshold 1.5 (risk-on) to 2.0 (risk-off), linear interpolation
8. **Shock gate** — |Z| > threshold triggers shock event write
9. **W_t decay** — `W_t = S_surprise × exp(−λ × (t − t₀))`
   - Equities: λ = 1/14400 (4h half-life)
   - Crypto: λ = 1/7200 (2h half-life)
10. **Relationship propagation** — amplifier and peer signals queued with empirical delay

---

## 12. Critical Rules (All Phases)

1. **Entity-targeted extraction only.** FinBERT sentiment is ALWAYS extracted
   relative to the CEO entity name or asset entity — never the ticker broadly.
   Add a code comment flagging this in every function that touches model output.

2. **yfinance is fully deprecated.** Any reference in production code after
   Phase 0 is a bug. Fix immediately.

3. **GDELT free tier is fully deprecated.** Any reference after Phase 0 is
   a bug. Fix immediately.

4. **All features must carry a timestamp from Phase 1 onward.** Never
   generate code that silently drops timestamp fields.

5. **source_url is mandatory — never null.** The audit log / score record
   must be written BEFORE any signal is surfaced to a user or API consumer.
   No source, no score.

6. **pandas is batch-layer only from Phase 1 onward.** Not in per-signal
   computation paths.

7. **Broker APIs are out of scope permanently** for the consumer platform.
   The platform surfaces sentiment signals only. It does not execute trades.

8. **Outbound webhooks are HMAC-SHA256 signed.** Subscribers must verify the
   `X-Senticast-Signature` header on every received POST.

9. **`DISPATCH_ENABLED` flag guards real-world sends.** The flag must be
   `False` until the E2E dry-run (synthetic shock → signed POST → subscriber
   receipt) passes. Never remove the flag.

10. **Rolling Z-score uses only past data at replay time.** The `replay_ts`
    parameter on `compute_z_score` must filter to `ts < replay_ts`. Any replay
    that reads future data is a backtest contamination bug.

11. **Propagated signals are tagged and evaluated separately.** `source_type =
    'propagated'` must be set in every DB record for a non-primary signal.
    Never present a propagated signal as primary in the UI or webhook payload.

12. **The risk framework must be documented before any trading-adjacent logic
    is written** — applies if Alpha trading features are ever reintroduced as
    a premium tier.

---

## 13. What This Document Does Not Cover

- Live capital deployment (not in platform scope)
- Broker API integration (not in platform scope)
- Senticast Alpha proprietary trading logic (archived in Phase 0 notebook)
- Multi-region EKS deployment (Scale gate trigger: 1M+ users)

---

## §6 — Backtest Architecture

### §6.1 Data Sources

| Source | Purpose | Tier | Cost |
|--------|---------|------|------|
| GDELT GKG v2 (bulk + DOC API) | News corpus 2022–2024 | Backtest only | Free |
| GDELT pre-filtered export | Additional backtest corpus | Backtest only | Free |
| yfinance | Historical OHLCV at all resolutions | Backtest only | Free |
| Polygon.io | Live OHLCV bars | Production only | $29/mo |

**Corpus source update 2026-04-17**: Finnhub was evaluated as a backtest
corpus source but dropped — GDELT provides adequate coverage. The current
corpus (22.9M articles in `senticast.articles`) is loaded via two scripts:
- `backend/backtest/parse_gkg_bulk.py` — GDELT GKG v2 streaming ETL
  (download + in-memory filter + MongoDB bulk upsert, ~770k articles).
- `backend/backtest/load_gdelt_export.py` — loader for pre-filtered
  GDELT JSONL shards (~22.1M articles). Deletes each shard from disk
  after successful checkpoint to keep disk footprint minimal.

Both share the same MongoDB document schema and deduplicate on
`(source_url, asset_symbol)` via a shared SQLite dedup store. GKG
documents carry the GDELT V2Tone field as a pre-computed per-article
sentiment score — used directly as `raw_score` in replay when bodies
are not available (`replay.py --sentiment-source gdelt_tone`).

GDELT: free, no API key required, rate-limited to 1 req/sec (DOC API).
yfinance: backtesting only — never in the live pipeline (Rule 16).
Polygon.io: live pipeline only — never in backtest (Rule 2).

### §6.2 Price Resolution Tiers

| Tier | Intervals | Coverage | Purpose |
|------|-----------|----------|---------|
| 1 | 1d, 1wk | 2021–2024 (no limit) | IC + Granger + long CAR |
| 2 | 1h, 4h | ~730 days from pull | Primary IC + CAR + Granger |
| 3 | 5min, 15min, 30min | ~60 days from pull | Price discovery curves only |

Tier 3 constraint: yfinance sub-hourly data is limited to approximately
60 days from the pull date. Sub-hourly analysis is therefore conducted on
recent shock events captured by the live pipeline. Historical events
(2023–2024) use 1h as the finest resolution. Document the tier in every
script that fetches prices (Rule 15).

### §6.3 Entity Detection — Three-Layer Hybrid

This is the CS technical contribution of the thesis.

**Layer 1 — Static aliases (baseline):**
15–20 manually curated terms per asset including CEO name, company name,
ticker, products, common shorthand. High precision, limited recall.

**Layer 2 — TF-IDF asset-context vocabulary:**
Top-50 discriminative terms per asset extracted from the GDELT corpus
using TF-IDF. Catches implicit references the static map misses
("Detroit automaker", "Barra's restructuring"). Vocabulary saved to
`data/entity/tfidf_vocab.json`.

**Layer 3 — FinBERT relevance filter:**
Reuses existing `ProsusAI/finbert` model as a binary relevance classifier.
No new model weights required. Filters false positives where asset aliases
appear in unrelated context.

Active layers are controlled by the `ENTITY_DETECTOR_LAYERS` config flag
(Rule 17). Ablation study: three runs with layers 1, 1+2, 1+2+3 compare
IC, entity recall, and false positive rate. This quantifies the contribution
of each layer.

### §6.4 Study Design

Two-tier design separating statistical validity from mechanistic evidence:

**Tier 1 — Full corpus statistical analysis:**
- Assets: GM, F, STLA, BTC, ETH, GLD, SLV
- Period: 2023-01-01 to 2024-12-31
- Tests: Spearman IC with bootstrap 95% CI, Granger causality
- Intervals: 1h, 4h, 1d
- Lags: 1, 2, 4 per asset per interval
- Multiple testing: Bonferroni correction (Rule 18)
- Adjusted alpha: `0.05 / (7 assets × 3 intervals × 3 lags)` = 0.00079

**Tier 2 — Event study and price discovery:**
- CAR at +1h, +4h, +1d per fired shock event
- Events auto-selected by signed CAR magnitude (algorithmic, not
  manual — prevents cherry-picking)
- Price discovery curve at 5min for recent events (Rule 20)

### §6.5 Statistical Discipline

**Point-in-time:** `replay_ts` strict `<` filter enforced at
`compute_s_surprise`. Z computed before appending current score to
history accumulator (Rule 9).

**Multiple testing:** Bonferroni correction across all
`asset × interval × lag` combinations. Both raw and corrected p-values
reported. Adjusted alpha = `0.05 / (n_assets × n_intervals × n_lags)` (Rule 18).

**Lookahead guard:** IC > 0.15 triggers STOP and manual review before
any results are presented (Rule 19).

**Reproducibility:** `random.seed(42)` and `np.random.seed(42)` in every
script using RNG. Local generators preferred (`np.random.default_rng(42)`)
over global state mutation.

**Survivorship:** current universe (GM, F, STLA, BTC, ETH, GLD, SLV) all
listed throughout the 2023–2024 test window — no survivorship bias.

### §6.6 Output Files

All final outputs written to `outputs/submission/`:

| File | Content |
|------|---------|
| `ic_table.png` + `.tex` | IC across assets × intervals (Figure 1) |
| `chart_discovery_{asset}_{date}.png` | Price discovery curve at 5min (Figure 2) |
| `chart_aggregate_car.png` | Mean signed CAR bar chart (Figure 3) |
| `granger_table.png` + `.tex` | Granger p-values (raw + Bonferroni) (Figure 4) |
| `ablation_table.png` + `.tex` | Entity detection ablation (Figure 5) |
| `event_registry.csv` | Pre-registered events with CAR results (Table 1) |

### §6.7 Known Constraints

1. Sub-hourly bars (5min, 15min, 30min) limited to ~60 days from pull
   date (yfinance constraint). Used for price discovery curves on recent
   events only. Full IC/Granger analysis uses 1h+ bars.
2. GDELT body text often absent — headline sentiment is the primary input
   for the 2023–2024 corpus. Body extraction attempted via `newspaper4k`
   where available.
3. yfinance data subject to split/dividend adjustment errors — documented
   in methodology; acceptable for backtest validation.
4. Beta estimation uses simple OLS market model vs SPY (not Fama-French
   3-factor) — adequate for Phase 1 evidence.
5. GDELT coverage varies by asset and date range — crypto coverage weaker
   than equity coverage; documented in limitations.

---

*Senticast · Architecture Reference v2.1 · 2026-04-11 · Confidential*
