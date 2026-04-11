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
- Next.js frontend
- Stripe billing or auth layer
- Prometheus / Grafana observability
- ECS / EKS infrastructure

Run this checklist and stop if any item fails.

### Checklist

1. Is FinBERT **headline** macro F1 ≥ 0.60 confirmed on the 240-row labeled test set?
2. Is FinBERT **headline** negative-class F1 ≥ 0.75 confirmed?
3. Is FinBERT **body-level** F1 ≥ 0.80 confirmed on 200+ Benzinga article bodies?
   *(If still BLOCKED on Benzinga bodies, note this explicitly — it does not
   block the webhook dispatcher or deployment, but does block body-level gate.)*
4. Is Benzinga webhooks ingesting real-time headlines without gaps?
5. Is Polygon.io streaming 1h / 4h bars for all target assets?
6. Does `docker-compose up` start the full stack cleanly?
7. Is TimescaleDB writing sentiment scores with timestamps?
8. Is `/v1/assets/{symbol}/sentiment` returning live scores?
9. Is yfinance fully removed from all production code paths?
10. Is GDELT fully removed from all production code paths?
11. Is the outbound webhook dispatcher live? (`dispatch_tasks.py`, HMAC signing, retry policy)
12. Is the E2E dry-run complete? (synthetic shock → signed POST → verified receipt at subscriber URL)
13. Is the public HTTPS URL live? (Hetzner CX22 + Caddy + custom domain)
14. Is there at least one backtest slide? (Z-vs-price chart for a real historical event)

### If Any Non-Blocked Item Above is NO

Do NOT generate Phase 2+ code.

Print this message exactly:

  "Phase 1 gate is not cleared. Phase 2 work cannot begin until
  all Phase 1 exit criteria are confirmed. Check which item above
  failed and complete Phase 1 first."

Then identify which Phase 1 workstream is likely incomplete based
on which checklist items failed:
- Items 1–3: NLP pipeline not fully validated
- Items 4–6: Data vendors or Docker not set up
- Items 7–8: Database or API layer not running
- Items 9–10: Deprecated Phase 0 tooling still present
- Items 11–12: Webhook dispatcher not shipped (critical path)
- Item 13: Public deployment not live
- Item 14: Backtest retrospective not complete

### If All Items Are YES (or body-level is explicitly BLOCKED/deferred)

Confirm: "Phase 1 gate CLEARED. You may proceed to Phase 2 planning."

Remind the user:
- X Filtered Stream API is the first new dependency at Phase 2
- RoBERTa-fin requires a separate fine-tuned checkpoint from FinBERT
- Kafka replaces Celery for high-throughput event flow — plan the
  topology before coding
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
- source_url is mandatory on all news-derived scores — never null
- Outbound webhooks must be HMAC-SHA256 signed — `X-Senticast-Signature`
  on every POST; subscribers verify with `hmac.compare_digest`
- `DISPATCH_ENABLED` must be `False` until the E2E dry-run passes —
  never remove the flag
- `compute_z_score` must accept `replay_ts` and filter `ts < replay_ts` —
  future data in a replay is a contamination bug
- Propagated signals must be tagged `source_type = 'propagated'`
  in every DB record, webhook payload, and API response — never
  surface as primary