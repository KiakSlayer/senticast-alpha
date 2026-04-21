# Backtest Methodology — Senticast Phase 1

Canonical methodology document for the Phase 1 backtest and Phase 3 chart
bundle. Every constant in this document is paired with a source-file
pointer so a reviewer can verify that the stated decision matches the
code. Outstanding work belongs in `docs/project_status.md`, not here —
this document describes only decisions already in effect.

**Status:** ship-gate cleared 2026-04-20. Lookahead audit passed with
max |delta| = 0.0 across 10 seeded primary events. See section 11 for
findings.

---

## 1. Data stack

Three decoupled ingestion corpora feed the pipeline. Each has a defined
time envelope and a declared purpose:

| Source        | Window                       | Purpose                                          |
|---------------|------------------------------|--------------------------------------------------|
| GDELT 2.0     | 2023-01-01 → 2026-03-31      | Audit history; not used live (CLAUDE.md rule 3) |
| Benzinga news | 2025-01-01 → 2026-04-17      | Primary corpus — 135,779 articles, 19,400 unique URLs, **101 primary events** post-dedup |
| yfinance 1d   | 2021-01-01 → 2026-04-17      | Continuous daily bars — 7 tradeable assets + SPY (benchmark) + VIX (macro overlay) |
| yfinance 1h/4h| 2024-04-12 onward            | 730-day rolling window (yfinance intraday ceiling) — Granger-validated alpha window resolution |
| Polygon 1m    | ±12h per-event (2025+)       | Lazy cache, ≈101 parquets once prefilled — `backend/backtest/price_fetch.py:219` |

Per-corpus reorganized layout lives under `outputs/{corpus}/{date-range}/`
via the registry at `backend/backtest/paths.py:31`. GDELT and Benzinga
results no longer collide.

---

## 2. Point-in-time discipline

Every baseline query filters on **strict inequality** `ts < event.ts` —
never `ts <= event.ts`. An article observed at exactly the event timestamp
is the article being scored and must not enter its own baseline.

- **Enforcement:** `backend/features/s_surprise.py:52`
  (`history = history[history.index < replay_ts]`)
- **Window:** 30 days ending strictly before `replay_ts` — `backend/features/s_surprise.py:27`
  (`WINDOW_DAYS = 30`)
- **`replay_ts` convention:** CLAUDE.md rule 9 — every function touching
  the Z computation accepts a `replay_ts` parameter; production callers
  leave it `None`.
- **Audit result:** `scripts/audit_lookahead.py` run on 2026-04-20 with
  seed=42 on 10 random primary events returned **10/10 PASS, max |delta|
  = 0.0**. Evidence: `outputs/audit/lookahead_audit.csv`. Re-run on any
  change to `s_surprise.py`, `replay.py`, or `shock_detector.py`.

The Phase 3 chart loader applies the same discipline at a different layer:
its beta-estimation window deliberately excludes the 10-day
contamination zone ending at `t0` — `backend/backtest/loader.py:158`
(`_estimate_beta(..., lookback_days=60, gap_days=10)`).

---

## 3. Event definition

Bar-level shock fires are deduplicated into **primary events** via a
per-asset cooldown window:

| Asset       | Cooldown | Code                              |
|-------------|----------|-----------------------------------|
| BTC, ETH    | 900 s    | `backend/features/dedup.py:41` (`_CRYPTO_COOLDOWN_S`) |
| GM, STLA, F | 1800 s   | `backend/features/dedup.py:42` (`_EQUITY_COOLDOWN_S`) |
| GLD, SLV    | 1800 s   | Default equity cooldown — `backend/features/dedup.py:56` |
| Unknown     | 1800 s   | Conservative default — `backend/features/dedup.py:55` |

Crypto is tighter (15 minutes) because the underlying moves 24/7 and new
information is incorporated on a shorter timescale.

**Direction** is derived directly from the Z sign:
- `up`   if `s_surprise > 0`
- `down` if `s_surprise < 0`

