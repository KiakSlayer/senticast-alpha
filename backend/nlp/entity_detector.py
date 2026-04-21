"""
nlp/entity_detector.py — Three-layer hybrid entity detector.

This is the CS technical contribution of the thesis.
Replaces the static alias map + entity_filter.py for the backtest corpus.
Controls which articles are attributed to each asset before NLP scoring.

Three layers (controlled by ENTITY_DETECTOR_LAYERS config):
  Layer 1 — Static aliases (high precision, limited recall)
  Layer 2 — TF-IDF asset-context vocabulary (adds implicit references)
  Layer 3 — FinBERT relevance filter (removes false positives)

CLAUDE.md rule 1: sentiment is ALWAYS extracted relative to the named
  entity / CEO name, never the ticker symbol broadly.
CLAUDE.md rule 17: every backtest result must document which layers were active.

Usage (build TF-IDF vocabulary):
    python backend/nlp/entity_detector.py \\
        --build-vocab \\
        --assets GM F STLA BTC ETH GLD SLV \\
        --corpus-source gdelt
"""
from __future__ import annotations

import argparse
import asyncio
import html
import json
import logging
import os
import random
import re
import sys
from pathlib import Path
from typing import Optional

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# ── Reproducibility ─────────────────────────────────────────────────────
random.seed(42)
np.random.seed(42)

logger = logging.getLogger("nlp.entity_detector")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


# ── HTML/entity cleanup for raw bodies ───────────────────────────────────
# Benzinga bodies ship with numeric HTML entities (&#8217;, &#8220;…) and
# occasionally embed <style>/<table> blocks from formatted earnings dumps.
# Feeding those raw into TfidfVectorizer makes "8217", "nth-child",
# "background-color", "td" look like top discriminative terms — obvious
# noise. This helper strips script/style blocks, then remaining tags,
# decodes entities, and collapses whitespace before vectorization.
_STYLE_RE    = re.compile(r"<(style|script)\b[^>]*>.*?</\1\s*>", re.IGNORECASE | re.DOTALL)
_TAG_RE      = re.compile(r"<[^>]+>")
# Unwrapped CSS rules: Benzinga ships some earnings-table bodies with the
# style block already inlined as "selector { prop: value; prop: value; }"
# without an enclosing <style> tag. Any "{ ... }" block in article prose is
# effectively a CSS rule set — real prose almost never contains bare braces.
_CSS_RULE_RE = re.compile(r"\{[^{}]*\}", re.DOTALL)
_WS_RE       = re.compile(r"\s+")

# Defense-in-depth blocklist for vocab terms that signal leftover CSS/HTML
# fragments — selectors (nth-child, nth-of-type, hover) and common property
# tokens (background-color, font-family, text-align). The brace-strip in
# _clean_body_text catches rule bodies; this catches selectors + stray
# property tokens that survive upstream cleaning.
_CSS_VOCAB_BLOCKLIST: frozenset[str] = frozenset({
    "nth-child", "nth-of-type", "hover", "first-child", "last-child",
    "background-color", "text-align", "font-family", "font-size",
    "font-weight", "border-radius", "padding", "margin", "color",
    "text-align left", "background", "border", "line-height",
    "display none", "display block", "z-index",
})


def _is_css_fragment(term: str) -> bool:
    """Return True if the term looks like CSS/HTML residue."""
    if term in _CSS_VOCAB_BLOCKLIST:
        return True
    # Also catch multi-word terms containing a blocked token.
    tokens = term.split()
    return any(t in _CSS_VOCAB_BLOCKLIST for t in tokens)


def _clean_body_text(text: str) -> str:
    """Strip HTML/CSS, decode entities, lowercase, collapse whitespace."""
    if not text:
        return ""
    text = _STYLE_RE.sub(" ", text)
    text = _TAG_RE.sub(" ", text)
    text = _CSS_RULE_RE.sub(" ", text)
    text = html.unescape(text)
    text = _WS_RE.sub(" ", text).strip().lower()
    return text

# ── Layer 1 — Static aliases ─────────────────────────────────────────────
# Expanded from backtest/entities.py ASSET_TO_ENTITY.
# CLAUDE.md rule 1: these are entity names (CEO / company), never raw tickers.

