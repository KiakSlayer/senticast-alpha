"""
tests/test_nlp.py — Unit tests for nlp.entity_filter and nlp.finbert.

Run from project root:
    PYTHONPATH=backend python -m pytest tests/test_nlp.py -v

No live network calls — transformers model loading is fully mocked.
"""
import os
import sys

# Ensure backend/ is on the path so flat imports (config, nlp.*) resolve.
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import inspect
from unittest.mock import MagicMock, patch

import torch
import pytest


# ---------------------------------------------------------------------------
# Mock helpers
# ---------------------------------------------------------------------------

def make_mock_model(probs: list[float]):
    """Return a mock AutoModelForSequenceClassification instance."""
    model = MagicMock()
    model.eval.return_value = model
    logits = torch.tensor([probs])
    output = MagicMock()
    output.logits = logits
    model.return_value = output
    model.config.id2label = {0: "positive", 1: "negative", 2: "neutral"}
    return model


def make_mock_tokenizer():
    """Return a mock AutoTokenizer instance."""
    tok = MagicMock()
    tok.return_value = {"input_ids": torch.zeros(1, 10, dtype=torch.long)}
    return tok


# ---------------------------------------------------------------------------
# Fixtures — patch transformers at import time so _model / _tokenizer globals
# are reset between tests via module-level reload or direct reset.
# ---------------------------------------------------------------------------

def _reset_finbert_globals():
    """Reset cached model/tokenizer globals inside the finbert module."""
    import nlp.finbert as fb
    fb._model = None
    fb._tokenizer = None


# ---------------------------------------------------------------------------
# entity_filter tests
# ---------------------------------------------------------------------------

class TestEntityPresent:
    def test_entity_present_returns_true(self):
        """CEO name 'Mary Barra' found in text → entity_present is True."""
        from nlp.entity_filter import entity_present

        # Patch spacy.load so no model download is needed.
        mock_doc = MagicMock()
        mock_doc.ents = []  # substring match should short-circuit NER
        mock_nlp = MagicMock(return_value=mock_doc)

        with patch("nlp.entity_filter._nlp", mock_nlp):
            result = entity_present(
                "Mary Barra announced strong earnings for GM today.", "Mary Barra"
            )
        assert result is True

    def test_entity_absent_returns_false(self):
        """Entity 'Mary Barra' not in neutral text → entity_present is False."""
        from nlp.entity_filter import entity_present

        mock_doc = MagicMock()
        mock_doc.ents = []
        mock_nlp = MagicMock(return_value=mock_doc)

        with patch("nlp.entity_filter._nlp", mock_nlp):
            result = entity_present("The market rose today.", "Mary Barra")
        assert result is False

    def test_entity_found_via_ner_when_not_substring(self):
        """Entity detected via spaCy NER even when substring check fails."""
        from nlp.entity_filter import entity_present

        # Simulate NER returning an entity that matches
        mock_ent = MagicMock()
        mock_ent.text = "Mary Barra"
        mock_doc = MagicMock()
        mock_doc.ents = [mock_ent]
        mock_nlp = MagicMock(return_value=mock_doc)

        # Text deliberately has no substring match (different casing handled,
        # but use a text that naturally has no direct substring for coverage)
        with patch("nlp.entity_filter._nlp", mock_nlp):
            result = entity_present("The CEO made an announcement.", "Mary Barra")
        assert result is True


class TestFilterForEntity:
    def test_filter_returns_none_when_no_entity(self):
        """filter_for_entity returns None when entity is absent."""
        from nlp.entity_filter import filter_for_entity

        mock_doc = MagicMock()
        mock_doc.ents = []
        mock_nlp = MagicMock(return_value=mock_doc)

        with patch("nlp.entity_filter._nlp", mock_nlp):
            result = filter_for_entity("The market rose today.", "Mary Barra")
        assert result is None

    def test_filter_returns_text_when_entity_present(self):
        """filter_for_entity returns the original text when entity is present."""
        from nlp.entity_filter import filter_for_entity

        mock_doc = MagicMock()
        mock_doc.ents = []
        mock_nlp = MagicMock(return_value=mock_doc)

        text = "Mary Barra announced record profits for GM this quarter."
        with patch("nlp.entity_filter._nlp", mock_nlp):
            result = filter_for_entity(text, "Mary Barra")
        assert result is text  # exact same object


# ---------------------------------------------------------------------------
# finbert tests
# ---------------------------------------------------------------------------

