```markdown
# Senticast Alpha — Architecture Reference
**Version:** 1.0
**Scope:** Phase 0 (PoC) + Phase 1–4 (MVP)
**Excludes:** Full Product upgrade path (TimescaleDB, Redis, Kafka,
Prometheus, Grafana, Broker APIs)

---

## 1. Three-Stage Overview

Senticast Alpha is built in three distinct stages. This document
covers Stage 0 and Stage 1 only. Never carry PoC tooling into the
MVP, and never carry MVP tooling into the Full Product.

```
┌─────────────────────┐    G1 GATE     ┌─────────────────────┐
│   STAGE 0 — PoC     │ ─────────────► │   STAGE 1 — MVP     │
│   Weeks 1–4         │  Granger       │   Weeks 5–22        │
│   Jupyter only      │  p < 0.05      │   Streamlit +       │
│   Prove the thesis  │  on >= 2       │   Docker + PostgreSQL│
│   No infrastructure │  tickers       │   Paper trading only │
└─────────────────────┘                └─────────────────────┘
                                                │
                                         NOT IN SCOPE
                                                │
                                                ▼
                                  ┌─────────────────────────┐
                                  │  STAGE 2 — Full Product  │
                                  │  FastAPI + Next.js       │
                                  │  Kafka + TimescaleDB     │
                                  │  Broker APIs             │
                                  │  (Post-MVP only)         │
                                  └─────────────────────────┘


---

## 2. Stage 0 — PoC Architecture

### 2.1 Guiding Principle
The PoC answers exactly one question: does CEO sentiment
statistically cause price movement? Everything is scoped to
proving or disproving this. No infrastructure. No dashboard.
No execution logic.

### 2.2 Stack

```
┌─────────────────────────────────────────────────────────┐
│                    INTERFACE LAYER                       │
│              Jupyter Notebook (single file)              │
│         matplotlib / seaborn (inline charts only)        │
└─────────────────────────────────────────────────────────┘
                           │
┌─────────────────────────────────────────────────────────┐
│                     DATA LAYER                           │
│                                                          │
│  yfinance ──────────────────► data/prices/*.parquet      │
│  (historical OHLCV only)      GM, F, STLA, SPY, VIX      │
│  NOT for live signals         1h and 4h bars             │
│                               2021-01-01 to 2024-12-31   │
│                                                          │
│  GDELT free tier ───────────► data/news/raw_articles.csv │
│  (24h delay OK here)          headline, body,            │
│  No API key required          published_at, source_url   │
└─────────────────────────────────────────────────────────┘
                           │
┌─────────────────────────────────────────────────────────┐
│                     NLP LAYER                            │
│                                                          │
│  spaCy NER ─────────────────► CEO entity confirmed?      │
│  (entity filtering)           YES ──► pass to FinBERT    │
│                               NO  ──► discard article    │
│                                                          │
│  FinBERT-TRC ───────────────► data/sentiment/            │
│  (ProsusAI/finbert)           ceo_sentiment.csv          │
│  CEO-entity targeted          sentiment_score [-1, 1]    │
│  NEVER ticker-level           confidence score           │
└─────────────────────────────────────────────────────────┘
                           │
┌─────────────────────────────────────────────────────────┐
│                   ANALYSIS LAYER                         │
│                                                          │
│  pandas + numpy ────────────► data/features/             │
│  S_surprise Z-score           s_surprise.csv             │
│  Topic_weight flags           candidate signals          │
│                                                          │
│  statsmodels ───────────────► outputs/                   │
│  Granger causality test       cross_correlation.png      │
│  Cross-correlation            Granger p-value table      │
│  15m / 1h / 4h lags           PASS / FAIL verdict        │
└─────────────────────────────────────────────────────────┘
```

### 2.3 Data Flow (PoC)

