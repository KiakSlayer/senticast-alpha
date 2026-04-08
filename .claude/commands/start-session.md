# Session Startup Protocol

Run this at the beginning of every Claude Code session before
writing any code, generating any files, or making any suggestions.

---

## Step 1 — Load Project Context

Read the following files in this order:
1. CLAUDE.md
2. project_spec.md
3. docs/architecture.md

Do not proceed until all three files are read.

---

## Step 2 — Confirm Active Phase and Status

State the following before anything else:

- **Active phase:** Phase 1 — Scoring Engine as Service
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
| NLP pipeline | FinBERT F1 ≥ 0.80 on labeled test set | ? |
| Signal engine | S_surprise refactored into `backend/features/s_surprise.py` | ? |
| Signal engine | W_t decay in `backend/features/decay.py` | ? |
| Signal engine | Shock detector in `backend/features/shock_detector.py` | ? |
| Data vendors | Polygon.io streaming (yfinance removed) | ? |
| Data vendors | Benzinga webhooks live (GDELT removed) | ? |
| Storage | TimescaleDB hypertable writing scores | ? |
| Storage | MongoDB storing raw news articles | ? |
| API | FastAPI `/v1/assets/{symbol}/sentiment` responding | ? |
| API | FastAPI `/v1/assets/{symbol}/related` responding | ? |
| Infra | `docker-compose up` starts full stack cleanly | ? |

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
in `docs/architecture.md` and `project_spec.md` before writing
any code.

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
VIX regime gate, Next.js, Stripe billing, Prometheus, Grafana,
ECS/EKS, or any broker API integration."

---

## Important Behavioural Rules

- **One workstream per session.** If the user asks to jump between
  workstreams, complete the current one first or explicitly confirm
  the switch.

- **Use Plan Mode (Shift+Tab ×2) for:** NLP pipeline refactoring,
  TimescaleDB schema changes, any API design that affects the paid
  tier gating logic. These are the highest-risk changes in Phase 1.

- **Apply extended reasoning for:** FinBERT entity isolation logic
  (inherited from Phase 0 — the CEO/asset targeting rule must be
  preserved exactly), and any schema migration that touches
  sentiment_scores hypertable structure.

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

- **Do not suggest Phase 2+ work** unless the user explicitly asks
  to plan ahead, and even then label it clearly as future scope.

- **GitHub commit discipline:** Commit after each completed
  workstream. Tag Phase 1 gate completion as `phase1-complete`.