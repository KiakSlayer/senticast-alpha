# Session Startup Protocol

Run this at the beginning of every Claude Code session before
writing any code, generating any files, or making any suggestions.

---

## Step 1 — Load Project Context

Read the following files in this order:
1. CLAUDE.md
2. docs/project_spec.md
3. docs/architecture.md

Do not proceed until all three files are read.

---

## Step 2 — Confirm Active Phase and Status

State the following before anything else:

- **Active phase:** Phase 1 — Scoring Engine + Webhook Product (85% complete)
- **Active sprint:** Apr 13–24 2026 — 6 items remaining
- **G1 status:** PERMANENTLY CLEARED (p < 0.05 at 1h + 4h on GM + F)
- **Phase 0 notebook:** Archived. Read-only. Do not modify.

If any prior conversation or file suggests Phase 2+ work has
begun without a confirmed Phase 1 gate, flag this immediately
and run `/granger-check` before continuing.

---

## Step 3 — Report Phase 1 Workstream Status

Check the current state of the Phase 1 deliverables.
Report status in a short table:

| Workstream | Deliverable | Status |
|------------|-------------|--------|
| NLP pipeline | FinBERT refactored into `backend/nlp/finbert.py` | ? |
| NLP pipeline | spaCy NER refactored into `backend/nlp/entity_filter.py` | ? |
| NLP pipeline | FinBERT **headline** macro F1 ≥ 0.60 on 240-row test set | ? |
| NLP pipeline | FinBERT **headline** negative-class F1 ≥ 0.75 | ? |
| NLP pipeline | FinBERT **body-level** F1 ≥ 0.80 on 200+ Benzinga rows | ? |
| Signal engine | S_surprise in `backend/features/s_surprise.py` (with `replay_ts`) | ? |
| Signal engine | W_t decay in `backend/features/decay.py` | ? |
| Signal engine | Shock detector in `backend/features/shock_detector.py` | ? |
| Signal engine | VIX regime gate in `backend/features/regime.py` | ? |
| Data vendors | Polygon.io streaming (yfinance removed) | ? |
| Data vendors | Benzinga webhooks live (GDELT removed) | ? |
| Storage | TimescaleDB hypertable writing scores | ? |
| Storage | MongoDB storing raw news articles | ? |
| API | FastAPI `/v1/assets/{symbol}/sentiment` responding | ? |
| API | FastAPI `/v1/assets/{symbol}/related` responding | ? |
| Infra | `docker-compose up` starts full stack cleanly | ? |
| Webhook | DB migration 002 — subscriptions + delivery tables | ? |
| Webhook | `POST/DELETE /v1/alerts/subscribe` + delivery log endpoint | ? |
| Webhook | `backend/workers/dispatch_tasks.py` — Celery dispatcher + HMAC | ? |
| Webhook | Dispatcher hooked into `shock_detector.py` + `DISPATCH_ENABLED` flag | ? |
| Webhook | E2E dry-run — synthetic shock → signed POST → subscriber receipt | ? |
| Deployment | Public HTTPS URL on Hetzner CX22 + Caddy + custom domain | ? |
| Deployment | Static landing page — hero, sample payload, beta signup | ? |
| Validation | Backtest replay CLI + ≥ 1 Z-vs-price chart for real event | ? |
| Backtest | `fetch_prices_yfinance.py` — 7 resolutions, 7 assets | ? |
| Backtest | `fetch_corpus_gdelt.py` — GDELT 2023–2024 corpus | ? |
| Backtest | `entity_detector.py` — 3-layer hybrid NER | ? |
| Backtest | `replay.py` — full corpus run (`--source gdelt`) | ? |
| Backtest | `ic.py` — multi-resolution IC (1h/4h/1d) | ? |
| Backtest | `car.py` — multi-resolution CAR + auto-select | ? |
| Backtest | `granger.py` — full corpus multi-asset | ? |
| Backtest | `price_discovery.py` — 5min price discovery curve | ? |
| Backtest | `ablation.py` — entity detection layers | ? |
| Backtest | `generate_submission.py` — LaTeX + PNG figures | ? |

Status values: COMPLETE · IN PROGRESS · NOT STARTED · BLOCKED

Determine status by checking which files and services exist in
the repository. If a file exists and has no obvious errors,
mark IN PROGRESS. If tests pass for it, mark COMPLETE.

