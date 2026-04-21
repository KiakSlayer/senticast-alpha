"""
eval_finbert_tone.py — Headline F1 on yiyanghkust/finbert-tone.

Runs the same 240-row test that backend/nlp/eval_finbert.py runs against
ProsusAI/finbert (Macro F1 0.6549, Positive F1 0.481), using the
alternative finbert-tone model trained specifically on financial news.
If macro F1 clears 0.80 → Option B (swap model) is the fix; if it's
similar to Prosus → the model is not the bottleneck.

Label mapping:
    finbert-tone returns {"positive", "negative", "neutral"} directly —
    no remapping required.
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path
from typing import Optional

import torch
from sklearn.metrics import classification_report, f1_score
from transformers import BertForSequenceClassification, BertTokenizer

REPO_ROOT = Path(__file__).resolve().parent.parent
TEST_SET_PATH = REPO_ROOT / "data" / "labels" / "finbert_test_set.jsonl"

MODEL = "yiyanghkust/finbert-tone"
CONFIDENCE_THRESHOLD = 0.55
LABELS = ["positive", "negative", "neutral"]


def main() -> int:
    print(f"loading {MODEL} ...", flush=True)
    tokenizer = BertTokenizer.from_pretrained(MODEL)
    model = BertForSequenceClassification.from_pretrained(MODEL)
    model.eval()
    id2label = {k: v.lower() for k, v in model.config.id2label.items()}
    print(f"id2label: {id2label}", flush=True)

    rows: list[dict] = []
    with TEST_SET_PATH.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))

    y_true: list[str] = []
    y_pred: list[str] = []
    discarded = 0

    for i, r in enumerate(rows, 1):
        text = r.get("headline") or ""
        if not text:
            continue
        inputs = tokenizer(text, return_tensors="pt", truncation=True, max_length=512)
        with torch.no_grad():
            logits = model(**inputs).logits.squeeze()
        probs = torch.softmax(logits, dim=-1)
        conf = float(probs.max())
        if conf < CONFIDENCE_THRESHOLD:
            discarded += 1
            continue
        pred_idx = int(probs.argmax())
        pred = id2label[pred_idx]
        y_pred.append(pred)
        y_true.append(r["gold_label"])
        if i % 20 == 0:
            print(f"  scored {i}/{len(rows)}", flush=True)

    print(f"\n=== finbert-tone F1 Evaluation ===")
    print(f"Total rows:    {len(rows)}")
    print(f"Scored:        {len(y_true)}")
    print(f"Discarded:     {discarded} ({discarded/len(rows)*100:.1f}%)")
    macro = f1_score(y_true, y_pred, labels=LABELS, average="macro", zero_division=0)
    weighted = f1_score(y_true, y_pred, labels=LABELS, average="weighted", zero_division=0)
    print(f"Macro F1:      {macro:.4f}  (Prosus baseline: 0.6549)")
    print(f"Weighted F1:   {weighted:.4f}")
    print("\nPer-class report:")
    print(classification_report(y_true, y_pred, labels=LABELS, digits=3, zero_division=0))
    return 0


if __name__ == "__main__":
    sys.exit(main())