ASSET_ALIASES: dict[str, list[str]] = {
    "GM": [
        "Mary Barra", "Barra", "General Motors", "GM", "GM CEO",
        "Detroit automaker", "Ultium", "Cruise", "GM's", "automaker",
        "General Motors CEO", "Mary Barra's", "GM executive", "GM management",
        "General Motors Company", "GM electric",
    ],
    "F": [
        "Jim Farley", "Farley", "Ford Motor", "Ford", "Ford CEO", "Ford's",
        "BlueOval", "F-150", "Mustang Mach-E", "Ford EV", "Dearborn",
        "Ford Motor Company", "Ford executive", "Ford management",
        "Ford Electric", "Ford Pro",
    ],
    "STLA": [
        "Carlos Tavares", "Tavares", "Stellantis", "STLA", "Stellantis CEO",
        "Jeep", "Ram", "Dodge", "Chrysler", "Fiat", "Stellantis executive",
        "Stellantis management",
    ],
    "BTC": [
        "Bitcoin", "BTC", "bitcoin", "leading cryptocurrency", "digital gold",
        "satoshi", "Bitcoin's", "crypto market", "BTC/USD", "Bitcoin price",
        "BTC price", "Bitcoin network", "crypto asset",
    ],
    "ETH": [
        "Ethereum", "ETH", "ether", "Vitalik", "Vitalik Buterin",
        "smart contract", "Ethereum's", "ETH/USD", "Ethereum price",
        "ETH price", "Ethereum network", "ERC-20", "DeFi",
    ],
    "GLD": [
        "gold", "Gold", "XAU", "bullion", "yellow metal", "safe haven",
        "precious metal", "gold price", "gold market", "spot gold",
        "gold futures", "gold demand", "gold rally",
    ],
    "SLV": [
        "silver", "Silver", "XAG", "silver price", "silver market",
        "precious metal", "spot silver", "silver bullion",
        "silver futures", "silver demand",
    ],
}

# CEO names that, when exactly matched, are high-confidence aliases
# (Layer 3 FinBERT filter is skipped for these)
CEO_NAMES: dict[str, list[str]] = {
    "GM":   ["Mary Barra", "Mary Barra's"],
    "F":    ["Jim Farley"],
    "STLA": ["Carlos Tavares", "Tavares"],
    "BTC":  [],  # no single CEO
    "ETH":  ["Vitalik Buterin", "Vitalik"],
    "GLD":  [],
    "SLV":  [],
}

# TF-IDF vocabulary path
TFIDF_VOCAB_PATH = Path("data/entity/tfidf_vocab.json")
TFIDF_THRESHOLD = 0.05  # minimum TF-IDF score sum to consider relevant

# FinBERT relevance filter threshold
FINBERT_RELEVANCE_THRESHOLD = 0.45  # confidence below this → discard


# ── EntityDetector class ─────────────────────────────────────────────────

