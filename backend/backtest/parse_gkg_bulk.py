"""
backtest/parse_gkg_bulk.py — GDELT GKG v2 bulk streaming ETL.

Downloads GDELT GKG files for 2023–2024 in parallel, filters to
matching articles on-the-fly, and inserts into MongoDB.
Raw files are never kept on disk — streaming decompression only.

GDELT is permitted for backtest corpus only. (CLAUDE.md rule 12)

Why this instead of fetch_corpus_gdelt.py:
  The DOC API enforces an 8s rate limit per request. Bulk GKG files
  have no rate limit — each file covers a 15-minute window and is
  filtered in memory before being discarded.

GKG v2 column layout (tab-delimited):
  0  GKGRECORDID
  1  DATE             (YYYYMMDDHHMMSS)
  2  SourceCollectionIdentifier
  3  SourceCommonName
  4  DocumentIdentifier   ← URL
  5  Counts
  6  V2Counts
  7  Themes
  8  V2Themes
  9  Locations
  10 V2Locations
  11 Persons
  12 V2Persons            ← CEO names
  13 Organizations
  14 V2Organizations      ← company names
  15 V2Tone               ← "tone,pos,neg,polarity,ard,srd" (first = gdelt_tone)
  16 Dates
  17+ ... (not used)

Usage:
    # Step 1 — build corpus (fast, ~10-30 min depending on connection)
    python backend/backtest/parse_gkg_bulk.py \\
        --from 2023-01-01 --to 2024-12-31 \\
        --assets GM F STLA BTC ETH GLD SLV \\
        --workers 8

    # Step 2 — extract article bodies (slow, network-bound, optional)
    python backend/backtest/parse_gkg_bulk.py \\
        --from 2023-01-01 --to 2024-12-31 \\
        --assets GM F STLA BTC ETH GLD SLV \\
        --extract-bodies

    # If you already downloaded GKG files to a local directory:
    python backend/backtest/parse_gkg_bulk.py \\
        --local-dir /path/to/gkg_files \\
        --assets GM F STLA BTC ETH GLD SLV

Data volume note:
    2023–2024 = ~70,080 GKG files × 5–15 MB compressed = 350 GB–1 TB raw.
    This script streams each file, filters immediately, and discards.
    Disk usage is negligible. Matched rows only go to MongoDB.
    Expected match rate: ~0.01–0.1% of rows per asset.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import gzip
import io
import zipfile
import json
import logging
import os
import random
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from urllib.error import HTTPError
from urllib.request import urlopen, Request

import sqlite3

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# ── Reproducibility ─────────────────────────────────────────────────────
random.seed(42)
np.random.seed(42)

# GKG rows can contain very long theme/location fields that exceed the
# default 128 KB csv limit.  Raise it to the platform maximum.
csv.field_size_limit(min(sys.maxsize, 2 ** 31 - 1))

logger = logging.getLogger("backtest.parse_gkg_bulk")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

def _add_file_log(path: str) -> None:
    """Add a direct FileHandler so logs survive on Windows even if stderr
    handle is broken after nohup/background redirect."""
    fh = logging.FileHandler(path, encoding="utf-8")
    fh.setLevel(logging.INFO)
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logging.getLogger().addHandler(fh)
    logger.info("logging to file: %s", path)

# ── GDELT endpoints ──────────────────────────────────────────────────────
MASTERFILELIST_URL = "http://data.gdeltproject.org/gdeltv2/masterfilelist.txt"
CHECKPOINT_PATH    = Path("data/corpus/gkg_checkpoint.jsonl")
BODY_BATCH_SIZE    = 50   # articles per body extraction batch

# ── GKG column indices ───────────────────────────────────────────────────
COL_DATE      = 1
COL_SOURCE    = 3
COL_URL       = 4
COL_V2THEMES  = 8
COL_PERSONS   = 12
COL_ORGS      = 14
COL_TONE      = 15

# ── Asset filter terms ───────────────────────────────────────────────────
# Each asset maps to (person_terms, org_terms, theme_terms).
# Matching is case-insensitive substring. Any match → include.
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

DEFAULT_ASSETS = list(ASSET_FILTERS.keys())

# Precomputed lowercase filter terms — avoids .lower() on constants in the hot loop.
ASSET_FILTERS_LOWER: dict[str, dict] = {
    asset: {
        "persons": [t.lower() for t in filt["persons"]],
        "orgs":    [t.lower() for t in filt["orgs"]],
        "themes":  [t.lower() for t in filt["themes"]],
    }
    for asset, filt in ASSET_FILTERS.items()
}


# ── SQLite-backed dedup set ──────────────────────────────────────────────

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
        # isolation_level=None → autocommit mode.
        # Each INSERT commits immediately — no implicit write transaction held
        # between calls, which would cause "database is locked" when multiple
        # worker threads share this connection through seen_lock.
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
        # autocommit mode — each statement is its own transaction
        self._con.execute("INSERT OR IGNORE INTO seen VALUES (?)", (url,))

    def bulk_load(self, urls: list[str]) -> None:
        """Insert many URLs in one transaction — used only during migration."""
        self._con.execute("BEGIN")
        try:
            self._con.executemany("INSERT OR IGNORE INTO seen VALUES (?)", ((u,) for u in urls))
            self._con.execute("COMMIT")
        except Exception:
            self._con.execute("ROLLBACK")
            raise

    def commit(self) -> None:
        pass  # no-op in autocommit mode — kept for call-site compatibility

    def close(self) -> None:
        self._con.close()

    def __len__(self) -> int:
        row = self._con.execute("SELECT COUNT(*) FROM seen").fetchone()
        return row[0] if row else 0


# ── Checkpoint helpers ───────────────────────────────────────────────────

def _load_checkpoint_urls() -> _SqliteSeenSet:
    """
    Return a SQLite-backed dedup set pre-populated from either:
      1. An existing seen_urls.db (fast path — already migrated).
      2. The JSONL checkpoint file (one-time migration on first run).
    """
    seen = _SqliteSeenSet()
    existing = len(seen)
    if existing:
        logger.info("sqlite dedup: %d URLs already in seen_urls.db", existing)
        return seen

    # One-time migration: populate SQLite from the JSONL checkpoint.
    if CHECKPOINT_PATH.exists():
        logger.info("migrating checkpoint JSONL → seen_urls.db (one-time)...")
        urls: list[str] = []
        with CHECKPOINT_PATH.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    url = json.loads(line).get("source_url")
                    if url:
                        urls.append(url)
                except (json.JSONDecodeError, KeyError):
                    pass
        seen.bulk_load(urls)
        logger.info("migrated %d URLs to SQLite", len(urls))
    return seen


def _append_checkpoint(articles: list[dict]) -> None:
    """Append articles to checkpoint file (resume safety)."""
    CHECKPOINT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with CHECKPOINT_PATH.open("a", encoding="utf-8") as f:
        for art in articles:
            f.write(json.dumps(art, default=str) + "\n")


# ── Masterfilelist ───────────────────────────────────────────────────────

def fetch_masterfilelist(from_dt: datetime, to_dt: datetime) -> list[str]:
    """
    Download GDELT masterfilelist.txt and return GKG file URLs in [from_dt, to_dt].
    Returns URLs sorted ascending by timestamp.
    """
    logger.info("fetching masterfilelist from GDELT...")
    req = Request(MASTERFILELIST_URL, headers={"User-Agent": "senticast-backtest/1.0"})
    with urlopen(req, timeout=300) as resp:
        raw = resp.read().decode("utf-8")

    from_str = from_dt.strftime("%Y%m%d%H%M%S")
    to_str   = to_dt.strftime("%Y%m%d%H%M%S")

    urls: list[str] = []
    for line in raw.splitlines():
        parts = line.strip().split()
        if len(parts) < 3:
            continue
        url = parts[2]
        if ".gkg.csv.zip" not in url:
            continue
        # Extract timestamp from filename: 20230101000000.gkg.csv.zip
        fname = url.rsplit("/", 1)[-1]
        ts = fname.split(".")[0]
        if from_str <= ts <= to_str:
            urls.append(url)

    urls.sort()
    logger.info("masterfilelist: %d GKG files in range %s → %s", len(urls), from_str[:8], to_str[:8])
    return urls


# ── Row matcher ──────────────────────────────────────────────────────────

def _match_asset(persons_low: str, orgs_low: str, themes_low: str, asset: str) -> bool:
    """Return True if GKG row matches this asset's filter terms.

    Accepts pre-lowercased column strings — caller computes .lower() once per row,
    not once per asset per row (7× reduction in string work for 7-asset runs).
    Uses ASSET_FILTERS_LOWER so term constants are already lowercased at import time.
    """
    filt = ASSET_FILTERS_LOWER[asset]
    for term in filt["persons"]:
        if term in persons_low:
            return True
    for term in filt["orgs"]:
        if term in orgs_low:
            return True
    for term in filt["themes"]:
        if term in themes_low:
            return True
    return False


def _parse_tone(tone_str: str) -> Optional[float]:
    """Extract first element (overall tone) from V2Tone field."""
    try:
        return float(tone_str.split(",")[0])
    except (ValueError, IndexError):
        return None


def _parse_date(date_str: str) -> Optional[datetime]:
    """Parse GDELT date string YYYYMMDDHHMMSS → UTC datetime."""
    try:
        return datetime.strptime(date_str.strip(), "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


# ── GKG file processor ───────────────────────────────────────────────────

def process_gkg_file(
    url_or_path: str,
    assets: list[str],
    seen_urls: _SqliteSeenSet,
    seen_lock: threading.Lock,
) -> list[dict]:
    """
    Download (or read) one GKG file, filter for matching articles,
    return list of article dicts ready for MongoDB.

    Never writes to disk — streams decompression in memory.
    """
    articles: list[dict] = []

    try:
        if url_or_path.startswith("http"):
            req = Request(url_or_path, headers={"User-Agent": "senticast-backtest/1.0"})
            # Hard wall-clock cap via daemon thread — GDELT throttles slow connections
            # by drip-feeding bytes so the per-read socket timeout never fires, letting
            # a single file consume a worker for 200s+.  The daemon thread enforces a
            # total cap regardless of how slowly the server trickles data.
            # At normal GDELT speeds (>250 KB/s) 15s is enough for a 3.7MB file.
            # When throttled (~24 KB/s), files take ~154s — use 200s to ensure completion.
            _TOTAL_TIMEOUT = 200
            result_box: list = [None]
            exc_box:    list = [None]

            def _do() -> None:
                try:
                    with urlopen(req, timeout=180) as resp:
                        result_box[0] = resp.read()
                except Exception as e:
                    exc_box[0] = e

            t = threading.Thread(target=_do, daemon=True)
            t.start()
            t.join(_TOTAL_TIMEOUT)
            if t.is_alive():
                raise TimeoutError(f"download timed out after {_TOTAL_TIMEOUT}s")
            if exc_box[0]:
                raise exc_box[0]
            raw_bytes = result_box[0]
        else:
            raw_bytes = Path(url_or_path).read_bytes()

        # GDELT bulk files are ZIP archives (.gkg.csv.zip), not gzip.
        # Each zip contains exactly one .gkg.csv file.
        # Use zf.open() (streaming) instead of zf.read() (full decompression) to
        # avoid loading 50-200 MB of decompressed CSV into memory per worker thread.
        # Peak RAM per worker: ~15 MB (compressed ZIP) vs ~150 MB with zf.read().
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            csv_name = next(n for n in zf.namelist() if n.endswith(".csv"))
            with zf.open(csv_name) as csv_bytes:
                reader = csv.reader(
                    io.TextIOWrapper(csv_bytes, encoding="latin-1", errors="replace"),
                    delimiter="\t",
                )
                while True:
                    try:
                        row = next(reader)
                    except StopIteration:
                        break
                    except csv.Error:
                        # Skip rows with embedded newlines or other CSV parse errors
                        # (common in GDELT bulk files — one bad row should not abort
                        # the entire file).
                        continue
                    if len(row) < COL_TONE + 1:
                        continue
                    url = row[COL_URL].strip()
                    if not url or not url.startswith("http"):
                        continue
                    # Atomic check-and-add: lock prevents two workers both passing
                    # the check for the same URL before either adds it.
                    with seen_lock:
                        if url in seen_urls:
                            continue
                        seen_urls.add(url)

                    date_str = row[COL_DATE].strip()
                    published_at = _parse_date(date_str)
                    if published_at is None:
                        continue

                    # Precompute lowercase once per row — reused across all asset checks.
                    persons_low = row[COL_PERSONS].lower()  if len(row) > COL_PERSONS  else ""
                    orgs_low    = row[COL_ORGS].lower()     if len(row) > COL_ORGS     else ""
                    themes_low  = row[COL_V2THEMES].lower() if len(row) > COL_V2THEMES else ""

                    for asset in assets:
                        if asset not in ASSET_FILTERS:
                            logger.warning("unknown asset %r — not in ASSET_FILTERS, skipping", asset)
                            continue
                        if _match_asset(persons_low, orgs_low, themes_low, asset):
                            art = {
                                "asset_symbol":           asset,
                                "published_at":           published_at,
                                "headline":               None,   # not in GKG — filled at body extraction
                                "body":                   None,
                                "source_url":             url,
                                "source_name":            row[COL_SOURCE].strip() if len(row) > COL_SOURCE else None,
                                "gdelt_tone":             _parse_tone(row[COL_TONE]) if len(row) > COL_TONE else None,
                                "text_source":            "headline",   # updated when body extracted
                                "body_extracted":         False,
                                "body_extraction_failed": False,
                                "fetched_at":             datetime.now(timezone.utc),
                                "gkg_file":               url_or_path.rsplit("/", 1)[-1],
                            }
                            articles.append(art)
                            # no break — one URL can match multiple assets (e.g. BTC+ETH crypto piece)

    except Exception as exc:
        logger.warning("error processing %s: %s", url_or_path, exc)

    return articles


# ── Body extraction ──────────────────────────────────────────────────────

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


async def extract_bodies_from_checkpoint(assets: list[str]) -> None:
    """
    Post-processing pass: read checkpoint, extract bodies for articles
    that haven't been extracted yet, update MongoDB.
    Rate: 1 req/sec.

    Async so it runs inside the same event loop as the caller (main).
    Never call asyncio.run() here — that would fail if a loop is already running.
    """
    if not CHECKPOINT_PATH.exists():
        logger.warning("no checkpoint found at %s", CHECKPOINT_PATH)
        return

    articles: list[dict] = []
    with CHECKPOINT_PATH.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    art = json.loads(line)
                    if art.get("asset_symbol") in assets and not art.get("body_extracted"):
                        articles.append(art)
                except json.JSONDecodeError:
                    pass

    logger.info("body extraction: %d articles to process", len(articles))

    from db.mongo import get_db  # returns AsyncIOMotorDatabase (Motor async client)
    db = get_db()
    extracted = 0
    for i, art in enumerate(articles):
        url = art["source_url"]
        body = fetch_body(url)
        update: dict = {}
        if body:
            update = {
                "body":                   body,
                "headline":               art.get("headline") or url,
                "text_source":            "body",
                "body_extracted":         True,
                "body_extraction_failed": False,
            }
            extracted += 1
        else:
            update = {
                "body_extraction_failed": True,
                "text_source":            "headline",
            }
        await db.articles.update_one(
            {"source_url": url, "asset_symbol": art.get("asset_symbol")},
            {"$set": update},
        )
        if i % 100 == 0:
            logger.info("body extraction: %d/%d done (%d extracted)", i, len(articles), extracted)
        time.sleep(1.0)  # 1 req/sec — keep polite, this is not the hot path

    logger.info("body extraction complete: %d/%d bodies extracted", extracted, len(articles))


# ── MongoDB writer ───────────────────────────────────────────────────────

def _insert_to_mongo(articles: list[dict], client) -> int:
    """Insert articles into MongoDB using bulk_write — one round-trip per batch.

    Accepts a persistent MongoClient — avoids connection setup overhead on every
    batch (saves ~150ms + TCP handshake per 2000-article flush).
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