```
GDELT (free, no key)          yfinance (free, no key)
        │                              │
        ▼                              ▼
raw_articles.csv              prices/*.parquet
        │                              │
        ▼                              │
spaCy NER                             │
CEO entity present?                   │
        │                              │
       YES                            │
        │                              │
        ▼                              │
FinBERT-TRC                           │
Extract CEO-targeted sentiment        │
        │                              │
        ▼                              │
ceo_sentiment.csv                     │
        │                              │
        ▼                              │
S_surprise Z-score ◄──────────────────┘
30-day rolling baseline        (aligned by timestamp)
Topic_weight flags
        │
        ├──────────────────────────────────────────┐
        │                                          │
        ▼                                          ▼
Cross-correlation analysis           Granger Causality Test
S_surprise vs forward returns        statsmodels
GM (primary)                         lags: 15m, 1h, 4h
F, STLA (laggards)                   tickers: GM + F or STLA
        │                                          │
        ▼                                          ▼
cross_correlation.png              p-value summary table
Peak lag identified                PASS / FAIL verdict
(Alpha Window)
```

### 2.4 File Structure (PoC)

```
senticast-alpha/
│
├── .claude/
│   ├── commands/
│   │   ├── granger-check.md
│   │   └── start-session.md
│   └── settings.local.json
│
├── docs/
│   ├── architecture.md
│   ├── changelog.md
│   └── project_status.md
│
├── data/
│   ├── prices/
│   │   ├── GM_1h.parquet
│   │   ├── GM_4h.parquet
│   │   ├── F_1h.parquet
│   │   ├── F_4h.parquet
│   │   ├── STLA_1h.parquet
│   │   ├── STLA_4h.parquet
│   │   ├── SPY_1h.parquet
│   │   └── VIX_1h.parquet
│   ├── news/
│   │   └── raw_articles.csv
│   ├── sentiment/
│   │   └── ceo_sentiment.csv
│   └── features/
│       └── s_surprise.csv
│
├── outputs/
│   └── cross_correlation.png
│
├── .env.example
├── .gitignore
├── CLAUDE.md
├── project_spec.md
├── requirements.txt
├── setup.ps1
└── senticast_poc.ipynb
```

### 2.5 PoC Exit Criteria (G1 Gate)

```
┌─────────────────────────────────────────────────────────┐
│                    G1 GRADUATION GATE                    │
├──────────────────────────────────┬──────────────────────┤
│ Deliverable                      │ Pass Criterion        │
├──────────────────────────────────┼──────────────────────┤
│ Granger causality confirmed      │ p < 0.05 at 15m, 1h, │
│                                  │ 4h on >= 2 tickers   │
├──────────────────────────────────┼──────────────────────┤
│ Alpha Window identified          │ Peak lag documented  │
├──────────────────────────────────┼──────────────────────┤
│ FinBERT-TRC baseline running     │ Scores for >= 3      │
│                                  │ months of data       │
├──────────────────────────────────┼──────────────────────┤
│ S_surprise baseline computed     │ 30-day rolling mean  │
│                                  │ and stdev for >= 1   │
│                                  │ CEO target           │
├──────────────────────────────────┼──────────────────────┤
│ Notebook reproducible            │ Runs end-to-end with │
│                                  │ Restart Kernel & Run │
│                                  │ All, no errors       │
└──────────────────────────────────┴──────────────────────┘

IF GRANGER FAILS: do not graduate. Revisit NLP entity
filtering, news source coverage, and baseline window length.
```

---

## 3. Stage 1 — MVP Architecture (Phases 1–4)

### 3.1 Guiding Principle
The MVP builds the full signal engine on top of the validated
PoC thesis. It introduces production-grade data vendors, a proper
database, Docker orchestration, and a Streamlit dashboard.
No live execution at this stage — paper trading only.

### 3.2 Stack Overview