class EntityDetector:
    """
    Three-layer hybrid entity relevance classifier.

    Layer 1: Static alias matching (case-insensitive substring search).
    Layer 2: TF-IDF vocabulary matching (loaded from data/entity/tfidf_vocab.json).
    Layer 3: FinBERT relevance filter (confidence gate — optional, slow).

    CLAUDE.md rule 1: sentiment extracted relative to entity name, never ticker symbol broadly.
    CLAUDE.md rule 17: active layers documented in every backtest result.
    """

    def __init__(
        self,
        asset_symbol: str,
        layers: list[str] | None = None,
    ) -> None:
        self.asset = asset_symbol
        self.layers = layers if layers is not None else ["alias", "tfidf", "finbert"]
        self._aliases = [a.lower() for a in ASSET_ALIASES.get(asset_symbol, [])]
        self._ceo_aliases = [c.lower() for c in CEO_NAMES.get(asset_symbol, [])]
        self._tfidf_vocab: dict[str, float] = {}
        if "tfidf" in self.layers:
            self._tfidf_vocab = self._load_tfidf_vocab(asset_symbol)

    @staticmethod
    def _load_tfidf_vocab(asset: str) -> dict[str, float]:
        if not TFIDF_VOCAB_PATH.exists():
            return {}
        try:
            data = json.loads(TFIDF_VOCAB_PATH.read_text(encoding="utf-8"))
            return data.get(asset, {})
        except Exception:
            return {}

    def _alias_match(self, text_lower: str) -> bool:
        return any(alias in text_lower for alias in self._aliases)

    def _is_ceo_exact(self, text_lower: str) -> bool:
        return any(ceo in text_lower for ceo in self._ceo_aliases)

    def _tfidf_score(self, text_lower: str) -> float:
        if not self._tfidf_vocab:
            return 0.0
        tokens = text_lower.split()
        # Check unigrams
        score = sum(self._tfidf_vocab.get(t, 0.0) for t in tokens)
        # Check bigrams
        bigrams = [f"{tokens[i]} {tokens[i+1]}" for i in range(len(tokens) - 1)]
        score += sum(self._tfidf_vocab.get(b, 0.0) for b in bigrams)
        return score

    def _finbert_relevant(self, text: str) -> bool:
        """
        Use FinBERT as a binary relevance filter.
        Returns True if the text is relevant (confidence ≥ FINBERT_RELEVANCE_THRESHOLD).

        CLAUDE.md rule 1: FinBERT sentiment extracted relative to entity name,
        never ticker symbol broadly.
        """
        try:
            from nlp.finbert import score_text
            result = score_text(text[:512])  # truncate to model max
            if result is None:
                return True  # if FinBERT can't score, let it through
            return result.confidence >= FINBERT_RELEVANCE_THRESHOLD
        except Exception:
            return True  # on error, let through

    def is_relevant(self, text: str) -> tuple[bool, str]:
        """
        Determine if text is relevant to this asset.

        Returns:
            (is_relevant, matched_layer) where matched_layer is one of:
            "alias", "tfidf", "filtered_out"

        CLAUDE.md rule 17: caller must record matched_layer in every result row.
        """
        text_lower = text.lower()

        # Layer 1: static alias
        alias_hit = "alias" in self.layers and self._alias_match(text_lower)
        tfidf_hit = False

        if not alias_hit and "tfidf" in self.layers:
            # Layer 2: TF-IDF vocabulary
            if self._tfidf_score(text_lower) >= TFIDF_THRESHOLD:
                tfidf_hit = True

        if not alias_hit and not tfidf_hit:
            return False, "filtered_out"

        matched_layer = "alias" if alias_hit else "tfidf"

        # Layer 3: FinBERT relevance filter
        if "finbert" in self.layers:
            # Skip FinBERT for exact CEO name matches (high-confidence alias)
            if alias_hit and self._is_ceo_exact(text_lower):
                return True, matched_layer
            if not self._finbert_relevant(text):
                return False, "filtered_out"

        return True, matched_layer

    def extract_relevant_text(self, article: dict) -> tuple[str | None, str]:
        """
        Select the best text from an article and check entity relevance.

        Text priority (CLAUDE.md rule — full text first):
            body if len(body) > 100, else headline.

        Returns:
            (text_to_score, text_source) where text_source is "body" | "headline"
            Returns (None, "filtered_out") if not relevant.

        CLAUDE.md rule 1: sentiment extracted relative to entity name, never ticker symbol broadly.
        """
        body = article.get("body") or ""
        headline = article.get("headline") or ""

        if body and len(body.strip()) > 100:
            text = body.strip()
            text_source = "body"
        else:
            text = headline.strip()
            text_source = "headline"

        if not text:
            return None, "filtered_out"

        relevant, matched_layer = self.is_relevant(text)
        if not relevant:
            return None, "filtered_out"

        return text, text_source

    @classmethod
    def build_tfidf_vocab(
        cls,
        assets: list[str],
        corpus_source: str = "gdelt",
        from_dt: Optional["datetime"] = None,
        to_dt: Optional["datetime"] = None,
    ) -> None:
        """
        Build TF-IDF asset-context vocabulary from the MongoDB corpus.
        Saves result to data/entity/tfidf_vocab.json.

        Algorithm:
          1. For each asset: fetch Layer-1-matched articles as positive set.
          2. Sample remaining articles as negative set (5× positive count).
          3. Fit TfidfVectorizer(max_features=5000, ngram_range=(1,2), min_df=5).
          4. Extract top-50 terms per asset (excluding Layer 1 aliases).
          5. Save to TFIDF_VOCAB_PATH.

        CLAUDE.md rule 17: run ablation to quantify Layer 2 contribution.

        from_dt / to_dt bound the vocab-build corpus window. Default
        (None/None) loads the full 2023-2024 range — use a narrower
        window on memory-constrained hosts (get_articles_in_range has
        no streaming; a full load can exceed 16 GB RAM on 22.9M docs).
        """
        asyncio.run(cls._build_tfidf_vocab_async(assets, corpus_source, from_dt, to_dt))

    @classmethod
    async def _build_tfidf_vocab_async(
        cls,
        assets: list[str],
        corpus_source: str,
        from_dt: Optional["datetime"] = None,
        to_dt: Optional["datetime"] = None,
    ) -> None:
        from sklearn.feature_extraction.text import TfidfVectorizer
        from db.mongo import get_articles_in_range
        from datetime import datetime, timezone

        # Default window: 2023-01-01 → 2024-12-31 (full 2-yr backtest range)
        if from_dt is None:
            from_dt = datetime(2023, 1, 1, tzinfo=timezone.utc)
        if to_dt is None:
            to_dt = datetime(2024, 12, 31, 23, 59, 59, tzinfo=timezone.utc)

        logger.info(
            "building TF-IDF vocabulary | assets=%s source=%s window=%s→%s",
            assets, corpus_source, from_dt.isoformat(), to_dt.isoformat(),
        )

        all_articles = await get_articles_in_range(
            assets, from_dt, to_dt, source_provider=corpus_source,
        )
        logger.info(
            "loaded %d articles from MongoDB for vocab build (source=%s)",
            len(all_articles), corpus_source,
        )

        # ── Pre-pass: clean once, index asset matches once ─────────────
        # Passes raw bodies through _clean_body_text to strip HTML entities,
        # <style>/<script> blocks, and remaining tags. Then computes the set
        # of Senticast-universe assets each cleaned article matches (by
        # Layer-1 aliases). This lets the per-asset loop draw negatives
        # from OTHER Senticast assets only, not from uniformly-random
        # Benzinga articles — the random sample was tech-skewed and polluted
        # equity vocabs with "apple"/"microsoft"/"meta" as false discriminators.
        aliases_lower_by_asset: dict[str, list[str]] = {
            a: [al.lower() for al in ASSET_ALIASES.get(a, [])] for a in assets
        }
        cleaned_texts: list[str] = []
        article_matches: list[set[str]] = []
        n_dropped_empty = 0
        for art in all_articles:
            body = art.get("body") or ""
            headline = art.get("headline") or ""
            raw = body if len(body.strip()) > 100 else headline
            text = _clean_body_text(raw)
            if not text:
                n_dropped_empty += 1
                continue
            matches = {
                a for a, aliases in aliases_lower_by_asset.items()
                if any(alias in text for alias in aliases)
            }
            cleaned_texts.append(text)
            article_matches.append(matches)
        del all_articles  # free raw corpus, bodies included
        logger.info(
            "cleaned %d articles (dropped %d empty). alias-match counts: %s",
            len(cleaned_texts), n_dropped_empty,
            {a: sum(1 for m in article_matches if a in m) for a in assets},
        )

        vocab_out: dict[str, dict[str, float]] = {}
        rng = np.random.default_rng(42)

        for asset in assets:
            aliases_lower = aliases_lower_by_asset[asset]
            pos_idx = [i for i, m in enumerate(article_matches) if asset in m]
            # Negatives: articles that matched SOME OTHER Senticast asset
            # but NOT this one. Keeps the contrast within the 7-asset
            # universe (auto vs. auto, crypto vs. crypto) instead of
            # within the tech-heavy Benzinga corpus at large.
            neg_idx = [
                i for i, m in enumerate(article_matches)
                if m and asset not in m
            ]
            if not pos_idx:
                logger.warning("no positive examples for %s — skipping", asset)
                vocab_out[asset] = {}
                continue
            if not neg_idx:
                logger.warning("no peer-asset negatives for %s — skipping", asset)
                vocab_out[asset] = {}
                continue

            n_neg = min(len(neg_idx), len(pos_idx) * 5)
            neg_sample_idx = rng.choice(len(neg_idx), size=n_neg, replace=False)
            neg_sample_idx = [neg_idx[i] for i in neg_sample_idx]

            corpus = [cleaned_texts[i] for i in pos_idx] + \
                     [cleaned_texts[i] for i in neg_sample_idx]

            vectorizer = TfidfVectorizer(
                max_features=2000,   # halved from 5000 to keep memory in check
                ngram_range=(1, 2),
                stop_words="english",
                min_df=5,
                # Token pattern explicitly excludes pure-digit tokens like
                # leftover "8217" entity fragments that survive cleaning.
                token_pattern=r"(?u)\b[A-Za-z][A-Za-z0-9\-']{2,}\b",
            )
            try:
                tfidf_matrix = vectorizer.fit_transform(corpus)
            except ValueError as exc:
                logger.warning("TF-IDF fit failed for %s: %s", asset, exc)
                vocab_out[asset] = {}
                continue

            feature_names = vectorizer.get_feature_names_out()
            n_pos = len(pos_idx)
            pos_mean = np.asarray(tfidf_matrix[:n_pos].mean(axis=0)).flatten()
            neg_mean = np.asarray(tfidf_matrix[n_pos:].mean(axis=0)).flatten()
            discriminative = pos_mean - neg_mean

            top_idx = discriminative.argsort()[::-1]
            terms: dict[str, float] = {}
            for idx in top_idx:
                term = feature_names[idx]
                if any(alias in term or term in alias for alias in aliases_lower):
                    continue
                if _is_css_fragment(term):
                    continue
                terms[term] = float(discriminative[idx])
                if len(terms) >= 50:
                    break

            vocab_out[asset] = terms
            logger.info(
                "built vocab for %s | pos=%d neg=%d | %d discriminative terms",
                asset, len(pos_idx), len(neg_sample_idx), len(terms),
            )

            # Free per-asset vectorizer state before the next iteration so
            # cumulative memory doesn't stack up across all 7 assets.
            del vectorizer, tfidf_matrix, feature_names, pos_mean, neg_mean, discriminative, top_idx

            TFIDF_VOCAB_PATH.parent.mkdir(parents=True, exist_ok=True)
            TFIDF_VOCAB_PATH.write_text(json.dumps(vocab_out, indent=2), encoding="utf-8")
            logger.info(
                "TF-IDF vocabulary saved (partial %d/%d) → %s",
                len(vocab_out), len(assets), TFIDF_VOCAB_PATH,
            )


