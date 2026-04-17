# CLAUDE.md

This file provides guidance to Claude Code when working with this repository.

---

## Session Startup

**Run `/start-session` at the beginning of every session before writing any
code.** This loads project context, confirms the active phase, and locks in
today's target work.

Run `/granger-check` before generating any infrastructure, ML, or API code to
confirm the gate conditions are still satisfied.

---

## Project Status — What Changed

**Phase 0 is COMPLETE. G1 is PASSED.**

- Granger causality confirmed: p < 0.05 at 1h and 4h lags on GM + F
- Alpha Window identified at 1h lag
- FinBERT-TRC CEO-targeted scores computed for >= 3 months of data
- S_surprise 30-day baseline computed for GM (Mary Barra)
- Notebook runs end-to-end, no errors
- PASS verdict printed in Summary cell

**The project has merged with Senticast — a freemium consumer sentiment
intelligence platform.** The Alpha signal engine (S_surprise, W_t, shock
detection, CEO NLP) becomes the scoring engine powering the platform.
The old Streamlit MVP target is dropped. The platform is now the target.

**Phase 1 is 90% complete. Priority pivot on 2026-04-17: prove the signal
is statistically valuable on the real corpus before shipping production.**

Already shipped (v2.1, Apr 11) — dispatcher + subscriptions + VIX gate are
code-complete with `DISPATCH_ENABLED=False` guard in place. Not flipped to
live until the backtest validates the signal.

Five items remain. In priority order:

1. **Real-corpus backtest validation** — run `replay.py` → `ic.py` →
   `granger.py` → `car.py` → `generate_submission.py` against the 22.9M
   GDELT article corpus for the 7-asset universe. Produce a submission
   figure bundle with Bonferroni-corrected IC / Granger tables + an
   aggregate signed-CAR chart. **Smoke test on 3 equities × 3 months
   complete (commit `2fb2ec8`)** — signed_CAR_1d t-stat=10.27 on 9,912
   fired shocks confirms the pipeline produces a directional signal.
2. **Full 7-asset corpus run** — expand to GM + F + STLA + BTC + ETH +
   GLD + SLV across 2022-2024. Target: at least one (asset × interval ×
   lag) cell surviving the Bonferroni correction at 0.05/63 = 0.00079.
3. **Hetzner CX22 deployment + Caddy + HTTPS** — *deferred-not-cancelled*,
   resumes after backtest validates.
4. **Static landing page** — *deferred* with deployment.
5. **Flip `DISPATCH_ENABLED=True`** — gated behind steps 1-3, then a
   second E2E dry-run on the live public URL.

**Items 1-2 are the critical path. Without real-corpus validation there
is no credible claim that the dispatched shocks carry a tradeable signal.**

---

## What Senticast Is

A freemium sentiment intelligence platform covering crypto and equities.
It aggregates signals from social media (X, Reddit), news feeds, and financial
data into a web dashboard and monetised developer API.

**Free tier:** sentiment score, trend chart, social volume, shock indicator,
related assets panel.
**Paid tier:** API access, historical data, real-time webhook alerts, CSV/JSON exports.

**Target users:** retail investors and crypto traders.

The Alpha signal math is the scoring engine underneath. The platform is the
consumer delivery layer on top. **The webhook dispatcher is the product at
Phase 1 — not the dashboard.**

---

## Project Goals & Active Milestones

| Phase | Period | Key Gate | Status |
|-------|--------|----------|--------|
| Phase 0 — PoC | Weeks 1–4 | G1: Granger p < 0.05 on ≥ 2 tickers | ✅ COMPLETE |
| **Phase 1 — Scoring Engine + Webhook** | Sprint Apr 13–24 | Headline F1 ≥ 0.60 ✅ · Negative-class F1 ≥ 0.75 ✅ · Dispatcher live · Public URL · Backtest slide | **ACTIVE (85%)** |
| Phase 1.1 — Harden + Monetise | Weeks 3–4 post-sprint | Body-level F1 ≥ 0.80 · Stripe $49 tier · Out-of-sample backtest split | Locked |
| Phase 2 — Ingestion + Scoring at Scale | Month 2–3 | X/Reddit ingestors · Kafka pipeline · RoBERTa-fin · Redis hot cache | Locked |
| Phase 3 — Platform Frontend | Month 4–6 | Next.js dashboard · WebSocket · Auth + Stripe billing | Locked |
| Phase 4 — Scale + Observability | Month 7–9 | Prometheus + Grafana · ECS/EKS · On-call · SLA commitments | Locked |

