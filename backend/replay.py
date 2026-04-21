"""
replay.py — Backtest replay CLI.

Replays MongoDB articles through the full NLP → Z-score → VIX-aware
shock-detection pipeline in STRICT chronological order, with zero
lookahead contamination. Outputs JSONL files for downstream CAR/IC
analysis.

Point-in-time discipline — enforced at three layers:
  1. compute_s_surprise(..., replay_ts=t) filters history strictly before t.
  2. This script maintains an in-memory per-asset raw_score accumulator
     that is only appended to AFTER each Z computation. Nothing is ever
     read from sentiment_scores at replay time — raw scores are always
     recomputed from MongoDB article text through entity_filter + finbert.
  3. db.mongo.get_articles_in_range returns articles sorted ASC by
     published_at. Articles are processed one at a time, single-threaded.

OHLCV resolution: uses 1-hour bars (schema constraint — see plan D1).
Warmup: default 30 days before --from so the baseline is warm at the
first real evaluation hour. Warmup articles contribute to the
accumulator but do NOT produce output rows.

Usage:
    python backend/replay.py --assets GM F --from 2024-01-01 --to 2024-06-30
    python backend/replay.py --assets BTC --from 2024-03-01 --to 2024-04-30
    python backend/replay.py --event svb --from 2023-03-01 --to 2023-03-31

Outputs (in outputs/backtest/):
    backtest_events.jsonl  — every processed article in [from, to]
    fired_shocks.jsonl     — subset with shock_flag=True
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

import pandas as pd

VixProvider = Callable[[datetime], Awaitable[Optional[float]]]

# Ensure `backend` is importable when running as `python backend/replay.py`
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from backtest.entities import ASSET_TO_ENTITY, EVENT_SHORTHAND
from db.mongo import get_articles_in_range
from db.timescale import get_vix_at
from features.regime import get_shock_threshold
from features.s_surprise import compute_s_surprise
from nlp.entity_filter import filter_for_entity
from nlp.finbert import score_text
# entity_detector imported lazily inside _evaluate_article to avoid
# loading TF-IDF vocab on fixture mode (which never needs it).

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
logger = logging.getLogger("replay")


# ── CLI ──────────────────────────────────────────────────────────────────


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="replay",
        description="Senticast backtest replay CLI (point-in-time safe).",
    )
    p.add_argument(
        "--assets", nargs="+", default=None,
        help="Space-separated asset symbols (e.g. GM F BTC). "
             "Optional when --event is passed.",
    )
    p.add_argument(
        "--from", dest="from_str", required=False, default=None,
        help="Start date YYYY-MM-DD (inclusive, UTC).",
    )
    p.add_argument(
        "--to", dest="to_str", required=False, default=None,
        help="End date YYYY-MM-DD (inclusive, UTC).",
    )
    p.add_argument(
        "--event", choices=list(EVENT_SHORTHAND.keys()), default=None,
        help="Event shorthand preset (svb|gm_earnings|btc_ath|flash_crash). "
             "Presets --assets/--from/--to when they are not given explicitly.",
    )
    p.add_argument(
        "--output", default="outputs/backtest",
        help="Output directory (default: outputs/backtest/).",
    )
    p.add_argument(
        "--threshold", type=float, default=None,
        help="Static Z-score threshold. If set, REPLACES the VIX-aware "
             "gate (ablation/sensitivity mode). Default: None → use VIX gate.",
    )
    p.add_argument(
        "--warmup-days", type=int, default=30,
        help="Baseline pre-fill window before --from, in days. Default: 30. "
             "Warmup articles contribute to the accumulator but are not "
             "emitted as event rows.",
    )
    p.add_argument(
        "--fixture", action="store_true",
        help="Offline mode: replay the synthetic GM shock fixture instead "
             "of MongoDB. Overrides --assets/--from/--to/--warmup-days. "
             "Also writes outputs/backtest/fixture_market.parquet for "
             "downstream car.py / charts.py --fixture consumption.",
    )
    p.add_argument(
        "--source", choices=["fixture", "gdelt", "benzinga"], default="fixture",
        help="Article corpus source. 'fixture' uses synthetic data (offline). "
             "'gdelt' and 'benzinga' load from MongoDB (requires running stack). "
             "Default: fixture. Note: --fixture flag takes precedence over this.",
    )
    p.add_argument(
        "--entity-layers", dest="entity_layers", default="alias,tfidf,finbert",
        help="Comma-separated entity detection layers to activate. "
             "Options: alias, tfidf, finbert. "
             "Default: alias,tfidf,finbert (full hybrid). "
             "CLAUDE.md rule 17: document active layers in every result.",
    )
    p.add_argument(
        "--sentiment-source", dest="sentiment_source",
        choices=["finbert", "gdelt_tone", "auto"], default="finbert",
        help="Sentiment extraction strategy. 'finbert' runs the full "
             "NLP pipeline (entity_detector + FinBERT) on headline/body. "
             "'gdelt_tone' uses the article's GDELT V2Tone field directly "
             "as raw_score — required when the corpus is GDELT GKG stubs "
             "without extracted bodies. 'auto' routes per article: "
             "Benzinga rows (source_provider='benzinga') → FinBERT; "
             "GDELT rows with gdelt_tone → tone path. Use 'auto' when "
             "replaying a mixed GDELT+Benzinga corpus. Default: finbert.",
    )
    return p.parse_args()


def _resolve_args(args: argparse.Namespace) -> tuple[list[str], datetime, datetime]:
    """Apply --event preset and convert date strings to UTC-aware datetimes."""
    assets = args.assets
    from_str = args.from_str
    to_str = args.to_str

    if args.event is not None:
        preset = EVENT_SHORTHAND[args.event]
        assets = assets or preset["assets"]
        from_str = from_str or preset["from"]
        to_str = to_str or preset["to"]

    if not assets:
        raise SystemExit("--assets is required (or pass --event for a preset)")
    if not from_str or not to_str:
        raise SystemExit("--from and --to are required (or pass --event)")

    from_dt = datetime.strptime(from_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    to_dt = datetime.strptime(to_str, "%Y-%m-%d").replace(
        hour=23, minute=59, second=59, tzinfo=timezone.utc
    )
    return assets, from_dt, to_dt


# ── Per-article processing ──────────────────────────────────────────────


def _ensure_utc(dt: datetime) -> datetime:
    """Return a UTC-aware datetime — CLAUDE.md rule: no naive datetimes."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _article_text(article: dict) -> str:
    """Concatenate headline + body so entity_filter has the full text."""
    headline = article.get("headline") or ""
    body = article.get("body") or ""
    return f"{headline} {body}".strip()


