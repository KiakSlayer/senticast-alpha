# Senticast Alpha — Project Specification
**Version:** 1.1
**Phase:** 0 (Proof of Concept) — **COMPLETE · G1 PASSED 2026-04-10**
**Classification:** Academic / Portfolio Project
**Team:** Multi-person
**Phase 0 Target:** 3 days to Granger Gate

> **ARCHIVED.** This document is the Phase 0 specification. It is retained as a
> read-only historical record. Do not modify. Active development is governed by
> `docs/project_spec.md` (v2.1) and `docs/architecture.md` (v2.1).

---

## 1. Project Overview

Senticast Alpha is an event-driven quantitative trading research framework that
captures alpha through CEO sentiment surprise and cross-asset lead-lag
propagation. It treats the CEO as the primary information vessel for firm
health, detecting price-moving information before the broader market adjusts.

This is an academic and portfolio project. It is not connected to live capital
at any stage of Phase 0.

### Core Thesis
Information does not hit the market all at once. By measuring the delta between
current CEO sentiment and its 30-day baseline (S_surprise Z-score), the system
detects statistically significant sentiment events and validates whether they
causally precede price movement in primary and laggard tickers.

### Three Edges
1. **CEO Proxy Effect** — CEO-specific news is a higher-conviction signal than
   general ticker news. Less noise, more specificity.
2. **Sentiment Surprise** — Trade only on the delta between new information and
   the 30-day baseline, not on raw sentiment direction.
3. **Cross-Asset Lead-Lag** — CEO news for a Leader ticker (GM) predicts
   lagged price movement in correlated tickers (F, STLA).

---

## 2. Phase 0 Scope

### Sole Objective
Prove or disprove Granger causality between CEO sentiment and stock returns.
Nothing else is in scope for Phase 0.

### Target Tickers
| Role | Ticker | CEO |
|---|---|---|
| Primary (Leader) | GM | Mary Barra |
| Laggard 1 | F | Jim Farley |
| Laggard 2 | STLA | Carlos Tavares |
| Macro reference | SPY | — |
| Volatility gate | VIX | — |

### Date Range
- Historical OHLCV: 2021-01-01 to 2024-12-31
- News corpus: matching range where GDELT coverage allows

### Graduation Gate (G1)
Phase 0 ends only when ALL of the following pass:

| Deliverable | Pass Criterion |
|---|---|
| Granger causality confirmed | p-value < 0.05 at 15m, 1h, and 4h lags on >= 2 tickers |
| Alpha Window identified | Cross-correlation peak lag documented (15m, 1h, or 4h) |
| FinBERT-TRC baseline running | CEO-targeted scores computed for >= 3 months of data |
| S_surprise baseline computed | 30-day rolling mean and stdev for >= 1 CEO target |
| Notebook reproducible | Runs end-to-end from raw data to Granger result, no errors |

If Granger fails: do not graduate to Phase 1. Revisit NLP entity filtering,
news source coverage, and baseline window length. Re-run until p < 0.05 is
confirmed or the thesis is invalidated.

---

## 3. Architecture — Phase 0

Phase 0 runs entirely in a single Jupyter notebook on one machine. There is no
server, no database, no dashboard, and no containerization. Everything is flat
files and inline analysis.

```
senticast-alpha/
│
├── CLAUDE.md                        # Claude Code project memory
├── project_spec.md                  # This file
├── requirements.txt                 # Python dependencies
├── setup.ps1                        # PowerShell environment setup script
│
├── senticast_poc.ipynb              # Master Jupyter notebook (all 7 steps)
│
├── data/
│   ├── prices/                      # Parquet files — OHLCV per ticker
│   ├── news/
│   │   └── raw_articles.csv         # Raw news articles from GDELT
│   ├── sentiment/
│   │   └── ceo_sentiment.csv        # FinBERT output per article
│   └── features/
│       └── s_surprise.csv           # Z-scores, topic weights, candidate signals
│
└── outputs/
    └── cross_correlation.png        # Cross-correlation chart (Step 6)
```

### Data Flow (Phase 0)

```
GDELT (free, 24h delay OK)
        │
        ▼
raw_articles.csv
        │
        ▼
spaCy NER ──► CEO entity confirmed?
        │              │
       YES             NO ──► discard article
        │
        ▼
FinBERT-TRC ──► sentiment score [-1, 1] + confidence
        │
        ▼
ceo_sentiment.csv
        │
        ▼
S_surprise Z-score + Topic_weight flags
        │
        ▼
s_surprise.csv
        │
        ├──► Cross-correlation vs. OHLCV returns (Step 6)
        │
        └──► Granger Causality Test (Step 7) ──► PASS / FAIL verdict
```

### Key Formulas