```
┌─────────────────────────────────────────────────────────┐
│                    DASHBOARD LAYER                       │
│                 Streamlit (Python only)                  │
│              Plotly via st.plotly_chart                  │
│        st.dataframe for audit log view                   │
│   NOTE: Single-user. No real-time WebSocket support.     │
│   Upgrade to FastAPI + Next.js before live execution.    │
└─────────────────────────────────────────────────────────┘
                           │
┌─────────────────────────────────────────────────────────┐
│                    BACKEND LAYER                         │
│           Python + pandas (batch layer only)             │
│         Docker + docker-compose (local orchestration)    │
│      pandas is NOT used in per-signal computation paths  │
└─────────────────────────────────────────────────────────┘
                           │
┌─────────────────────────────────────────────────────────┐
│                   ML / NLP LAYER                         │
│                                                          │
│  FinBERT-TRC ── CEO-entity targeted sentiment (all phases)│
│  spaCy NER ──── CEO name extraction (carried from PoC)   │
│  XGBoost ─────── conviction classifier (primary)         │
│  LightGBM ────── alternative if XGBoost underperforms   │
│  scikit-learn ── feature engineering pipeline            │
└─────────────────────────────────────────────────────────┘
                           │
┌─────────────────────────────────────────────────────────┐
│                    DATA STORE LAYER                      │
│                                                          │
│  PostgreSQL ─── OHLCV prices, features, audit log        │
│  MongoDB ──────  unstructured news text (raw articles)   │
│  (or Elasticsearch as MongoDB alternative)               │
└─────────────────────────────────────────────────────────┘
                           │
┌─────────────────────────────────────────────────────────┐
│                 INFRASTRUCTURE LAYER                     │
│              Docker + docker-compose                     │
│         Full stack starts with single command            │
└─────────────────────────────────────────────────────────┘
```

### 3.3 Data Sources (MVP — PoC vendors replaced)

```
┌──────────────────┬──────────────────┬────────────────────┐
│ Layer            │ PoC (replaced)   │ MVP (required)     │
├──────────────────┼──────────────────┼────────────────────┤
│ Price data       │ yfinance         │ Polygon.io or      │
│                  │ (DEPRECATED)     │ Alpaca             │
│                  │                  │ 1h / 4h live bars  │
├──────────────────┼──────────────────┼────────────────────┤
│ News feed        │ GDELT free tier  │ Benzinga or        │
│                  │ (DEPRECATED)     │ Refinitiv or       │
│                  │                  │ Alphanews          │
│                  │                  │ Real-time delivery │
├──────────────────┼──────────────────┼────────────────────┤
│ Macro data       │ yfinance         │ Same paid vendor   │
│ VIX, SPY, ETFs   │ (DEPRECATED)     │ as price data      │
└──────────────────┴──────────────────┴────────────────────┘

yfinance and GDELT must be fully removed at G1 graduation.
Any live signal code using yfinance after Phase 0 is a bug.
```

### 3.4 MVP Data Flow

```
PAID NEWS FEED                    POLYGON.IO / ALPACA
(Benzinga / Refinitiv)            (live 1h / 4h bars)
        │                                  │
        ▼                                  ▼
MongoDB / Elasticsearch            PostgreSQL
(raw news store)                   (OHLCV store)
        │                                  │
        ▼                                  │
spaCy NER                                 │
CEO entity confirmed?                     │
        │                                  │
       YES                                │
        │                                  │
        ▼                                  │
FinBERT-TRC                               │
CEO-targeted sentiment                    │
score [-1, 1] + confidence               │
        │                                  │
        ▼                                  │
S_surprise Z-score ◄──────────────────────┘
vs 30-day rolling baseline
        │
        ▼
Gate 1: |S_surprise| > 1.5?
        │
       YES
        │
        ▼
Gate 2: VIX regime check
Risk-On / Risk-Off threshold
        │
        ▼
W_t decay applied
S_surprise × exp(-λ × (t - t0))
        │
        ▼
XGBoost conviction score [0, 1]
(from all Tier 1/2/3 features)
        │
        ▼
Position size = f(conviction, W_t, risk rules)
        │
        ▼
AUDIT LOG written to PostgreSQL  ◄── BEFORE any position
        │
        ▼
Streamlit dashboard
(signal feed, S_surprise, W_t, regime, position)
```

### 3.5 PostgreSQL Schema

