# Changelog

## v2.0 — 2026-04-08

### Phase 0 Complete — G1 Gate Passed

**Notebook (`senticast_poc.ipynb`) — all 7 steps implemented and verified:**

- **Step 1** — Environment Verification: all Phase 0 dependencies confirmed (yfinance, pandas, numpy, statsmodels, transformers, spaCy, torch, matplotlib, seaborn)
- **Step 2** — Price Data Pull: OHLCV data fetched via yfinance for GM, F, STLA, SPY, VIX at 1h, 4h, and 1d intervals; stored as Parquet in `data/prices/`
- **Step 3** — News Data Pull: GDELT 2.0 DOC API queried by CEO full name (Mary Barra, Jim Farley, Carlos Tavares) with alias coverage; rate-limit-safe pagination with exponential backoff; 24,022 articles in `data/news/raw_articles.csv`
- **Step 4** — CEO-Targeted Sentiment Extraction: spaCy NER + FinBERT-TRC (`ProsusAI/finbert`) pipeline; CEO entity targeting enforced at sentence level (never ticker-level); 1,353+ scored articles in `data/sentiment/ceo_sentiment.csv`
- **Step 5** — S_surprise Baseline: 30-day rolling mean/std per CEO; Z-score computed; `is_candidate_signal` flagged at |Z| > 1.5; topic flags (earnings, resignation, M&A, guidance) added; output in `data/features/s_surprise.csv`
- **Step 6** — Cross-Correlation Analysis: alignment at 1h bars across lags −4h to +4h; peak correlation at lag 0 for all tickers; heatmap saved to `outputs/cross_correlation.png`
- **Step 7** — Granger Causality Test: ADF stationarity confirmed (p ≈ 0 for all series); Granger SSR F-test at 1h/4h/1d intervals; GM passes at 4h (p=0.0071) and 1d (p=0.0115); STLA passes at 4h (p=0.0023); F fails all lags; **G1 gate: PASS (2/3 tickers)**

**G1 Gate result:** p < 0.05 confirmed on GM and STLA at ≥ 1 lag. Phase 0 thesis validated.

**Alpha Window:** 4h bars. Same-bar cross-correlation peak (lag 0) with multi-bar Granger carry at 4h and 1d for GM.

**Notebook quality fixes:**
- Repaired mojibake encoding in 10 cells (em dashes, ≥ signs, middle dots double-encoded via Windows-1252)
- Recovered 4 code cells from character-by-character JSON storage format back to proper line arrays
- Fixed incorrect "≥ 2 lags" verdict message to "≥ 1 lag" (matching `PASS_MIN_LAGS = 1`)
- Fixed `project_status.md` auto-update logic (regex date match + correct ≥ character)
- Updated `docs/project_status.md`: all steps COMPLETE, all G1 gate items PASS/COMPLETE

---

## v1.0 — 2026-03-19

### Project Initialization

- Created project scaffold for Senticast Alpha Phase 0 (PoC)
- Added `requirements.txt` with Phase 0 dependencies
- Added `setup.ps1` for one-command environment setup on Windows
- Added `.env.example` with NEWSAPI_KEY placeholder and GDELT note
- Created empty data directories with `.gitkeep`: `data/prices/`, `data/news/`, `data/sentiment/`, `data/features/`, `outputs/`
- Created `senticast_poc.ipynb` with title, objective, and 7 step placeholder cells (no code yet)
- Created `docs/changelog.md` (this file)
- Created `docs/project_status.md` with step status table
- All Phase 0 constraints confirmed: no Docker, no database, no dashboard, no Phase 1+ tooling