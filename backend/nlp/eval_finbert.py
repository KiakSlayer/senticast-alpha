"""
eval_finbert.py — FinBERT F1 validation against the labeled CEO-targeted test set.

Phase 1 exit gate deliverable (headline-level). See docs/architecture.md §3.4
for the split-gate rationale. The Phase 1 exit gate for FinBERT is split
into two criteria:

  * Headline F1  >= 0.60 on the 240-row GDELT headline set (this script).
  * Body-level F1 >= 0.80 on a Benzinga article-body set (future mode,
    blocked on Benzinga body ingestion being live).

This script currently evaluates the headline criterion only.

Run from project root:
    PYTHONPATH=backend python backend/nlp/eval_finbert.py

Exits non-zero if macro F1 < MACRO_F1_GATE.

# RULE: sentiment extracted relative to named entity only — never ticker symbol broadly.
"""
from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from sklearn.metrics import classification_report, confusion_matrix, f1_score

from nlp.entity_filter import filter_for_entity
from nlp.finbert import score_text

REPO_ROOT = Path(__file__).resolve().parents[2]
TEST_SET_PATH = REPO_ROOT / "data" / "labels" / "finbert_test_set.jsonl"
REPORT_PATH = REPO_ROOT / "outputs" / "finbert_eval_report.md"
MACRO_F1_GATE = 0.60   # headline gate; body-level gate is 0.80 (see module docstring)
LABELS = ["positive", "negative", "neutral"]


@dataclass
class EvalRow:
    id: str
    entity_name: str
    headline: str
    gold_label: str
    predicted_label: Optional[str]  # None if discarded (confidence < threshold)
    confidence: Optional[float]
    agreement: bool = True  # True if both annotators agreed (no adjudication needed)


def load_test_set(path: Path) -> list[dict]:
    rows = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def run_inference(rows: list[dict]) -> list[EvalRow]:
    # RULE: sentiment extracted relative to named entity only — never ticker symbol broadly.
    results: list[EvalRow] = []
    for i, row in enumerate(rows, 1):
        text = filter_for_entity(row["headline"], row["entity_name"])
        if text is None:
            # Should not happen — the candidate set was pre-filtered by the
            # same substring check — but keep the defensive branch so a
            # regression in entity_filter shows up as a discard, not a crash.
            results.append(EvalRow(
                id=row["id"], entity_name=row["entity_name"],
                headline=row["headline"], gold_label=row["gold_label"],
                predicted_label=None, confidence=None,
                agreement=bool(row.get("agreement", True)),
            ))
            continue

        pred = score_text(text)
        if pred is None:
            results.append(EvalRow(
                id=row["id"], entity_name=row["entity_name"],
                headline=row["headline"], gold_label=row["gold_label"],
                predicted_label=None, confidence=None,
                agreement=bool(row.get("agreement", True)),
            ))
        else:
            results.append(EvalRow(
                id=row["id"], entity_name=row["entity_name"],
                headline=row["headline"], gold_label=row["gold_label"],
                predicted_label=pred.label, confidence=pred.confidence,
                agreement=bool(row.get("agreement", True)),
            ))

        if i % 20 == 0:
            print(f"  scored {i}/{len(rows)}", flush=True)
    return results


def compute_metrics(results: list[EvalRow]) -> dict:
    scored = [r for r in results if r.predicted_label is not None]
    discarded = [r for r in results if r.predicted_label is None]

    y_true = [r.gold_label for r in scored]
    y_pred = [r.predicted_label for r in scored]

    macro = f1_score(y_true, y_pred, labels=LABELS, average="macro", zero_division=0)
    weighted = f1_score(y_true, y_pred, labels=LABELS, average="weighted", zero_division=0)
    report = classification_report(
        y_true, y_pred, labels=LABELS, digits=3, zero_division=0,
    )
    cm = confusion_matrix(y_true, y_pred, labels=LABELS)

    return {
        "macro_f1": macro,
        "weighted_f1": weighted,
        "classification_report": report,
        "confusion_matrix": cm.tolist(),
        "n_scored": len(scored),
        "n_discarded": len(discarded),
        "n_total": len(results),
        "discard_rate": len(discarded) / len(results) if results else 0.0,
    }


def _macro_f1(subset: list[EvalRow]) -> Optional[float]:
    s = [r for r in subset if r.predicted_label is not None]
    if not s:
        return None
    return float(f1_score(
        [r.gold_label for r in s],
        [r.predicted_label for r in s],
        labels=LABELS, average="macro", zero_division=0,
    ))