Derived at event creation — `backend/backtest/loader.py:104`
(`df["direction"] = df["s_surprise"].apply(lambda z: "up" if z >= 0 else "down")`).

**Source types:**
- `primary`   — direct NLP output from article text; the 101 events here
- `propagated` — cross-asset graph spill (not yet implemented in this
  phase; see `docs/decisions/` for the deferred ADR)

Propagated signals, once live, carry `source_type = 'propagated'` in every
DB record, webhook payload, and API response (CLAUDE.md rule 10).

---

## 4. Benchmark choice per asset class

| Asset class | Benchmark | Model                                   |
|-------------|-----------|-----------------------------------------|
| Equities (GM, F, STLA) | SPY | Market model — OLS beta on daily closes |
| Metals (GLD, SLV)      | SPY | Approximation — no dedicated metals benchmark maintained; documented in `backend/backtest/loader.py:58` |
| Crypto (BTC, ETH)      | SELF | Raw returns (self-benchmark → beta = 0 by construction) — `backend/backtest/loader.py:64` |

**Beta window:** `[t0 - 70d, t0 - 10d]` on daily closes. The 10-day
contamination gap follows MacKinlay 1997 — `backend/backtest/loader.py:158`.
Insufficient coverage (< 10 observations) falls back to beta = 1.0 —
`backend/backtest/loader.py:163`.

**Intraday beta:** sub-daily horizons use raw returns (no beta
adjustment). We do not maintain an intraday SPY series dense enough to
support a clean per-minute market model — `backend/backtest/loader.py:219`.

---

## 5. CAR sign convention

`signed_CAR = shock_sign × abnormal_return`
where `shock_sign = +1` for UP shocks, `-1` for DOWN shocks.

A positive `signed_CAR` means the price moved in the predicted direction,
regardless of whether the absolute return was positive or negative.
Implementation: `backend/backtest/loader.py:204`
(`sign = 1.0 if direction == "up" else -1.0`).

Aggregated `signed_CAR > 0` at a horizon means the signal direction
matched price direction on average across the cohort.

---

## 6. Horizon list

Six horizons are reported: `+15m, +30m, +1h, +4h, +1d, +5d` —
`scripts/chart_cohort_forest.py:31`.

| Horizon | Source                                              | Rationale |
|---------|-----------------------------------------------------|-----------|
| +15m    | 1m cache preferred; 1h parquet fallback            | Price-discovery start |
| +30m    | same                                               | Price-discovery mid |
| +1h     | 1h continuous parquet                              | Phase 0 Granger-validated alpha window |
| +4h     | 1h continuous parquet                              | Alpha-window tail |
| +1d     | 1d continuous parquet (anchor-to-anchor)           | Daily-close baseline |
| +5d     | 1d continuous parquet                              | Drift context (not an alpha claim) |

**Why +1m and +5m are omitted:** signed CAR over a single 1m or 5m bar
is dominated by bid/ask bounce and quoting noise — the signal/noise ratio
drops below what can be distinguished from zero at n = 101. Adding them
would inflate the horizon grid with non-diagnostic cells.

**Why +5d is the longest:** the Phase 0 thesis is a 1–4 h alpha window.
+5d is included for drift context (post-event reversion / continuation
patterns), not as part of the alpha claim. A reviewer should read +5d
as "did the market digest the news within a week?" — not as a tradeable
edge.

---

## 7. Threshold

**Base:** `|Z| > 1.5` — `backend/features/shock_detector.py:22`
(`SHOCK_THRESHOLD: float = 1.5`). Rationale: academic convention and the
calibration knee from the Phase 0 PoC on GM/F Granger data.

**VIX-aware adjustment:**
- VIX < 20 (risk-on): threshold = 1.5
- VIX > 30 (risk-off): threshold = 2.0 — `backend/features/shock_detector.py:7`
- 20 ≤ VIX ≤ 30: linear interpolation between 1.5 and 2.0 —
  `backend/features/regime.py`