class TestScoreText:
    def setup_method(self):
        _reset_finbert_globals()

    def test_score_text_returns_result_above_threshold(self):
        """High-confidence mock output → SentimentResult with valid ranges."""
        # Logits [3.0, 0.0, 0.0] → softmax ~[0.909, 0.045, 0.045] — well above 0.55 threshold
        mock_model = make_mock_model([3.0, 0.0, 0.0])  # positive dominates after softmax
        mock_tok = make_mock_tokenizer()

        with patch(
            "nlp.finbert.AutoModelForSequenceClassification.from_pretrained",
            return_value=mock_model,
        ), patch(
            "nlp.finbert.AutoTokenizer.from_pretrained",
            return_value=mock_tok,
        ):
            from nlp.finbert import score_text, SentimentResult

            result = score_text("Mary Barra led GM to record revenue this quarter.")

        assert result is not None
        assert isinstance(result, SentimentResult)
        assert -1.0 <= result.score <= 1.0
        assert 0.0 <= result.confidence <= 1.0
        assert result.label in {"positive", "negative", "neutral"}
        assert result.label == "positive"
        # score = P(pos) - P(neg) ≈ 0.909 - 0.045 = 0.864 after softmax of [3.0, 0.0, 0.0]
        assert result.score > 0

    def test_score_text_discards_low_confidence(self):
        """All probabilities below 0.55 → score_text returns None."""
        # Logits [0.34, 0.33, 0.33] → softmax ~[0.336, 0.332, 0.332] — all below 0.55 threshold
        mock_model = make_mock_model([0.34, 0.33, 0.33])
        mock_tok = make_mock_tokenizer()

        with patch(
            "nlp.finbert.AutoModelForSequenceClassification.from_pretrained",
            return_value=mock_model,
        ), patch(
            "nlp.finbert.AutoTokenizer.from_pretrained",
            return_value=mock_tok,
        ):
            from nlp.finbert import score_text

            result = score_text("Some ambiguous news headline.")

        assert result is None

    def test_score_text_negative_label(self):
        """Negative-dominant probabilities → label is 'negative', score < 0."""
        # Logits [0.0, 3.0, 0.0] → softmax ~[0.045, 0.909, 0.045] — negative dominates
        mock_model = make_mock_model([0.0, 3.0, 0.0])  # negative dominates after softmax
        mock_tok = make_mock_tokenizer()

        with patch(
            "nlp.finbert.AutoModelForSequenceClassification.from_pretrained",
            return_value=mock_model,
        ), patch(
            "nlp.finbert.AutoTokenizer.from_pretrained",
            return_value=mock_tok,
        ):
            from nlp.finbert import score_text

            result = score_text("GM faces massive losses and CEO under fire.")

        assert result is not None
        assert result.label == "negative"
        assert result.score < 0


class TestScoreBatch:
    def setup_method(self):
        _reset_finbert_globals()

    def test_score_batch_length_matches_input(self):
        """Batch output length must equal input list length."""
        # Mix: first item high-confidence, second low-confidence
        call_count = 0
        probs_sequence = [
            [3.0, 0.0, 0.0],    # → SentimentResult (softmax max ~0.91)
            [0.34, 0.33, 0.33], # → None (softmax max ~0.34)
            [0.0, 3.0, 0.0],    # → SentimentResult (softmax max ~0.91)
        ]

        def mock_from_pretrained_side_effect(*args, **kwargs):
            # Return a new model each call — but score_batch calls score_text
            # which calls _load_model() only once. Return a model that cycles
            # through probs by intercepting __call__ via side_effect.
            return make_mock_model(probs_sequence[0])

        # We test length only; patch score_text directly for simplicity.
        texts = [
            "Mary Barra reported strong gains.",
            "Ambiguous market movement.",
            "CEO faces legal trouble amid losses.",
        ]

        # Logits [3.0, 0.0, 0.0] → softmax max ~0.909, well above 0.55 threshold
        mock_model = make_mock_model([3.0, 0.0, 0.0])
        mock_tok = make_mock_tokenizer()

        with patch(
            "nlp.finbert.AutoModelForSequenceClassification.from_pretrained",
            return_value=mock_model,
        ), patch(
            "nlp.finbert.AutoTokenizer.from_pretrained",
            return_value=mock_tok,
        ):
            from nlp.finbert import score_batch

            results = score_batch(texts)

        assert len(results) == len(texts)

    def test_score_batch_empty_list(self):
        """Empty input list → empty output list."""
        from nlp.finbert import score_batch

        results = score_batch([])
        assert results == []


# ---------------------------------------------------------------------------
# Rule comment enforcement test
# ---------------------------------------------------------------------------

class TestRuleCommentExists:
    def test_score_text_rule_comment_exists(self):
        """Verify RULE comment is present in finbert.py source."""
        import nlp.finbert as fb

        source = inspect.getsource(fb)
        assert "# RULE: sentiment extracted relative to named entity only" in source

    def test_entity_filter_rule_comment_exists(self):
        """Verify RULE comment is present in entity_filter.py source."""
        import nlp.entity_filter as ef

        source = inspect.getsource(ef)
        assert "# RULE: sentiment extracted relative to named entity only" in source
