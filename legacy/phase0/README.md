# Phase 0 Legacy Archive

This directory contains read-only artifacts from the Senticast Alpha Phase 0
proof-of-concept. Phase 0 concluded on 2026-04-08 with G1 gate PASSED.

**Do not modify any file in this directory.**

---

## Contents

| File / Directory | Description |
|---|---|
| `senticast_poc.ipynb` | Phase 0 Granger causality notebook — end-to-end proof |
| `project_spec.md` | Phase 0 project specification v1.1 (archived) |
| `requirements.txt` | Phase 0 Python dependencies (yfinance, GPU torch, no Docker) |
| `setup.ps1` | Phase 0 one-command Windows environment setup script |
| `data/features/s_surprise.csv` | S_surprise Z-scores computed over Phase 0 GDELT corpus |
| `data/labels/finbert_candidates.jsonl` | Raw headline labeling candidates (pre-adjudication) |
| `data/labels/labels_agent_a.jsonl` | Annotator A labels (pre-adjudication) |
| `data/labels/labels_agent_b.jsonl` | Annotator B labels (pre-adjudication) |
| `outputs/cross_correlation.png` | GM / F / STLA cross-correlation heatmap (Step 6 output) |

## What is NOT here

These Phase 0 outputs are excluded from git (too large or regenerable):

- `data/prices/*.parquet` — yfinance OHLCV bars for GM, F, STLA, SPY, VIX
- `data/news/raw_articles.csv` — 24,022 GDELT articles
- `data/sentiment/ceo_sentiment.csv` — 1,353+ CEO-targeted FinBERT scores

## Phase 0 Key Results

- Granger causality confirmed: p < 0.05 at 1h and 4h lags for GM and STLA
- Alpha Window: 4h bars (peak cross-correlation at lag 0, multi-bar Granger carry)
- FinBERT-TRC pipeline validated on CEO-targeted sentences
- G1 gate: PASS (2/3 tickers, required ≥ 1)

## Deprecated dependencies (replaced at Phase 1)

| Deprecated | Replacement |
|---|---|
| yfinance | Polygon.io |
| GDELT free tier | Benzinga webhooks |
| Jupyter notebook | FastAPI service |
| CSV / Parquet flat files | TimescaleDB + MongoDB |
| Python venv only | Docker Compose |