**Sentiment Surprise (Z-score)**
```
S_surprise = (S_current - mean(S_30d)) / stdev(S_30d)
Threshold: |S_surprise| > 1.5 to flag as candidate signal
```

**Time-Weighted Decay** (reference only at Phase 0 — not traded)
```
W_t = S_surprise * exp(-lambda * (t - t0))
Lambda calibrated to 4-hour windows
```

**VIX Regime Gate** (reference only at Phase 0)
```
Risk-On  (low VIX):  tight threshold, high sensitivity
Risk-Off (high VIX): wide threshold, requires extreme S_surprise
```

---

## 4. Technology Stack — Phase 0

| Layer | Component | Technology | Notes |
|---|---|---|---|
| Interface | Notebook | Jupyter Notebook | All analysis in one place |
| Interface | Charting | matplotlib / seaborn | Inline plots only |
| Data — price | Historical OHLCV | yfinance | Phase 0 only. Replace at G1. |
| Data — news | Raw articles | GDELT free tier | 24h delay acceptable here |
| NLP | Sentiment model | FinBERT-TRC (ProsusAI/finbert) | CEO-entity targeted only |
| NLP | Entity filtering | spaCy NER | Lightweight CEO name extraction |
| Analysis | Statistics | statsmodels | Granger causality + cross-correlation |
| Analysis | Data wrangling | pandas + numpy | Unrestricted at Phase 0 |
| Storage | Flat files | CSV / Parquet | No database at Phase 0 |
| Environment | Runtime | Python venv | No Docker at Phase 0 |

### News Data Setup (GDELT — No API Key Required)
GDELT is a free public database requiring no account or API key. Access it via
the GDELT 2.0 API endpoint:
```
https://api.gdeltproject.org/api/v2/doc/doc?query=...&mode=artlist&format=json
```
Query terms should include CEO full names:
- "Mary Barra" GM
- "Jim Farley" Ford
- "Carlos Tavares" Stellantis

24-hour delay on free tier is acceptable for historical Granger testing.

---

## 5. Notebook Structure — 7 Steps

The master notebook `senticast_poc.ipynb` must follow this exact structure.
Every step has a markdown explanation cell before its code cell.

### Step 1 — Environment Verification
Confirm all required packages are importable. Print versions. Fail loudly if
anything is missing.

### Step 2 — Price Data Pull
Pull OHLCV for GM, F, STLA, SPY, VIX using yfinance.
- Interval: 1h and 4h bars
- Range: 2021-01-01 to 2024-12-31
- Save: `data/prices/<ticker>_<interval>.parquet`

### Step 3 — News Data Pull
Fetch CEO-related articles from GDELT for all three CEOs.
- Save: `data/news/raw_articles.csv`
- Columns: headline, body, published_at, source_url, ceo_target

### Step 4 — CEO-Targeted Sentiment Extraction
Load FinBERT-TRC. Use spaCy NER to confirm CEO entity present. Extract
sentiment ONLY for sentences referencing the CEO — not the ticker broadly.
This rule must be explicit in code comments.
- Save: `data/sentiment/ceo_sentiment.csv`
- Columns: article_id, ceo_entity, sentiment_score, confidence, published_at

### Step 5 — S_surprise Baseline
Compute 30-day rolling mean and stdev. Calculate Z-score. Flag candidate
signals where |S_surprise| > 1.5. Add Topic_weight binary flags for:
Earnings, Resign, M&A, Guidance.
- Save: `data/features/s_surprise.csv`

### Step 6 — Cross-Correlation Analysis
Align sentiment time series with price returns at 15m, 1h, 4h lags. Plot
cross-correlation for GM (primary) and F / STLA (laggards). Identify peak-lag
Alpha Window.
- Save chart: `outputs/cross_correlation.png`

### Step 7 — Granger Causality Test (The Gate)
Run statsmodels Granger test. Does S_t-1 cause R_t?
- Lags: 15m, 1h, 4h
- Tickers: GM + at least one of F or STLA
- Output: p-value summary table
- Print clear PASS or FAIL verdict with diagnostic checklist on failure

### Final Cell — Summary
Granger results table, Alpha Window identified, PASS/FAIL verdict, and next
step instructions.

---

## 6. Feature Engineering (Phase 0 Subset)

Only two features are required at Phase 0. All others are Phase 1+.

| Feature | Phase | Description |
|---|---|---|
| S_surprise | Phase 0 | Z-score of current sentiment vs 30-day baseline |
| Topic_weight | Phase 0 | Binary: Earnings / Resign / M&A / Guidance present |
| Attn_spike | Phase 1 | Mention volume vs 30-day average |
| V_rel | Phase 1 | Relative volatility vs Sector ETF |
| T_lag | Phase 1 | Time elapsed since news hit the wire |
| W_t (decay) | Phase 1 | Time-decayed signal weight |
| VIX_regime | Phase 1 | Risk-On / Risk-Off gate |