# ── CLI ──────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(
        prog="entity_detector",
        description="Three-layer hybrid entity detector for Senticast backtest.",
    )
    parser.add_argument(
        "--build-vocab", action="store_true",
        help="Build TF-IDF vocabulary from MongoDB corpus and save to data/entity/tfidf_vocab.json.",
    )
    parser.add_argument(
        "--assets", nargs="+", default=list(ASSET_ALIASES.keys()),
        help="Assets to build vocab for (default: all).",
    )
    parser.add_argument(
        "--corpus-source", default="gdelt",
        choices=["gdelt", "benzinga"],
        help="Which corpus to use for vocab build (default: gdelt).",
    )
    parser.add_argument(
        "--from", dest="from_str", default=None,
        help="Corpus window start YYYY-MM-DD (UTC). Default: 2023-01-01. "
             "Narrow the window on memory-constrained hosts (the loader does "
             "not stream — a 2-yr GDELT pull can exceed 16 GB RAM).",
    )
    parser.add_argument(
        "--to", dest="to_str", default=None,
        help="Corpus window end YYYY-MM-DD (UTC, inclusive). Default: 2024-12-31.",
    )
    args = parser.parse_args()

    if args.build_vocab:
        from datetime import datetime, timezone
        from_dt = (
            datetime.strptime(args.from_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            if args.from_str else None
        )
        to_dt = (
            datetime.strptime(args.to_str, "%Y-%m-%d").replace(
                hour=23, minute=59, second=59, tzinfo=timezone.utc,
            )
            if args.to_str else None
        )
        EntityDetector.build_tfidf_vocab(
            args.assets, args.corpus_source, from_dt=from_dt, to_dt=to_dt,
        )
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
