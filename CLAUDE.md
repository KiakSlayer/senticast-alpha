# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

---

## Session Startup

**Run `/start-session` at the beginning of every session before writing any code.** This loads project context, confirms the active phase, reports notebook step status, and locks in the target step.

Run `/granger-check` before generating any Phase 1+ code or infrastructure suggestions.

---

## Project Goals & Current Milestones

**Senticast Alpha** is an event-driven quantitative trading research framework that captures alpha through CEO sentiment surprise and cross-asset lead-lag propagation. It treats the CEO as the primary information vessel for firm health, detecting price-moving information before the broader market adjusts.

### Core Thesis
By measuring the delta between current CEO sentiment and its 30-day baseline (S_surprise Z-score), the system detects statistically significant sentiment events and validates whether they causally precede price movement in primary and laggard tickers.

### Three Edges
1. **CEO Proxy Effect** — CEO-specific news is a higher-conviction signal than general ticker news.
2. **Sentiment Surprise** — Trade only on the delta between new information and the 30-day baseline, not raw sentiment direction.
3. **Cross-Asset Lead-Lag** — CEO news for a Leader ticker (GM) predicts lagged price movement in correlated tickers (F, STLA).

### Milestones

| Stage | Weeks | Key Gate | Status |
|-------|-------|----------|--------|
| **Stage 0 — PoC** | 1–4 | G1: Granger p < 0.05 on ≥ 2 tickers | **ACTIVE** |
| Stage 1 — MVP (Phase 1) | 5–8 | FinBERT F1 ≥ 0.80. Paid vendors live. Docker running. | Locked |
| Stage 1 — MVP (Phase 2) | 9–12 | All features scripted. VIX regime gate operational. | Locked |
| Stage 1 — MVP (Phase 3) | 13–19 | Out-of-sample Sharpe > 1.0. Slippage at 5/15/25 bps. | Locked |
| Stage 1 — MVP (Phase 4) | 20–22 | Risk framework before code. Streamlit live. | Locked |
| Stage 2 — Full Product | Post-MVP | FastAPI + Next.js + Kafka + Broker APIs | Locked |

**Do not discuss or begin any locked stage** until the preceding gate is confirmed.

---

## Architecture Overview

> **Source of truth: `docs/architecture.md`** — always read it before proposing structural changes.

### Three-Stage Model

```
Stage 0 — PoC          G1 GATE          Stage 1 — MVP
Jupyter only      ──────────────►    Streamlit + Docker +
Prove the thesis    Granger p<0.05     PostgreSQL
No infrastructure   on >= 2 tickers    Paper trading only
```

Stage 2 (FastAPI, Next.js, Kafka, TimescaleDB, Broker APIs) is out of scope until Phase 4 MVP is complete.

### Stage 0 Stack (Current)

| Layer | Technology |
|-------|-----------|
| Interface | Jupyter Notebook |
| Charting | matplotlib / seaborn (inline only) |
| Price data | yfinance (historical only — replace at G1) |
| News data | GDELT free tier (no API key — replace at G1) |
| NLP | FinBERT-TRC (`ProsusAI/finbert`) + spaCy NER |
| Analysis | statsmodels (Granger + cross-correlation) |
| Data wrangling | pandas + numpy (unrestricted at Phase 0) |
| Storage | CSV / Parquet flat files |
| Runtime | Python venv |

### Stage 0 Data Flow

```
GDELT (free, no key)              yfinance (historical)
        │                                  │
        ▼                                  ▼
raw_articles.csv                  prices/*.parquet
        │                                  │
        ▼                                  │
spaCy NER — CEO entity confirmed?          │
        │ YES                              │
        ▼                                  │
FinBERT-TRC (CEO-entity targeted)         │
        │                                  │
        ▼                                  │
ceo_sentiment.csv                          │
        │                                  │
        ▼                                  │
S_surprise Z-score ◄───────────────────────┘
30-day rolling baseline
        │
        ├──────────────────────────────────┐
        ▼                                  ▼
Cross-correlation analysis     Granger Causality Test
Peak lag → Alpha Window        p-value table, PASS/FAIL
```

### Stage 1 Stack (Post-G1, reference only)

| Layer | Technology |
|-------|-----------|
| Interface | Streamlit + Plotly |
| Price data | Polygon.io or Alpaca |
| News feed | Benzinga / Refinitiv / Alphanews |
| ML | XGBoost (primary), LightGBM (fallback), scikit-learn |
| Primary store | PostgreSQL |
| News store | MongoDB (or Elasticsearch) |
| Orchestration | Docker + docker-compose |

**pandas is batch-layer only from Phase 1 onward — never in per-signal computation paths.**

### Key Formulas

```
S_surprise = (S_current - mean(S_30d)) / stdev(S_30d)
Signal threshold: |S_surprise| > 1.5

W_t = S_surprise × exp(-λ × (t - t0))          # Phase 1+
λ calibrated to 4-hour windows
```

---

## Target Tickers & Data Range

| Role | Ticker | CEO |
|------|--------|-----|
| Primary (Leader) | GM | Mary Barra |
| Laggard 1 | F | Jim Farley |
| Laggard 2 | STLA | Carlos Tavares |
| Macro reference | SPY | — |
| Volatility gate | VIX | — |

Historical range: **2021-01-01 to 2024-12-31** | Intervals: 1h and 4h bars

---

## Notebook: 7 Steps

`senticast_poc.ipynb` is the single deliverable for Stage 0. One step per session.

