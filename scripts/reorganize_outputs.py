"""
scripts/reorganize_outputs.py — Migrate outputs/ into corpus × date × content structure.

Moves all files from the old flat outputs/backtest/ layout into:
  outputs/gdelt/2023_2026/{events,results,charts/{ASSET},ablation,extended}/
  outputs/benzinga/2025_2026/{events,results}/
  outputs/archive/gdelt_2023_2024_bak/
  outputs/logs/  (stray log files)

Usage:
  python scripts/reorganize_outputs.py            # dry-run (default — safe)
  python scripts/reorganize_outputs.py --execute  # perform all moves
"""
from __future__ import annotations

import argparse
import datetime
import logging
import re
import shutil
import sys
from pathlib import Path

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
logger = logging.getLogger("reorganize")

REPO_ROOT = Path(__file__).resolve().parent.parent

OLD_BACKTEST = REPO_ROOT / "outputs" / "backtest"
GDELT_BASE   = REPO_ROOT / "outputs" / "gdelt"   / "2023_2026"
BENZINGA_BASE = REPO_ROOT / "outputs" / "benzinga" / "2025_2026"
ARCHIVE_DIR  = REPO_ROOT / "outputs" / "archive" / "gdelt_2023_2024_bak"
LOGS_DIR     = REPO_ROOT / "outputs" / "logs"
AUDIT_DIR    = REPO_ROOT / "outputs" / "audit"

ASSETS = ["BTC", "ETH", "F", "GLD", "GM", "SLV", "STLA"]

_total_bytes = 0
_total_files = 0


def _move(src: Path, dst: Path, dry: bool) -> None:
    global _total_bytes, _total_files
    if not src.exists():
        logger.warning("SKIP (missing): %s", src)
        return
    if dry:
        size = src.stat().st_size if src.is_file() else 0
        logger.info("  MOVE  %s  →  %s  (%.1f MB)", src.relative_to(REPO_ROOT),
                    dst.relative_to(REPO_ROOT), size / 1_048_576)
        _total_bytes += size
        _total_files += 1
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        logger.warning("  SKIP (dst exists): %s", dst.relative_to(REPO_ROOT))
        return
    size = src.stat().st_size if src.is_file() else 0
    shutil.move(str(src), str(dst))
    logger.info("  moved  %s  (%.1f MB)", dst.relative_to(REPO_ROOT), size / 1_048_576)
    _total_bytes += size
    _total_files += 1


def _move_dir_contents(src_dir: Path, dst_dir: Path, dry: bool) -> None:
    """Move all files in src_dir into dst_dir (non-recursive)."""
    if not src_dir.exists():
        logger.warning("SKIP (missing dir): %s", src_dir)
        return
    for f in src_dir.iterdir():
        if f.is_file():
            _move(f, dst_dir / f.name, dry)


def _rmdir_if_empty(d: Path, dry: bool) -> None:
    if not d.exists():
        return
    children = list(d.iterdir())
    if children:
        logger.warning("  NOT removing non-empty dir: %s (%d items)", d.relative_to(REPO_ROOT), len(children))
        return
    if dry:
        logger.info("  RMDIR %s", d.relative_to(REPO_ROOT))
        return
    d.rmdir()
    logger.info("  removed empty dir: %s", d.relative_to(REPO_ROOT))


def _create_skeleton(dry: bool) -> None:
    dirs = [
        GDELT_BASE / "events",
        GDELT_BASE / "results",
        GDELT_BASE / "charts",
        GDELT_BASE / "ablation" / "alias",
        GDELT_BASE / "ablation" / "alias_tfidf",
        GDELT_BASE / "ablation" / "alias_tfidf_finbert",
        GDELT_BASE / "extended" / "primary",
        GDELT_BASE / "extended" / "tail",
        GDELT_BASE / "extended" / "test",
        BENZINGA_BASE / "events",
        BENZINGA_BASE / "results",
        ARCHIVE_DIR,
        LOGS_DIR,
        AUDIT_DIR,
    ]
    for asset in ASSETS:
        dirs.append(GDELT_BASE / "charts" / asset)

    for d in dirs:
        if dry:
            logger.info("  MKDIR %s", d.relative_to(REPO_ROOT))
        else:
            d.mkdir(parents=True, exist_ok=True)