---

## Step 3.5 — Data Availability Check (backtest tasks only)

Run these checks at session start to understand what data is available
before picking a backtest task. Skip if today's focus is a non-backtest
workstream.

**Price data (TimescaleDB):**
```bash
docker-compose exec timescaledb psql -U senticast -d senticast -c "
SELECT asset_symbol, bar_interval,
       COUNT(*) as rows,
       MIN(timestamp)::date as from_date,
       MAX(timestamp)::date as to_date
FROM ohlcv_prices
GROUP BY 1,2 ORDER BY 1,2;"
```

**Article corpus (MongoDB):**
```bash
docker-compose exec api python -c "
import asyncio
from db.mongo import get_db
async def check():
    db = get_db()
    result = await db.articles.aggregate([
        {'\$group': {
            '_id': '\$asset_symbol',
            'count': {'\$sum': 1},
            'from': {'\$min': '\$published_at'},
            'to': {'\$max': '\$published_at'}
        }},
        {'\$sort': {'_id': 1}}
    ]).to_list(None)
    for r in result:
        print(r)
asyncio.run(check())"
```

**Warnings:**
- ⚠️  If `ohlcv_prices` is empty → run task 9 (fetch prices) first
- ⚠️  If MongoDB articles < 1,000 → run task 10 (GDELT corpus) first
- ⚠️  If TF-IDF vocab missing (`data/entity/tfidf_vocab.json`) → run task 11 first

---

## Step 4 — Confirm Today's Target Workstream

Ask the user exactly one question:

"Which workstream are we focusing on today?"

Provide a numbered list of the incomplete workstreams from Step 3
so the user can pick by number.

Wait for the answer before doing anything else.

---

## Step 4.5 — Backtest Pipeline Command Reference

When the user selects a backtest task, use these exact commands.
Tasks must run in dependency order: 9 → 10 → 11 → 12 → 13 → 14 → 15 → 16 → 17 → 18.

**9. Fetch price data** (run once — takes 5–10 min, caches to Parquet)
```bash
python backend/backtest/fetch_prices_yfinance.py \
  --assets GM F STLA BTC ETH GLD SLV SPY VIX \
  --intervals 5min 15min 30min 1h 4h 1d 1wk
```
Tier 1 (1d, 1wk): full history, no limit.
Tier 2 (1h, 4h): ~730 days from pull.
Tier 3 (5min, 15min, 30min): ~60 days from pull — price discovery only.

**10. Build GDELT corpus** (run once — takes 30–60 min, ~50k–200k articles)
```bash
python backend/backtest/fetch_corpus_gdelt.py \
  --from 2023-01-01 --to 2024-12-31
```
After fetching GDELT metadata, attempt full body extraction via `newspaper4k`
(1 req/sec, 10s timeout, skip if body < 100 chars). Expected yield: 40–70%.
MongoDB schema: `body` (str|null), `body_extracted` (bool),
`body_extraction_failed` (bool). Text routing in entity_detector.py:
```python
text = article.get("body") or article.get("headline")
text_source = "body" if article.get("body") else "headline"
```
Record `text_source` in `backtest_events.jsonl` to enable IC stratification
(IC_body_only vs IC_headline_only).

**11. Build TF-IDF entity vocabulary** (requires task 10 complete)
```bash
python backend/nlp/entity_detector.py \
  --build-vocab --corpus-source gdelt
```
Output: `data/entity/tfidf_vocab.json` — top-50 discriminative terms per asset.

**12. Run full corpus replay** (requires tasks 10 + 11 complete)
```bash
python backend/replay.py --source gdelt \
  --assets GM F STLA BTC ETH GLD SLV \
  --from 2023-01-01 --to 2024-12-31 \
  --entity-layers alias,tfidf,finbert
```

**13. Run IC analysis — multi-resolution** (requires task 12)
```bash
python -m backtest.ic --intervals 1h 4h 1d
```
Outputs `outputs/submission/ic_table.png` + `.tex` (Figure 1).
IC > 0.15 triggers WARNING + `suspicious=true` — investigate lookahead before continuing.

**14. Run CAR analysis — multi-resolution** (requires task 12)
```bash
python -m backtest.car
```
Outputs `outputs/submission/chart_aggregate_car.png` (Figure 3) +
`outputs/submission/event_registry.csv` (Table 1).

