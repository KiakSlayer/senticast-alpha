# ADR-009 — No paid-product signal claim. Ship pipeline + audit only.

**Status:** Accepted
**Date:** 2026-04-20
**Phase:** 1 — Scoring Engine + Webhook (final gate item)
**Supersedes:** §6.4 Tier 2 "uniform directional signal" narrative for the
                Benzinga 2025-2026 corpus.
**Context:** Drafted after the stratified direction audit + stratified CAR
             + FinBERT model-swap + **asset-level permutation test** were
             run on `outputs/backtest/benzinga/` and `outputs/backtest/`
             (GDELT baseline). See `outputs/audit/direction_audit.csv`,
             `outputs/backtest/benzinga/car_results.csv`, and
             `outputs/audit/permutation_asset_class.json` for raw data.

---

## Background

After the `/debugger` fixes (`916c9e1`) and the Benzinga 2025-2026 pipeline
(`8bce027`), a superficial 2/6 direction-agreement at n=6 was correctly
called out as an underpowered verdict. The expanded diagnostic suite
ran four tests in sequence:

1. **Stratified direction audit** — showed metals median bps negative,
   equities positive (n=50+, stratified by asset_class × vix_regime).
2. **Stratified CAR** — metal aggregate signed_CAR_1h t=-2.28 (p≈0.02 on
   a *marginal* interpretation), equity positive directional but t<1.
3. **Model swap (finbert-tone)** — refuted the "swap the model" fix:
   Prosus 0.655 > tone 0.593 on headline macro F1.
4. **Asset-level permutation test** — the decisive check: enumerate all
   210 distinct (3, 2, 2) partitions of the 7-asset universe, compute
   the minimum class t-stat under each partition, and rank the observed
   min_t against that null distribution.

---

## The permutation test result (the reason for this decision)

Shuffling unit: **asset** (not event), per reviewer methodology note.
Event-level shuffling destroys within-asset autocorrelation and inflates
power. Asset-level gives 7! / (3! × 2! × 2!) = **210** distinct
partitions — small enough to **enumerate**, not sample.

Test statistic: **minimum class-level t-stat** across the three classes.
Asks: "if asset class is unrelated to signal sign, how often does some
class in a random partition show a t-stat as extreme as what we observed
for metal?"

| Horizon | Observed min_t | Null p5 | Null p50 | Null p95 | **Observed percentile** |
|---|---:|---:|---:|---:|---:|
| 1h | -2.28 | -2.57 | -1.74 | -1.21 | **40th** |
| 4h | -1.93 | -2.16 | -1.64 | -1.21 | **73rd** |
| 1d | -1.95 | -2.14 | -1.60 | -1.15 | **63rd** |

**One-sided p-values: 0.40 / 0.73 / 0.63.**

Translation: under the null that asset class is unrelated to signal
sign, there is a **40% chance at 1h** that some random partition of
the 7 assets into (3, 2, 2) buckets will produce a t-stat at least as
negative as -2.28. The observed "metals invert at t=-2.28" is
**indistinguishable from noise** under proper asset-label permutation.

Diagnostic: the top-5 most extreme partitions at 4h and 1d *all* place
**GM** into the 2-group. GM drives the apparent inversion, not the metal
asset class. With only 2 assets in each of the 2-groups, a single asset
with a strongly-negative mean signed_CAR skews the cell t-stat
regardless of what label it wears.

---

## Decision

**End Phase 1 with Option 4: ship the pipeline + audit evidence, NOT a
paid directional product.**

Specifically:

1. **Do not add an `asset_class` field to the webhook payload** as a
   product-differentiating claim. The stratified CAR pattern that
   motivated it does not survive permutation testing.
2. **Do not reframe the signal as regime- or asset-class-conditional.**
   The conditioning looks real when you look at the data post-hoc but
   fails the correct null-distribution test.
3. **Keep the existing unconditional webhook** (schema v1, current
   payload) as-is. No product-claim reshaping.
4. **Document what was built and what was tested, honestly.** The
   pipeline is real, the audit methodology is real, the negative result
   is real. That is a defensible Phase 1 exit — just not on an alpha
   claim.

### What we do ship (unchanged from prior commits)

- End-to-end ingestion: Benzinga free-tier newsfeed pull (135,800
  articles, 19,400 unique URLs) with date-chunking around the 10k
  pagination cap.