**Do not discuss or begin any locked phase** until the preceding gate is confirmed.

---

## Architecture Overview

> **Source of truth: `docs/architecture.md`** — always read it before
> proposing structural changes.

### The Merged Stack

```
┌──────────────────────────────────────────────────────┐
│            SENTICAST PLATFORM (Phase 3+)              │
│   Next.js dashboard · FastAPI · Redis                 │
│   TimescaleDB · MongoDB · Stripe billing              │
└──────────────────────┬───────────────────────────────┘
                       │ consumes
┌──────────────────────▼───────────────────────────────┐
│         SCORING ENGINE + WEBHOOK (Phase 1–2)          │
│   S_surprise Z-score · W_t decay · Shock detector    │
│   FinBERT-TRC (news) · RoBERTa-fin (social @P2)      │
│   spaCy NER · Asset Relationship Graph               │
│   HMAC-signed outbound webhook dispatcher            │
└──────────────────────────────────────────────────────┘
```

### Phase 1 Active Stack

Docker Compose, 5 services, all healthy.

| Layer | Technology | Notes |
|-------|------------|-------|
| API server | FastAPI | Async, uvicorn, OpenAPI at `/docs` |
| Task queue | Celery + Redis | Replaces Kafka at MVP throughput — Kafka is Phase 2 |
| NLP — news | FinBERT-TRC (`ProsusAI/finbert`) | Self-hosted, CPU inference on VM |
| NLP — social | RoBERTa-fin | Phase 2 — stub only at Phase 1 |
| Entity filtering | spaCy NER | CEO + asset extraction |
| Price data | Polygon.io | Replaces yfinance |
| News feed | Benzinga | Replaces GDELT |
| Primary store | TimescaleDB | Time-series hypertable |
| News store | MongoDB | Raw articles + audit |
| Cache + broker | Redis | Hot cache + Celery broker + rate limiting |
| Deployment | Hetzner CX22 + Caddy | Single VM, zero refactor from compose |

### Key Signal Formulas (unchanged from Phase 0)

```
S_surprise = (S_current - mean(S_30d)) / stdev(S_30d)
Shock threshold: |S_surprise| > 1.5  (risk-on, VIX < 20)
                 |S_surprise| > 2.0  (risk-off, VIX > 30)
                 Linear interpolation 20 ≤ VIX ≤ 30

W_t = S_surprise × exp(-λ × (t - t₀))
λ = 1/14400  →  4h half-life for equities
λ = 1/7200   →  2h half-life for crypto
```

### Asset Universe (expanded from Phase 0)

| Category | Assets |
|----------|--------|
| Crypto | BTC, ETH, SOL |
| Precious metals | Gold (XAU), Silver (XAG) |
| US equities | GM, F, STLA + broad coverage |
| Macro | VIX, SPY, Copper, DXY |

---

## What Carries Over From Phase 0

Non-negotiable rules inherited from the PoC and enforced at all future stages.

1. **FinBERT sentiment is ALWAYS extracted relative to the CEO entity name**
   — never the ticker symbol. Add a code comment flagging this rule in every
   function that touches FinBERT output.

2. **yfinance is fully deprecated.** Any code using yfinance after Phase 0 is
   a bug. Replace with Polygon.io immediately.

3. **GDELT free tier is fully deprecated.** Replace with Benzinga. The 24h
   delay is fatal to live signal generation.

4. **All features must carry a timestamp from Phase 1 onward.** Never
   generate code that silently drops timestamp fields.

5. **The audit log row must be written BEFORE any signal is surfaced.**
   `source_url` is mandatory on all news-derived scores — never null.

6. **pandas is batch-layer only from Phase 1 onward.** Never in per-signal
   computation paths.

7. **Outbound webhooks must be HMAC-SHA256 signed.** Every outbound POST
   must include `X-Senticast-Signature`. Subscribers must verify it.
   Use `hmac.compare_digest` for constant-time comparison.