#### Table: ohlcv_prices
```
┌──────────────┬─────────────┬──────────────────────────────┐
│ Column       │ Type        │ Description                  │
├──────────────┼─────────────┼──────────────────────────────┤
│ id           │ SERIAL PK   │ Row identifier               │
│ ticker       │ VARCHAR(10) │ GM, F, STLA, SPY, VIX        │
│ timestamp    │ TIMESTAMPTZ │ Bar open time (UTC)          │
│ interval     │ VARCHAR(5)  │ 1h or 4h                     │
│ open         │ FLOAT       │ Open price                   │
│ high         │ FLOAT       │ High price                   │
│ low          │ FLOAT       │ Low price                    │
│ close        │ FLOAT       │ Close price                  │
│ volume       │ BIGINT      │ Volume                       │
└──────────────┴─────────────┴──────────────────────────────┘
```

#### Table: features
```
┌──────────────┬─────────────┬──────────────────────────────┐
│ Column       │ Type        │ Description                  │
├──────────────┼─────────────┼──────────────────────────────┤
│ id           │ SERIAL PK   │ Row identifier               │
│ timestamp    │ TIMESTAMPTZ │ Feature computation time     │
│ ceo_entity   │ VARCHAR     │ CEO name                     │
│ ticker       │ VARCHAR(10) │ Primary ticker               │
│ s_surprise   │ FLOAT       │ Z-score vs 30-day baseline   │
│ attn_spike   │ FLOAT       │ Mention volume ratio         │
│ v_rel        │ FLOAT       │ Relative volatility          │
│ t_lag        │ FLOAT       │ Time since news hit wire     │
│ w_t          │ FLOAT       │ Time-decayed signal weight   │
│ vix_regime   │ VARCHAR(10) │ Risk-On or Risk-Off          │
│ topic_earn   │ BOOLEAN     │ Earnings keyword present     │
│ topic_resign │ BOOLEAN     │ Resign keyword present       │
│ topic_ma     │ BOOLEAN     │ M&A keyword present          │
│ topic_guid   │ BOOLEAN     │ Guidance keyword present     │
└──────────────┴─────────────┴──────────────────────────────┘
```

#### Table: audit_log
```
┌──────────────┬─────────────┬──────────────────────────────┐
│ Column       │ Type        │ Description                  │
├──────────────┼─────────────┼──────────────────────────────┤
│ event_id     │ UUID PK     │ Unique signal event ID       │
│ timestamp    │ TIMESTAMPTZ │ News detection time (UTC)    │
│ ceo_entity   │ VARCHAR     │ CEO name from FinBERT        │
│ ticker       │ VARCHAR(10) │ Primary + laggard tickers    │
│ s_surprise   │ FLOAT       │ Z-score at signal time       │
│ w_t          │ FLOAT       │ Decayed weight at firing     │
│ vix_regime   │ VARCHAR(10) │ Risk-On or Risk-Off          │
│ conviction   │ FLOAT       │ XGBoost score [0, 1]         │
│ position_size│ FLOAT       │ Fraction of portfolio        │
│ source_url   │ TEXT        │ Originating article URL      │
└──────────────┴─────────────┴──────────────────────────────┘

RULE: audit_log row must be written BEFORE any position is taken.
timestamp and source_url are mandatory — never null.
```

#### MongoDB Collection: news_articles
```
{
  "_id":          ObjectId,
  "headline":     String,
  "body":         String,
  "published_at": ISODate,
  "source_url":   String,
  "ceo_target":   String,     // "Mary Barra" | "Jim Farley" | etc.
  "ticker":       String,     // primary ticker associated
  "ingested_at":  ISODate,    // when our pipeline received it
  "processed":    Boolean     // has FinBERT run on this article?
}
```

### 3.6 MVP File Structure

