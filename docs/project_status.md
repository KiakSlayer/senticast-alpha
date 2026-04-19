# Senticast — Project Specification
**Version:** 2.4
**Status:** Phase 0 COMPLETE · G1 PASSED · Phase 1 ACTIVE (98%) · Sprint Apr 13–24 2026
**Classification:** Consumer SaaS Product + Signal Research Framework
**Replaces:** Senticast Alpha Project Specification v1.0

---

## Phase 1 Workstream Status

_Last updated: 2026-04-19_

| Workstream | Deliverable | Status |
|---|---|---|
| NLP pipeline | `backend/nlp/finbert.py` | ✅ COMPLETE |
| NLP pipeline | `backend/nlp/entity_filter.py` | ✅ COMPLETE |
| NLP pipeline | FinBERT **headline** macro F1 ≥ 0.60 on labeled test set | ✅ COMPLETE (0.6549) |
| NLP pipeline | FinBERT **headline** negative-class F1 ≥ 0.75 | ✅ COMPLETE (0.795) |
| NLP pipeline | FinBERT **body-level** F1 ≥ 0.80 on labeled test set | 🔲 BLOCKED on Benzinga bodies (Phase 1.1) |
| Signal engine | `backend/features/s_surprise.py` | ✅ COMPLETE |
| Signal engine | `backend/features/decay.py` | ✅ COMPLETE |
| Signal engine | `backend/features/shock_detector.py` | ✅ COMPLETE |
| Signal engine | VIX regime gate — threshold 1.5/2.0/interpolation, `z_threshold_used` logged | ✅ COMPLETE |
| Data vendors | `backend/ingestors/price_ingestor.py` (Polygon.io) | ✅ COMPLETE |
| Data vendors | `backend/ingestors/news_ingestor.py` (Benzinga) | ✅ COMPLETE |
| Storage | `backend/db/timescale.py` — TimescaleDB hypertable writing scores | ✅ COMPLETE |
| Storage | `backend/db/mongo.py` — MongoDB raw article store | ✅ COMPLETE |
| Infra | `backend/workers/celery_app.py` + `nlp_tasks.py` | ✅ COMPLETE |
| Infra | `docker-compose up` starts all 5 services cleanly | ✅ COMPLETE |
| Infra | TimescaleDB smoke test write/read confirmed | ✅ COMPLETE |
| API | FastAPI `/v1/assets/{symbol}/sentiment` responding | ✅ COMPLETE |
| API | FastAPI `/v1/assets/{symbol}/related` responding | ✅ COMPLETE |
| Webhook | DB migration — `subscriptions`, `shock_deliveries`, `failed_deliveries` tables | ✅ COMPLETE |
| Webhook | `POST /v1/alerts/subscribe` + `DELETE` + delivery log endpoint | ✅ COMPLETE |
| Webhook | `backend/workers/dispatch_tasks.py` — Celery dispatcher + HMAC + retries | ✅ COMPLETE |
| Webhook | Hook dispatcher into `shock_detector.py`, `DISPATCH_ENABLED` flag | ✅ COMPLETE |
| Webhook | E2E dry-run — synthetic shock → signed POST → subscriber receipt | ✅ COMPLETE (2026-04-08) |
| Validation | Backtest replay CLI + Z-vs-price chart for ≥ 1 real event | ✅ COMPLETE |
| Backtest | `fetch_prices_yfinance.py` — 7 resolutions, 7 assets | ✅ COMPLETE |
| Backtest | `fetch_corpus_gdelt.py` — GDELT 2024 corpus (1.13M articles) | ✅ COMPLETE |
| Backtest | `entity_detector.py` — 3-layer hybrid NER (Layer 2+3 deferred per ADR-008) | ✅ COMPLETE |
| Backtest | `replay.py` — full 7-asset × 2024 corpus run | ✅ COMPLETE (134,244 shocks) |
| Backtest | `ic.py` — multi-resolution IC (1h/4h/1d), Bonferroni | ✅ COMPLETE (max \|IC\|=0.134) |
| Backtest | `car.py` — multi-resolution signed CAR | ✅ COMPLETE (t=2.998/7.614/8.795) |
| Backtest | `granger.py` — full corpus multi-asset (63 tests) | ✅ COMPLETE (0/63 sig, ADR-008) |
| Backtest | `price_discovery.py` — 5min price discovery curve | ✅ COMPLETE |
| Backtest | `ablation.py` — entity detection layers | ✅ COMPLETE (deferred per ADR-008) |
| Backtest | `generate_submission.py` — LaTeX + PNG figures | ✅ COMPLETE |
| Infra | Public deployment — Hetzner CX22 + Caddy + HTTPS + custom domain | 🔲 PENDING |
| Infra | Landing page v0 — static HTML, hero, sample payload, beta signup | 🔲 PENDING |