8. **`DISPATCH_ENABLED` must be `False` until the E2E dry-run passes.**
   Synthetic shock → signed POST → verified receipt at subscriber URL.
   Never set it `True` before the dry-run. Never remove the flag.

9. **Rolling Z-score uses only past data.** `compute_z_score` must accept
   a `replay_ts` parameter and filter `ts < replay_ts`. Any replay that
   reads future data is a backtest contamination bug — stop and fix.

10. **Propagated signals are tagged `source_type = 'propagated'` everywhere.**
    DB records, webhook payloads, API responses. Never present a propagated
    signal as primary.

11. **yfinance is permitted for backtesting only — never in the live pipeline.**
    See rule 16 below.

12. **GDELT 2.0 DOC API is permitted for backtest corpus only — never in the
    live pipeline.** The live pipeline uses Benzinga (see rule 3).

13. **All backtest results must document which entity detection layers were
    active.** See rule 17 below.

14. **Multiple testing correction is mandatory.** Report Bonferroni-corrected
    p-values alongside raw values. See rule 18 below.

15. **Multi-resolution price data — document the tier in every script that
    fetches prices.** Price data is fetched at seven resolutions: 5min, 15min,
    30min (event windows, ~60 day yfinance limit), 1h, 4h (corpus, ~730 day
    limit), 1d, 1wk (full history, no limit). Sub-hourly bars are used for
    price discovery curves only — never for IC or Granger which require full
    2-year coverage.

16. **yfinance scope is backtest-only.** Never use yfinance in the live
    pipeline — that is a production bug (see rule 2). Every file using yfinance
    must include the comment:
    ```
    # yfinance: backtesting only.
    # Replace with Polygon.io for production.
    ```

17. **Entity detection uses a three-layer hybrid.** The layers are: (1) static
    aliases, (2) TF-IDF asset-context vocabulary (corpus-derived, top-50
    discriminative terms), (3) FinBERT relevance filter (reuses existing model,
    no new weights). Active layers are controlled by the `ENTITY_DETECTOR_LAYERS`
    config flag. Every backtest result must document which layers were active.
    Ablation results must be reported alongside full-hybrid results.

18. **Multiple testing correction is mandatory across all p-values.** Report
    Bonferroni-corrected p-values alongside raw values. Adjusted alpha =
    `0.05 / (n_assets × n_intervals × n_lags)`. Document the correction formula
    in every results file. Never report raw p-values alone.

19. **IC suspicion threshold must be enforced.** IC > 0.15 is suspicious —
    triggers WARNING log and `suspicious=true` in results. IC > 0.10 triggers a
    note. Do not present suspicious IC to the advisor without investigating for
    lookahead contamination first.

20. **Price discovery curves use 5min bars on recent shock events** (within the
    ~60 day yfinance sub-hourly limit). If no recent real shocks exist, use the
    synthetic fixture labeled clearly as such. Alpha window boundaries are
    computed algorithmically — never manually selected. Outputs go to
    `outputs/submission/`.

---

## Phase 1 Hard Guardrails

The following are NOT permitted at Phase 1. Flag and reject any suggestion:

| Forbidden at Phase 1 | Reason |
|----------------------|--------|
| Broker API integration | Never before Prometheus/Grafana live (Phase 4) |
| Live capital or execution logic | Never before Phase 4 risk framework |
| Next.js / React frontend | Phase 3 only — sprint ships static HTML landing page |
| Kafka event streaming | Phase 2 only — Celery is sufficient at MVP throughput |
| Prometheus / Grafana (paid) | Phase 2 (basic) / Phase 4 (full) |
| XGBoost / ML models | Phase 2+ — Phase 1 validates the NLP pipeline only |
| Redis Cluster | Phase 4 only — scale gate > 10GB |
| ECS / EKS | Phase 4 only |

---

## Repository Structure (Phase 1 Current)