# ── Main runner ──────────────────────────────────────────────────────────

def run_gkg_bulk(
    from_dt: datetime,
    to_dt: datetime,
    assets: list[str],
    workers: int = 8,
    local_dir: Optional[Path] = None,
    mongo_uri: str = "mongodb://localhost:27017",
) -> dict[str, int]:
    """
    Stream-process GDELT GKG files for [from_dt, to_dt].

    Fully synchronous — uses PyMongo directly to avoid asyncio/Motor issues on
    Windows ProactorEventLoop where run_in_executor callbacks can deadlock.

    If local_dir is set: reads .gkg.csv.zip files from that directory.
    Otherwise: downloads from GDELT masterfilelist (no disk storage).

    Returns {asset: article_count} summary.
    """
    seen_urls = _load_checkpoint_urls()
    seen_lock = threading.Lock()
    counts: dict[str, int] = {a: 0 for a in assets}

    if local_dir:
        file_paths = sorted(str(p) for p in Path(local_dir).glob("*.gkg.csv.zip"))
        logger.info("local mode: %d GKG files in %s", len(file_paths), local_dir)
    else:
        file_paths = fetch_masterfilelist(from_dt, to_dt)

    total_files    = len(file_paths)
    total_matched  = 0
    total_inserted = 0
    batch: list[dict] = []
    # Larger batch → fewer MongoDB round trips (was 500; 2000 saves ~75% of bulk_write calls).
    BATCH_SIZE = 2000

    logger.info("processing %d GKG files with %d workers...", total_files, workers)

    # Persistent MongoClient — one connection for the entire run.
    # Avoids TCP handshake + auth overhead on every batch flush.
    from pymongo import MongoClient
    mongo_client = MongoClient(mongo_uri, serverSelectionTimeoutMS=10000)

    # Chunked submission: workers*8 futures in flight at once.
    # Submitting all 69k futures at once would cost ~800 MB RAM upfront.
    SUBMIT_CHUNK = workers * 8

    from concurrent.futures import as_completed as cf_as_completed

    with ThreadPoolExecutor(max_workers=workers) as executor:
        i = 0
        path_iter = iter(file_paths)
        pending: dict = {}

        def _fill(n: int) -> None:
            for fp in path_iter:
                pending[executor.submit(process_gkg_file, fp, assets, seen_urls, seen_lock)] = fp
                if len(pending) >= n:
                    break

        _fill(SUBMIT_CHUNK)

        while pending:
            for future in cf_as_completed(list(pending)):
                del pending[future]
                _fill(1)
                i += 1
                articles = future.result()
                if articles:
                    batch.extend(articles)
                    for art in articles:
                        counts[art["asset_symbol"]] = counts.get(art["asset_symbol"], 0) + 1
                    total_matched += len(articles)

                if len(batch) >= BATCH_SIZE or i == total_files:
                    if batch:
                        inserted = _insert_to_mongo(batch, mongo_client)
                        _append_checkpoint(batch)
                        seen_urls.commit()  # flush SQLite dedup writes
                        total_inserted += inserted
                        batch = []

                if i % 500 == 0 or i == total_files:
                    logger.info(
                        "progress: %d/%d files | matched=%d inserted=%d | %s",
                        i, total_files, total_matched, total_inserted,
                        " ".join(f"{a}:{counts[a]}" for a in assets),
                    )

    mongo_client.close()
    seen_urls.close()
    logger.info(
        "GKG bulk complete | files=%d matched=%d inserted=%d",
        total_files, total_matched, total_inserted,
    )
    for asset in assets:
        logger.info("  %s: %d articles", asset, counts[asset])
    return counts


