"""
backtest/load_gdelt_export.py — Load pre-filtered GDELT export JSONL into MongoDB.

Reads the JSONL files in data/corpus/gdelt_export/ and bulk-upserts them into
the senticast.articles collection using the same schema as parse_gkg_bulk.py.

Input schema (per line):
  date_str     YYYYMMDDHHMMSS
  source_url   str
  source_name  str
  persons      str  (raw GKG field — not mapped to mongo)
  orgs         str  (raw GKG field — not mapped to mongo)
  themes       str  (raw GKG field — not mapped to mongo)
  gdelt_tone   float
  asset_symbol str

Output schema matches senticast.articles (parse_gkg_bulk.py format):
  asset_symbol, published_at, headline (None), body (None),
  source_url, source_name, gdelt_tone, text_source="headline",
  body_extracted=False, body_extraction_failed=False,
  fetched_at (now), gkg_file=None, corpus_source="gdelt_export"

Upsert key: (source_url, asset_symbol) — same as parse_gkg_bulk.py.
Resume-safe: checkpoint tracks last completed file index.

Usage:
    cd senticast-alpha
    python backend/backtest/load_gdelt_export.py
    python backend/backtest/load_gdelt_export.py --batch-size 5000
    python backend/backtest/load_gdelt_export.py --export-dir data/corpus/gdelt_export
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

# ── Bootstrap path ───────────────────────────────────────────────────────
_SCRIPT_DIR  = Path(os.path.abspath(__file__)).parent   # .../backend/backtest/
_BACKEND_DIR = _SCRIPT_DIR.parent                        # .../backend/
_REPO_ROOT   = _BACKEND_DIR.parent                       # .../senticast-alpha/

sys.path.insert(0, str(_BACKEND_DIR))

# ── .env loading ─────────────────────────────────────────────────────────
try:
    from dotenv import load_dotenv
    for _c in [_BACKEND_DIR / ".env", _REPO_ROOT / ".env"]:
        if _c.exists():
            load_dotenv(_c, override=False)
            break
except ImportError:
    pass

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("backtest.load_gdelt_export")

DEFAULT_EXPORT_DIR  = _REPO_ROOT / "data" / "corpus" / "gdelt_export"
CHECKPOINT_PATH     = _REPO_ROOT / "data" / "corpus" / "gdelt_export_checkpoint.json"
DEFAULT_BATCH_SIZE  = 2000


# ── MongoDB URI resolver (mirrors fetch_finnhub_corpus.py) ───────────────

def _resolve_mongo_uri(uri: str) -> str:
    import socket
    from urllib.parse import urlparse

    parsed = urlparse(uri)
    host = parsed.hostname or ""
    if host in ("localhost", "127.0.0.1") or not host:
        return uri
    try:
        socket.getaddrinfo(host, parsed.port or 27017, proto=socket.IPPROTO_TCP)
        return uri
    except OSError:
        fallback = uri.replace(f"//{host}", "//localhost", 1)
        logger.warning(
            "MongoDB host %r did not resolve — falling back to localhost. "
            "URI: %s  Fallback: %s", host, uri, fallback,
        )
        return fallback


# ── Checkpoint ───────────────────────────────────────────────────────────

def _load_checkpoint() -> dict:
    if CHECKPOINT_PATH.exists():
        try:
            with CHECKPOINT_PATH.open("r", encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, KeyError):
            pass
    return {"completed_files": [], "total_inserted": 0, "total_dupes": 0}


def _save_checkpoint(cp: dict) -> None:
    cp["last_updated"] = datetime.now(timezone.utc).isoformat()
    tmp = CHECKPOINT_PATH.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(cp, f, indent=2)
    os.replace(str(tmp), str(CHECKPOINT_PATH))


# ── Document builder ─────────────────────────────────────────────────────

def _parse_date(date_str: str) -> Optional[datetime]:
    try:
        return datetime.strptime(date_str.strip(), "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    except (ValueError, AttributeError):
        return None


def _build_doc(row: dict, now: datetime) -> Optional[dict]:
    url = (row.get("source_url") or "").strip()
    if not url or not url.startswith("http"):
        return None
    asset = (row.get("asset_symbol") or "").strip()
    if not asset:
        return None
    published_at = _parse_date(row.get("date_str", ""))
    if published_at is None:
        return None

    return {
        "asset_symbol":           asset,
        "published_at":           published_at,
        "headline":               None,
        "body":                   None,
        "source_url":             url,
        "source_name":            (row.get("source_name") or "").strip() or None,
        "gdelt_tone":             row.get("gdelt_tone"),
        "text_source":            "headline",
        "body_extracted":         False,
        "body_extraction_failed": False,
        "fetched_at":             now,
        "gkg_file":               None,
        "corpus_source":          "gdelt_export",
    }


# ── MongoDB bulk writer ──────────────────────────────────────────────────

def _bulk_upsert(batch: list[dict], collection) -> tuple[int, int]:
    """Returns (inserted, dupes)."""
    if not batch:
        return 0, 0
    from pymongo import UpdateOne
    ops = [
        UpdateOne(
            {"source_url": doc["source_url"], "asset_symbol": doc["asset_symbol"]},
            {"$setOnInsert": doc},
            upsert=True,
        )
        for doc in batch
    ]
    result = collection.bulk_write(ops, ordered=False)
    inserted = result.upserted_count
    dupes    = len(batch) - inserted
    return inserted, dupes


# ── Main loader ──────────────────────────────────────────────────────────

def run(export_dir: Path, mongo_uri: str, batch_size: int) -> None:
    files = sorted(export_dir.glob("articles_*.jsonl"))
    if not files:
        logger.error("No JSONL files found in %s", export_dir)
        return

    mongo_uri = _resolve_mongo_uri(mongo_uri)
    from pymongo import MongoClient
    client     = MongoClient(mongo_uri, serverSelectionTimeoutMS=10000)
    collection = client["senticast"]["articles"]

    # Warm-up ping
    client.admin.command("ping")
    logger.info("MongoDB connected: %s", mongo_uri)
    logger.info("Existing articles: %d", collection.count_documents({}))

    cp = _load_checkpoint()
    completed = set(cp["completed_files"])
    total_inserted = cp["total_inserted"]
    total_dupes    = cp["total_dupes"]

    pending_files = [f for f in files if f.name not in completed]
    logger.info(
        "Files: %d total | %d already done | %d to process",
        len(files), len(completed), len(pending_files),
    )

    if not pending_files:
        logger.info("All files already loaded. Done.")
        client.close()
        return

    # ── Timing estimation ────────────────────────────────────────────────
    # Probe: time a single batch write to calibrate per-batch ms
    probe_batch: list[dict] = []
    now_probe = datetime.now(timezone.utc)
    try:
        with pending_files[0].open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                doc = _build_doc(row, now_probe)
                if doc:
                    probe_batch.append(doc)
                if len(probe_batch) >= batch_size:
                    break
    except Exception as exc:
        logger.warning("probe read failed: %s", exc)

    ms_per_batch: float = 300.0  # default fallback
    if probe_batch:
        t0 = time.perf_counter()
        _bulk_upsert(probe_batch, collection)
        ms_per_batch = (time.perf_counter() - t0) * 1000
        logger.info("Probe batch: %d docs in %.0f ms → %.1f ms/batch", len(probe_batch), ms_per_batch, ms_per_batch)

    # Estimate total rows from file count × average from probe file
    approx_rows_per_file = max(len(probe_batch), 1)  # at least what we probed
    # Better: use actual probe file line count if probed a full batch
    if len(probe_batch) < batch_size:
        # probe file had fewer than batch_size rows — use as-is
        pass
    else:
        # Couldn't count full file during probe — use empirical average
        approx_rows_per_file = 85_000  # measured average across sampled files

    total_approx_rows     = approx_rows_per_file * len(pending_files)
    approx_batches        = total_approx_rows / batch_size
    est_seconds           = (approx_batches * ms_per_batch) / 1000
    est_minutes           = est_seconds / 60

    logger.info(
        "Estimate | ~%.0fM rows | ~%.0f batches of %d | "
        "%.0f ms/batch → ETA ~%.0f min",
        total_approx_rows / 1_000_000,
        approx_batches,
        batch_size,
        ms_per_batch,
        est_minutes,
    )

    # ── Main loop ────────────────────────────────────────────────────────
    run_start   = time.perf_counter()
    files_done  = 0
    batch: list[dict] = []
    now = datetime.now(timezone.utc)

    for fpath in pending_files:
        file_start = time.perf_counter()
        file_inserted = 0
        file_dupes    = 0
        file_rows     = 0

        try:
            with fpath.open("r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    doc = _build_doc(row, now)
                    if doc is None:
                        continue
                    batch.append(doc)
                    file_rows += 1

                    if len(batch) >= batch_size:
                        ins, dup = _bulk_upsert(batch, collection)
                        file_inserted += ins
                        file_dupes    += dup
                        total_inserted += ins
                        total_dupes    += dup
                        batch = []

            # Flush remainder for this file
            if batch:
                ins, dup = _bulk_upsert(batch, collection)
                file_inserted += ins
                file_dupes    += dup
                total_inserted += ins
                total_dupes    += dup
                batch = []

        except Exception as exc:
            logger.error("Error reading %s: %s — skipping file", fpath.name, exc)
            batch = []
            continue

        files_done += 1
        completed.add(fpath.name)
        cp["completed_files"] = list(completed)
        cp["total_inserted"]  = total_inserted
        cp["total_dupes"]     = total_dupes
        _save_checkpoint(cp)

        # Delete the file immediately after checkpoint to free disk space.
        # The checkpoint records it as complete, so a re-run will skip it.
        try:
            fpath.unlink()
        except Exception as exc:
            logger.warning("Could not delete %s: %s", fpath.name, exc)

        elapsed       = time.perf_counter() - run_start
        file_elapsed  = time.perf_counter() - file_start
        files_left    = len(pending_files) - files_done
        eta_sec       = (elapsed / files_done * files_left) if files_done else 0
        eta_min       = eta_sec / 60

        logger.info(
            "[%d/%d] %s | rows=%d ins=%d dup=%d | %.1fs | "
            "total_ins=%d total_dup=%d | ETA ~%.0f min",
            files_done, len(pending_files), fpath.name,
            file_rows, file_inserted, file_dupes, file_elapsed,
            total_inserted, total_dupes, eta_min,
        )

    # Final flush (shouldn't be needed — flushed per file — but safety net)
    if batch:
        ins, dup = _bulk_upsert(batch, collection)
        total_inserted += ins
        total_dupes    += dup

    client.close()
    total_elapsed = time.perf_counter() - run_start

    logger.info(
        "DONE | files=%d inserted=%d dupes=%d | total_time=%.0fs (%.1f min)",
        files_done, total_inserted, total_dupes,
        total_elapsed, total_elapsed / 60,
    )


# ── CLI ──────────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(prog="load_gdelt_export")
    parser.add_argument(
        "--export-dir", default=str(DEFAULT_EXPORT_DIR),
        help="Directory containing articles_*.jsonl files.",
    )
    parser.add_argument(
        "--batch-size", type=int, default=DEFAULT_BATCH_SIZE,
        help="MongoDB bulk_write batch size (default: 2000).",
    )
    args = parser.parse_args()

    mongo_uri = os.environ.get("MONGODB_URI", "mongodb://localhost:27017")
    run(
        export_dir=Path(args.export_dir),
        mongo_uri=mongo_uri,
        batch_size=args.batch_size,
    )


if __name__ == "__main__":
    main()
