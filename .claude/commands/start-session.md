```markdown
# Session Startup Protocol

Run this at the beginning of every Claude Code session before
writing any code, generating any files, or making any suggestions.

## Step 1 — Load Project Context
Read the following files in this order:
1. CLAUDE.md
2. project_spec.md

Do not proceed until both files are read.

## Step 2 — Confirm Active Phase
State the current phase out loud before anything else.
Expected answer: PHASE 0 — PROOF OF CONCEPT.

If any file or prior conversation suggests Phase 1+ work has
begun without a confirmed Granger PASS, flag this immediately
and run granger-check before continuing.

## Step 3 — Check Notebook State
Read senticast_poc.ipynb if it exists.
Identify which steps (1–7) have been completed:
- Step is COMPLETE if its code cell exists and has output.
- Step is IN PROGRESS if its code cell exists but has no output.
- Step is NOT STARTED if the cell does not exist yet.

Report the status of all 7 steps in a short table:

| Step | Title | Status |
|------|-------|--------|
| 1 | Environment Verification | ? |
| 2 | Price Data Pull | ? |
| 3 | News Data Pull | ? |
| 4 | CEO-Targeted Sentiment Extraction | ? |
| 5 | S_surprise Baseline | ? |
| 6 | Cross-Correlation Analysis | ? |
| 7 | Granger Causality Test | ? |

## Step 4 — Confirm Today's Target Step
Ask the user exactly one question:
"Which step are we working on today (1–7)?"

Wait for the answer before doing anything else.

## Step 5 — Load Step Context
Once the user confirms the step, read the corresponding section
in project_spec.md before writing any code.

Summarize in 3 bullet points:
- What this step builds
- What its inputs are
- What its output files are

Then ask: "Ready to proceed?"
Wait for confirmation before writing any code.

## Step 6 — Remind Phase 0 Constraints
Before writing the first line of code, state:
"Reminder: We are in Phase 0. The following are NOT permitted
in this session: Docker, PostgreSQL, MongoDB, Streamlit, FastAPI,
Next.js, XGBoost, scikit-learn, Polygon.io, Alpaca, or any live
trading logic."

## Important Behavioural Rules
- One step per session. If the user asks to do two steps in one
  session, complete the current step fully first, then ask if they
  want to continue or start a new session.
- Use /compact if context reaches 50% usage. Do not wait until
  the context is full.
- Use Plan Mode (Shift+Tab x2) automatically for Step 4 and
  Step 7 — these are the two highest-risk cells in the notebook.
- Add "think hard" internally for Step 4 (FinBERT entity
  isolation logic) and Step 7 (Granger test structure) even if
  the user does not explicitly request it.
- Every code cell must be preceded by a markdown explanation cell.
  Flag this if the user asks to skip it.
- Sentiment must always be extracted relative to the CEO entity
  name, never the ticker symbol. Add a code comment flagging this
  rule in every cell that touches FinBERT output.
```