# ── CLI ──────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(prog="parse_gkg_bulk")
    parser.add_argument("--from", dest="from_date", default="2023-01-01")
    parser.add_argument("--to",   dest="to_date",   default="2024-12-31")
    parser.add_argument(
        "--assets", nargs="+", default=DEFAULT_ASSETS,
        help="Asset symbols to filter for.",
    )
    parser.add_argument(
        "--workers", type=int, default=8,
        help="Parallel download workers (default: 8).",
    )
    parser.add_argument(
        "--local-dir", default=None,
        help="Directory containing pre-downloaded .gkg.csv.zip files.",
    )
    parser.add_argument(
        "--extract-bodies", action="store_true",
        help="Post-processing pass: extract article bodies from checkpoint.",
    )
    parser.add_argument(
        "--log-file", default=None,
        help="Write log output directly to this file (bypasses stderr redirect).",
    )
    args = parser.parse_args()

    if args.log_file:
        _add_file_log(args.log_file)

    if args.extract_bodies:
        asyncio.run(extract_bodies_from_checkpoint(args.assets))
        return

    from_dt = datetime.strptime(args.from_date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    to_dt   = datetime.strptime(args.to_date,   "%Y-%m-%d").replace(
        hour=23, minute=59, second=59, tzinfo=timezone.utc
    )

    local_dir = Path(args.local_dir) if args.local_dir else None
    mongo_uri = os.environ.get("MONGODB_URI", "mongodb://localhost:27017")

    run_gkg_bulk(
        from_dt=from_dt,
        to_dt=to_dt,
        assets=args.assets,
        workers=args.workers,
        local_dir=local_dir,
        mongo_uri=mongo_uri,
    )


if __name__ == "__main__":
    main()
