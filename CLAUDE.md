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

---

## What Senticast Is

A freemium sentiment intelligence platform covering crypto and equities.
It aggregates signals from social media (X, Reddit), news feeds, and financial
data into a web dashboard and monetised developer API.

**Free tier:** sentiment score, trend chart, social volume, shock indicator,
related assets panel.
**Paid tier:** API access, historical data, real-time alerts, CSV/JSON exports.

**Target users:** retail investors and crypto traders.

The Alpha signal math is the scoring engine underneath. The platform is the
consumer delivery layer on top.

---

## Project Goals & Active Milestones

| Phase | Weeks | Key Gate | Status |
|-------|-------|----------|--------|
| Phase 0 — PoC | 1–4 | G1: Granger p < 0.05 on ≥ 2 tickers | ✅ COMPLETE |
| **Phase 1 — Scoring Engine as Service** | 5–8 | NLP pipeline as FastAPI service. FinBERT F1 ≥ 0.80. Paid vendors live. TimescaleDB + MongoDB running. | **ACTIVE** |
| Phase 2 — Ingestion + Scoring at Scale | 9–12 | X/Reddit ingestors live. Kafka pipeline. S_surprise + shock detector producing scores for BTC + Gold + equities. Redis hot cache. | Locked |
| Phase 3 — Platform Frontend | 13–18 | Next.js dashboard live. Asset detail page. Related Assets panel. WebSocket live scores. Auth + Stripe billing. | Locked |
| Phase 4 — Scale + Observability | 19–24 | Prometheus + Grafana. ECS/EKS. API developer portal. On-call rotation. SLA commitments. | Locked |

**Do not discuss or begin any locked phase** until the preceding gate is
confirmed.

---

## Architecture Overview

> **Source of truth: `docs/architecture.md`** — always read it before
> proposing structural changes.

### The Merged Stack

```
┌──────────────────────────────────────────────────────┐
│            SENTICAST PLATFORM (Phase 3+)              │
│   Next.js dashboard · FastAPI · Redis · Kafka         │
│   TimescaleDB · MongoDB · Stripe billing              │
└──────────────────────┬───────────────────────────────┘
                       │ consumes
┌──────────────────────▼───────────────────────────────┐
│         SCORING ENGINE (Phase 1–2)                    │
│   S_surprise Z-score · W_t decay · Shock detector    │
│   FinBERT-TRC (news) · RoBERTa-fin (social)          │
│   spaCy NER · Asset Relationship Graph               │
└──────────────────────────────────────────────────────┘
```

### Phase 1 Active Stack

| Layer | Technology |
|-------|------------|
| API server | FastAPI (replaces Jupyter as the interface) |
| NLP — news | FinBERT-TRC (`ProsusAI/finbert`) |
| NLP — social | RoBERTa-fin (new — social text only) |
| Entity filtering | spaCy NER |
| Price data | Polygon.io (replaces yfinance) |
| News feed | Benzinga (replaces GDELT) |
| Primary store | TimescaleDB (time-series hypertable) |
| News store | MongoDB (raw articles) |
| Task queue | Celery + Redis |
| Orchestration | Docker + docker-compose |

### Key Signal Formulas (unchanged from Phase 0)

```
S_surprise = (S_current - mean(S_30d)) / stdev(S_30d)
Shock threshold: |S_surprise| > 1.5

W_t = S_surprise × exp(-λ × (t - t₀))
λ = 4h half-life for equities | 2h half-life for crypto
```

### Asset Universe (expanded from Phase 0)

Phase 0 covered GM, F, STLA. The platform expands to:

| Category | Assets |
|----------|--------|
| Crypto | BTC, ETH, SOL |
| Precious metals | Gold (XAU), Silver (XAG) |
| US equities | GM, F, STLA + broad coverage |
| Macro | VIX, SPY, Copper, DXY |

---

## What Carries Over From Phase 0

These are non-negotiable rules inherited from the PoC and enforced at all
future stages.

1. **FinBERT sentiment is ALWAYS extracted relative to the CEO entity name**
   — never the ticker symbol. Add a code comment flagging this rule in every
   cell or function that touches FinBERT output.