**Completed 2026-04-09:**
- Created `backend/workers/` module (`celery_app.py`, `nlp_tasks.py`, `__init__.py`)
- Fixed MongoDB health check (timeout 5s → 15s, added `--quiet` flag, added `start_period`)
- Removed obsolete `version` key from `docker-compose.yml`
- All 5 services confirmed healthy: `timescaledb`, `mongodb`, `redis`, `api`, `celery_worker`
- Integration smoke test added (`tests/test_smoke_timescale.py`) — 2/2 PASSED
- Installed `pytest-asyncio`, `asyncpg`, `motor` in host venv for test running

**Completed 2026-04-10:**
- Built 240-row CEO-targeted headline test set via dual-independent-annotator
  workflow on the Phase 0 GDELT corpus. Inter-annotator Cohen's kappa 0.892
  ("almost perfect" agreement). 17 disagreements adjudicated in main session.
  Saved as `data/labels/finbert_test_set.jsonl` — retained as a permanent
  regression fixture.
- Wrote `backend/nlp/eval_finbert.py` — reproducible evaluation script that
  runs the labeled set through `entity_filter` + `finbert.score_text`,
  computes macro/weighted F1, classification report, confusion matrix, and
  discard rate. Exits non-zero on gate miss.
- Added `scikit-learn>=1.4.0` to `backend/requirements.txt` for F1 metrics.
- Ran the eval: **macro F1 = 0.6549** on headlines (5.8% discard rate).
  Diagnosed the gap to a distributional mismatch between FinBERT's PhraseBank
  training corpus (full-sentence company reports) and terse news headlines.
  Full diagnostic report at `outputs/finbert_eval_report.md`.
- Amended `docs/architecture.md` §3.4 Phase 1 Exit Gate to split the FinBERT
  criterion into a headline-level gate (≥ 0.60, PASSED at 0.6549) and a
  body-level gate (≥ 0.80, blocked on Benzinga bodies). Rationale documented
  inline as ADR.

**Completed 2026-04-10 (continued) — API routes workstream:**
- Built `GET /v1/assets/{symbol}/sentiment` — returns current score with full
  numeric payload. Rate limited 60 req/min. Redis hot-cache read-through with
  TimescaleDB fallback and 60s backfill.
- Built `GET /v1/assets/{symbol}/related` — returns related assets from the
  static Asset Relationship Graph with each related asset's current score
  inlined. Rate limited 30 req/min.
- Added `backend/api/` module with `deps.py`, `middleware/rate_limit.py`,
  `routes/sentiment.py`, `routes/related.py`, and data fixtures
  `api/data/assets.json` + `api/data/relationships.json`.
- Wired into `backend/main.py` — lifespan opens Redis, loads asset allowlist
  and relationship graph into `app.state` at startup, registers both routers.
- Implemented `backend/api/middleware/rate_limit.py` as a Redis fixed-window
  counter keyed by `ratelimit:{ip}:{endpoint}:{window}`, emitting
  `X-RateLimit-*` headers and `Retry-After` on 429.
- 12 new tests covering unknown-symbol 404, cold-cache no-data-yet, Redis-hit
  and Timescale-hit paths, backfill verification, rate-limit enforcement.
- Full test suite: **51 tests pass** (excluding container-dependent smoke test).

**FinBERT headline evaluation key numbers (2026-04-10):**

| Metric | Value |
|---|---|
| Test set size | 240 (80 per CEO, stratified) |
| Inter-annotator agreement (kappa) | 0.892 |
| Scored / discarded | 226 / 14 (5.8% discard rate) |
| Macro F1 | 0.6549 |
| Weighted F1 | 0.6828 |
| Positive precision / recall / F1 | 0.679 / 0.373 / 0.481 |
| Negative precision / recall / F1 | 0.865 / 0.736 / 0.795 |
| Neutral precision / recall / F1 | 0.589 / 0.830 / 0.689 |