| Step | Title | Output |
|------|-------|--------|
| 1 | Environment Verification | Printed package versions |
| 2 | Price Data Pull | `data/prices/<ticker>_<interval>.parquet` |
| 3 | News Data Pull | `data/news/raw_articles.csv` |
| 4 | CEO-Targeted Sentiment Extraction | `data/sentiment/ceo_sentiment.csv` |
| 5 | S_surprise Baseline | `data/features/s_surprise.csv` |
| 6 | Cross-Correlation Analysis | `outputs/cross_correlation.png` |
| 7 | Granger Causality Test | p-value table + PASS/FAIL verdict |

Every code cell must be preceded by a markdown explanation cell — flag if the user asks to skip it.

---

## Design Style Guide

- **CEO entity targeting is non-negotiable.** Sentiment must always be extracted relative to the CEO's full name (e.g. "Mary Barra"), never the ticker symbol. Add a code comment flagging this rule in every cell that touches FinBERT output.
- **Audit log before position.** From Phase 1 onward, the `audit_log` row must be written to PostgreSQL *before* any position is taken. `timestamp` and `source_url` are mandatory — never null.
- **Timestamps on all features.** From Phase 1 onward, never generate code that silently drops timestamp fields.
- **One markdown cell per code cell.** Each step's code cell must be preceded by a markdown explanation cell in the notebook.
- **Flat before fancy.** At Phase 0, prefer CSV/Parquet over any database. Prefer Jupyter over any app framework.

---

## Constraints & Policies

### Phase 0 Hard Guardrails

The following are **never permitted during Phase 0**. Reject any suggestion of these and return to the notebook:

| Forbidden | Reason |
|-----------|--------|
| Docker / docker-compose | Phase 1+ only |
| PostgreSQL, MongoDB, any DB | Phase 1+ only |
| Streamlit, FastAPI, any dashboard/API | Phase 1+ only |
| Next.js or any frontend | Phase 2+ only |
| XGBoost, scikit-learn | Phase 3 only — statsmodels is sufficient |
| Polygon.io, Alpaca, paid vendors | Phase 1+ only |
| Any live signal or execution logic | Never before G1 + Phase 4 |
| Broker API integration | Never before Prometheus/Grafana are live |

### Cross-Stage Rules (Always Enforced)

1. FinBERT sentiment is **always** extracted relative to the CEO entity name — never the ticker.
2. The audit log row must be written **before** any position is taken.
3. yfinance must be fully removed at G1 graduation — any live signal code using yfinance after Phase 0 is a bug.
4. GDELT free tier must be replaced at G1 — its 24h delay is fatal to live signal generation.
5. Streamlit cannot support real-time WebSocket feeds — FastAPI + Next.js is required before live execution (Full Product only).
6. The risk framework must be documented in writing before any execution code is written in Phase 4.
7. Broker APIs must never be connected until Prometheus and Grafana are live (Full Product only).

---

## Repository Etiquette

### Branch Strategy

```
main        ──► stable, tested notebook only
dev         ──► active development
feature/*   ──► one branch per notebook step
```

### Notebook Discipline

- Never merge a notebook with broken cells into `main`.
- Run **Restart Kernel & Run All** before every pull request.
- Commit outputs (charts, CSVs) so reviewers can see results without re-running the pipeline.

### Commit Hygiene

- Never commit `.env` — only `.env.example`.
- Never commit files in `data/` or `outputs/` that are listed in `.gitignore`.

---

## Commands

### Environment Setup

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows
pip install -r requirements.txt
```

Or run `setup.ps1` in PowerShell.

### Jupyter

```bash
jupyter notebook senticast_poc.ipynb
```

### Validate Notebook End-to-End

In Jupyter: **Kernel → Restart Kernel and Run All Cells**
Required before every merge to `main`.

---

## Testing

Phase 0 has no automated test suite — the notebook itself is the test. The acceptance criteria is:

- Notebook runs end-to-end with **Restart Kernel & Run All**, no errors.
- Step 7 prints a clear **PASS** or **FAIL** verdict.

From Phase 1 onward, tests live in `tests/test_features.py` and cover feature computation logic.

---

## G1 Graduation Gate

Phase 0 ends only when **all** of the following pass:

| Deliverable | Pass Criterion |
|-------------|----------------|
| Granger causality | p < 0.05 at 15m, 1h, and 4h lags on ≥ 2 tickers |
| Alpha Window | Peak cross-correlation lag documented |
| FinBERT-TRC | CEO-targeted scores for ≥ 3 months of data |
| S_surprise | 30-day rolling baseline computed for ≥ 1 CEO |
| Notebook | Runs end-to-end, Restart Kernel & Run All, no errors |
| Outputs committed | `cross_correlation.png` + all CSVs in repo |
| PASS verdict | Printed in Summary cell |

If Granger fails: revisit NLP entity filtering, news source coverage, and baseline window length. Do not graduate.

---

## Documentation

| File | Purpose |
|------|---------|
| `project_spec.md` | Full requirements, phase scope, team workflow, and what NOT to build |
| `docs/architecture.md` | **Source of truth** for stack decisions, data flow, schemas, and layer boundaries |
| `docs/changelog.md` | Record of significant changes per session/step |
| `docs/project_status.md` | Current step status, blockers, and next actions |
| `.claude/commands/granger-check.md` | Gate check — run before any Phase 1+ code |
| `.claude/commands/start-session.md` | Session startup protocol — run at the start of every session |

### Claude Code Behavioural Rules

- **One step per session.** Complete the current step fully before moving on.
- **Use Plan Mode (Shift+Tab ×2) for Steps 4 and 7** — highest-risk cells.
- **Apply extended reasoning for Steps 4 and 7** even if not explicitly requested.
- **Use `/compact`** if context reaches 50% usage — do not wait until it is full.
- **Confirm the active phase is Phase 0** before generating any code.
- **Do not suggest graduating to Phase 1** unless Granger p < 0.05 is confirmed on ≥ 2 tickers at ≥ 2 lags.
