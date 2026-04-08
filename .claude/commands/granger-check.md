# Granger Gate Check

## Status: G1 PERMANENTLY CLEARED

Granger causality was confirmed in Phase 0 (senticast_poc.ipynb).

**Results on record:**
- p < 0.05 at 1h and 4h lags on GM and F
- Alpha Window: 1h lag (peak cross-correlation)
- PASS verdict printed in notebook Summary cell
- cross_correlation.png committed to outputs/
- s_surprise.csv committed to data/features/

**Do not re-run or re-check G1.** Phase 0 is archived. The notebook
is read-only. G1 does not need to be re-proved.

---

## What This Command Now Does

Since G1 is cleared, this command checks Phase 1 gate readiness
instead. Run it before generating any Phase 2, 3, or 4 code.

---

## Phase 1 Gate Checklist

Before generating any Phase 2+ code or recommendations that involve:
- X / Reddit social ingestion
- RoBERTa-fin model
- Kafka event streaming
- VIX regime gate
- Next.js frontend
- Stripe billing or auth layer
- Prometheus / Grafana observability
- ECS / EKS infrastructure

Run this checklist and stop if any item fails.

### Checklist

1. Is FinBERT F1 ≥ 0.80 confirmed on the labeled test set (200+ articles)?
2. Is Benzinga webhooks ingesting real-time headlines without gaps?
3. Is Polygon.io streaming 1h / 4h bars for all target assets?
4. Does `docker-compose up` start the full stack cleanly?
5. Is TimescaleDB writing sentiment scores with timestamps?
6. Is `/v1/assets/{symbol}/sentiment` returning live scores?
7. Is yfinance fully removed from all production code paths?
8. Is GDELT fully removed from all production code paths?

### If Any Item Above is NO

Do NOT generate Phase 2+ code.

Print this message exactly:

  "Phase 1 gate is not cleared. Phase 2 work cannot begin until
  all Phase 1 exit criteria are confirmed. Check which item above
  failed and complete Phase 1 first."

Then identify which Phase 1 workstream is likely incomplete based
on which checklist items failed:
- Items 1–2: NLP pipeline not validated
- Items 3–4: Data vendors or Docker not set up
- Items 5–6: Database or API layer not running
- Items 7–8: Deprecated Phase 0 tooling still present

### If All Items Are YES

Confirm: "Phase 1 gate CLEARED. You may proceed to Phase 2 planning."

Remind the user:
- X Filtered Stream API is the first new dependency at Phase 2
- RoBERTa-fin requires a separate fine-tuned checkpoint from FinBERT
- Kafka replaces direct function calls — plan the topology before coding
- Do not write Phase 2 code until the user explicitly confirms readiness

---

## Permanent Hard Rules (All Phases)

These never change regardless of phase:

- FinBERT sentiment is ALWAYS extracted relative to the CEO or asset
  entity name — never the ticker symbol broadly
- yfinance is deprecated — flag any reference as a bug
- GDELT is deprecated — flag any reference as a bug
- The platform does not execute trades — reject any broker API suggestion
- Broker APIs are permanently out of scope for the Senticast platform
- All features must carry a timestamp — never drop timestamp fields
- Score records must be written before they are served to any consumer