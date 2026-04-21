"""
fetch_benzinga_news.py — Benzinga Newsfeed v2 backfill → MongoDB.

Pulls 2025-01-01 through 2026-03-31 for the 7-asset universe and writes
into the existing `articles` collection alongside the GDELT GKG corpus.
Articles are tagged `source_provider="benzinga"` so the replay can
route per-article (GDELT → gdelt_tone path; Benzinga → FinBERT path).

Key behaviours
--------------
- Uses `tickers[]=SYMBOL` array-style filter (scalar `tickers=` silently
  returns empty on Benzinga v2 — discovered during probe).
- `displayOutput=full` so we get article body (up to ~10k chars).
- Per-asset pagination: pageSize=100, page=0,1,2,... until empty.
- Idempotent upsert on (asset_symbol, source_url) — rerunning is safe.
- Checkpoint after each asset so crashes lose at most one ticker.
- Conservative 1 req/sec pacing; backs off on HTTP 429.

Ticker map (probed against live API)
    GM, F, STLA, GLD, SLV  → direct Benzinga ticker
    BTC                    → BTCUSD (crypto — Benzinga recognises both
                              but canonical is USD-suffixed)
    ETH                    → ETHUSD

Mongo schema alignment with parse_gkg_bulk.py:461
    asset_symbol: str
    published_at: datetime (UTC)
    headline:     str (title)
    body:         str (plain-text, HTML stripped)
    source_url:   str
    source_name:  str (author)
    source:       "benzinga"
    source_provider: "benzinga"         ← routing key for replay.py
    gdelt_tone:   None                  ← set for GDELT rows only
    text_source:  "body" | "headline"   ← matches replay convention
    body_extracted: True
    body_extraction_failed: False
    fetched_at:   datetime (UTC)
    benzinga_id:  int                   ← for debug/auditing
    stocks_tagged: list[str]            ← raw Benzinga stock tags

Usage:
    python scripts/fetch_benzinga_news.py \
        --from 2025-01-01 --to 2026-03-31 \
        --assets GM F STLA GLD SLV BTC ETH

    # Resume after crash (checkpoint-aware):
    python scripts/fetch_benzinga_news.py --from 2025-01-01 --to 2026-03-31
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import requests

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "backend"))

from config import get_settings  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("fetch_benzinga_news")

NEWS_URL = "https://api.benzinga.com/api/v2/news"
CHECKPOINT_PATH = REPO_ROOT / "data" / "corpus" / "benzinga_checkpoint.json"

# Probed ticker mapping — see verify_benzinga_news.py for the go/no-go.
TICKER_MAP: dict[str, str] = {
    "GM":   "GM",
    "F":    "F",
    "STLA": "STLA",
    "GLD":  "GLD",
    "SLV":  "SLV",
    "BTC":  "BTCUSD",
    "ETH":  "ETHUSD",
}

DEFAULT_ASSETS = list(TICKER_MAP.keys())
# Free tier caps per-page response at 25 regardless of requested pageSize
# (confirmed via probe — asking for 100 still returns 25). We request 100
# anyway so a future tier upgrade is automatic.
PAGE_SIZE = 100
SLEEP_BETWEEN_REQUESTS = 1.0       # 1 req/sec — conservative free-tier pacing
BACKOFF_ON_429_SECONDS = 30

# Benzinga caps (pageSize x page) at 10,000 results per query window.
# After that, further pages return HTTP 400. We chunk the date range so
# each chunk stays under that cap. Default chunk = 30 days, which keeps
# even the densest tickers (GM at ~670/month) well under 10k per chunk.
DEFAULT_CHUNK_DAYS = 30
HARD_RESULT_CAP = 10_000

# ── HTML body sanitisation ──────────────────────────────────────────────

_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")


def _strip_html(raw: str) -> str:
    """Minimal HTML-to-text. FinBERT tokenises fine without perfect cleanup."""
    if not raw:
        return ""
    txt = _TAG_RE.sub(" ", raw)
    txt = txt.replace("&nbsp;", " ").replace("&amp;", "&").replace("&quot;", '"')
    txt = _WHITESPACE_RE.sub(" ", txt).strip()
    return txt


# ── Benzinga request ────────────────────────────────────────────────────


def _parse_created(s: str) -> Optional[datetime]:
    """
    Benzinga `created` is like 'Wed, 01 Jan 2025 10:15:41 -0400'
    (RFC 1123 with tz offset). Fall back to ISO parse if format drifts.
    """
    for fmt in ("%a, %d %b %Y %H:%M:%S %z", "%a, %d %b %Y %H:%M:%S %Z"):
        try:
            dt = datetime.strptime(s, fmt)
            return dt.astimezone(timezone.utc)
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _fetch_page(
    token: str, ticker: str, date_from: str, date_to: str, page: int
) -> tuple[list[dict], int]:
    """
    One GET against Benzinga v2/news.
    Returns (articles_list, http_status). Handles 429 with backoff.
    """
    params = [
        ("token", token),
        ("tickers[]", ticker),
        ("dateFrom", date_from),
        ("dateTo", date_to),
        ("pageSize", str(PAGE_SIZE)),
        ("page", str(page)),
        ("displayOutput", "full"),
        ("sort", "created:asc"),
    ]
    for attempt in range(3):
        try:
            r = requests.get(
                NEWS_URL,
                headers={"accept": "application/json"},
                params=params,
                timeout=30,
            )
        except requests.RequestException as e:
            logger.warning("network error (attempt %d): %s", attempt + 1, e)
            time.sleep(2 ** attempt)
            continue

        if r.status_code == 429:
            logger.warning("HTTP 429 rate-limited — sleeping %ds", BACKOFF_ON_429_SECONDS)
            time.sleep(BACKOFF_ON_429_SECONDS)
            continue

        if r.status_code != 200:
            logger.warning(
                "HTTP %d on page=%d ticker=%s: %s",
                r.status_code, page, ticker, r.text[:200],
            )
            return [], r.status_code

        ct = r.headers.get("content-type", "")
        if "json" not in ct:
            logger.warning("unexpected content-type %s", ct)
            return [], r.status_code
        try:
            data = r.json()
        except ValueError:
            return [], r.status_code
        items = data if isinstance(data, list) else data.get("news", [])
        return items, 200
    return [], 0


# ── Mongo write path ────────────────────────────────────────────────────


async def _write_articles_batch(asset_symbol: str, articles: list[dict]) -> tuple[int, int]:
    """
    Upsert a batch of normalised Benzinga articles into Mongo `articles`.
    Returns (inserted, updated).

    Idempotent on (asset_symbol, source_url). Safe to rerun.
    """
    from db.mongo import get_db

    db = get_db()
    inserted = 0
    updated = 0
    for art in articles:
        res = await db.articles.update_one(
            {"asset_symbol": asset_symbol, "source_url": art["source_url"]},
            {"$set": art, "$setOnInsert": {"scored": False}},
            upsert=True,
        )
        if res.upserted_id is not None:
            inserted += 1
        elif res.modified_count:
            updated += 1
    return inserted, updated


def _normalise_article(benzinga_item: dict, asset_symbol: str) -> Optional[dict]:
    """Convert raw Benzinga item to the Mongo schema used by replay.py."""
    url = (benzinga_item.get("url") or "").strip()
    if not url:
        return None
    published = _parse_created(benzinga_item.get("created") or "")
    if published is None:
        return None

    title = (benzinga_item.get("title") or "").strip()
    body = _strip_html(benzinga_item.get("body") or "")
    teaser = (benzinga_item.get("teaser") or "").strip()
    if not body and teaser:
        body = teaser
    text_source = "body" if len(body) >= 200 else "headline"

    stocks = benzinga_item.get("stocks") or []
    stock_tags = [s.get("name") for s in stocks if isinstance(s, dict) and s.get("name")]

    return {
        "asset_symbol":           asset_symbol,
        "published_at":           published,
        "headline":               title,
        "body":                   body,
        "source_url":             url,
        "source_name":            benzinga_item.get("author") or "benzinga",
        "source":                 "benzinga",
        "source_provider":        "benzinga",
        "gdelt_tone":             None,
        "text_source":            text_source,
        "body_extracted":         bool(body),
        "body_extraction_failed": False,
        "fetched_at":             datetime.now(timezone.utc),
        "benzinga_id":            benzinga_item.get("id"),
        "stocks_tagged":          stock_tags,
    }


# ── Checkpoint ──────────────────────────────────────────────────────────


def _load_checkpoint() -> dict:
    if CHECKPOINT_PATH.exists():
        return json.loads(CHECKPOINT_PATH.read_text(encoding="utf-8"))
    return {"completed_runs": {}, "per_asset_stats": {}}


def _save_checkpoint(state: dict) -> None:
    CHECKPOINT_PATH.parent.mkdir(parents=True, exist_ok=True)
    CHECKPOINT_PATH.write_text(json.dumps(state, indent=2, default=str), encoding="utf-8")


def _run_key(asset: str, date_from: str, date_to: str) -> str:
    """Checkpoint key that separates different date ranges for the same asset."""
    return f"{asset}|{date_from}|{date_to}"


# ── Driver ──────────────────────────────────────────────────────────────


def _chunk_date_range(
    date_from: str, date_to: str, chunk_days: int
) -> list[tuple[str, str]]:
    """
    Yield (chunk_from, chunk_to) YYYY-MM-DD pairs covering [date_from, date_to]
    in chunk_days-sized slices. Last chunk may be shorter.
    """
    dfrom = datetime.strptime(date_from, "%Y-%m-%d").date()
    dto = datetime.strptime(date_to, "%Y-%m-%d").date()
    chunks: list[tuple[str, str]] = []
    cursor = dfrom
    while cursor <= dto:
        chunk_end = cursor + timedelta(days=chunk_days - 1)
        if chunk_end > dto:
            chunk_end = dto
        chunks.append((cursor.strftime("%Y-%m-%d"), chunk_end.strftime("%Y-%m-%d")))
        cursor = chunk_end + timedelta(days=1)
    return chunks


async def _fetch_asset_window(
    token: str, asset: str, ticker: str,
    chunk_from: str, chunk_to: str,
) -> dict:
    """Pull one (asset, date-chunk) combination. Stops cleanly at 10k cap."""
    stats = {"chunk_from": chunk_from, "chunk_to": chunk_to,
             "pages": 0, "raw": 0, "kept": 0, "inserted": 0, "updated": 0,
             "hit_cap": False}
    page = 0
    seen_ids: set[int] = set()

    while True:
        items, status = _fetch_page(token, ticker, chunk_from, chunk_to, page)
        stats["pages"] += 1
        stats["raw"] += len(items)

        if status == 400:
            # 10k-result cap hit mid-chunk — shouldn't happen with 30-day
            # chunks for our universe, but surface it.
            logger.warning(
                "[%s %s..%s] 10k-cap hit at page=%d — shrink chunk_days next run",
                asset, chunk_from, chunk_to, page,
            )
            stats["hit_cap"] = True
            break
        if status != 200:
            logger.error(
                "[%s %s..%s] aborted at page=%d status=%d",
                asset, chunk_from, chunk_to, page, status,
            )
            break
        if not items:
            break

        new_items = [it for it in items if it.get("id") not in seen_ids]
        for it in new_items:
            seen_ids.add(it.get("id"))

        normalised: list[dict] = []
        for it in new_items:
            art = _normalise_article(it, asset)
            if art is not None:
                normalised.append(art)
        stats["kept"] += len(normalised)

        if normalised:
            ins, upd = await _write_articles_batch(asset, normalised)
            stats["inserted"] += ins
            stats["updated"] += upd

        page += 1
        time.sleep(SLEEP_BETWEEN_REQUESTS)
        # Defensive upper bound: if one chunk legitimately returned >10k
        # items we'd have hit the 400 above, so 500 pages for a 30-day
        # chunk is clearly a bug.
        if page > 500:
            logger.warning("[%s %s..%s] exceeded 500 pages — abort", asset, chunk_from, chunk_to)
            break

    return stats


async def fetch_asset(
    token: str,
    asset: str,
    date_from: str,
    date_to: str,
    chunk_days: int = DEFAULT_CHUNK_DAYS,
) -> dict:
    """
    Paginate through Benzinga for one asset across the full window, chunking
    the date range into `chunk_days` slices so each stays under the 10k
    pagination cap.
    """
    ticker = TICKER_MAP.get(asset, asset)
    logger.info(
        "[%s] starting fetch (ticker=%s, %s -> %s, chunk_days=%d)",
        asset, ticker, date_from, date_to, chunk_days,
    )

    chunks = _chunk_date_range(date_from, date_to, chunk_days)
    logger.info("[%s] %d date chunks", asset, len(chunks))

    total = {"asset": asset, "pages": 0, "raw": 0, "kept": 0, "inserted": 0,
             "updated": 0, "chunks_done": 0, "chunks_hit_cap": 0}

    for chunk_from, chunk_to in chunks:
        s = await _fetch_asset_window(token, asset, ticker, chunk_from, chunk_to)
        total["pages"]    += s["pages"]
        total["raw"]      += s["raw"]
        total["kept"]     += s["kept"]
        total["inserted"] += s["inserted"]
        total["updated"]  += s["updated"]
        total["chunks_done"] += 1
        if s.get("hit_cap"):
            total["chunks_hit_cap"] += 1
        logger.info(
            "[%s %s..%s] chunk done: pages=%d raw=%d kept=%d ins=%d upd=%d%s",
            asset, chunk_from, chunk_to, s["pages"], s["raw"], s["kept"],
            s["inserted"], s["updated"],
            " (HIT 10k CAP — reduce chunk_days)" if s.get("hit_cap") else "",
        )

    logger.info(
        "[%s] DONE chunks=%d pages=%d raw=%d kept=%d inserted=%d updated=%d cap_hits=%d",
        asset, total["chunks_done"], total["pages"], total["raw"], total["kept"],
        total["inserted"], total["updated"], total["chunks_hit_cap"],
    )
    return total


async def main_async(args) -> int:
    settings = get_settings()
    token = settings.benzinga_api_key
    if not token:
        logger.error("BENZINGA_API_KEY not set in .env")
        return 1

    checkpoint = _load_checkpoint() if args.resume else {
        "completed_runs": {}, "per_asset_stats": {}
    }
    # Accept both the old schema (list completed_assets) and the new
    # (dict completed_runs keyed on asset|from|to). A plain --resume
    # against an old checkpoint will continue to work.
    completed_runs: dict = checkpoint.get("completed_runs") or {}
    legacy_assets: set[str] = set(checkpoint.get("completed_assets") or [])

    for asset in args.assets:
        key = _run_key(asset, args.date_from, args.date_to)
        if key in completed_runs:
            logger.info("[%s] already completed for %s..%s — skipping", asset, args.date_from, args.date_to)
            continue
        if asset in legacy_assets and not args.force:
            logger.info(
                "[%s] legacy checkpoint flagged this asset (range unknown). "
                "Re-fetching for %s..%s anyway — upserts are idempotent.",
                asset, args.date_from, args.date_to,
            )
        stats = await fetch_asset(
            token, asset, args.date_from, args.date_to,
            chunk_days=args.chunk_days,
        )
        checkpoint["per_asset_stats"][asset] = stats
        completed_runs[key] = stats
        checkpoint["completed_runs"] = completed_runs
        _save_checkpoint(checkpoint)

    from db.mongo import close_client
    await close_client()

    # Final summary
    total_inserted = sum(s.get("inserted", 0) for s in checkpoint["per_asset_stats"].values())
    total_kept = sum(s.get("kept", 0) for s in checkpoint["per_asset_stats"].values())
    logger.info(
        "ALL DONE — assets=%d kept=%d inserted=%d (checkpoint=%s)",
        len(args.assets), total_kept, total_inserted, CHECKPOINT_PATH,
    )
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(prog="fetch_benzinga_news")
    parser.add_argument("--from", dest="date_from", default="2025-01-01")
    parser.add_argument("--to",   dest="date_to",   default="2026-03-31")
    parser.add_argument("--assets", nargs="+", default=DEFAULT_ASSETS)
    parser.add_argument("--chunk-days", type=int, default=DEFAULT_CHUNK_DAYS,
                        help="Date-range chunk size in days. Reduce if any "
                             "chunk reports HIT 10k CAP in the log.")
    parser.add_argument("--resume", action="store_true",
                        help="Skip (asset, date_from, date_to) triples already in checkpoint.")
    parser.add_argument("--force", action="store_true",
                        help="Ignore legacy checkpoint entries that don't carry a date range.")
    args = parser.parse_args()

    rc = asyncio.run(main_async(args))
    sys.exit(rc)


if __name__ == "__main__":
    main()