```
senticast-alpha/
├── CLAUDE.md
├── project_spec.md
├── architecture.md
├── docker-compose.yml
├── .env                        ← API keys (never commit)
├── .env.example                ← template (commit this)
├── requirements.txt
│
├── senticast_poc.ipynb         ← Phase 0 only, kept for reference
│
├── backend/
│   ├── Dockerfile
│   ├── main.py                 ← Streamlit entry point
│   ├── config.py               ← env var loading
│   │
│   ├── data/
│   │   ├── fetcher.py          ← Polygon.io / Alpaca ingestion
│   │   └── news_fetcher.py     ← paid news feed ingestion
│   │
│   ├── nlp/
│   │   ├── entity_filter.py    ← spaCy NER CEO extraction
│   │   └── sentiment.py        ← FinBERT-TRC pipeline
│   │
│   ├── features/
│   │   ├── s_surprise.py       ← Z-score computation
│   │   ├── decay.py            ← W_t time decay
│   │   ├── regime.py           ← VIX gate logic
│   │   └── topic_weight.py     ← keyword binary flags
│   │
│   ├── models/
│   │   └── xgboost_model.py    ← conviction classifier
│   │
│   ├── signals/
│   │   ├── gate.py             ← S_surprise + VIX gate logic
│   │   └── audit.py            ← audit log writer
│   │
│   └── dashboard/
│       ├── pages/
│       │   ├── signals.py      ← live signal feed
│       │   ├── backtest.py     ← backtest results
│       │   └── audit.py        ← audit log viewer
│       └── components/
│           └── charts.py       ← Plotly chart helpers
│
├── db/
│   └── migrations/             ← PostgreSQL schema migrations
│
└── tests/
    └── test_features.py        ← feature computation tests
```

### 3.7 Docker Compose Structure

```
docker-compose.yml
        │
        ├── streamlit          ← Streamlit dashboard
        │   port: 8501
        │   depends on: postgres, mongo
        │
        ├── postgres           ← PostgreSQL
        │   port: 5432
        │   volume: pgdata
        │
        └── mongo              ← MongoDB
            port: 27017
            volume: mongodata

Start entire stack:
  docker-compose up --build

Stop stack:
  docker-compose down
```

### 3.8 .env.example (commit this, not .env)

```
# Market data vendor (choose one)
POLYGON_API_KEY=your_key_here
ALPACA_API_KEY=your_key_here
ALPACA_SECRET_KEY=your_key_here

# News feed vendor (choose one)
BENZINGA_API_KEY=your_key_here
REFINITIV_API_KEY=your_key_here

# PostgreSQL
POSTGRES_HOST=localhost
POSTGRES_PORT=5432
POSTGRES_DB=senticast
POSTGRES_USER=senticast_user
POSTGRES_PASSWORD=your_password_here

# MongoDB
MONGO_HOST=localhost
MONGO_PORT=27017
MONGO_DB=senticast_news
```

### 3.9 MVP Feature Engineering

All features must carry a timestamp from Phase 1 onward.
Never drop timestamp fields.

```
┌──────────────┬──────────┬────────────────────────────────┐
│ Feature      │ Phase    │ Description                    │
├──────────────┼──────────┼────────────────────────────────┤
│ Topic_weight │ Phase 0  │ Binary: Earnings / Resign /    │
│              │ (PoC)    │ M&A / Guidance present         │
├──────────────┼──────────┼────────────────────────────────┤
│ S_surprise   │ Phase 1  │ (S_current - mean_30d) /       │
│              │          │ stdev_30d. Triggers at > 1.5   │
├──────────────┼──────────┼────────────────────────────────┤
│ Attn_spike   │ Phase 1  │ Mention volume today vs        │
│              │          │ 30-day average                 │
├──────────────┼──────────┼────────────────────────────────┤
│ V_rel        │ Phase 1  │ Asset volatility vs sector     │
│              │          │ ETF (XLY / XLP)                │
├──────────────┼──────────┼────────────────────────────────┤
│ T_lag        │ Phase 1  │ Time elapsed since CEO news    │
│              │          │ hit the wire                   │
├──────────────┼──────────┼────────────────────────────────┤
│ W_t (decay)  │ Phase 1  │ S_surprise × exp(-λ(t - t0))  │
│              │          │ λ calibrated to 4h windows     │
├──────────────┼──────────┼────────────────────────────────┤
│ VIX_regime   │ Phase 1  │ Risk-On / Risk-Off gate based  │
│              │          │ on live VIX level              │
└──────────────┴──────────┴────────────────────────────────┘
```