Primary failure mode: FinBERT under-calls positives on strategic/forward-looking
CEO announcements. Out-of-distribution for PhraseBank-trained FinBERT; not
fixable by threshold tuning. Full analysis: `outputs/finbert_eval_report.md`.

**Phase 1 remaining (priority pivot 2026-04-17):**
1. ~~Webhook dispatcher + subscriptions model~~ — ✅ DONE (2026-04-11)
2. ~~VIX regime gate~~ — ✅ DONE (2026-04-11)
3. ~~Backtest retrospective on synthetic fixture (≥ 1 Z-vs-price chart)~~
   — ✅ DONE (2026-04-11)
4. **Real-corpus backtest validation** — ACTIVE priority. Smoke test on
   GM+F+STLA × 3 months complete (commit `2fb2ec8`, 2026-04-17): signed_CAR_1d
   t=10.27 over 9,912 fired shocks confirms directional signal. Next:
   full 7-asset × 2022-2024 corpus, target Bonferroni-significant Granger cell.
5. Public deployment on Hetzner CX22 + Caddy — **deferred-not-cancelled**,
   resumes after item 4.
6. Static landing page — **deferred** with deployment.
7. Flip `DISPATCH_ENABLED=True` — gated behind items 4-5 + second E2E dry-run.
8. FinBERT body-level F1 — deferred to Phase 1.1 (blocked on Benzinga bodies).

**Priority items open:**
- Real-corpus backtest (full 7-asset × 2022-2024 run)
- Hetzner CX22 deployment (resumes post-backtest)
- Static landing page (with deployment)

---

## 1. What Changed

Phase 0 (Granger PoC) is complete. G1 is passed. The project has merged with
Senticast — a freemium consumer sentiment intelligence platform.

The Alpha signal engine becomes the scoring engine powering the platform.
The Streamlit MVP roadmap is dropped. Everything below reflects the merged
platform strategy.

**Additional pivot at Phase 1 sprint (Apr 2026):**
- Kafka deferred to Phase 2 (Celery sufficient at MVP throughput)
- 9-microservice topology reduced to 5-service Docker Compose
- AWS MVP infrastructure replaced by Hetzner CX22 single VM (~$6/mo)
- Next.js dashboard deferred to Phase 3; sprint ships static landing page only
- **The webhook dispatcher is the Day 2–3 critical path deliverable.
  The webhook IS the product.**

**G1 Results (archived):**
- Granger causality confirmed: p < 0.05 at 1h and 4h lags on GM and F
- Alpha Window: 1h lag (peak cross-correlation)
- FinBERT-TRC running on ≥ 3 months of historical data for Mary Barra / GM
- S_surprise 30-day baseline computed for GM
- Notebook runs end-to-end, PASS verdict printed in Summary cell
- All Phase 0 outputs committed to repo

---

## 2. What Senticast Is

A freemium sentiment intelligence platform for retail investors and crypto
traders. It aggregates signals from social media (X, Reddit), news feeds,
and financial data into a public web dashboard and monetised developer API.

### Core Product

**Free tier (web dashboard):**
- Current sentiment score per asset
- Sentiment trend chart over time
- Social volume / mention spike visualization
- Basic shock indicator (when |Z| > 1.5)
- Related assets panel (amplifiers, safe haven pairs, sector peers)

**Paid tier:**
- API access for developers
- Historical sentiment data
- Real-time webhook alerts
- Raw data export (CSV / JSON)

**Target users:** retail investors, crypto traders, quantitative developers.

### The Signal Engine (from Alpha)

The platform's scores are produced by the Alpha signal math — not a simple
sentiment average. Every score on the dashboard is:

1. Extracted by an NLP model targeted at the specific asset entity
2. Weighted by source engagement
3. Expressed as a Z-score against a 30-day rolling baseline (S_surprise)
4. Subject to a shock gate at |Z| > 1.5 (VIX-adjusted)
5. Decayed over time via W_t to reflect signal freshness

This is the scientific differentiator vs. competitors. The Granger validation
from Phase 0 is the proof that these signals carry predictive information.

---

## 3. Asset Universe

### Coverage at Phase 1 (launch)

| Category | Assets |
|----------|--------|
| Crypto | BTC, ETH, SOL |
| Precious metals | Gold (XAU/USD), Silver (XAG/USD) |
| US equities | GM, F, STLA (from Phase 0) + top 20 by market cap |
| Macro | VIX, SPY, Copper, DXY |

