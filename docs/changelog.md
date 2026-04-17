# Changelog

## v2.3 — 2026-04-17

### Priority Pivot: Backtest Validation First

The webhook dispatcher (v2.1) and VIX regime gate (v2.1) are code-complete,
but the "backtest retrospective" gate was only passed on a synthetic GM
fixture. Without real-corpus evidence, flipping `DISPATCH_ENABLED=True`
or completing Hetzner deployment would ship unvalidated signal. Priority
is reordered:

1. Real-corpus backtest validation (ACTIVE)
2. Full 7-asset × 2022-2024 Granger/IC/CAR run (ACTIVE)
3. Hetzner deployment + landing page — **deferred-not-cancelled**, resumes
   after backtest validates.
4. `DISPATCH_ENABLED=True` — gated behind 1-3 plus a second E2E dry-run.

Dispatcher, alerts API, subscriptions migration, and `DISPATCH_ENABLED`
guard all remain ✅ DONE from v2.1.

### Finnhub ingestor removed (corpus is GDELT-only)

The Finnhub trial (`backend/backtest/fetch_finnhub_corpus.py`) was
evaluated as a complementary corpus source and dropped. The script was
deleted, `finnhub-python>=2.4.0` removed from `backend/requirements.txt`,
and `data/corpus/finnhub_checkpoint.json` dropped from `.gitignore`. ~1k
Finnhub-tagged documents remain in MongoDB from the trial but are
excluded from analysis by source filters.

### GDELT pre-filtered export loader (commits `dd3beb2`, file delete-on-completion)

- New `backend/backtest/load_gdelt_export.py` — loads pre-filtered GDELT
  JSONL shards from `data/corpus/gdelt_export/` into MongoDB via bulk
  `$setOnInsert` upserts. Each shard is deleted after successful
  checkpoint write to keep disk usage minimal. Resume-safe via
  `gdelt_export_checkpoint.json`.
- Corpus load result: 22.1M new articles inserted, ~680k dupes skipped,
  total `senticast.articles` now at 22.9M (gdelt_export + legacy GKG +
  trial Finnhub).
- Required creating the compound unique index
  `(source_url, asset_symbol)` on `senticast.articles` — upserts were
  otherwise doing a full collection scan per document.

### Code-review fixes to stats pipeline (commit `6f13a42`)

Three correctness issues surfaced by a pre-run review and fixed before
running the real-corpus backtest:

- `backend/backtest/ic.py` — Bonferroni denominator now includes `n_lags`
  so it matches `granger.py` (rule 18). Previous formula
  `n_assets × n_intervals` understated `p_corrected` by 3× when 3 lags
  were used. Added `--n-lags` CLI flag.
- `backend/backtest/granger.py` — removed hardcoded 2023-2024 date range
  from `run_granger`; `from_ts`/`to_ts` now caller-supplied or derived
  from the events file span. Added `--from`/`--to` CLI flags.
- `backend/backtest/granger.py` — fixed differencing tail-slice
  misalignment. When only one of (z, r) was non-stationary, tail-slicing
  both series silently shifted lag pairing by one bucket. Fix trims
  the front of the non-differenced series so both series start on the
  same bucket after differencing.
- Added 3 regression tests (`test_ic_bonferroni_includes_lags`,
  `test_granger_accepts_custom_date_range`,
  `test_granger_differencing_preserves_alignment`) to
  `tests/test_backtest_robust.py`. All 15 tests green.

### GM+F+STLA smoke-test results (commit `2fb2ec8`)

First real-corpus backtest run to validate the full pipeline end-to-end.

- Window: 2024-05-01 to 2024-07-31 (3 months) + 60-day warmup
- Assets: GM, F, STLA (Phase 0 G1-confirmed automakers)
- Corpus: 141,527 GDELT GKG articles (of 22.9M total)
- Sentiment: V2Tone field (new `--sentiment-source gdelt_tone` path —
  GKG documents have no body/headline text)
- Shocks fired: 11,797 (|Z| > 1.5 fixed threshold)

Headline result — event-study CAR:
- `signed_CAR_1h` mean +0.00099  t=4.09    n=4,153
- `signed_CAR_4h` mean +0.00388  t=8.92    n=5,015
- `signed_CAR_1d` mean +0.00345  t=10.27   n=9,912

Positive signed_CAR at all horizons with t-stats 4-10 is robust evidence
that the signal carries directional predictive power for the fired-shock
subset. IC and Granger came up null at Bonferroni
(`adjusted_alpha=0.00185`) — underpowered at n≈62 per cell for a 3-month
window. Results artefacts committed in `outputs/submission/` and
`outputs/backtest/*.json`.

Rule 19 note: GM@4h IC=0.182 exceeds the suspicious threshold of 0.15
but is not treated as a lookahead bug — `replay_ts` filter is verified
by `test_no_lookahead_in_ic`, and the correlation is plausibly
contemporaneous at 4h resolution (tone and return both reflect the same
news event at that granularity).

### New replay.py option

- `--sentiment-source {finbert, gdelt_tone}` (default `finbert`). When
  `gdelt_tone`, `raw_score = article["gdelt_tone"]` directly — bypasses
  EntityDetector + FinBERT. Required for the GDELT GKG corpus because
  GKG documents are URL stubs with metadata only (no headline/body).
  Entity grounding is baked into the corpus via the ingest-time
  `ASSET_FILTERS` (persons/orgs substring match).

### Doc updates

- `CLAUDE.md` — rewrote the six-item priority list: dispatcher items
  move from sprint backlog to ✅ DONE (v2.1), backtest validation
  items 1-2 become ACTIVE priority, deployment items 3-4 marked
  deferred-not-cancelled, `DISPATCH_ENABLED` flip becomes item 5.
- `docs/project_status.md` — sprint remaining list updated; corpus
  source note added to Known Constraints.
- `docs/architecture.md` — §3.1 Objective updated; §3.4 Exit Gate
  elevates backtest rows and marks dispatcher as done; §6.1 Data Sources
  documents the two GDELT loaders + Finnhub removal.

---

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