**15. Run Granger analysis — full corpus** (requires task 12)
```bash
python -m backtest.granger --intervals 1h 4h 1d --lags 1 2 4
```
Outputs `outputs/submission/granger_table.png` + `.tex` (Figure 4).
Bonferroni correction applied: adjusted alpha = `0.05 / (7 × 3 × 3)` = 0.00079.

**16. Generate price discovery curve** (requires recent real shocks OR synthetic fixture)
```bash
python -m backtest.price_discovery --interval 5min
```
Outputs `outputs/submission/chart_discovery_{asset}_{date}.png` (Figure 2).
Uses 5min bars — limited to ~60 days from pull. If no recent real shocks,
uses synthetic fixture (labeled clearly as such in the figure caption).

**17. Run ablation study** (requires task 12)
```bash
python -m backtest.ablation
```
Three runs: alias-only vs alias+tfidf vs full hybrid.
Outputs `outputs/submission/ablation_table.png` + `.tex` (Figure 5).

**18. Generate submission figures** (requires tasks 13–17 complete)
```bash
python -m backtest.generate_submission
```
Compiles all `outputs/submission/` figures into final LaTeX-ready bundle.

> **Execution order:** 9 → 10 → 11 → 12 → 13 → 14 → 15 → 16 → 17 → 18.
> Each step depends on the previous. Check data availability (Step 3.5) before starting.

---

## Step 5 — Load Workstream Context

Once the user confirms the workstream, read the relevant section
in `docs/architecture.md` and `docs/project_spec.md` before
writing any code.

Summarize in 3 bullet points:
- What this workstream builds
- What its inputs and dependencies are
- What its output files or endpoints are

Then ask: "Ready to proceed?"
Wait for confirmation before writing any code.

---

## Step 6 — Remind Phase 1 Constraints

Before writing the first line of code, state:

"Reminder: We are in Phase 1. The following are NOT permitted
in this session: X/Reddit ingestion, RoBERTa-fin, Kafka,
Next.js, Stripe billing, Prometheus/Grafana paid tier,
ECS/EKS, or any broker API integration."

---

## Important Behavioural Rules

- **One workstream per session.** If the user asks to jump between
  workstreams, complete the current one first or explicitly confirm
  the switch.

- **Use Plan Mode (Shift+Tab ×2) for:** NLP pipeline refactoring,
  TimescaleDB schema changes, webhook dispatcher design, any API
  design that affects the paid tier gating logic.

- **Apply extended reasoning for:** FinBERT entity isolation logic
  (the CEO/asset targeting rule must be preserved exactly),
  HMAC signing implementation, and any schema migration that touches
  the `sentiment_scores` hypertable.

- **Use `/compact` if context reaches 50% usage.** Do not wait
  until the context is full.

- **Every production function that touches model output must include
  a comment stating:** "# RULE: sentiment extracted relative to
  entity name, never ticker symbol broadly."

- **Flag and reject immediately if the user suggests:**
  - Using yfinance (deprecated)
  - Using GDELT (deprecated)
  - Adding Streamlit (replaced by Next.js at Phase 3)
  - Any broker API or trade execution logic (permanently out of scope)

- **Outbound webhooks must be HMAC-SHA256 signed.** Use
  `hmac.compare_digest` for constant-time comparison on the
  subscriber side. Include `X-Senticast-Signature` on every POST.

- **`DISPATCH_ENABLED` must be `False` until the E2E dry-run passes.**
  Never set it `True` before a synthetic shock has been verified
  at the subscriber URL. Never remove the flag.

- **`compute_z_score` must accept `replay_ts` and filter
  `ts < replay_ts`.** Any replay that reads future data is a
  backtest contamination bug — stop and fix before continuing.

- **Propagated signals must be tagged `source_type = 'propagated'`**
  in every DB record, webhook payload, and API response. Never
  surface a propagated signal as primary.

- **Do not suggest Phase 2+ work** unless the user explicitly asks
  to plan ahead, and even then label it clearly as future scope.

- **Sprint non-negotiables — never drop:**
  the dispatcher, one backtest slide, the public URL, the FinBERT
  gate ADR. Everything else in the sprint can slip; these cannot.

- **GitHub commit discipline:** Commit after each completed
  workstream. Tag Phase 1 gate completion as `phase1-complete`.