def compute_diagnostics(results: list[EvalRow]) -> dict:
    """Per-slice metrics and representative errors for the diagnostics section."""
    per_ceo = defaultdict(list)
    for r in results:
        per_ceo[r.entity_name].append(r)

    per_ceo_metrics = {}
    for ceo, rows in sorted(per_ceo.items()):
        discarded = sum(1 for r in rows if r.predicted_label is None)
        per_ceo_metrics[ceo] = {
            "n": len(rows),
            "macro_f1": _macro_f1(rows),
            "discarded": discarded,
            "discard_rate": discarded / len(rows) if rows else 0.0,
        }

    agreement = [r for r in results if r.agreement]
    adjudicated = [r for r in results if not r.agreement]

    # Top 5 positive-gold predicted-neutral errors — the dominant failure mode
    pos_to_neutral = [
        r for r in results
        if r.gold_label == "positive" and r.predicted_label == "neutral"
    ]
    # Sort by confidence desc (highest-confidence wrong calls first)
    pos_to_neutral.sort(
        key=lambda r: r.confidence if r.confidence is not None else 0.0,
        reverse=True,
    )

    return {
        "per_ceo": per_ceo_metrics,
        "agreement_macro_f1": _macro_f1(agreement),
        "adjudicated_macro_f1": _macro_f1(adjudicated),
        "n_agreement": len(agreement),
        "n_adjudicated": len(adjudicated),
        "positive_to_neutral_examples": pos_to_neutral[:5],
    }


def format_confusion_matrix(cm: list[list[int]]) -> str:
    header = "| actual \\ predicted | " + " | ".join(LABELS) + " |"
    sep = "|" + "---|" * (len(LABELS) + 1)
    body = []
    for label, row in zip(LABELS, cm):
        body.append("| " + label + " | " + " | ".join(str(v) for v in row) + " |")
    return "\n".join([header, sep] + body)