- FinBERT prescoring with URL-level dedup and broadcast UpdateMany
  (7× speedup over doc-level).
- `stocks_tagged` entity gate routing in `replay.py` (the bug fix
  from `8bce027`, where the Benzinga filter had been unreachable
  behind the precomputed-raw_score shortcut).
- Cooldown dedup, stratified audit, stratified CAR, permutation test
  as **audit infrastructure**, not as live product features.
- Column-collision fix in `load_prices_to_timescale.py`.

### What we stop claiming

- No "metals invert" language in marketing or docs. The correct
  statement is "metals show a median-bps tilt in sample, but permutation
  testing places the observation at the 40th percentile of the
  asset-level null — we cannot reject chance."
- No product-differentiating schema change. The webhook payload keeps
  `direction` as the single sentiment-polarity field.

### What the Phase 1 exit actually looks like

Per original gates (docs/project_status.md):

| Gate | Status |
|---|---|
| Headline F1 ≥ 0.60 | PASS (0.6549) |
| Negative-class F1 ≥ 0.75 | PASS (0.795) |
| Dispatcher live | Engineering-complete, DISPATCH_ENABLED=False |
| Public URL | Open |
| Backtest slide | Backtest evidence is **negative** — no alpha claim |

Deployment work (Hetzner + Caddy + HTTPS) remains on the critical path
for the "public URL" gate. The backtest slide becomes a **methodology
demonstration** rather than an alpha pitch: the pipeline runs
end-to-end, the audit framework is rigorous enough to catch the
stratification-illusion trap the unified-aggregate-after-flip test
would have fallen into, and no false alpha claim is being shipped.

---

## Consequences

**Positive:**

- Phase 1 exits with no dishonest marketing. The methodology is
  defensible to an advisor in a way that a cherry-picked "metals
  invert at t=-2.28" headline would not have been.
- Zero risk of shipping a feature that later gets invalidated as the
  Benzinga corpus grows.
- Reviewer's instinct ("the conditioning itself needs a permutation
  p-value to be real") is now enshrined in the audit stack and will
  automatically protect against future data-mining-by-stratum mistakes.

**Negative:**

- No paid signal product at Phase 1 exit. Senticast ships as a
  freemium observability + audit tool, not as a paid alpha webhook.
- Marketing narrative has to be rewritten in "negative results are
  still results" mode — harder to sell, more defensible long-term.
- Equity-only ship (Option 2) and regime-conditional ship (Option 3)
  are both off the table until either (a) more data accumulates or
  (b) a new scoring model delivers a materially different positive-
  class F1.

**Neutral / open follow-ups (not blocking Phase 1 exit):**

- If the Benzinga corpus grows past 1,000 unique shock-relevant
  events, re-run the permutation test. Power should increase and
  residual structure — if any exists — may survive permutation.
- Body-level FinBERT F1 eval is still blocked on labeled body data.
  A one-day labeling sprint on 100 Benzinga bodies would unlock the
  0.80 gate assessment. Deferred until post-Phase-1 if useful.
- LLM zero-shot scoring (GPT-4/Claude) as a Phase 2 model candidate:
  retains the infrastructure, changes only the scorer. Would unlock
  a fresh permutation test with stronger positive-class detection.

---

## Evidence artifacts

- `outputs/audit/permutation_asset_class.json` — **the decisive file**;
  contains observed min_t, null distribution quantiles, and the top
  most-extreme partitions at the chosen horizon.
- `outputs/audit/direction_audit.csv` — 101-event stratified direction
  audit with asset_class × vix_regime columns.
- `outputs/backtest/benzinga/car_results.csv` — per-event signed_CAR
  used as the permutation-test input.
- `outputs/backtest/benzinga/fired_shocks.unique.jsonl` — shock source.
- Commit `a19117a` — stratified analysis + model swap + CAR fix.
- Commit `8bce027` — Benzinga corpus + pipeline + stocks_tagged gate.
- Commit `916c9e1` — /debugger original fixes.

## Methodology note for the next audit cycle

Never use the "unified-aggregate-after-flip" statistic. It is invalid
because the sign choice was made after looking at the data. If a future
analyst is tempted to compute "signed_CAR_1h with metal direction
inverted" and call that the verdict, the correct response is to run
the permutation test instead. Keep
`scripts/permutation_test_asset_class.py` as the template.