- VIX unavailable: defaults to 1.5 (risk-on) — `backend/features/shock_detector.py:95`

**Robustness sweep:** `scripts/robustness_sweep.py` re-runs the cohort CAR
at `|Z| ∈ {1.3, 1.5, 1.7, 2.0}` — `scripts/robustness_sweep.py:37`. The +1h
aggregate sign is **not stable** across those thresholds at current n;
see results in `outputs/benzinga/2025_2026/charts/cohort/06_robustness.csv`
and section 11.

---

## 8. Confidence floor

FinBERT softmax max-class probability `< 0.55` is discarded before the
article enters the Z-computation pipeline — `backend/nlp/finbert.py:10`
(module docstring) and `backend/nlp/eval_finbert.py:207` (evaluation table).

The 0.55 knee came from FinBERT PhraseBank calibration at Phase 0:
below 0.55, max-probability distribution is flat (model uncertain);
above 0.55 the model sharply picks one class. Headlines with a
max-probability tie near 0.5 are exactly the confused calls we want to
drop from the signal stream.

---

## 9. Engagement weighting

Social ingestion applies a compressive transform:
`engagement_weight = log1p(likes + retweets + upvotes)`

This is the Phase 2 RoBERTa-social path. **The Benzinga corpus does not
carry engagement metadata** — engagement-weighted scoring is stubbed in
Phase 1 (`backend/nlp/roberta_social.py` — Phase 2 stub only) and does
not affect any number in this document. It is documented here because
the same field appears in live API payloads for Phase 2 consumers.

---

## 10. Known limitations

- **yfinance intraday ceiling (730 days):** pre-April-2024 events cannot
  be analyzed at 1h or 4h resolution — `backend/backtest/price_loader.py:20`
  (`VALID_CONTINUOUS = {"1wk", "1d", "4h", "1h"}`).
- **Polygon free tier (2-year history):** pre-April-2024 events cannot
  be cached at 1m — `backend/backtest/price_fetch.py:36`
  (`_FREE_TIER_YEARS = 2`).
- **Sample size:** n = 101 primary events is **underpowered** for
  directional hypothesis testing at asset-class granularity. The Phase 1
  audit concluded the signal cannot be distinguished from zero at this n.
- **Single-region equity coverage:** US exchanges only (GM, F, STLA,
  GLD, SLV). No international overlap; no ADR adjustments.
- **No slippage / transaction-cost model:** signed CAR is pre-cost.
  Charts include a ±20 bps dashed reference for round-trip cost context
  but do not net it out — `scripts/chart_cohort_forest.py:175`.
- **English-language only:** FinBERT and the Benzinga ingest both assume
  English. Non-English headlines are silently dropped upstream of the
  Z computation.
- **Benchmark approximation for metals:** SPY is used for GLD and SLV
  in the absence of a maintained metals-specific benchmark —
  `backend/backtest/loader.py:58`. Metal-class results should be read
  with this caveat.

---

## 11. Audit findings — post-prefill update

All figures below are computed with the **full Polygon 1-minute intraday
cache** (98 / 101 events cached 2026-04-20; 3 failures are weekend/holiday
equity windows with no bars). The prior pinned numbers (pre-prefill) used
the 1 h continuous parquet as a fallback for sub-hourly horizons and
materially understated the short-horizon effect. See the reference-CSV
commit log for the full history.

- **Direction agreement:** 33–50 % on high-|Z| events across the
  subsample audit — `scripts/audit_direction.py`, output
  `outputs/audit/direction_audit.csv`.
- **Cohort +1h signed CAR:** mean = **+25.65 bps**, se = 9.49,
  t = **+2.70**, p ≈ 0.008 at n = 88 —
  `outputs/benzinga/2025_2026/charts/cohort/01_cohort_forest.csv` row
  `+1h`. Distinguishable from zero at the 1% level — a genuine effect
  on the aggregate, but see the caveats below.