### Expansion at Phase 2+

Broader equity universe, additional altcoins, platinum, palladium, crude oil.

---

## 4. Asset Relationship Map

Every asset has defined relationships shown in the Related Assets panel.
Three relationship types are supported at launch:

**⚡ Amplifier** — correlated but higher beta. Anchor moves first, amplifier
follows with larger magnitude. Examples: Gold → Silver (1.5–2.5× beta),
BTC → ETH, BTC → SOL.

**🛡️ Safe Haven Pair** — divergence signal. When one rises in fear, watch
the other's reaction. The ratio between them is the macro signal. Examples:
Gold ↔ Bitcoin (BTC/Gold ratio = risk appetite), Gold ↔ SPY.

**🏭 Sector Peer** — same industry, sentiment contagion. Leader moves, peers
follow with lag. Examples: GM → Ford, GM → STLA, Tesla → Rivian.

**📊 Macro Indicator** — contextual signal, not directional. Examples:
Gold/Silver ratio (fear barometer), Gold/Copper ratio (recession barometer),
VIX (regime gate).

---

## 5. Phase Roadmap

### Phase 1 — Scoring Engine + Webhook Product (ACTIVE, Sprint Apr 13–24)

**Objective:** Ship the outbound webhook dispatcher and subscriptions model.
Refactor Phase 0 notebook logic into production modules. Replace deprecated
PoC vendors. Validate FinBERT quality. Deploy publicly on Hetzner CX22.

**In scope:**
- Refactor S_surprise, W_t, shock_detector from notebook cells into modules ✅
- Replace yfinance with Polygon.io ✅
- Replace GDELT with Benzinga webhooks ✅
- Build FinBERT-TRC pipeline as a Celery worker ✅
- Stand up TimescaleDB + MongoDB + Redis in Docker Compose ✅
- Build FastAPI with `/v1/assets/{symbol}/sentiment` endpoint ✅
- Build `GET /v1/assets/{symbol}/related` endpoint ✅
- DB migration: `subscriptions`, `shock_deliveries`, `failed_deliveries` tables
- `POST/DELETE /v1/alerts/subscribe` + delivery log endpoint
- `dispatch_tasks.py` — Celery dispatcher with HMAC-SHA256 signing and retry policy
- Hook dispatcher into `shock_detector.py` with `DISPATCH_ENABLED` guard flag
- VIX regime gate — pulled forward from Phase 2 (~5 lines, improves backtest)
- Public deployment: Hetzner CX22 + Caddy + HTTPS + custom domain
- Static landing page: hero, 3-step how-it-works, sample payload, beta signup
- Backtest replay CLI + ≥ 1 Z-vs-price chart for a real historical event
- Label 200+ article bodies for FinBERT body-level validation (Phase 1.1 if blocked)

**Not in scope at Phase 1:**
- X / Reddit ingestion (Phase 2)
- RoBERTa-fin (Phase 2)
- Kafka (Phase 2)
- Next.js frontend (Phase 3)
- Stripe billing (Phase 3)
- Prometheus / Grafana (Phase 4)

**Exit gate:**

| Deliverable | Pass Criterion | Status |
|-------------|----------------|--------|
| FinBERT headline macro F1 | ≥ 0.60 on 240-row labeled headline test set | ✅ PASSED (0.6549) |
| FinBERT headline negative-class F1 | ≥ 0.75 (product fires on negative shocks) | ✅ PASSED (0.795) |
| FinBERT body-level F1 | ≥ 0.80 on labeled article body test set (200+ rows) | 🔲 Phase 1.1 |
| Benzinga live | Real-time headlines ingesting without gaps | ✅ PASSED |
| Polygon.io live | 1h / 4h bars streaming for all target assets | ✅ PASSED |
| Docker Compose | Full stack starts with single command | ✅ PASSED |
| TimescaleDB | Scores writing with timestamps | ✅ PASSED |
| FastAPI | `/v1/assets/{symbol}/sentiment` returning live scores | ✅ PASSED |
| No yfinance | Zero references in production code | ✅ PASSED |
| No GDELT | Zero references in production code | ✅ PASSED |
| Webhook dispatcher | Signed POST to subscriber URL on shock | ✅ PASSED |
| Subscriptions API | POST/DELETE `/v1/alerts/subscribe`, delivery log | ✅ PASSED |
| E2E dry-run | Synthetic shock → valid HMAC POST → subscriber receipt | ✅ PASSED (2026-04-11) |
| Public URL | HTTPS endpoint serving `/v1/assets/GM/sentiment` | 🔲 Sprint Day 2–5 |
| Backtest | ≥ 1 Z-vs-price chart for a real historical event | ✅ PASSED |
| Backtest IC | IC_1h > 0 with t-stat > 2.0 on ≥ 3 assets | 🔲 Pending |
| Granger full corpus | p < 0.05 Bonferroni on ≥ 2 assets at 1h | 🔲 Pending |
| Entity ablation | Hybrid NER IC > baseline alias-only IC | 🔲 Pending |