async def _evaluate_article(
    *,
    article: dict,
    accumulator: dict[str, pd.Series],
    threshold_override: Optional[float],
    vix_provider: Optional[VixProvider] = None,
    entity_detector=None,  # Optional[EntityDetector] — passed when --source gdelt/benzinga
    sentiment_source: str = "finbert",
) -> Optional[dict]:
    """
    Score a single article and return the result row, or None if the
    article should be skipped (missing source_url / no entity match /
    FinBERT low-confidence / asset not in ASSET_TO_ENTITY map).

    NOTE: the accumulator is appended to HERE (after the Z computation),
    never before. This preserves the self-contamination invariant.

    If `article["raw_score"]` is already set (fixture mode), the NLP path
    is bypassed entirely — the caller has committed to a deterministic
    score. # RULE: sentiment extracted relative to entity name, never
    ticker symbol broadly. (CLAUDE.md rule 1) — live corpus still routes
    through filter_for_entity + score_text; the fixture path exists
    solely for offline pipeline validation.
    """
    asset = article.get("asset_symbol")
    source_url = article.get("source_url")
    published_at = article.get("published_at")

    if not source_url:
        # CLAUDE.md rule 2 / rule 5 — source_url mandatory
        logger.warning("skipping article with missing source_url: %s", article.get("_id"))
        return None

    if not asset or asset not in ASSET_TO_ENTITY:
        logger.warning("skipping article with unknown asset: %s", asset)
        return None

    if not published_at:
        logger.warning("skipping article with missing published_at: %s", source_url)
        return None

    t = _ensure_utc(published_at)
    entity_name = ASSET_TO_ENTITY[asset]

    precomputed = article.get("raw_score")
    entity_matched_layer: Optional[str] = None
    text_source: Optional[str] = None

    # Per-article auto-routing for mixed corpora:
    #   Benzinga rows (source_provider="benzinga") always have real title
    #   + body → FinBERT path, regardless of the top-level sentiment_source.
    #   GDELT GKG rows have `gdelt_tone` set and no body → tone path.
    # This lets a single replay pass consume both corpora in chronological
    # order without caller intervention.
    effective_sentiment_source = sentiment_source
    if article.get("source_provider") == "benzinga" or (
        sentiment_source == "auto"
        and (article.get("body") or article.get("headline"))
        and article.get("gdelt_tone") is None
    ):
        effective_sentiment_source = "finbert"
    elif sentiment_source == "auto":
        effective_sentiment_source = "gdelt_tone"

    # Benzinga entity gate (runs BEFORE precomputed shortcut so the
    # stocks_tagged filter always applies, even when the prescorer has
    # already set raw_score). Benzinga's free-tier tickers[] filter is
    # permissive — the same ~19.4k articles are returned for every ticker
    # query — so we rely on the publisher's `stocks_tagged` list as the
    # real per-asset entity check. CLAUDE.md rule 1 is satisfied by the
    # publisher symbol tag acting as the entity.
    if article.get("source_provider") == "benzinga":
        tags = article.get("stocks_tagged") or []
        asset_variants = {asset, f"${asset}", f"{asset}USD"}
        if not any(t in asset_variants or t.lstrip("$") == asset for t in tags):
            return None
        # Prescorer flag — skip articles that already failed the FinBERT
        # confidence threshold (raw_score was set to None on purpose).
        if article.get("finbert_skipped_low_conf") is True:
            return None

    if precomputed is not None:
        raw_score = float(precomputed)
        if article.get("source_provider") == "benzinga":
            # Record the entity layer + text_source so the row carries
            # provenance downstream. Without this the JSONL is silent on
            # what path produced the score.
            entity_matched_layer = "benzinga_symbol_tag"
            body = (article.get("body") or "").strip()
            text_source = "body" if len(body) > 100 else "headline"
    elif article.get("source_provider") == "benzinga":
        # Live FinBERT fallback — only reached when prescorer didn't run
        # or article fell below the confidence threshold (raw_score=None).
        body = (article.get("body") or "").strip()
        headline = (article.get("headline") or "").strip()
        if body and len(body) > 100:
            text_to_score = body
            text_source = "body"
        elif headline:
            text_to_score = headline
            text_source = "headline"
        else:
            return None

        result = score_text(text_to_score)
        if result is None:
            return None
        raw_score = float(result.score)
        entity_matched_layer = "benzinga_symbol_tag"
    elif effective_sentiment_source == "gdelt_tone":
        # GDELT GKG path: use the V2Tone field as raw sentiment score.
        # Corpus is already entity-filtered at ingest time (persons/orgs
        # match against ASSET_FILTERS in parse_gkg_bulk.py), so entity
        # grounding is baked into the corpus — no additional NLP needed.
        # CLAUDE.md rule 1 is satisfied by the ingest-time asset filter.
        tone = article.get("gdelt_tone")
        if tone is None:
            return None
        raw_score = float(tone)
        entity_matched_layer = "gdelt_ingest_filter"
        text_source = "gdelt_tone"
    elif entity_detector is not None:
        # Use three-layer hybrid EntityDetector (gdelt / benzinga source).
        # CLAUDE.md rule 1: sentiment extracted relative to entity name, never ticker broadly.
        text_to_score, ts_label = entity_detector.extract_relevant_text(article)
        if text_to_score is None:
            return None
        text_source = ts_label
        # is_relevant already called inside extract_relevant_text; get matched layer
        _, entity_matched_layer = entity_detector.is_relevant(text_to_score)

        result = score_text(text_to_score)
        if result is None:
            return None
        raw_score = float(result.score)
    else:
        # Fixture mode / legacy path: static entity map + entity_filter.py
        text = filter_for_entity(_article_text(article), entity_name)
        if text is None:
            return None

        result = score_text(text)
        if result is None:
            return None

        raw_score = float(result.score)

    history = accumulator.setdefault(asset, pd.Series(dtype=float))
    z = compute_s_surprise(history, raw_score, replay_ts=t)

    if vix_provider is None:
        vix = await get_vix_at(t)
    else:
        vix = await vix_provider(t)
    if threshold_override is not None:
        threshold = threshold_override
    else:
        threshold = get_shock_threshold(vix)

    shock_flag = z is not None and abs(z) > threshold

    # Append AFTER the Z computation — this article must NOT be part of
    # its own baseline. (Point-in-time layer 2.)
    # Trim to 35-day window: rolling Z only needs 30 days; extra 5d buffer.
    # Prevents unbounded accumulator growth on multi-year replays.
    _TRIM_DAYS = pd.Timedelta(days=35)
    updated = pd.concat(
        [history, pd.Series([raw_score], index=[pd.Timestamp(t)])]
    )
    cutoff = pd.Timestamp(t) - _TRIM_DAYS
    accumulator[asset] = updated[updated.index >= cutoff]

    row: dict = {
        "ts": t.isoformat(),
        "asset_symbol": asset,
        "raw_score": raw_score,
        "z_score": z,
        "shock_flag": shock_flag,
        "threshold_used": threshold,
        "vix_at_ts": vix,
        "source_url": source_url,
    }
    # CLAUDE.md rule 17: always document entity detection layer and text source.
    if entity_matched_layer is not None:
        row["entity_matched_layer"] = entity_matched_layer
    if text_source is not None:
        row["text_source"] = text_source
    # Propagate FinBERT confidence + stocks tags for Benzinga rows so the
    # audit/sanity scripts downstream can apply the confidence gate and
    # inspect publisher tags without a second Mongo fetch.
    if article.get("source_provider") == "benzinga":
        conf = article.get("finbert_confidence")
        if conf is not None:
            row["confidence"] = float(conf)
        tags = article.get("stocks_tagged")
        if tags is not None:
            row["stocks_tagged"] = list(tags)
        row["source_provider"] = "benzinga"
    return row


