"""
finbert.py — FinBERT-TRC inference for news sentiment.

Model: ProsusAI/finbert (FinBERT trained on Financial PhraseBank).
Input:  text string — entity presence must already be confirmed by entity_filter.
Output: SentimentResult(score, confidence, label) or None if confidence < threshold.

score ∈ [-1, 1] = P(positive) - P(negative)
confidence = max class probability ∈ [0, 1]
Discard result if confidence < settings.finbert_confidence_threshold (default 0.55)

Architecture reference: docs/architecture.md §10.1, §10.2 steps 3–4.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import torch
from transformers import AutoModelForSequenceClassification, AutoTokenizer

from config import get_settings

_tokenizer = None
_model = None


@dataclass
class SentimentResult:
    score: float        # [-1, 1]
    confidence: float   # [0, 1]
    label: str          # positive | negative | neutral


def _load_model() -> None:
    global _tokenizer, _model
    if _model is None:
        settings = get_settings()
        _tokenizer = AutoTokenizer.from_pretrained(settings.finbert_model)
        _model = AutoModelForSequenceClassification.from_pretrained(settings.finbert_model)
        _model.eval()


def score_text(text: str) -> Optional[SentimentResult]:
    """
    Run FinBERT on a single text string.
    Returns SentimentResult or None when confidence is below the configured threshold.

    # RULE: sentiment extracted relative to named entity only — never ticker symbol broadly.
    # entity_filter.filter_for_entity() must be called before this function.
    """
    _load_model()
    settings = get_settings()

    inputs = _tokenizer(text, return_tensors="pt", truncation=True, max_length=512)
    with torch.no_grad():
        logits = _model(**inputs).logits

    probs = torch.softmax(logits, dim=-1).squeeze()
    id2label = _model.config.id2label

    # Build {label_name: probability} mapping
    prob_map: dict[str, float] = {
        id2label[i].lower(): probs[i].item() for i in range(len(probs))
    }

    confidence = float(probs.max())
    if confidence < settings.finbert_confidence_threshold:
        return None

    label = max(prob_map, key=prob_map.get)
    score = prob_map.get("positive", 0.0) - prob_map.get("negative", 0.0)

    # RULE: sentiment extracted relative to named entity only — never ticker symbol broadly.
    return SentimentResult(score=score, confidence=confidence, label=label)


def score_batch(
    texts: list[str], *, batch_size: int = 32
) -> list[Optional[SentimentResult]]:
    """
    True-batched FinBERT inference. One forward pass per batch of up to
    `batch_size` texts — roughly 3-8x faster than calling score_text per
    item on CPU because of matmul fusion and tokenisation amortisation.

    Returns one result per input; items whose max-class confidence falls
    below settings.finbert_confidence_threshold become None (same as
    score_text's per-item gate).

    # RULE: sentiment extracted relative to named entity only — never ticker symbol broadly.
    # All texts must have passed entity_filter before reaching this function.
    """
    _load_model()
    settings = get_settings()
    id2label = _model.config.id2label
    threshold = settings.finbert_confidence_threshold

    results: list[Optional[SentimentResult]] = []
    for start in range(0, len(texts), batch_size):
        chunk = texts[start:start + batch_size]
        # FinBERT max_length=512 tokens; Benzinga bodies routinely exceed
        # this — truncation=True is required to avoid tensor mismatch.
        inputs = _tokenizer(
            chunk, return_tensors="pt",
            truncation=True, max_length=512,
            padding=True,
        )
        with torch.no_grad():
            logits = _model(**inputs).logits
        probs = torch.softmax(logits, dim=-1)

        for i in range(probs.shape[0]):
            row = probs[i]
            confidence = float(row.max())
            if confidence < threshold:
                results.append(None)
                continue
            prob_map = {id2label[j].lower(): float(row[j]) for j in range(row.shape[0])}
            label = max(prob_map, key=prob_map.get)
            score = prob_map.get("positive", 0.0) - prob_map.get("negative", 0.0)
            results.append(SentimentResult(score=score, confidence=confidence, label=label))

    return results