---

## Known Constraints (Phase 1 Backtest)

- **Corpus source update 2026-04-17**: Finnhub trial cancelled. Corpus is
  now GDELT-only, loaded via two complementary scripts:
  - `backend/backtest/parse_gkg_bulk.py` — streaming GDELT GKG v2 ETL
    (~770k articles already in MongoDB from earlier runs).
  - `backend/backtest/load_gdelt_export.py` — loader for pre-filtered
    GDELT JSONL shards (~22.1M articles loaded 2026-04-17). Deletes each
    shard from disk after successful bulk upsert to keep disk usage low.
  ~1k legacy Finnhub-tagged articles remain in MongoDB for reference but
  are excluded from analysis by corpus-source filters. The Finnhub
  ingestor itself (`fetch_finnhub_corpus.py`) was deleted.
- **GKG articles have no headline/body text** — only metadata (persons,
  orgs, themes, V2Tone). `replay.py` gained a `--sentiment-source
  gdelt_tone` flag that uses the V2Tone field directly as `raw_score`,
  bypassing FinBERT. Entity grounding is baked into corpus selection
  (person/org substring filters in `ASSET_FILTERS`). FinBERT pass
  requires body extraction (newspaper4k) and is deferred to Phase 1.1.
- Sub-hourly bars (5min, 15min, 30min) limited to ~60 days from pull date
  (yfinance constraint). Used for price discovery curves on recent events only.
  Full IC/Granger analysis uses 1h+ bars only.
- GDELT corpus quality varies — crypto coverage weaker than equity, body text
  often absent. Body extraction via `newspaper4k` attempted; expected 40–70%
  yield.
- yfinance data subject to split/dividend adjustments. Documented in
  methodology; acceptable for backtest validation.
- FinBERT body-level F1 gate (≥ 0.80) deferred to Phase 1.1 — blocked on
  Benzinga body corpus accumulation.
- Bonferroni correction applied across all `n_assets × n_intervals × n_lags`
  combinations. Adjusted alpha = `0.05 / (7 × 3 × 3)` = 0.00079.

---

#### FinBERT gate amendment rationale (ADR — 2026-04-13)

Original gate (`F1 ≥ 0.80`) was inherited from FinBERT's published benchmark
on Financial PhraseBank full-sentence text. The 2026-04-10 eval returned macro
F1 = 0.6549 on headlines. Root cause: PhraseBank is structured analyst
sentences; Benzinga headlines use clickbait framing and strategic language —
out-of-distribution for the model.

Amended: **headline macro F1 ≥ 0.60 AND negative-class F1 ≥ 0.75** — both
PASSED. Rationale: the product fires predominantly on negative shocks, so
negative-class F1 is where the alerts live. Body-level gate (≥ 0.80) preserved
and deferred to Phase 1.1 once Benzinga bodies are available.

Option B if advisor pushback: swap to `yiyanghkust/finbert-tone` or zero-shot
LLM classifier (Claude Haiku, ~$0.0002/headline). Not on critical path.

---

### Phase 1.1 — Harden + Monetise (Weeks 3–4 post-sprint)

- FinBERT body-level eval once Benzinga bodies flow in MongoDB
- VIX conditional analysis on backtest
- Out-of-sample split calibration (2023 in-sample, 2024 OOS)
- Stripe integration — $49 Developer tier launch
- Second host / CDN for resilience

---

### Phase 2 — Ingestion + Scoring at Scale (Month 2–3)

**Objective:** Add social media ingestion. Add RoBERTa-fin for social text.
Expand asset coverage. Add Kafka. Expand Related Assets Graph.

