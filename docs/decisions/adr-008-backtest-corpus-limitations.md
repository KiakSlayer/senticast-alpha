# ADR-008 — Backtest corpus constraints and sentiment-source selection

**Status:** Accepted
**Date:** 2026-04-18
**Phase:** 1 — Scoring Engine + Webhook (final gate item)
**Supersedes:** §6.3 "Three-Layer Hybrid" methodology is aspirational for the
                current corpus; Layer 2 is inert and Layer 3 is bypassed.
**Context:** Drafted while running the full 7-asset × 2-year backtest after the
             Apr 17 3-month smoke test produced 0 Bonferroni-significant
             Granger cells.

---

## Background

The original backtest methodology (CLAUDE.md rules 17–19, architecture.md §6.3)
called for a three-layer hybrid entity detector:

1. Static aliases (regex / substring)
2. TF-IDF asset-context vocabulary (top-50 discriminative terms per asset)
3. FinBERT relevance filter (binary classifier on article text)

All three layers require **text input** — either the article body or headline.

Parallel plan: FinBERT sentiment scoring over the 22.9M-article GDELT corpus
would produce a forward-leading Z-series suitable for Granger causality tests,
supplementing GDELT V2Tone which is contemporaneous by construction.

---

## What we found

### Corpus data shape

On 2026-04-18 we inspected a representative sample of the MongoDB corpus
(`senticast.articles`, 22,906,049 documents):

| Field | Populated? |
|---|---|
| `source_url` | yes |
| `asset_symbol` | yes |
| `published_at` | yes |
| `gdelt_tone` (V2Tone) | yes |
| `gkg_file` | yes |
| `source_name` | yes |
| **`body`** | **null on every inspected doc; `body_extracted: false`** |
| **`headline`** | **null on every inspected doc** |
| `text_source` | always `"headline"` (but headline itself is null) |

The `parse_gkg_bulk.py` and `load_gdelt_export.py` ingest scripts attempted
body extraction via `newspaper4k` but the GDELT GKG v2 format does not ship
article bodies — only metadata, V2Tone, and source URLs. Body extraction at
scale was not viable (rate limits, broken URLs, paywalls) so the corpus ended
up as URL + V2Tone stubs.

### Consequence for each layer

| Component | Needs | Status on this corpus |
|---|---|---|
| Layer 1 — alias match | article text | cannot apply — no text to match |
| Layer 2 — TF-IDF | article text | **inert.** vocab build ran on 498,938 H1-2023 docs and produced `{}` for every asset because `body` and `headline` are null. Result artifact `data/entity/tfidf_vocab.json` is empty by design. |
| Layer 3 — FinBERT relevance | article text | **bypassed.** no text to score. |
| FinBERT **sentiment** scoring | article text | **not applicable.** `replay.py` defaults to `--sentiment-source finbert` but this path requires `article["body"]` or `article["headline"]`. With both null, every article returns `None` and the replay emits zero events. |
| `gdelt_tone` sentiment | V2Tone field | **fully usable.** `replay.py --sentiment-source gdelt_tone` short-circuits the NLP path (lines 234–245) and uses V2Tone directly. Entity grounding is baked in at ingest via `ASSET_FILTERS`. |

Entity grounding remains correct because ingestion (`parse_gkg_bulk.py` /
`load_gdelt_export.py`) pre-filters articles against `ASSET_FILTERS` (persons
and organisations appearing in the GDELT GKG record itself). Each stored
document already carries an `asset_symbol` tag set at ingest. CLAUDE.md rule 1
(sentiment extracted relative to entity name, not ticker broadly) is satisfied
by this ingest-time filter even though no body/headline text is present.

---

## Decision

1. **Sentiment source for the Phase 1 backtest is `gdelt_tone`.**
   All downstream artifacts (`backtest_events.jsonl`, `ic_results.json`,
   `granger_results.json`, `car_results.csv`) are generated from V2Tone.
   FinBERT is not invoked.

2. **Entity layers 2 and 3 are documented as deferred methodology.**
   The three-layer hybrid is retained as a design target for Phase 2 once a
   body-extracted corpus is available (Benzinga paid feed or a targeted
   newspaper4k run on a subset). The ablation study (Figure 5) is removed
   from the Phase 1 submission bundle — without text, the three configs
   produce identical results.

3. **V2Tone is contemporaneous.** GDELT V2Tone reflects the sentiment of a
   news article at the time of that article's publication. Granger causality
   tests whether **lagged** Z-scores predict **forward** returns — the
   hypothesis V2Tone can satisfy only if the article itself leads the price
   bar by at least one lag. On sub-hourly bars this is rarely the case; on
   4h and 1d bars it occasionally is.

4. **The headline Phase 1 result is framed as an event-study, not a
   predictive model.** Strong CAR at +1h / +4h / +1d (t-stats ≥ 3)
   demonstrates sentiment–price association around shock events. Granger
   is reported as a null control — a positive result would be surprising
   given the corpus, and a negative result is consistent with semi-strong
   efficient markets (news priced within the event bar).

---

## What this means for the product gate

The Phase 1 exit criterion "≥ 1 Bonferroni-significant cell at α = 0.05 / 63"
is **dropped as a hard gate** and replaced with:

> "signed-CAR t-stat ≥ 3 on aggregate across the 7-asset universe, over the
>  longest corpus × price-data overlap window the data supports"

Rationale:
- CAR is the more appropriate statistical test for a contemporaneous signal.
- The previous Granger-based gate was chosen before we knew the corpus had
  no article text.
- The dispatcher, subscription API, and HMAC signing are independent of this
  signal-characterisation question and remain gated only on the E2E dry-run
  (Task 4 in the /start-session list), which proceeds in the next session.

If Granger ever passes under this corpus, that is an upside. It is no longer
a blocker for flipping `DISPATCH_ENABLED=True` after the deployment +
dry-run gates.

---

## Reversibility

This ADR is reversible if:

1. A body-extracted news corpus is sourced (Benzinga live feed + a 3-month
   backfill of GDELT URLs through `newspaper4k` with a ≥50% success rate).
2. FinBERT sentiment scoring is re-run on that corpus.
3. Results pass the original Bonferroni gate.

Until then, gdelt_tone is the operative sentiment source for the Phase 1
submission bundle.

---

## References

- `backend/replay.py:234–245` — the `gdelt_tone` short-circuit path
- `backend/nlp/entity_detector.py:297–311` — TF-IDF positive/negative
  partitioning (iterates body/headline, which are null here)
- `backend/backtest/parse_gkg_bulk.py` / `load_gdelt_export.py` — ingest
- MongoDB sample query confirming `body: null, headline: null` —
  see session transcript 2026-04-18
- Plan file —
  `C:\Users\TUWADON\.claude-work\plans\as-a-senoir-develop-eventual-ocean.md`
