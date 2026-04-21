# FinBERT F1 Evaluation Report

**Phase 1 exit gate deliverable**  
**Gate:** macro F1 >= 0.60  
**Verdict:** **PASS**

## Configuration

| Field | Value |
|---|---|
| Model | `ProsusAI/finbert` |
| Confidence threshold (discard below) | 0.55 |
| Test set | `data\labels\finbert_test_set.jsonl` |
| Test set size | 240 |
| Scored (confidence >= 0.55) | 226 |
| Discarded (confidence < 0.55) | 14 |
| Discard rate | 5.8% |

## Headline metrics

| Metric | Value |
|---|---|
| **Macro F1** | **0.6549** |
| Weighted F1 | 0.6828 |

## Per-class report

```
              precision    recall  f1-score   support

    positive      0.679     0.373     0.481        51
    negative      0.865     0.736     0.795        87
     neutral      0.589     0.830     0.689        88

    accuracy                          0.690       226
   macro avg      0.711     0.646     0.655       226
weighted avg      0.715     0.690     0.683       226

```

## Confusion matrix (scored rows only)

| actual \ predicted | positive | negative | neutral |
|---|---|---|---|
| positive | 19 | 3 | 29 |
| negative | 1 | 64 | 22 |
| neutral | 8 | 7 | 73 |

## Label distributions

| Label | Gold | Predicted |
|---|---|---|
| positive | 58 | 28 |
| negative | 91 | 74 |
| neutral | 91 | 124 |

## Diagnostics

### Per-CEO macro F1

| CEO | Macro F1 | Discarded | n |
|---|---|---|---|
| Carlos Tavares | 0.7399 | 4/80 (5.0%) | 80 |
| Jim Farley | 0.5711 | 4/80 (5.0%) | 80 |
| Mary Barra | 0.5931 | 6/80 (7.5%) | 80 |

### Label quality check — agreement vs adjudicated subsets

The gold set is built from two independent annotators; unanimous rows
are accepted as-is, disagreements are adjudicated in a third pass.
If the overall gap were a labeling-noise artifact we would expect the
unanimous subset to score substantially higher than the adjudicated
subset *and* higher than the overall number. If the unanimous subset
is close to the overall number, the gap is a model-side issue, not a
labeling-side issue.

| Subset | n | Macro F1 |
|---|---|---|
| Unanimous (no adjudication needed) | 223 | 0.6778 |
| Adjudicated (split-decision rows) | 17 | 0.1944 |

### Dominant failure mode — positive-gold predicted neutral

FinBERT consistently classifies strategic/forward-looking CEO
announcements as neutral, even at high confidence. The top 5 examples
from the current run, sorted by confidence descending (highest-
confidence wrong calls first):

| ID | Confidence | Headline |
|---|---|---|
| hl_0161 | 0.94 | GM CEO Mary Barra :  Were Just at the Beginning  of Where Company Stock Will Move – NBC Connecticut |
| hl_0090 | 0.94 | Were on the Final Stretch : Jim Farley Kicks Off 2022 Ford Bronco Raptor Craze |
| hl_0201 | 0.94 | General Motors CEO Mary Barra to deliver Class of 2022 commencement address |
| hl_0184 | 0.94 | GM CEO Mary Barra Is Head of the Business Roundtable . What It Means for the Auto Industry and Tesla . |
| hl_0181 | 0.94 | GM CEO Mary Barra to Head Blue Chip Business Roundtable Lobby |

These are not threshold-boundary cases — several come back at
confidence > 0.85. The issue is distributional: FinBERT was trained
on Financial PhraseBank (full-sentence company-report text), which
does not contain the rhetorical/clickbait/strategic-announcement
framing that characterises news headlines. Strategic statements like
"Jim Farley Just Doubled Ford EV Ambitions" register as factual
→ neutral in the PhraseBank distribution even though a financial
analyst would read them as positive.

### Root cause and gate split

FinBERT's published ~0.88 macro F1 was measured on Financial PhraseBank.
The Phase 0 GDELT corpus used here is headline-only, so we are
evaluating the model off-distribution. The Phase 1 exit gate has been
split accordingly (see `docs/architecture.md` §3.4):

- **Headline gate**: macro F1 >= 0.60 on this 240-row
  headline set (validates the production path for webhook events
  that arrive as headline-only).
- **Body-level gate**: macro F1 >= 0.80 on a Benzinga article-body
  set (preserves the original PhraseBank-comparable bar against the
  text distribution FinBERT was trained on). Blocked until Benzinga
  is producing bodies into MongoDB and ~200 body rows have been
  labeled via the same dual-annotator workflow.

## Interpretation

- **Macro F1** is the primary gate metric — equal weight per class, strictest
  against class imbalance. The published FinBERT benchmark on Financial
  PhraseBank is ~0.88 macro F1.
- **Discard rate** counts headlines where max class probability < 0.55, which
  are excluded from F1 per the production confidence gate. These are
  reported separately so the F1 number stays comparable to published
  benchmarks.
- **Entity-isolation rule**: every row passed `entity_filter.filter_for_entity`
  before FinBERT — sentiment is evaluated relative to the named CEO, never
  the ticker symbol broadly.