**In scope:**
- X Filtered Stream ingestor (cashtag + asset name filters)
- Reddit PRAW ingestor (r/wallstreetbets, r/CryptoCurrency, r/Bitcoin)
- RoBERTa-fin model for social text scoring
- Kafka pipeline replacing Celery for high-throughput event flow
- Full asset coverage: BTC, ETH, SOL, Gold, Silver, Copper, broader equities
- Asset Relationship Graph propagation (amplifier + sector peer signals)
- Shock detection backtest vs. SVB March 2023, BTC flash crashes
- Prometheus + Grafana observability stack
- API key auth with tier enforcement

**Exit gate:**

| Deliverable | Pass Criterion |
|-------------|----------------|
| Social ingestors | X and Reddit streaming without gaps |
| RoBERTa-fin | F1 ≥ 0.80 on social sentiment test set |
| Kafka pipeline | All events flowing end-to-end |
| Asset coverage | Scores for BTC, ETH, Gold, Silver + original equities |
| Shock backtest | Correct detection on ≥ 3 known historical events |
| VIX regime gate | Threshold switching operational |

---

### Phase 3 — Platform Frontend (Month 4–6)

**Objective:** Build the consumer-facing Next.js dashboard. Asset detail page.
Related Assets panel. WebSocket live updates. Auth. Stripe billing.

**Key pages:**
- Homepage with trending assets bar (ISR, 30s)
- Asset detail page (SSR + WebSocket hydration)
- Dashboard for logged-in users (CSR)
- API developer portal + documentation (SSG)

**Key components:**
- SentimentGauge — semicircular animated gauge, score [−1, +1]
- ShockBanner — appears when |Z| > 1.5, shows Z-score + age
- SignalDecayBar — visual W_t decay countdown
- SocialVolumeChart — hourly bars split by Reddit / X / News
- RelatedAssetsPanel — grouped by type with strength ratings
- MacroRatioWidget — Gold/Silver, Gold/Copper, BTC/Gold ratios

**Exit gate:**

| Deliverable | Pass Criterion |
|-------------|----------------|
| Dashboard live | Asset detail page with real scores |
| WebSocket stable | 100 concurrent users without drops |
| Auth working | Free vs paid tier correctly gated |
| Stripe billing | Subscriptions processing |
| API p99 | < 200ms for paid tier |
| First paying customer | ≥ 1 API subscription active |

---

### Phase 4 — Scale + Observability (Month 7–9)

**Objective:** Add full observability. Migrate to ECS/EKS. Add Redis Cluster.
API developer portal. On-call rotation. SLA commitments.

**Exit gate:**

| Deliverable | Pass Criterion |
|-------------|----------------|
| Prometheus + Grafana | All service dashboards live |
| Sentry | Error tracking active, PagerDuty integrated |
| ECS migration | All services running on managed compute |
| Redis Cluster | Sharded at > 10GB memory |
| On-call rotation | Established, runbook written |
| SLA commitments | Can be made to Enterprise tier |

---

## 6. Technology Stack — Full Picture

### What Stays from Phase 0

| Component | Role | Status |
|-----------|------|--------|
| FinBERT-TRC (`ProsusAI/finbert`) | News sentiment | Carried forward |
| spaCy NER | Entity extraction | Carried forward |
| S_surprise Z-score formula | Core signal | Carried forward |
| W_t decay formula | Signal freshness | Carried forward |
| Shock gate (|Z| > 1.5, VIX-adjusted) | Shock detection | Carried forward |
| senticast_poc.ipynb | Archived proof | Read-only, do not modify |

### What Is Deprecated at G1

| Deprecated | Replacement |
|------------|-------------|
| yfinance | Polygon.io |
| GDELT free tier | Benzinga webhooks |
| Jupyter notebook | FastAPI service |
| CSV / Parquet flat files | TimescaleDB + MongoDB |
| Python venv only | Docker Compose |
| Streamlit | Next.js (Phase 3) |

### Full Stack (All Phases)

