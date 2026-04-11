# Changelog

## v2.2 — 2026-04-12

### Phase 0 Legacy Cleanup

- Moved all Phase 0 read-only artifacts into `legacy/phase0/`:
  `senticast_poc.ipynb`, `project_spec.md`, `requirements.txt`, `setup.ps1`,
  `data/features/s_surprise.csv`, `data/labels/finbert_candidates.jsonl`,
  `data/labels/labels_agent_a.jsonl`, `data/labels/labels_agent_b.jsonl`,
  `outputs/cross_correlation.png`
- Added `legacy/phase0/README.md` documenting the archive contents, G1 results,
  and deprecated dependencies
- Deleted ephemeral E2E debug scripts from repo root (`check_schema.py`,
  `fire_dispatch.py`, `get_event_id.py`, `insert_shock.py`) and garbage files
  (`$3`, `Optional[float]`, `SUSPICIOUS`, `dict`)
- Extended `.gitignore` to suppress regenerated backtest outputs
  (`*.jsonl`, `*.csv`, `*.parquet`, `chart_GM_202402–04*.png`) while preserving
  committed submission charts (`chart_GM_20240131_1000.png`,
  `chart_aggregate_car.png`)
- Updated `docs/project_status.md` to v2.2: all webhook / VIX / backtest
  workstream items marked ✅ COMPLETE; only Hetzner deployment + landing page
  remain open

---

## v2.1 — 2026-04-11

### Sprint Completions — Webhook Dispatcher + Backtest

**Webhook dispatcher (commits 35aaa90, be55058, c21e33a, b35623e):**

- DB migration `002_alerts.sql` — `subscriptions`, `shock_deliveries`,
  `failed_deliveries` tables; `shock_events` schema locked to minimal surface
- `POST /v1/alerts/subscribe` returns subscription `id` + `hmac_secret` (once);
  `DELETE /v1/alerts/subscribe/{id}` deactivates; `GET /v1/alerts/{id}/deliveries`
  returns delivery audit log
- `backend/workers/dispatch_tasks.py` — fan-out to matching active subscribers,
  HMAC-SHA256 over deterministic JSON (`sort_keys=True`), `X-Senticast-Signature`
  header, retry schedule `[60, 300, 1800]s`, dead-letter on `failures_count ≥ 5`,
  auto-deactivation after 5 consecutive failures
- `DISPATCH_ENABLED` kill-switch wired into `_do_deliver()` — single source of
  truth; `dry_run` audit row written when disabled
- `shock_detector.py` wired: `dispatch_shock_alert.delay(str(event_id))` called
  after INSERT commits
- VIX regime gate in `backend/features/regime.py`: threshold 1.5 (VIX < 20),
  2.0 (VIX > 30), linear interpolation in between; `z_threshold_used` logged to
  all shock events and webhook payloads

**E2E dry-run (results in `docs/e2e_dryrun.md`):**

- Dry-run (DISPATCH_ENABLED=False): `status=dry_run`, `http_code=NULL`, signed
  payload logged, HMAC independently verified — PASS
- Live dispatch (DISPATCH_ENABLED=True): POST received at webhook.site,
  `X-Senticast-Signature` present and verified with `hmac.compare_digest` — PASS
- DISPATCH_ENABLED reverted to False; operational note documented:
  `docker-compose up -d --force-recreate celery_worker` required (not just restart)

**Backtest (commit bc7f39b):**

- `backend/backtest/fixtures.py` — synthetic 60-day GM shock fixture (seed=42);
  day 31 `t=10:00 UTC` recall shock, `raw_score=-0.80`, price drop -1.8%,
  β(GM,SPY)=1.04, VIX=16.5 (risk-on throughout → threshold=1.5)
- `backend/replay.py` — `--fixture` flag; injectable `vix_provider` callable;
  point-in-time discipline: `replay_ts` enforces strict `ts < replay_ts` filter
- `backend/backtest/car.py` — OLS β on `[t0-70d, t0-10d]`; CAR at +1h/+4h/+1d;
  `signed_CAR = CAR × sign(Z)` — fixture result: Z=-5.86, CAR_1h=-1.95%,
  signed_CAR_1h=+1.95%
- `backend/backtest/charts.py` — dual-axis Z-vs-price chart + aggregate
  signed-CAR bar chart; injectable `price_fetcher`; footer corrected to Phase 1
  / Benzinga language
- Submission artifacts committed: `outputs/backtest/chart_GM_20240131_1000.png`,
  `outputs/backtest/chart_aggregate_car.png`

---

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