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

Status values: COMPLETE · IN PROGRESS · NOT STARTED · BLOCKED

Determine status by checking which files and services exist in
the repository. If a file exists and has no obvious errors,
mark IN PROGRESS. If tests pass for it, mark COMPLETE.

---

## Step 4 — Confirm Today's Target Workstream

Ask the user exactly one question:

"Which workstream are we focusing on today?"

Provide a numbered list of the incomplete workstreams from Step 3
so the user can pick by number.

Wait for the answer before doing anything else.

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