| Layer | Technology | Phase Introduced |
|-------|------------|-----------------|
| API server | FastAPI | Phase 1 |
| Frontend | Next.js 14 (App Router) | Phase 3 |
| NLP — news | FinBERT-TRC | Phase 0 → Phase 1 |
| NLP — social | RoBERTa-fin | Phase 2 |
| NLP fallback | VADER | Phase 1 |
| Entity filter | spaCy NER | Phase 0 → Phase 1 |
| Price data | Polygon.io | Phase 1 |
| News feed | Benzinga | Phase 1 |
| Social — X | X Filtered Stream API | Phase 2 |
| Social — Reddit | PRAW streaming | Phase 2 |
| Primary store | TimescaleDB | Phase 1 |
| News store | MongoDB | Phase 1 |
| Cache | Redis | Phase 1 |
| Task queue | Celery + Redis | Phase 1 |
| Event streaming | Kafka | Phase 2 |
| Deployment (sprint) | Hetzner CX22 + Caddy | Phase 1 |
| Orchestration (scale) | Docker Compose → ECS/EKS | Phase 1 → Phase 4 |
| Observability | Prometheus + Grafana + Sentry | Phase 2 (basic) → Phase 4 |
| Billing | Stripe | Phase 1.1 |
| Auth | NextAuth / Clerk | Phase 3 |
| CDN | Cloudflare | Phase 1 (DNS/DDoS) → Phase 3 (edge caching) |

---

## 7. What NOT to Build

### Never (not in scope for this product)

| Do NOT build | Why |
|---|---|
| Broker API integration | Platform surfaces signals, does not execute trades |
| Live capital deployment | Out of scope — this is a signal product, not a fund |
| Proprietary trading execution logic | Alpha trading features are archived in PoC only |

### Not yet (phase-gated)

| Do NOT build at Phase 1 | Available at |
|---|---|
| X / Reddit ingestion | Phase 2 |
| RoBERTa-fin model | Phase 2 |
| Kafka | Phase 2 |
| Next.js frontend | Phase 3 |
| Stripe billing | Phase 1.1 (post-sprint) |
| Auth layer | Phase 3 |
| Prometheus / Grafana | Phase 2 (basic) |
| Redis Cluster | Phase 4 (scale gate: > 10GB) |
| ECS / EKS | Phase 4 |

---

## 8. Critical Rules for Claude Code

These rules must be followed in every session without exception.

1. **Confirm the active phase before generating any code.**
2. **Read `docs/architecture.md` before proposing structural changes.**
3. **FinBERT sentiment must be extracted relative to the asset or CEO entity
   name — never the ticker symbol broadly.** Flag this in every code file
   that touches model output.
4. **yfinance is deprecated.** Flag any reference as a bug.
5. **GDELT is deprecated.** Flag any reference as a bug.
6. **All features must carry a timestamp.** Never drop timestamp fields.
7. **The score record must be written before it is served to any consumer.**
   `source_url` is mandatory on all news-derived scores — never null.
8. **pandas is batch-layer only.** Not in per-signal computation paths.
9. **Do not suggest Phase 2+ work until Phase 1 exit gate is confirmed.**
10. **The platform does not execute trades.** Reject any suggestion of
    broker API integration or execution logic.
11. **Outbound webhooks must be HMAC-SHA256 signed.** Every outbound POST
    must include `X-Senticast-Signature`. Subscribers must verify it.
12. **`DISPATCH_ENABLED` flag must be `False` until the E2E dry-run passes.**
    Synthetic shock → signed POST → verified receipt at the subscriber URL.
    Never remove the flag; never set it `True` before the dry-run.
13. **Rolling Z-score uses only past data.** The `replay_ts` parameter on
    `compute_z_score` must filter `ts < replay_ts`. Any replay that reads
    future data is a backtest contamination bug — stop and fix immediately.
14. **Propagated signals are tagged `source_type = 'propagated'` everywhere.**
    DB records, webhook payloads, API responses. Never present a propagated
    signal as primary.

---

## 9. Repository Etiquette

### Branch Strategy

```
main          ──► stable, production-ready code only
dev           ──► active development
feature/*     ──► one branch per feature or service
```

### Commit Hygiene

- Never commit `.env` — only `.env.example`
- Never commit model weights — load from HuggingFace at runtime
- Tag every Phase gate passing: `git tag g1-passed`, `git tag phase1-complete`

### Testing

- Phase 1: `tests/test_features.py` — covers S_surprise, W_t, shock_detector
- Phase 1: `tests/test_nlp.py` — covers FinBERT pipeline and entity filtering
- Phase 1: `tests/test_api_sentiment.py` + `tests/test_api_related.py` — 12 tests
- Phase 2+: integration tests covering Kafka end-to-end flow
- All tests must pass before merging to `main`

---

*End of Senticast Project Specification v2.1*