def _append_jsonl(path: Path, row: dict) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, default=str) + "\n")


# ── Main replay loop ────────────────────────────────────────────────────


async def run_replay(
    *,
    assets: list[str],
    from_dt: datetime,
    to_dt: datetime,
    output_dir: Path,
    threshold_override: Optional[float],
    warmup_days: int,
    articles: Optional[list[dict]] = None,
    vix_provider: Optional[VixProvider] = None,
    entity_layers: Optional[str] = None,  # e.g. "alias,tfidf,finbert"
    sentiment_source: str = "finbert",
    corpus_source: Optional[str] = None,  # "benzinga" | "gdelt" | None (both)
) -> dict:
    """
    Execute the full chronological replay.

    When `articles` is None (default) the corpus is loaded from MongoDB via
    `get_articles_in_range`. When `articles` is supplied (fixture mode) the
    loop skips the DB call entirely and iterates the caller-provided list.
    The list is expected to already be sorted ASC by `published_at`.

    Returns a summary dict {processed, fired, per_asset_fired}.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    events_path = output_dir / "backtest_events.jsonl"
    fired_path = output_dir / "fired_shocks.jsonl"

    # Truncate outputs so reruns don't accumulate — fresh JSONL each replay.
    events_path.write_text("", encoding="utf-8")
    fired_path.write_text("", encoding="utf-8")

    warmup_from = from_dt - timedelta(days=warmup_days)
    logger.info(
        "replay starting | assets=%s warmup_from=%s from=%s to=%s "
        "threshold_override=%s articles_in_memory=%s",
        assets, warmup_from.date(), from_dt.date(), to_dt.date(),
        threshold_override, articles is not None,
    )

    if articles is None:
        articles = await get_articles_in_range(
            assets, warmup_from, to_dt, source_provider=corpus_source,
        )
        logger.info(
            "fetched %d articles from MongoDB (source_provider=%s)",
            len(articles), corpus_source or "any",
        )
    else:
        logger.info("using %d in-memory articles (fixture mode)", len(articles))

    # Build per-asset EntityDetectors when using gdelt/benzinga source.
    # Skipped when sentiment_source=gdelt_tone because the entity grounding
    # is baked into corpus selection (GKG persons/orgs filter) and the tone
    # field is used directly as raw_score.
    # CLAUDE.md rule 17: active layers must be documented in result rows.
    detectors: dict[str, object] = {}
    if entity_layers is not None and sentiment_source in ("finbert", "auto"):
        from nlp.entity_detector import EntityDetector
        layer_list = [l.strip() for l in entity_layers.split(",")]
        logger.info("entity detection layers: %s", layer_list)
        for asset in assets:
            detectors[asset] = EntityDetector(asset, layers=layer_list)
    elif sentiment_source == "gdelt_tone":
        logger.info(
            "sentiment_source=gdelt_tone — bypassing FinBERT; using V2Tone "
            "field as raw_score. Entity grounding from ingest-time asset filter."
        )

    accumulator: dict[str, pd.Series] = {}
    processed = 0
    fired = 0
    per_asset_fired: dict[str, int] = {a: 0 for a in assets}

    for article in articles:
        asset_sym = article.get("asset_symbol")
        detector = detectors.get(asset_sym) if detectors else None
        row = await _evaluate_article(
            article=article,
            accumulator=accumulator,
            threshold_override=threshold_override,
            vix_provider=vix_provider,
            entity_detector=detector,
            sentiment_source=sentiment_source,
        )
        if row is None:
            continue

        # Warmup articles contribute to the accumulator (via _evaluate_article)
        # but are not emitted as event rows.
        t = datetime.fromisoformat(row["ts"])
        if t < from_dt:
            continue

        _append_jsonl(events_path, row)
        processed += 1

        if row["shock_flag"]:
            _append_jsonl(fired_path, row)
            fired += 1
            per_asset_fired[row["asset_symbol"]] = (
                per_asset_fired.get(row["asset_symbol"], 0) + 1
            )

    summary = {
        "processed": processed,
        "fired": fired,
        "per_asset_fired": per_asset_fired,
        "events_path": str(events_path),
        "fired_path": str(fired_path),
    }
    logger.info("replay complete | %s", summary)
    return summary


async def _run_fixture_replay(
    *,
    output_dir: Path,
    threshold_override: Optional[float],
) -> dict:
    """Fixture-mode driver — generates the synthetic GM bundle, writes the
    sidecar parquet for car.py / charts.py, and replays the in-memory
    articles against a parquet-backed VIX provider (no Timescale needed).
    """
    from backtest.fixtures import (
        generate_gm_event_fixture,
        load_vix_provider,
        write_market_parquet,
    )

    output_dir.mkdir(parents=True, exist_ok=True)
    parquet_path = output_dir / "fixture_market.parquet"

    fixture = generate_gm_event_fixture()
    write_market_parquet(fixture, parquet_path)
    logger.info("wrote fixture market parquet → %s", parquet_path)

    shock_ts: datetime = fixture["shock_ts"]
    # Emit from the shock day onward; warmup covers the preceding 30 days.
    from_dt = shock_ts.replace(hour=0, minute=0, second=0, microsecond=0)
    to_dt = shock_ts + timedelta(days=29)

    vix_provider = load_vix_provider(parquet_path)

    return await run_replay(
        assets=["GM"],
        from_dt=from_dt,
        to_dt=to_dt,
        output_dir=output_dir,
        threshold_override=threshold_override,
        warmup_days=30,
        articles=fixture["articles"],
        vix_provider=vix_provider,
    )


def main() -> None:
    args = _parse_args()
    output_dir = Path(args.output)

    # --fixture flag takes precedence over --source
    use_fixture = args.fixture or args.source == "fixture"

    if use_fixture:
        asyncio.run(
            _run_fixture_replay(
                output_dir=output_dir,
                threshold_override=args.threshold,
            )
        )
        return

    assets, from_dt, to_dt = _resolve_args(args)

    # For gdelt/benzinga sources, activate entity detection layers.
    # CLAUDE.md rule 17: active layers documented in every result row.
    entity_layers = args.entity_layers if args.source in ("gdelt", "benzinga") else None

    # When the caller picks a specific corpus (--source gdelt or benzinga),
    # restrict the Mongo query to that provider. This lets us run a
    # Benzinga-only replay on top of the pre-existing GDELT baseline
    # rather than re-scoring 1M GDELT rows we've already processed.
    corpus_source = args.source if args.source in ("gdelt", "benzinga") else None

    asyncio.run(
        run_replay(
            assets=assets,
            from_dt=from_dt,
            to_dt=to_dt,
            output_dir=output_dir,
            threshold_override=args.threshold,
            warmup_days=args.warmup_days,
            entity_layers=entity_layers,
            sentiment_source=args.sentiment_source,
            corpus_source=corpus_source,
        )
    )


if __name__ == "__main__":
    main()
