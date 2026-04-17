"""
backtest/fetch_finnhub_corpus.py — Finnhub news corpus ingestion.

Drop-in complement to the GDELT pipeline (parse_gkg_bulk.py).
Writes to the same MongoDB collection (senticast.articles) with the same
upsert key (source_url, asset_symbol) and shared URL dedup store
(data/corpus/seen_urls.db).

Finnhub is permitted for backtest corpus only — never in the live pipeline.
(CLAUDE.md rule 12 applies to GDELT; Finnhub follows the same principle.)

API routing:
  Equities (GM, F, STLA)        → client.company_news()  — date range native
  Non-equity (BTC, ETH, GLD...) → client.general_news()   — post-filtered

Body extraction is INLINE during the main fetch (3-tier fallback):
  1. newspaper4k full text  → body_source = "full_text"
  2. Finnhub summary field  → body_source = "summary"
  3. Headline only          → body_source = "headline_only"

Checkpoint: data/corpus/finnhub_checkpoint.json (JSON, not JSONL).
Resume-safe — crash loses at most one (ticker, window) pair.

Usage:
    python backend/backtest/fetch_finnhub_corpus.py \\
        --from 2022-01-01 --to 2026-04-16 \\
        --assets GM F STLA BTC ETH GLD SLV SPY VIX \\
        --log-file outputs/logs/finnhub_corpus.log

    # Post-processing: re-attempt body extraction on failed articles
    python backend/backtest/fetch_finnhub_corpus.py \\
        --extract-bodies \\
        --assets GM F STLA BTC ETH GLD SLV SPY VIX
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sqlite3
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# ── .env loading ─────────────────────────────────────────────────────────
# Load .env before anything else so FINNHUB_API_KEY and MONGODB_URI are
# available without manual `export` commands.
# Search order (first found wins): backend/.env  →  ../.env (repo root)
# Running from repo root:   python backend/backtest/fetch_finnhub_corpus.py
# Running from backend/:    python backtest/fetch_finnhub_corpus.py
_SCRIPT_DIR = Path(os.path.abspath(__file__)).parent          # .../backend/backtest/
_BACKEND_DIR = _SCRIPT_DIR.parent                              # .../backend/
_REPO_ROOT   = _BACKEND_DIR.parent                             # .../senticast-alpha/

try:
    from dotenv import load_dotenv
    for _env_candidate in [_BACKEND_DIR / ".env", _REPO_ROOT / ".env"]:
        if _env_candidate.exists():
            load_dotenv(_env_candidate, override=False)
            break
except ImportError:
    pass  # python-dotenv not installed — rely on shell env


def _resolve_mongo_uri(uri: str) -> str:
    """Replace the Docker-internal hostname 'mongodb' with 'localhost' when
    running outside Docker (i.e. when the hostname does not resolve).

    The .env file uses mongodb://mongodb:27017 (Docker service name).
    From the host machine that name doesn't resolve; localhost:27017 does
    because port 27017 is mapped in docker-compose.yml.

    If the hostname resolves fine (e.g. inside a container), returns uri unchanged.
    """
    import socket
    from urllib.parse import urlparse, urlunparse

    parsed = urlparse(uri)
    host = parsed.hostname or ""
    if host == "localhost" or not host:
        return uri
    try:
        socket.getaddrinfo(host, parsed.port or 27017, proto=socket.IPPROTO_TCP)
        return uri                   # hostname resolved — we're inside Docker or host DNS works
    except OSError:
        fallback = uri.replace(f"//{host}", "//localhost", 1)
        import logging as _log
        _log.getLogger("backtest.fetch_finnhub_corpus").warning(
            "MongoDB host %r did not resolve — falling back to localhost. "
            "Original URI: %s  Fallback: %s", host, uri, fallback,
        )
        return fallback


import finnhub

logger = logging.getLogger("backtest.fetch_finnhub_corpus")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


def _add_file_log(path: str) -> None:
    """Add a direct FileHandler so logs survive on Windows even if stderr
    handle is broken after nohup/background redirect."""
    fh = logging.FileHandler(path, encoding="utf-8")
    fh.setLevel(logging.INFO)
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logging.getLogger().addHandler(fh)
    logger.info("logging to file: %s", path)


# ── Constants ────────────────────────────────────────────────────────────

FINNHUB_CHECKPOINT_PATH = Path("data/corpus/finnhub_checkpoint.json")

API_SLEEP = 1.0           # seconds between every Finnhub API call
BODY_FETCH_SLEEP = 1.0    # seconds between newspaper4k body extraction attempts
BATCH_SIZE = 2000         # MongoDB bulk_write batch size

EQUITY_ASSETS = {"GM", "F", "STLA"}
NON_EQUITY_ASSETS = {"BTC", "ETH", "GLD", "SLV", "SPY", "VIX"}

# Maximum pagination depth for general_news() (non-equity assets).
# general_news() has no date-range parameter — historical windows will
# likely return empty.  These limits prevent burning API quota.
MAX_PAGES = 50
MAX_CONSECUTIVE_EMPTY = 5

# ── Asset filter terms (copied verbatim from parse_gkg_bulk.py:124-170) ─

ASSET_FILTERS: dict[str, dict] = {
    "GM": {
        "persons": ["mary barra", "barra"],
        "orgs":    ["general motors", "gm ", " gm,", "gm\t"],
        "themes":  [],
    },
    "F": {
        "persons": ["jim farley", "farley"],
        "orgs":    ["ford motor", "ford ", " ford,"],
        "themes":  [],
    },
    "STLA": {
        "persons": ["carlos tavares", "tavares"],
        "orgs":    ["stellantis", "chrysler", "fiat"],
        "themes":  [],
    },
    "BTC": {
        "persons": [],
        "orgs":    ["bitcoin", "btc"],
        "themes":  ["ECON_BITCOIN", "ECON_CRYPTOCURRENCY"],
    },
    "ETH": {
        "persons": [],
        "orgs":    ["ethereum", " eth "],
        "themes":  ["ECON_ETHEREUM", "ECON_CRYPTOCURRENCY"],
    },
    "GLD": {
        "persons": [],
        "orgs":    ["gold price", "gold market", "xau"],
        "themes":  ["ECON_COMMODITIES_GOLD", "ECON_GOLD"],
    },
    "SLV": {
        "persons": [],
        "orgs":    ["silver price", "silver market", "xag"],
        "themes":  ["ECON_COMMODITIES_SILVER", "ECON_SILVER"],
    },
    "SPY": {
        "persons": [],
        "orgs":    ["s&p 500", "s&p500", "spdr s&p", "spy etf"],
        "themes":  ["ECON_STOCKMARKET", "ECON_EQUITIES"],
    },
    "VIX": {
        "persons": [],
        "orgs":    ["vix index", "cboe vix", "volatility index"],
        "themes":  ["ECON_MARKETVOLATILITY", "ECON_VIX"],
    },
}

DEFAULT_ASSETS = sorted(ASSET_FILTERS.keys())

# Precomputed lowercase filter terms — avoids .lower() on constants in the hot loop.
ASSET_FILTERS_LOWER: dict[str, dict] = {
    asset: {
        "persons": [t.lower() for t in filt["persons"]],
        "orgs":    [t.lower() for t in filt["orgs"]],
        "themes":  [t.lower() for t in filt["themes"]],
    }
    for asset, filt in ASSET_FILTERS.items()
}


# ── SQLite-backed dedup set (copied verbatim from parse_gkg_bulk.py) ────

class _SqliteSeenSet:
    """
    Thread-safe URL dedup store backed by SQLite.

    Replaces the in-memory Python set to avoid RAM exhaustion on large
    runs (60k+ files × thousands of rows per file).  The old approach
    grew to 3+ GB and caused the OS to page-thrash, stalling progress.

    All access MUST be serialised through the caller's seen_lock so that
    the check-then-add is still atomic across worker threads.
    check_same_thread=False is safe because of that guarantee.
    """

    DB_PATH = Path("data/corpus/seen_urls.db")

    def __init__(self) -> None:
        self.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(
            str(self.DB_PATH),
            check_same_thread=False,
            isolation_level=None,
        )
        self._con.execute("PRAGMA journal_mode=WAL")
        self._con.execute("PRAGMA synchronous=NORMAL")
        self._con.execute("CREATE TABLE IF NOT EXISTS seen (url TEXT PRIMARY KEY)")

    def __contains__(self, url: str) -> bool:
        return (
            self._con.execute("SELECT 1 FROM seen WHERE url=?", (url,)).fetchone()
            is not None
        )

    def add(self, url: str) -> None:
        self._con.execute("INSERT OR IGNORE INTO seen VALUES (?)", (url,))

    def commit(self) -> None:
        pass  # no-op in autocommit mode — kept for call-site compatibility

    def close(self) -> None:
        self._con.close()

    def __len__(self) -> int:
        row = self._con.execute("SELECT COUNT(*) FROM seen").fetchone()
        return row[0] if row else 0


# ── Checkpoint helpers ──────────────────────────────────────────────────

def _load_checkpoint() -> dict:
    """Load finnhub_checkpoint.json.  Returns empty structure if missing or corrupt."""
    if FINNHUB_CHECKPOINT_PATH.exists():
        try:
            with FINNHUB_CHECKPOINT_PATH.open("r", encoding="utf-8") as f:
                data = json.load(f)
            return {
                "last_updated": data.get("last_updated", ""),
                "completed": data.get("completed", []),
            }
        except (json.JSONDecodeError, KeyError) as exc:
            logger.warning("checkpoint corrupt, starting fresh: %s", exc)
    return {"last_updated": "", "completed": []}


def _save_checkpoint(checkpoint: dict) -> None:
    """Atomically write checkpoint (write .tmp then os.replace)."""
    checkpoint["last_updated"] = datetime.now(timezone.utc).isoformat()
    FINNHUB_CHECKPOINT_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = FINNHUB_CHECKPOINT_PATH.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(checkpoint, f, indent=2)
    os.replace(str(tmp), str(FINNHUB_CHECKPOINT_PATH))


def _is_completed(checkpoint: dict, ticker: str, ws: str, we: str) -> bool:
    return any(
        c["ticker"] == ticker and c["window_start"] == ws and c["window_end"] == we
        for c in checkpoint["completed"]
    )


# ── Date windowing ──────────────────────────────────────────────────────

def _generate_windows(from_date: str, to_date: str) -> list[tuple[str, str]]:
    """Generate 3-month (window_start, window_end) pairs covering [from_date, to_date].

    Last window is clipped to to_date.
    """
    start = datetime.strptime(from_date, "%Y-%m-%d").date()
    end = datetime.strptime(to_date, "%Y-%m-%d").date()
    windows: list[tuple[str, str]] = []
    cursor = start
    while cursor < end:
        m = cursor.month + 3
        y = cursor.year + (m - 1) // 12
        m = (m - 1) % 12 + 1
        next_start = cursor.replace(year=y, month=m, day=1)
        window_end = min(next_start - timedelta(days=1), end)
        windows.append((cursor.strftime("%Y-%m-%d"), window_end.strftime("%Y-%m-%d")))
        cursor = next_start
    return windows


# ── Asset matching (for general_news post-filter) ───────────────────────

def _matches_asset(article: dict, ticker: str) -> bool:
    """Check if a Finnhub general_news article matches the given non-equity asset.

    Matches headline + summary text against ASSET_FILTERS_LOWER[ticker]
    using the same substring matching logic as parse_gkg_bulk.py.

    Note: GDELT theme terms (e.g. "ECON_BITCOIN") are GKG taxonomy and will
    not appear in Finnhub text — they are included for structural parity but
    are effectively no-ops here.  The orgs terms ("bitcoin", "ethereum", etc.)
    provide sufficient coverage.
    """
    text = (
        (article.get("headline") or "") + " " + (article.get("summary") or "")
    ).lower()
    filt = ASSET_FILTERS_LOWER.get(ticker)
    if not filt:
        return False
    for term in filt["persons"]:
        if term in text:
            return True
    for term in filt["orgs"]:
        if term in text:
            return True
    for term in filt["themes"]:
        if term in text:
            return True
    return False


# ── Body extraction ─────────────────────────────────────────────────────

def fetch_body(url: str) -> Optional[str]:
    """
    Extract article body via newspaper4k.
    Returns body text if len > 100, else None.
    """
    try:
        from newspaper import Article  # type: ignore
        a = Article(url, request_timeout=10)
        a.download()
        a.parse()
        body = a.text.strip()
        return body if len(body) > 100 else None
    except Exception:
        return None


def _extract_body(
    url: str, finnhub_summary: str, headline: str,
) -> tuple[Optional[str], str, bool, bool]:
    """3-tier body extraction fallback.

    Returns (body, body_source, body_extracted, body_extraction_failed).

    Tier 1: newspaper4k full text   → ("full_text", True, False)
    Tier 2: Finnhub summary field   → ("summary",  False, True)
    Tier 3: Headline only           → ("headline_only", False, True)

    Sleeps BODY_FETCH_SLEEP after the newspaper4k attempt.
    """
    # Tier 1 — newspaper4k
    body = fetch_body(url)
    time.sleep(BODY_FETCH_SLEEP)

    if body:
        return body, "full_text", True, False

    # Tier 2 — Finnhub summary
    if finnhub_summary and len(finnhub_summary) > 50:
        return finnhub_summary, "summary", False, True

    # Tier 3 — headline only
    return (headline if headline else None), "headline_only", False, True


# ── Document builder ────────────────────────────────────────────────────

def _build_doc(
    raw: dict,
    ticker: str,
    body: Optional[str],
    body_source: str,
    headline: str,
    body_extracted: bool,
    body_extraction_failed: bool,
) -> dict:
    """Build a MongoDB document matching the senticast.articles schema.

    Reproduces every field from parse_gkg_bulk.py output plus two additive
    fields: body_source and corpus_source.
    """
    ts = raw.get("datetime", 0)
    published_at = datetime.fromtimestamp(ts, tz=timezone.utc) if ts else datetime.now(timezone.utc)

    # text_source follows GDELT convention: "body" if newspaper4k succeeded, else "headline"
    text_source = "body" if body_source == "full_text" else "headline"

    return {
        "asset_symbol":           ticker,
        "published_at":           published_at,
        "headline":               headline or None,
        "body":                   body,
        "source_url":             raw.get("url", ""),
        "source_name":            raw.get("source") or None,
        "gdelt_tone":             None,      # always None for Finnhub
        "text_source":            text_source,
        "body_extracted":         body_extracted,
        "body_extraction_failed": body_extraction_failed,
        "fetched_at":             datetime.now(timezone.utc),
        "gkg_file":               None,      # always None for Finnhub
        # NEW additive fields
        "body_source":            body_source,
        "corpus_source":          "finnhub",
        "finnhub_summary":        (raw.get("summary") or "").strip(),
    }


# ── MongoDB writer (copied from parse_gkg_bulk.py:560-585) ─────────────

def _insert_to_mongo(articles: list[dict], client) -> int:
    """Insert articles into MongoDB using bulk_write — one round-trip per batch.

    Upsert key is (source_url, asset_symbol) so multi-asset URLs produce one
    doc per asset rather than overwriting each other.
    """
    if not articles:
        return 0
    try:
        from pymongo import UpdateOne
        db = client["senticast"]
        ops = [
            UpdateOne(
                {"source_url": art["source_url"], "asset_symbol": art["asset_symbol"]},
                {"$setOnInsert": art},
                upsert=True,
            )
            for art in articles
        ]
        result = db.articles.bulk_write(ops, ordered=False)
        return result.upserted_count
    except Exception as exc:
        logger.warning("mongo insert failed (%d articles lost): %s", len(articles), exc)
        return 0


# ── Finnhub API fetchers ───────────────────────────────────────────────

def _fetch_equity_window(
    fh_client: finnhub.Client, ticker: str, ws: str, we: str,
) -> list[dict]:
    """Call client.company_news() for an equity ticker in [ws, we].

    Sleeps API_SLEEP after the call.
    """
    time.sleep(API_SLEEP)
    try:
        articles = fh_client.company_news(ticker, _from=ws, to=we)
        return articles if articles else []
    except Exception as exc:
        if "429" in str(exc):
            logger.warning("[%s] rate limited — sleeping 60s then retrying", ticker)
            time.sleep(60)
            try:
                articles = fh_client.company_news(ticker, _from=ws, to=we)
                return articles if articles else []
            except Exception as exc2:
                logger.warning("[%s] retry failed: %s", ticker, exc2)
                return []
        logger.warning("[%s] company_news error for %s→%s: %s", ticker, ws, we, exc)
        return []


def _fetch_general_window(
    fh_client: finnhub.Client, ticker: str, ws: str, we: str,
) -> list[dict]:
    """Paginate general_news() and post-filter for a non-equity asset.

    general_news() has no date-range parameter — it returns recent articles
    paginated by min_id.  For historical windows this will likely return empty.
    Stops early after MAX_CONSECUTIVE_EMPTY pages with zero in-range matches.
    """
    ws_ts = int(datetime.strptime(ws, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
    we_ts = int(
        datetime.strptime(we, "%Y-%m-%d")
        .replace(hour=23, minute=59, second=59, tzinfo=timezone.utc)
        .timestamp()
    )

    matched: list[dict] = []
    min_id = 0
    consecutive_empty = 0

    for page in range(MAX_PAGES):
        time.sleep(API_SLEEP)
        try:
            news = fh_client.general_news(category="general", min_id=min_id)
        except Exception as exc:
            if "429" in str(exc):
                logger.warning("[%s] rate limited on general_news page %d — sleeping 60s", ticker, page)
                time.sleep(60)
                try:
                    news = fh_client.general_news(category="general", min_id=min_id)
                except Exception as exc2:
                    logger.warning("[%s] retry failed: %s", ticker, exc2)
                    break
            else:
                logger.warning("[%s] general_news error page %d: %s", ticker, page, exc)
                break

        if not news:
            break

        page_matched = False
        all_before_window = True
        for article in news:
            ts = article.get("datetime", 0)
            if ts > ws_ts:
                all_before_window = False
            if ws_ts <= ts <= we_ts:
                if _matches_asset(article, ticker):
                    matched.append(article)
                    page_matched = True

        # Advance pagination — min_id is the highest id seen
        page_ids = [a.get("id", 0) for a in news]
        if page_ids:
            min_id = max(page_ids)

        if not page_matched:
            consecutive_empty += 1
        else:
            consecutive_empty = 0

        # Stop if all articles on the page are before our window
        if all_before_window:
            logger.debug("[%s] all articles before window start — stopping", ticker)
            break

        if consecutive_empty >= MAX_CONSECUTIVE_EMPTY:
            logger.debug(
                "[%s] %d consecutive empty pages — stopping general_news pagination",
                ticker, MAX_CONSECUTIVE_EMPTY,
            )
            break

    return matched


# ── Main fetch loop ─────────────────────────────────────────────────────

def run_finnhub_fetch(
    from_date: str,
    to_date: str,
    assets: list[str],
    mongo_uri: str = "mongodb://localhost:27017",
) -> dict[str, dict]:
    """Fetch Finnhub news corpus for all assets across 3-month windows.

    Returns per-asset stats dict.
    """
    api_key = os.environ.get("FINNHUB_API_KEY", "")
    if not api_key:
        raise SystemExit(
            "FINNHUB_API_KEY environment variable is required. "
            "Get a free key at https://finnhub.io/"
        )

    fh_client = finnhub.Client(api_key=api_key)

    mongo_uri = _resolve_mongo_uri(mongo_uri)
    from pymongo import MongoClient
    mongo_client = MongoClient(mongo_uri, serverSelectionTimeoutMS=10000)

    seen_urls = _SqliteSeenSet()
    seen_lock = threading.Lock()
    checkpoint = _load_checkpoint()
    windows = _generate_windows(from_date, to_date)

    logger.info(
        "finnhub fetch starting | assets=%s windows=%d range=%s→%s",
        assets, len(windows), from_date, to_date,
    )

    stats: dict[str, dict] = {
        a: {"returned": 0, "written": 0, "dupes": 0,
            "full_text": 0, "summary": 0, "headline_only": 0}
        for a in assets
    }

    try:
        for asset in assets:
            for ws, we in windows:
                if _is_completed(checkpoint, asset, ws, we):
                    continue

                # Fetch from Finnhub API
                if asset in EQUITY_ASSETS:
                    raw_articles = _fetch_equity_window(fh_client, asset, ws, we)
                else:
                    raw_articles = _fetch_general_window(fh_client, asset, ws, we)

                stats[asset]["returned"] += len(raw_articles)

                # Process: dedup + body extraction + doc build
                batch: list[dict] = []
                dupes = 0
                body_counts = {"full_text": 0, "summary": 0, "headline_only": 0}

                for raw in raw_articles:
                    url = (raw.get("url") or "").strip()
                    if not url or not url.startswith("http"):
                        continue

                    with seen_lock:
                        if url in seen_urls:
                            dupes += 1
                            continue
                        seen_urls.add(url)

                    headline = (raw.get("headline") or "").strip()
                    summary = (raw.get("summary") or "").strip()

                    body, body_source, extracted, failed = _extract_body(url, summary, headline)
                    body_counts[body_source] += 1

                    doc = _build_doc(raw, asset, body, body_source, headline, extracted, failed)
                    batch.append(doc)

                # Write batch to MongoDB
                written = _insert_to_mongo(batch, mongo_client)

                stats[asset]["written"] += written
                stats[asset]["dupes"] += dupes
                stats[asset]["full_text"] += body_counts["full_text"]
                stats[asset]["summary"] += body_counts["summary"]
                stats[asset]["headline_only"] += body_counts["headline_only"]

                # Log per-window summary
                quarter = f"{ws[:4]}-Q{((int(ws[5:7]) - 1) // 3) + 1}"
                logger.info(
                    "[%s][%s] Finnhub returned %d articles | body: %d full_text, "
                    "%d summary, %d headline_only | written: %d (%d dupes skipped)",
                    asset, quarter, len(raw_articles),
                    body_counts["full_text"], body_counts["summary"],
                    body_counts["headline_only"], written, dupes,
                )

                # Checkpoint — mark this (ticker, window) as done
                checkpoint["completed"].append({
                    "ticker": asset,
                    "window_start": ws,
                    "window_end": we,
                })
                _save_checkpoint(checkpoint)

    except KeyboardInterrupt:
        logger.info("interrupted — saving checkpoint")
        _save_checkpoint(checkpoint)

    finally:
        mongo_client.close()
        seen_urls.close()

    _log_final_summary(stats)
    return stats


# ── Body extraction post-processing pass ────────────────────────────────

def _extract_bodies_pass(
    assets: list[str],
    mongo_uri: str = "mongodb://localhost:27017",
) -> None:
    """Re-attempt body extraction on Finnhub articles where body_extracted=False.

    Queries MongoDB directly (PyMongo sync).  Uses the 3-tier fallback with
    the stored finnhub_summary field as tier 2.
    """
    mongo_uri = _resolve_mongo_uri(mongo_uri)
    from pymongo import MongoClient
    mongo_client = MongoClient(mongo_uri, serverSelectionTimeoutMS=10000)
    db = mongo_client["senticast"]

    query = {
        "corpus_source": "finnhub",
        "body_extracted": False,
        "asset_symbol": {"$in": assets},
    }
    cursor = db.articles.find(query).sort("published_at", 1)
    articles = list(cursor)
    logger.info("body extraction pass: %d articles to process", len(articles))

    extracted = 0
    for i, art in enumerate(articles):
        url = art.get("source_url", "")
        summary = art.get("finnhub_summary", "")
        headline = art.get("headline", "")

        body, body_source, bext, bfail = _extract_body(url, summary, headline)

        update: dict = {
            "body_source": body_source,
        }
        if body_source == "full_text" and body:
            update["body"] = body
            update["text_source"] = "body"
            update["body_extracted"] = True
            update["body_extraction_failed"] = False
            extracted += 1
        # If still not full_text, leave existing fields unchanged

        db.articles.update_one({"_id": art["_id"]}, {"$set": update})

        if (i + 1) % 100 == 0:
            logger.info(
                "body extraction: %d/%d done (%d newly extracted)",
                i + 1, len(articles), extracted,
            )

    mongo_client.close()
    logger.info("body extraction complete: %d/%d bodies newly extracted", extracted, len(articles))


# ── Final summary ───────────────────────────────────────────────────────

def _log_final_summary(stats: dict[str, dict]) -> None:
    """Print box-drawing summary table."""
    total_written = sum(s["written"] for s in stats.values())
    total_ft = sum(s["full_text"] for s in stats.values())
    total_sm = sum(s["summary"] for s in stats.values())
    total_ho = sum(s["headline_only"] for s in stats.values())

    pct_ft = (total_ft / total_written * 100) if total_written else 0
    pct_sm = (total_sm / total_written * 100) if total_written else 0
    pct_ho = (total_ho / total_written * 100) if total_written else 0

    completed_assets = sum(1 for s in stats.values() if s["returned"] > 0 or s["written"] > 0)
    total_assets = len(stats)

    lines = [
        "",
        "\u2550" * 48,
        "FINNHUB CORPUS COMPLETE",
        f"Total articles written : {total_written:,}",
        f"full_text              : {pct_ft:.0f}%",
        f"summary                : {pct_sm:.0f}%",
        f"headline_only          : {pct_ho:.0f}%",
        f"Assets completed       : {completed_assets}/{total_assets}",
        f"Corpus source          : finnhub",
        f"Output                 : MongoDB senticast.articles",
        "\u2550" * 48,
        "",
    ]
    for line in lines:
        logger.info(line)


# ── CLI ─────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(
        prog="fetch_finnhub_corpus",
        description="Finnhub news corpus ingestion (backtesting only).",
    )
    parser.add_argument("--from", dest="from_date", default="2022-01-01")
    parser.add_argument("--to", dest="to_date",
                        default=datetime.now(timezone.utc).strftime("%Y-%m-%d"))
    parser.add_argument(
        "--assets", nargs="+", default=DEFAULT_ASSETS,
        help="Asset symbols to fetch. Default: all 9.",
    )
    parser.add_argument(
        "--extract-bodies", action="store_true",
        help="Post-processing pass: re-attempt body extraction on Finnhub "
             "articles in MongoDB where body_extracted=False.",
    )
    parser.add_argument(
        "--log-file", default=None,
        help="Write log output directly to this file.",
    )
    args = parser.parse_args()

    if args.log_file:
        _add_file_log(args.log_file)

    # MONGODB_URI is loaded from .env by the dotenv block above.
    # Default is localhost — _resolve_mongo_uri() will substitute it if the
    # .env value uses the Docker-internal hostname 'mongodb' and we're outside
    # a container.
    mongo_uri = os.environ.get("MONGODB_URI", "mongodb://localhost:27017")

    if args.extract_bodies:
        _extract_bodies_pass(args.assets, mongo_uri)
        return

    run_finnhub_fetch(
        from_date=args.from_date,
        to_date=args.to_date,
        assets=args.assets,
        mongo_uri=mongo_uri,
    )


if __name__ == "__main__":
    main()