- **Horizon profile:** cohort mean peaks at +1h and decays: +15m = +11.83
  bps (t=+1.64), +30m = +18.47 (t=+2.50), +1h = +25.65 (t=+2.70), +4h =
  +4.47 (t=+0.27), +1d = +13.43 (t=+0.42), +5d = −33.53 (t=−0.62).
  Consistent with a short-window impact that dissipates by +4h.
- **Robustness sweep +1h:** sign **stable** across `|Z| ∈ {1.3, 1.5, 1.7,
  2.0}` — aggregate stays between +14 bps and +26 bps. All three asset
  classes (equity, metal, crypto) come through positive at every
  threshold. Metal magnitude is smallest (+2 to +6 bps, effectively a
  rounding error); the aggregate effect is carried by equity (+30 to
  +60 bps) with crypto contributing (+13 to +18 bps).
- **Metals-inversion hypothesis refuted:** asset-level permutation test
  yields `p = 0.40` at +1h — `scripts/permutation_test_asset_class.py`,
  output `outputs/audit/permutation_asset_class.json`. Consistent with
  the post-prefill metals-positive finding (both analyses say "no
  metals inversion").
- **Monotonicity slope:** t = **−0.41** at +1h, t = **−0.81** at +4h,
  R² ≈ 0 at both —
  `outputs/benzinga/2025_2026/charts/monotonicity/05_monotonicity_{1h,4h}.png`.
  **Z magnitude does not predict return magnitude.** This is the key
  caveat: the aggregate effect exists but is not driven by the strongest
  signals. Likely mechanism is a fixed-shape reaction to any "this is
  a shock" classification, rather than a scalable alpha.

**Revised conclusion:** there is a statistically meaningful +1h aggregate
effect (+25.65 bps, t=+2.70) that is stable across thresholds and present
in every asset class, but the absence of magnitude-proportionality
(monotonicity |t| < 1 at both horizons) means a naive "trade bigger on
higher |Z|" strategy would not capture the effect. The signal is a
detection of "something happened" more than a measurement of "how much."

The pipeline and methodology are demonstrated. A tradeable strategy
based on this signal requires either (a) a larger n to narrow the
per-event CI band so position sizing does not need to scale with Z,
or (b) the Phase 2 roadmap (RoBERTa-social + X/Reddit ingestion) to
produce more independent shock events per day. Net transaction cost
(+25.65 bps − ~20 bps round-trip reference per Phase 3 chart 1) leaves
only ~5 bps of residual alpha at +1h; sample more carefully before
committing capital.

The Phase 0 Granger result on GM/F at 1h lag (measured on a different
corpus) remains valid at p < 0.05 and is consistent with this finding.

---

## 12. Reproducibility

Every number and chart in this document is regenerable from a clean
clone via:

```
bash scripts/reproduce.sh
```

The script:
1. Verifies `.env` + `POLYGON_API_KEY` are set.
2. Installs dependencies (`requirements.txt`).
3. Runs Alembic migrations through 004.
4. Verifies continuous price-data checksums.
5. Replays the corpus through the full pipeline.
6. Runs the cooldown dedup pass.
7. Prefills the Polygon intraday cache (≈20 min on free tier).
8. Regenerates all five Phase 3 charts.
9. Runs the lookahead audit and robustness sweep — **exits non-zero on
   any leak or delta > 1e-6 vs the pinned reference**.
10. Compares `01_cohort_forest.csv` byte-for-byte against
    `docs/reference/01_cohort_forest_ref.csv`.

Reference CSV pinned 2026-04-20 at commit `<see git log>`. If a future
code change legitimately moves a cohort number, the reference is
updated in a **separate** commit with a one-paragraph justification —
never bundled with the code change that produced the new number.

Pipeline tests (`pytest tests/test_loader.py -v`) enforce the CAR
contract at the unit level: sign correctness, horizon routing,
beta-window boundary, and the no-live-Polygon invariant during chart
generation.