def _write_manifest(dry: bool) -> None:
    manifest = ARCHIVE_DIR / "MANIFEST.txt"
    content = (
        f"Archived: {datetime.datetime.utcnow().isoformat()} UTC\n"
        "Contents: backup files from the pre-reorganization outputs/backtest/ layout.\n\n"
        "backtest_events.jsonl.v2024_bak\n"
        "  GDELT 2023-01-04 → 2024-12-31 corpus snapshot.\n"
        "  Backed up before the Jan 2023 → Apr 2026 extended replay was promoted.\n\n"
        "fired_shocks.jsonl.benzinga_tmp\n"
        "  Stray temporary file from a Benzinga pilot run; not part of any final result.\n"
    )
    if dry:
        logger.info("  WRITE %s", manifest.relative_to(REPO_ROOT))
        return
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(content, encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Reorganize outputs/ directory.")
    parser.add_argument("--execute", action="store_true",
                        help="Actually move files (default is dry-run)")
    args = parser.parse_args()
    dry = not args.execute

    if dry:
        logger.info("=== DRY-RUN mode — no files will be moved. Pass --execute to apply. ===\n")
    else:
        logger.info("=== EXECUTE mode — files will be moved. ===\n")

    # ── Phase 1: directory skeleton ───────────────────────────────────────
    logger.info("Phase 1: creating new directory skeleton")
    _create_skeleton(dry)

    # ── Phase 2: GDELT primary events ─────────────────────────────────────
    logger.info("\nPhase 2: GDELT primary events")
    for fname in [
        "backtest_events.jsonl",
        "fired_shocks.jsonl",
        "fired_shocks.dedup.jsonl",
        "fired_shocks.unique.jsonl",
    ]:
        _move(OLD_BACKTEST / fname, GDELT_BASE / "events" / fname, dry)

    # ── Phase 3: GDELT results ────────────────────────────────────────────
    logger.info("\nPhase 3: GDELT results")
    for fname in [
        "ic_results.json",
        "granger_results.json",
        "ablation_results.json",
        "best_events.json",
        "car_results.csv",
        "fixture_market.parquet",
    ]:
        _move(OLD_BACKTEST / fname, GDELT_BASE / "results" / fname, dry)

    # ── Phase 4: charts — per-asset subdirs ──────────────────────────────
    logger.info("\nPhase 4: charts → per-asset subdirs")
    _move(OLD_BACKTEST / "chart_aggregate_car.png", GDELT_BASE / "charts" / "chart_aggregate_car.png", dry)
    for asset in ASSETS:
        pattern = f"chart_{asset}_*.png"
        matches = sorted(OLD_BACKTEST.glob(pattern))
        if not matches:
            logger.info("  no charts for %s", asset)
            continue
        for f in matches:
            _move(f, GDELT_BASE / "charts" / asset / f.name, dry)
        logger.info("  %s: %d charts", asset, len(matches))

    # ── Phase 5: ablation subdirs ─────────────────────────────────────────
    logger.info("\nPhase 5: ablation subdirs")
    ablation_map = {
        "ablation_alias":               "alias",
        "ablation_alias_tfidf":         "alias_tfidf",
        "ablation_alias_tfidf_finbert": "alias_tfidf_finbert",
    }
    for old_name, new_slug in ablation_map.items():
        src_dir = OLD_BACKTEST / old_name
        dst_dir = GDELT_BASE / "ablation" / new_slug
        _move_dir_contents(src_dir, dst_dir, dry)
        _rmdir_if_empty(src_dir, dry)

    # ── Phase 6: extended runs ────────────────────────────────────────────
    logger.info("\nPhase 6: extended runs")
    extended_map = {
        "extended":      "primary",
        "extended_tail": "tail",
        "extended_test": "test",
    }
    for old_name, new_slug in extended_map.items():
        src_dir = OLD_BACKTEST / old_name
        dst_dir = GDELT_BASE / "extended" / new_slug
        _move_dir_contents(src_dir, dst_dir, dry)
        _rmdir_if_empty(src_dir, dry)

    # ── Phase 7: Benzinga corpus ──────────────────────────────────────────
    logger.info("\nPhase 7: Benzinga corpus")
    benz_src = OLD_BACKTEST / "benzinga"
    for fname in [
        "backtest_events.jsonl",
        "fired_shocks.jsonl",
        "fired_shocks.dedup.jsonl",
        "fired_shocks.unique.jsonl",
    ]:
        _move(benz_src / fname, BENZINGA_BASE / "events" / fname, dry)
    for fname in ["car_results.csv", "best_events.json", "ic_results.json"]:
        _move(benz_src / fname, BENZINGA_BASE / "results" / fname, dry)
    _rmdir_if_empty(benz_src, dry)

    # ── Phase 8: archive backup/tmp files ─────────────────────────────────
    logger.info("\nPhase 8: archive backups")
    _move(OLD_BACKTEST / "backtest_events.jsonl.v2024_bak",
          ARCHIVE_DIR / "backtest_events.jsonl.v2024_bak", dry)
    _move(OLD_BACKTEST / "fired_shocks.jsonl.benzinga_tmp",
          ARCHIVE_DIR / "fired_shocks.jsonl.benzinga_tmp", dry)
    _write_manifest(dry)

    # ── Phase 9: stray logs ────────────────────────────────────────────────
    logger.info("\nPhase 9: stray logs")
    for fname in ["extended_tail_stdout.log", "extended_tail_stderr.log"]:
        _move(OLD_BACKTEST / fname, LOGS_DIR / fname, dry)
    _move(REPO_ROOT / "outputs" / "cache_fill_errors.log", LOGS_DIR / "cache_fill_errors.log", dry)

    # ── Phase 10: remove empty remnants ──────────────────────────────────
    logger.info("\nPhase 10: remove empty directories")
    _rmdir_if_empty(OLD_BACKTEST / "test_mini", dry)
    _rmdir_if_empty(OLD_BACKTEST, dry)

    # ── Summary ───────────────────────────────────────────────────────────
    print(f"\n{'='*60}")
    if dry:
        print("  DRY-RUN complete — no changes made.")
    else:
        print("  Migration complete.")
    print(f"  Files processed : {_total_files}")
    print(f"  Data moved      : {_total_bytes / (1024**3):.2f} GB")
    print(f"{'='*60}")
    if dry:
        print("\nRun with --execute to apply.")


if __name__ == "__main__":
    main()
