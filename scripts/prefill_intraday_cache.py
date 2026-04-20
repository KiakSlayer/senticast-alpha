"""
scripts/prefill_intraday_cache.py — One-shot Polygon.io intraday cache prefill.

Reads shock_events from TimescaleDB and fetches ±window_hours of 1-minute bars
for each event via the price_fetch library. Results are written to
data/prices/intraday_cache/{asset}_{event_id}.parquet.

Free tier rate: 5 req/min (12s between calls). Estimated wall-clock:
  ~(n_events × 12) seconds for a full run.

Usage:
  python scripts/prefill_intraday_cache.py --dry-run        # plan only
  python scripts/prefill_intraday_cache.py --events 5 --yes
  python scripts/prefill_intraday_cache.py --yes            # all events
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import signal
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Make backend importable regardless of invocation directory.
sys.path.insert(0, str(Path(__file__).parent.parent / "backend"))

from backtest.paths import shared as _s  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("prefill_cache")

# When running outside Docker the service name 'timescaledb' doesn't resolve.
# Force-replace the DSN with localhost whenever the Docker service hostname is present.
_DEFAULT_HOST_DSN = "postgresql://senticast:senticast@localhost:5432/senticast"
if "timescaledb" in os.getenv("TIMESCALE_DSN", "timescaledb"):
    os.environ["TIMESCALE_DSN"] = _DEFAULT_HOST_DSN

CACHE_DIR = Path("data/prices/intraday_cache")
ERRORS_LOG = _s.cache_fill_errors_log
_FREE_TIER_YEARS = 2

_interrupted = False


def _handle_sigint(sig, frame):
    global _interrupted
    _interrupted = True
    print("\n[SIGINT] Finishing in-flight fetch, then exiting...", flush=True)


signal.signal(signal.SIGINT, _handle_sigint)


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Prefill Polygon intraday price cache for all shock events.")
    p.add_argument("--events", type=int, default=None, help="Max events to process (default: all)")
    p.add_argument("--window-hours", type=int, default=12, help="±window around t0 in hours (default: 12)")
    p.add_argument("--dry-run", action="store_true", help="Print plan without fetching")
    p.add_argument("--yes", action="store_true", help="Skip confirmation prompt")
    p.add_argument("--only-missing", type=lambda v: v.lower() != "false", default=True,
                   help="Skip events with existing cache files (default: True)")
    p.add_argument(
        "--from-jsonl",
        default=None,
        help="Read events from a fired_shocks.unique.jsonl file instead of "
             "the live shock_events DB table. Uses cluster_id as event_id for "
             "cache filenames so chart scripts that load events from jsonl can "
             "find the cached bars. Default: read from DB.",
    )
    return p.parse_args()


async def load_shock_events(limit: int | None) -> list[dict]:
    """Read shock events from TimescaleDB. Prefer t_source_published as t0; fall back to timestamp."""
    from db.timescale import get_pool
    pool = await get_pool()
    query = """
        SELECT event_id::text, asset_symbol,
               COALESCE(t_source_published, timestamp) AS t0,
               t_source_published IS NOT NULL AS has_source_ts,
               timestamp AS event_ts
        FROM shock_events
        ORDER BY timestamp ASC
    """
    if limit:
        query += f" LIMIT {limit}"
    rows = await pool.fetch(query)
    return [dict(r) for r in rows]


def load_shock_events_from_jsonl(path: Path, limit: int | None) -> list[dict]:
    """Read the deduped primary-event stream from jsonl.

    Uses cluster_id as event_id so the resulting cache filename matches what
    chart_per_event.py looks up (loader.load_events maps cluster_id -> event_id).
    Events without cluster_id fall back to a sha1-ish slug from source_url.
    """
    rows: list[dict] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            r = json.loads(line)
            event_id = r.get("cluster_id") or r.get("event_id")
            if not event_id:
                continue
            ts = datetime.fromisoformat(r["ts"])
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
            rows.append({
                "event_id": event_id,
                "asset_symbol": r["asset_symbol"],
                "t0": ts,
                "has_source_ts": True,  # ts in jsonl IS the source-published ts
                "event_ts": ts,
            })
    rows.sort(key=lambda x: x["t0"])
    if limit:
        rows = rows[:limit]
    return rows


def cache_path_for(asset: str, event_id: str) -> Path:
    return CACHE_DIR / f"{asset}_{event_id}.parquet"


def estimate_wall_clock(n_fetches: int) -> str:
    tier = os.getenv("POLYGON_TIER", "free").lower()
    throttle = 0.05 if tier == "paid" else 12.0
    secs = n_fetches * throttle
    if secs < 120:
        return f"~{secs:.0f}s"
    return f"~{secs / 60:.1f} minutes"


def main() -> None:
    args = parse_args()

    # ── Verify prerequisites ──────────────────────────────────────────────────
    api_key = (
        os.getenv("POLYGON_API_KEY")
        or os.getenv("POLYGON_API_KEY_STOCKS")
        or os.getenv("POLYGON_API_KEY_CRYPTO")
    )
    if not api_key and not args.dry_run:
        sys.exit("ERROR: POLYGON_API_KEY is not set. Cannot fetch from Polygon.")

    try:
        from backend.backtest.price_fetch import get_intraday_around, PriceDataMissingError  # type: ignore
    except ImportError:
        from backtest.price_fetch import get_intraday_around, PriceDataMissingError

    # ── Load events ───────────────────────────────────────────────────────────
    if args.from_jsonl:
        jsonl_path = Path(args.from_jsonl)
        if not jsonl_path.exists():
            sys.exit(f"ERROR: --from-jsonl path does not exist: {jsonl_path}")
        try:
            events = load_shock_events_from_jsonl(jsonl_path, args.events)
        except Exception as exc:
            sys.exit(f"ERROR: Failed to load events from {jsonl_path}: {exc}")
        if not events:
            print(f"No events found in {jsonl_path}. Nothing to do.")
            return
        print(f"Loaded {len(events)} events from {jsonl_path}")
    else:
        try:
            events = asyncio.run(load_shock_events(args.events))
        except Exception as exc:
            sys.exit(f"ERROR: Failed to load shock_events from TimescaleDB: {exc}")

        if not events:
            print("No shock_events found in TimescaleDB. Nothing to do.")
            return

    # ── Classify events ───────────────────────────────────────────────────────
    cutoff = datetime.now(timezone.utc) - timedelta(days=_FREE_TIER_YEARS * 365)
    tier = os.getenv("POLYGON_TIER", "free").lower()

    pre_cutoff: list[dict] = []
    missing_cache: list[dict] = []
    already_cached: list[dict] = []
    fallback_ts_count = 0

    for ev in events:
        t0: datetime = ev["t0"]
        if t0.tzinfo is None:
            t0 = t0.replace(tzinfo=timezone.utc)
        ev["t0"] = t0
        if not ev["has_source_ts"]:
            fallback_ts_count += 1

        cp = cache_path_for(ev["asset_symbol"], ev["event_id"])
        if args.only_missing and cp.exists():
            already_cached.append(ev)
            continue
        if tier == "free" and t0 < cutoff:
            pre_cutoff.append(ev)
            continue
        missing_cache.append(ev)

    to_fetch = missing_cache

    # ── Pre-flight output ─────────────────────────────────────────────────────
    print(f"\n{'='*60}")
    print(f"  Senticast — Intraday Cache Prefill")
    print(f"{'='*60}")
    print(f"  Total shock_events in DB    : {len(events)}")
    print(f"  Already cached (will skip)  : {len(already_cached)}")
    print(f"  Pre-2yr cutoff (free tier)  : {len(pre_cutoff)}")
    print(f"  Using fallback timestamp    : {fallback_ts_count}  (event_ts instead of source_ts)")
    print(f"  Events to fetch             : {len(to_fetch)}")
    print(f"  Window hours                : ±{args.window_hours}h per event")
    print(f"  Estimated wall-clock        : {estimate_wall_clock(len(to_fetch))}")
    if tier == "free":
        print(f"  Rate limit                  : 12s between calls (free tier)")
    else:
        print(f"  Rate limit                  : 50ms between calls (paid tier)")
    if fallback_ts_count:
        print(f"\n  NOTE: {fallback_ts_count} event(s) will use event_ts (not source_ts) as t0 because")
        print(f"        migration 004 has not yet backfilled t_source_published for those rows.")
    if pre_cutoff:
        print(f"\n  WARNING: {len(pre_cutoff)} event(s) predate the Polygon free-tier 2-year window")
        print(f"           and will be skipped. Set POLYGON_TIER=paid to fetch them.")
    print(f"{'='*60}\n")

    if args.dry_run:
        print("Dry run — no network calls made.")
        return

    estimated_secs = len(to_fetch) * (12.0 if tier == "free" else 0.05)
    if estimated_secs > 2700 and not args.yes:  # > 45 minutes
        print(f"WARNING: Estimated wall-clock ({estimate_wall_clock(len(to_fetch))}) exceeds 45 minutes.")
        print("Pass --yes to confirm you want to proceed.")
        sys.exit(1)

    if not args.yes:
        answer = input(f"Fetch {len(to_fetch)} events ({estimate_wall_clock(len(to_fetch))})? [y/N] ").strip().lower()
        if answer not in ("y", "yes"):
            print("Aborted.")
            return

    # ── Fetch loop ────────────────────────────────────────────────────────────
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    ERRORS_LOG.parent.mkdir(parents=True, exist_ok=True)

    n_fetched = 0
    n_failed = 0
    errors: list[dict] = []

    total_start = time.monotonic()

    for i, ev in enumerate(to_fetch, 1):
        if _interrupted:
            print(f"\n[SIGINT] Stopping after {i-1}/{len(to_fetch)} events.")
            break

        asset = ev["asset_symbol"]
        event_id = ev["event_id"]
        t0 = ev["t0"]

        label = f"[{i}/{len(to_fetch)}] {asset} {event_id[:8]}..."
        t_start = time.monotonic()

        try:
            df = get_intraday_around(asset, t0, event_id, window_hours=args.window_hours)
            elapsed = time.monotonic() - t_start
            print(f"{label} fetched {len(df)} bars in {elapsed:.1f}s")
            n_fetched += 1
        except PriceDataMissingError as exc:
            elapsed = time.monotonic() - t_start
            print(f"{label} FAILED: PriceDataMissingError: {exc}")
            n_failed += 1
            errors.append({
                "event_id": event_id,
                "asset": asset,
                "t0": t0.isoformat(),
                "error_class": "PriceDataMissingError",
                "error_message": str(exc),
                "timestamp": datetime.now(timezone.utc).isoformat(),
            })
        except Exception as exc:
            elapsed = time.monotonic() - t_start
            print(f"{label} FAILED: {type(exc).__name__}: {exc}")
            n_failed += 1
            errors.append({
                "event_id": event_id,
                "asset": asset,
                "t0": t0.isoformat(),
                "error_class": type(exc).__name__,
                "error_message": str(exc),
                "timestamp": datetime.now(timezone.utc).isoformat(),
            })

    total_elapsed = time.monotonic() - total_start

    # ── Write error log ───────────────────────────────────────────────────────
    if errors:
        with ERRORS_LOG.open("a", encoding="utf-8") as f:
            for err in errors:
                f.write(json.dumps(err) + "\n")

    # ── Compute cache directory size ──────────────────────────────────────────
    cache_bytes = sum(p.stat().st_size for p in CACHE_DIR.glob("*.parquet")) if CACHE_DIR.exists() else 0
    cache_mb = cache_bytes / (1024 * 1024)

    # ── Summary ───────────────────────────────────────────────────────────────
    print(f"\n{'='*60}")
    print(f"  Prefill Complete")
    print(f"{'='*60}")
    print(f"  Total processed   : {len(to_fetch)}")
    print(f"  Already cached    : {len(already_cached)}")
    print(f"  Newly fetched     : {n_fetched}")
    print(f"  Failed            : {n_failed}")
    print(f"  Skipped (pre-2yr) : {len(pre_cutoff)}")
    print(f"  Total wall-clock  : {total_elapsed:.1f}s")
    print(f"  Cache dir size    : {cache_mb:.1f} MB  ({CACHE_DIR})")
    if n_failed:
        print(f"\n  Failures logged to: {ERRORS_LOG}")
        print("  Common causes:")
        print("    (1) Event t0 outside Polygon free-tier 2yr window → set POLYGON_TIER=paid")
        print("    (2) No bars for asset/window (crypto outage, equity holiday)")
        print("    (3) Transient network/rate-limit error → safe to re-run")
    print(f"{'='*60}\n")


if __name__ == "__main__":
    main()