2. **yfinance is fully deprecated.** Any code using yfinance after Phase 0 is
   a bug. Replace with Polygon.io at Phase 1.

3. **GDELT free tier is fully deprecated.** Replace with Benzinga at Phase 1.
   The 24h delay is fatal to live signal generation.

4. **All features must carry a timestamp from Phase 1 onward.** Never
   generate code that silently drops timestamp fields.

5. **The audit log row must be written BEFORE any signal is surfaced.**
   `timestamp` and `source_url` are mandatory — never null.

6. **pandas is batch-layer only from Phase 1 onward.** Never in per-signal
   computation paths.

---

## Phase 1 Hard Guardrails

The following are NOT permitted at Phase 1. Flag and reject any suggestion:

| Forbidden at Phase 1 | Reason |
|----------------------|--------|
| Broker API integration | Never before Prometheus/Grafana live (Phase 4) |
| Live capital or execution logic | Never before Phase 4 risk framework |
| Next.js / React frontend | Phase 3 only |
| Kafka event streaming | Phase 2 only |
| Prometheus / Grafana | Phase 4 only |
| XGBoost / ML models | Phase 2+ — Phase 1 validates the NLP pipeline only |

---

## Repository Structure (Phase 1 Target)

```
senticast/
│
├── CLAUDE.md
├── project_spec.md
├── docs/
│   ├── architecture.md
│   ├── changelog.md
│   └── project_status.md
│
├── senticast_poc.ipynb         ← archived Phase 0 proof — do not modify
│
├── backend/
│   ├── Dockerfile
│   ├── docker-compose.yml
│   ├── main.py                 ← FastAPI entry point
│   ├── config.py
│   │
│   ├── ingestors/
│   │   ├── news_ingestor.py    ← Benzinga webhook receiver
│   │   └── price_ingestor.py   ← Polygon.io OHLCV fetcher
│   │
│   ├── nlp/
│   │   ├── entity_filter.py    ← spaCy NER CEO/asset extraction
│   │   ├── finbert.py          ← FinBERT-TRC for news
│   │   └── roberta_social.py   ← RoBERTa-fin for social (Phase 2)
│   │
│   ├── features/
│   │   ├── s_surprise.py       ← Z-score computation
│   │   ├── decay.py            ← W_t time decay
│   │   ├── shock_detector.py   ← |Z| > 1.5 gate
│   │   └── regime.py           ← VIX gate (Phase 2)
│   │
│   ├── api/
│   │   ├── routes/
│   │   │   ├── sentiment.py    ← /v1/assets/{symbol}/sentiment
│   │   │   ├── history.py      ← /v1/assets/{symbol}/history
│   │   │   └── related.py      ← /v1/assets/{symbol}/related
│   │   └── middleware/
│   │       └── rate_limit.py   ← Redis-based rate limiting
│   │
│   └── db/
│       ├── timescale.py        ← TimescaleDB connection + queries
│       ├── mongo.py            ← MongoDB connection
│       └── migrations/         ← SQL schema migrations
│
├── data/                       ← Phase 0 outputs (archived, read-only)
│   ├── prices/
│   ├── news/
│   ├── sentiment/
│   └── features/
│
├── outputs/                    ← Phase 0 outputs (archived, read-only)
│
├── .env.example
├── .gitignore
└── requirements.txt
```

---

## Claude Code Behavioural Rules

- **Confirm the active phase before generating any code.**
- **Read `docs/architecture.md` before proposing any structural changes.**
- **One workstream per session.** Complete what you start before moving on.
- **Use Plan Mode (Shift+Tab ×2) for:** NLP pipeline changes, schema
  migrations, Kafka/Redis architecture decisions — anything that touches
  multiple services.
- **Apply extended reasoning for:** entity isolation logic, Granger-derived
  signal structure, any API design that affects the paid tier.
- **Use `/compact` if context reaches 50% usage.**
- **Do not suggest Phase 2+ work** until Phase 1 gate is confirmed.