---

## 7. Team Workflow

### Branch Strategy
```
main          ──► stable, tested notebook only
dev           ──► active development
feature/*     ──► one branch per notebook step
```

### Recommended Step Ownership (3-day sprint)

| Day | Steps | Owner suggestion |
|---|---|---|
| Day 1 | Steps 1, 2, 3 | Data person — environment + data pulls |
| Day 2 | Steps 4, 5 | NLP person — FinBERT + S_surprise |
| Day 3 | Steps 6, 7 + Summary | Stats person — correlation + Granger Gate |

### Notebook Discipline
- Never merge a notebook with broken cells into main
- Run Restart Kernel & Run All before every pull request
- Outputs (charts, CSVs) should be committed so reviewers can see results
  without re-running the full pipeline

---

## 8. What NOT to Build at Phase 0

This section is a hard guardrail for Claude Code and all team members.
If any of the following is suggested during Phase 0, reject it and return
to the notebook.

| Do NOT build | Why |
|---|---|
| Docker or docker-compose | Phase 1+ only. Adds zero value before Granger passes. |
| PostgreSQL or MongoDB | Phase 1+ only. CSV/Parquet is sufficient for PoC. |
| Streamlit or any dashboard | Phase 1+ only. Jupyter is the interface. |
| FastAPI or any REST API | Phase 1+ only. No serving needed at PoC. |
| Next.js or any frontend | Phase 2+ only. |
| XGBoost or scikit-learn | Phase 3 only. statsmodels is the only ML tool needed. |
| Polygon.io or Alpaca | Phase 1+ only. yfinance is acceptable for historical data. |
| Paid news feeds | Phase 1+ only. GDELT free tier is sufficient for Granger test. |
| Any live signal or execution logic | Never before G1 graduation and Phase 4. |
| Broker API integration | Never before Prometheus/Grafana are live (upgrade Step 5). |

---

## 9. Critical Rules for Claude Code

These rules must be followed in every Claude Code session without exception.

1. **Always confirm the active phase is Phase 0** before generating any code.
2. **Sentiment must be extracted relative to the CEO entity name**, never the
   ticker symbol. Flag this in every code cell that touches FinBERT output.
3. **Do not suggest graduating to Phase 1** unless Granger p < 0.05 is
   confirmed on >= 2 tickers at >= 2 lags.
4. **yfinance is acceptable at Phase 0** for historical data only. Flag it as
   a replacement target at G1.
5. **pandas is unrestricted at Phase 0.** From Phase 1 onward it is batch-layer
   only — but that is not a concern yet.
6. **One step per Claude Code session.** Start a new session for each notebook
   step to keep context clean.
7. **Use Plan Mode (Shift+Tab twice) before Steps 4 and 7.** These are the
   most complex cells — review the plan before execution.
8. **Use "think hard" in the prompt for Steps 4 and 7** to trigger extended
   reasoning on the NLP entity isolation logic and Granger test structure.

---

## 10. Graduation Checklist (End of Phase 0)

**G1 PASSED — 2026-04-10**

- [x] Granger p < 0.05 confirmed at 1h and 4h lags *(15m lag not tested — 1h and 4h sufficient)*
- [x] >= 2 tickers pass — GM and F both confirmed
- [x] Alpha Window documented — peak cross-correlation at 1h lag
- [x] FinBERT running on >= 3 months of historical data for Mary Barra / GM
- [x] S_surprise 30-day baseline computed for GM
- [x] Notebook runs end-to-end with Restart Kernel & Run All, no errors
- [x] All outputs committed to repo (CSV files + cross_correlation.png)
- [x] PASS verdict printed in the final notebook cell

*See `outputs/finbert_eval_report.md` for full G1 diagnostic results.*
*Project continues under `docs/project_spec.md` v2.1.*

---

## 11. Post-Phase 0 Roadmap (Reference Only)

*Superseded by `docs/project_spec.md` v2.1. Retained here for historical
context only.*

| Phase | Weeks | Key Gate |
|---|---|---|
| Phase 1 — Infrastructure & NLP | 5–8 | FinBERT F1 >= 0.80. Paid vendors live. Docker running. |
| Phase 2 — Surprise & Lead-Lag Engine | 9–12 | All features scripted. VIX regime gate operational. |
| Phase 3 — ML & Backtest | 13–19 | Out-of-sample Sharpe > 1.0. Slippage at 5/15/25 bps. |
| Phase 4 — Risk & Dashboard | 20–22 | Risk framework before code. Streamlit live. Whitepaper done. |

Full stack upgrade path after Phase 4:
G1 → FastAPI/Next.js → TimescaleDB → Redis/Celery → Kafka →
Prometheus/Grafana → Broker APIs (live capital last, never before Step 5)

---

*End of Senticast Alpha Project Specification v1.0*