```
senticast/
│
├── CLAUDE.md
├── docs/
│   ├── architecture.md          ← source of truth — read before structural changes
│   ├── project_spec.md          ← active spec (v2.1)
│   ├── changelog.md
│   ├── project_status.md
│   └── decisions/               ← ADRs (FinBERT gate amendment, deployment choice)
│
├── senticast_poc.ipynb          ← archived Phase 0 proof — do not modify
│
├── data/
│   ├── labels/
│   │   └── finbert_test_set.jsonl  ← 240-row headline regression fixture
│   ├── prices/                  ← Phase 0 outputs (read-only)
│   ├── news/
│   ├── sentiment/
│   └── features/
│
├── outputs/
│   └── finbert_eval_report.md   ← headline F1 diagnostic (2026-04-10)
│
├── backend/
│   ├── Dockerfile
│   ├── docker-compose.yml
│   ├── main.py                  ← FastAPI entry point + lifespan (Redis, Timescale, Mongo)
│   ├── config.py
│   ├── requirements.txt
│   │
│   ├── ingestors/
│   │   ├── news_ingestor.py     ← Benzinga webhook receiver
│   │   └── price_ingestor.py    ← Polygon.io OHLCV fetcher
│   │
│   ├── nlp/
│   │   ├── entity_filter.py     ← spaCy NER CEO/asset extraction
│   │   ├── finbert.py           ← FinBERT-TRC for news
│   │   ├── eval_finbert.py      ← F1 evaluation script (exits non-zero on gate miss)
│   │   └── roberta_social.py    ← RoBERTa-fin for social (Phase 2 stub)
│   │
│   ├── features/
│   │   ├── s_surprise.py        ← Z-score computation (replay_ts param required)
│   │   ├── decay.py             ← W_t time decay
│   │   ├── shock_detector.py    ← |Z| > threshold gate + DISPATCH_ENABLED guard
│   │   └── regime.py            ← VIX gate (pulled forward to Phase 1 sprint)
│   │
│   ├── workers/
│   │   ├── celery_app.py        ← Celery + Redis broker config
│   │   ├── nlp_tasks.py         ← async NLP inference tasks
│   │   └── dispatch_tasks.py    ← webhook dispatcher (sprint Day 3)
│   │
│   ├── api/
│   │   ├── deps.py              ← shared FastAPI dependencies
│   │   ├── data/
│   │   │   ├── assets.json      ← Phase 1 asset allowlist
│   │   │   └── relationships.json  ← static relationship graph seed
│   │   ├── routes/
│   │   │   ├── sentiment.py     ← GET /v1/assets/{symbol}/sentiment
│   │   │   ├── related.py       ← GET /v1/assets/{symbol}/related
│   │   │   ├── alerts.py        ← POST/DELETE /v1/alerts/subscribe (sprint Day 2)
│   │   │   └── history.py       ← GET /v1/assets/{symbol}/history (Phase 3)
│   │   └── middleware/
│   │       └── rate_limit.py    ← Redis fixed-window counter
│   │
│   └── db/
│       ├── timescale.py         ← TimescaleDB connection + queries
│       ├── mongo.py             ← MongoDB connection
│       └── migrations/
│           ├── 001_initial.sql
│           └── 002_alerts.sql   ← subscriptions + deliveries (sprint Day 1)
│
└── tests/
    ├── test_features.py         ← S_surprise, W_t, shock_detector
    ├── test_nlp.py              ← FinBERT pipeline + entity filtering
    ├── test_api_sentiment.py    ← sentiment endpoint (12 tests)
    ├── test_api_related.py      ← related endpoint
    └── test_smoke_timescale.py  ← container-dependent integration smoke test
```

---

## Claude Code Behavioural Rules

- **Confirm the active phase before generating any code.**
- **Read `docs/architecture.md` before proposing any structural changes.**
- **One workstream per session.** Complete what you start before moving on.
- **Use Plan Mode (Shift+Tab ×2) for:** NLP pipeline changes, schema
  migrations, webhook dispatcher design, anything that touches multiple services.
- **Apply extended reasoning for:** entity isolation logic, Granger-derived
  signal structure, HMAC signing implementation, any API design that affects
  the paid tier.
- **Use `/compact` if context reaches 50% usage.**
- **Do not suggest Phase 2+ work** until Phase 1 exit gate is confirmed.
- **Sprint non-negotiables — never drop:**
  the dispatcher, one backtest slide, the public URL, the FinBERT gate ADR.