"""
entity_filter.py — spaCy NER gate before NLP inference.

Checks that a CEO name or asset entity is present in the text.
If no entity is found, returns None — do NOT pass text to FinBERT.

Architecture reference: docs/architecture.md §10.2 step 1.
"""
import re
from typing import Optional

import spacy

from config import get_settings

_nlp = None
CASHTAG_RE = re.compile(r'\$[A-Z]{1,5}\b')


def _get_nlp():
    global _nlp
    if _nlp is None:
        settings = get_settings()
        _nlp = spacy.load(settings.spacy_model)
    return _nlp


def entity_present(text: str, entity_name: str) -> bool:
    """
    Return True if entity_name (CEO full name or asset name) appears in text
    via case-insensitive substring match or spaCy NER result.

    # RULE: sentiment extracted relative to named entity only — never ticker symbol broadly.
    """
    # 1. Fast substring check (case-insensitive)
    if entity_name.lower() in text.lower():
        return True
    # 2. spaCy NER check
    doc = _get_nlp()(text)
    for ent in doc.ents:
        if entity_name.lower() in ent.text.lower():
            return True
    return False


def filter_for_entity(text: str, entity_name: str) -> Optional[str]:
    """
    Returns text if entity_name is present, None otherwise.
    Caller MUST NOT pass None to FinBERT.

    # RULE: sentiment extracted relative to named entity only — never ticker symbol broadly.
    """
    return text if entity_present(text, entity_name) else None