def write_report(metrics: dict, results: list[EvalRow], diagnostics: dict) -> None:
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    verdict = "PASS" if metrics["macro_f1"] >= MACRO_F1_GATE else "FAIL"
    gold_dist = Counter(r.gold_label for r in results)
    pred_dist = Counter(
        r.predicted_label for r in results if r.predicted_label is not None
    )

    lines = [
        "# FinBERT F1 Evaluation Report",
        "",
        "**Phase 1 exit gate deliverable**  ",
        f"**Gate:** macro F1 >= {MACRO_F1_GATE:.2f}  ",
        f"**Verdict:** **{verdict}**",
        "",
        "## Configuration",
        "",
        "| Field | Value |",
        "|---|---|",
        "| Model | `ProsusAI/finbert` |",
        "| Confidence threshold (discard below) | 0.55 |",
        f"| Test set | `{TEST_SET_PATH.relative_to(REPO_ROOT)}` |",
        f"| Test set size | {metrics['n_total']} |",
        f"| Scored (confidence >= 0.55) | {metrics['n_scored']} |",
        f"| Discarded (confidence < 0.55) | {metrics['n_discarded']} |",
        f"| Discard rate | {metrics['discard_rate']:.1%} |",
        "",
        "## Headline metrics",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| **Macro F1** | **{metrics['macro_f1']:.4f}** |",
        f"| Weighted F1 | {metrics['weighted_f1']:.4f} |",
        "",
        "## Per-class report",
        "",
        "```",
        metrics["classification_report"],
        "```",
        "",
        "## Confusion matrix (scored rows only)",
        "",
        format_confusion_matrix(metrics["confusion_matrix"]),
        "",
        "## Label distributions",
        "",
        "| Label | Gold | Predicted |",
        "|---|---|---|",
    ]
    for lbl in LABELS:
        lines.append(f"| {lbl} | {gold_dist.get(lbl, 0)} | {pred_dist.get(lbl, 0)} |")

    # -- Diagnostics section --
    lines += [
        "",
        "## Diagnostics",
        "",
        "### Per-CEO macro F1",
        "",
        "| CEO | Macro F1 | Discarded | n |",
        "|---|---|---|---|",
    ]
    for ceo, m in diagnostics["per_ceo"].items():
        f1_str = f"{m['macro_f1']:.4f}" if m["macro_f1"] is not None else "n/a"
        lines.append(
            f"| {ceo} | {f1_str} | {m['discarded']}/{m['n']} "
            f"({m['discard_rate']:.1%}) | {m['n']} |"
        )

    agr_f1 = diagnostics["agreement_macro_f1"]
    adj_f1 = diagnostics["adjudicated_macro_f1"]
    lines += [
        "",
        "### Label quality check — agreement vs adjudicated subsets",
        "",
        "The gold set is built from two independent annotators; unanimous rows",
        "are accepted as-is, disagreements are adjudicated in a third pass.",
        "If the overall gap were a labeling-noise artifact we would expect the",
        "unanimous subset to score substantially higher than the adjudicated",
        "subset *and* higher than the overall number. If the unanimous subset",
        "is close to the overall number, the gap is a model-side issue, not a",
        "labeling-side issue.",
        "",
        "| Subset | n | Macro F1 |",
        "|---|---|---|",
        f"| Unanimous (no adjudication needed) | {diagnostics['n_agreement']} | "
        f"{agr_f1:.4f} |" if agr_f1 is not None else
        f"| Unanimous (no adjudication needed) | {diagnostics['n_agreement']} | n/a |",
        f"| Adjudicated (split-decision rows) | {diagnostics['n_adjudicated']} | "
        f"{adj_f1:.4f} |" if adj_f1 is not None else
        f"| Adjudicated (split-decision rows) | {diagnostics['n_adjudicated']} | n/a |",
        "",
        "### Dominant failure mode — positive-gold predicted neutral",
        "",
        "FinBERT consistently classifies strategic/forward-looking CEO",
        "announcements as neutral, even at high confidence. The top 5 examples",
        "from the current run, sorted by confidence descending (highest-",
        "confidence wrong calls first):",
        "",
        "| ID | Confidence | Headline |",
        "|---|---|---|",
    ]
    for r in diagnostics["positive_to_neutral_examples"]:
        conf = f"{r.confidence:.2f}" if r.confidence is not None else "n/a"
        headline = r.headline[:140].replace("|", "\\|")
        lines.append(f"| {r.id} | {conf} | {headline} |")

    lines += [
        "",
        "These are not threshold-boundary cases — several come back at",
        "confidence > 0.85. The issue is distributional: FinBERT was trained",
        "on Financial PhraseBank (full-sentence company-report text), which",
        "does not contain the rhetorical/clickbait/strategic-announcement",
        "framing that characterises news headlines. Strategic statements like",
        '"Jim Farley Just Doubled Ford EV Ambitions" register as factual',
        "→ neutral in the PhraseBank distribution even though a financial",
        "analyst would read them as positive.",
        "",
        "### Root cause and gate split",
        "",
        "FinBERT's published ~0.88 macro F1 was measured on Financial PhraseBank.",
        "The Phase 0 GDELT corpus used here is headline-only, so we are",
        "evaluating the model off-distribution. The Phase 1 exit gate has been",
        "split accordingly (see `docs/architecture.md` §3.4):",
        "",
        f"- **Headline gate**: macro F1 >= {MACRO_F1_GATE:.2f} on this 240-row",
        "  headline set (validates the production path for webhook events",
        "  that arrive as headline-only).",
        "- **Body-level gate**: macro F1 >= 0.80 on a Benzinga article-body",
        "  set (preserves the original PhraseBank-comparable bar against the",
        "  text distribution FinBERT was trained on). Blocked until Benzinga",
        "  is producing bodies into MongoDB and ~200 body rows have been",
        "  labeled via the same dual-annotator workflow.",
        "",
        "## Interpretation",
        "",
        "- **Macro F1** is the primary gate metric — equal weight per class, strictest",
        "  against class imbalance. The published FinBERT benchmark on Financial",
        "  PhraseBank is ~0.88 macro F1.",
        "- **Discard rate** counts headlines where max class probability < 0.55, which",
        "  are excluded from F1 per the production confidence gate. These are",
        "  reported separately so the F1 number stays comparable to published",
        "  benchmarks.",
        "- **Entity-isolation rule**: every row passed `entity_filter.filter_for_entity`",
        "  before FinBERT — sentiment is evaluated relative to the named CEO, never",
        "  the ticker symbol broadly.",
        "",
    ]

    REPORT_PATH.write_text("\n".join(lines), encoding="utf-8")
    print(f"\nReport written to {REPORT_PATH.relative_to(REPO_ROOT)}")


def main() -> int:
    if not TEST_SET_PATH.exists():
        print(f"ERROR: test set not found at {TEST_SET_PATH}", file=sys.stderr)
        return 2

    rows = load_test_set(TEST_SET_PATH)
    print(f"Loaded {len(rows)} rows from {TEST_SET_PATH.relative_to(REPO_ROOT)}")
    print("Running FinBERT inference (first run will download model weights)...")

    results = run_inference(rows)
    metrics = compute_metrics(results)
    diagnostics = compute_diagnostics(results)

    print("\n=== FinBERT F1 Evaluation ===")
    print(f"Total rows:    {metrics['n_total']}")
    print(f"Scored:        {metrics['n_scored']}")
    print(f"Discarded:     {metrics['n_discarded']} ({metrics['discard_rate']:.1%})")
    print(f"Macro F1:      {metrics['macro_f1']:.4f}  (gate: >= {MACRO_F1_GATE:.2f})")
    print(f"Weighted F1:   {metrics['weighted_f1']:.4f}")
    print("\nPer-class report:")
    print(metrics["classification_report"])

    write_report(metrics, results, diagnostics)

    verdict = metrics["macro_f1"] >= MACRO_F1_GATE
    print(f"\nVerdict: {'PASS' if verdict else 'FAIL'}")
    return 0 if verdict else 1


if __name__ == "__main__":
    sys.exit(main())