### 3.10 Signal Path (Per Event)

```
1. CEO news event detected by spaCy entity filter
         │
2. FinBERT-TRC extracts targeted sentiment [-1,1] + confidence
         │
3. S_surprise Z-score computed vs 30-day rolling baseline
         │
4. GATE 1: |S_surprise| > 1.5?
         │ NO  ──► event dropped
         │ YES
         │
5. GATE 2: VIX regime check
         │ Risk-Off widens required threshold
         │
6. W_t decay applied
         │
7. XGBoost conviction score from feature vector
         │
8. Position size = f(conviction, W_t, risk rules)
         │
9. AUDIT LOG written to PostgreSQL  ◄── happens BEFORE step 10
         │
10. Signal surfaced to Streamlit dashboard
```

---

## 4. Layer Comparison: PoC vs MVP

```
┌──────────────────┬──────────────────┬─────────────────────┐
│ Layer            │ PoC              │ MVP                 │
├──────────────────┼──────────────────┼─────────────────────┤
│ Interface        │ Jupyter Notebook │ Streamlit           │
│ Charting         │ matplotlib /     │ Plotly              │
│                  │ seaborn          │ (st.plotly_chart)   │
│ API layer        │ None             │ None (Streamlit     │
│                  │                  │ direct)             │
│ Price data       │ yfinance         │ Polygon.io / Alpaca │
│ News feed        │ GDELT free       │ Benzinga / Refinitiv│
│ NLP              │ FinBERT-TRC      │ FinBERT-TRC         │
│ Entity filter    │ spaCy NER        │ spaCy NER           │
│ ML model         │ statsmodels      │ XGBoost + sklearn   │
│ Data wrangling   │ pandas (all)     │ pandas (batch only) │
│ Primary store    │ CSV / Parquet    │ PostgreSQL          │
│ News store       │ Flat files       │ MongoDB / ES        │
│ Orchestration    │ Python venv      │ Docker Compose      │
│ Monitoring       │ None             │ Streamlit logs only │
│ Execution        │ None             │ None (paper review) │
└──────────────────┴──────────────────┴─────────────────────┘
```

---

## 5. Critical Architecture Rules

These apply across both stages and must never be violated.

1. FinBERT sentiment is ALWAYS extracted relative to the CEO
   entity name — never the ticker symbol. At every stage.

2. All features must carry a timestamp from Phase 1 onward.
   Never generate code that silently drops timestamp fields.

3. The audit log row must be written BEFORE any position is
   taken. timestamp and source_url are mandatory, never null.

4. pandas is unrestricted at PoC. From Phase 1 onward it is
   batch-layer only — not in per-signal computation paths.

5. Streamlit is single-user and cannot support real-time
   WebSocket feeds. FastAPI + Next.js is mandatory before
   live execution (Full Product only — not in MVP scope).

6. yfinance must be fully replaced at G1 graduation. Any live
   signal code using yfinance after Phase 0 is a bug.

7. GDELT free tier must be replaced at G1 graduation. The 24h
   delay is fatal to live signal generation.

8. The risk framework must be documented in writing before any
   execution code is written in Phase 4. Never reverse this.

9. Broker APIs must never be connected until Prometheus and
   Grafana are live (Full Product only). Not MVP scope.

---

## 6. What This Document Is Not

This document does not cover:

- TimescaleDB migration (Full Product only)
- Redis + Celery async inference (Full Product only)
- Kafka event streaming (Full Product only)
- Prometheus + Grafana observability (Full Product only)
- FastAPI + Next.js production UI (Full Product only)
- Broker API integration — Alpaca / Interactive Brokers
- Live capital deployment of any kind

None of the above should be designed, prototyped, or discussed
until Phase 4 MVP is complete and G1 graduation has been
confirmed. See project_spec.md section 11 for the full
post-MVP upgrade path.

---

*End of Senticast Alpha Architecture Reference v1.0*
```