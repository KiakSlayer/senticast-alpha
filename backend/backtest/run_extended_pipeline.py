"""
backtest/run_extended_pipeline.py — Post-replay IC → Granger → CAR → Charts → Submission.

Run AFTER extended replay finishes (extended/backtest_events.jsonl exists and is large).
Copies extended events/shocks to outputs/backtest/ (backing up 2024-only files first),
then runs the full analysis pipeline.

Usage:
    python backend/backtest/run_extended_pipeline.py
    python backend/backtest/run_extended_pipeline.py --dry-run
"""
from __future__ import annotations

import argparse
import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

logger = logging.getLogger("extended_pipeline")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

EXTENDED_DIR   = Path("outputs/backtest/extended")
BACKTEST_DIR   = Path("outputs/backtest")
EVENTS_PATH    = EXTENDED_DIR / "backtest_events.jsonl"
SHOCKS_PATH    = EXTENDED_DIR / "fired_shocks.jsonl"
MAIN_EVENTS    = BACKTEST_DIR / "backtest_events.jsonl"
MAIN_SHOCKS    = BACKTEST_DIR / "fired_shocks.jsonl"

ENV = {
    **os.environ,
    "MONGODB_URI": "mongodb://localhost:27017",
    "TIMESCALE_DSN": "postgresql://senticast:senticast@localhost:5432/senticast",
}

PYTHON = sys.executable


def run(cmd: list[str], label: str, dry_run: bool = False) -> int:
    logger.info("=== %s ===", label)
    if dry_run:
        logger.info("[DRY-RUN] %s", " ".join(str(c) for c in cmd))
        return 0
    logger.info("cmd: %s", " ".join(str(c) for c in cmd))
    result = subprocess.run(cmd, env=ENV)
    if result.returncode != 0:
        logger.error("%s FAILED (exit %d)", label, result.returncode)
    else:
        logger.info("%s DONE", label)
    return result.returncode


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()
    dry = args.dry_run

    # Verify replay completed
    if not EVENTS_PATH.exists() or EVENTS_PATH.stat().st_size < 1_000_000:
        logger.error("Extended events file missing or too small (%d bytes). "
                     "Wait for replay to complete.",
                     EVENTS_PATH.stat().st_size if EVENTS_PATH.exists() else -1)
        sys.exit(1)

    size_mb = EVENTS_PATH.stat().st_size / 1_048_576
    logger.info("Extended events: %.1f MB", size_mb)

    # Step 1: Back up 2024-only files and promote extended outputs to main paths
    logger.info("=== Promoting extended results to main outputs/backtest/ ===")
    for src, dst in [(EVENTS_PATH, MAIN_EVENTS), (SHOCKS_PATH, MAIN_SHOCKS)]:
        if src.exists():
            bak = dst.with_suffix(dst.suffix + ".v2024_bak")
            if dst.exists() and not bak.exists():
                if not dry:
                    shutil.copy2(dst, bak)
                logger.info("Backed up %s → %s", dst.name, bak.name)
            if not dry:
                shutil.copy2(src, dst)
            logger.info("Copied %s → %s", src, dst)

    # Step 2: IC (all three intervals)
    rc = run(
        [PYTHON, "-m", "backtest.ic",
         "--events", str(MAIN_EVENTS),
         "--output", str(BACKTEST_DIR / "ic_results.json"),
         "--intervals", "1h", "4h", "1d"],
        "IC computation", dry
    )
    if rc != 0:
        sys.exit(rc)

    # Step 3: Granger causality
    rc = run(
        [PYTHON, "-m", "backtest.granger",
         "--events", str(MAIN_EVENTS),
         "--output", str(BACKTEST_DIR / "granger_results.json")],
        "Granger causality", dry
    )
    if rc != 0:
        sys.exit(rc)

    # Step 4: CAR (reads outputs/backtest/fired_shocks.jsonl — now updated)
    rc = run(
        [PYTHON, "-m", "backtest.car", "--earnings-blackout", "5"],
        "CAR analysis", dry
    )
    if rc != 0:
        sys.exit(rc)

    # Step 5: Charts (discovery charts + aggregate CAR chart)
    rc = run(
        [PYTHON, "-m", "backtest.charts"],
        "Discovery charts", dry
    )
    if rc != 0:
        sys.exit(rc)

    # Step 6: Ablation (fast — reuses pre-computed events, ADR-008 bypass)
    rc = run(
        [PYTHON, "-m", "backtest.ablation",
         "--from", "2023-01-04", "--to", "2026-04-01"],
        "Ablation study", dry
    )
    if rc != 0:
        logger.warning("Ablation failed — continuing (non-critical)")

    # Step 7: Generate submission bundle
    rc = run(
        [PYTHON, "-m", "backtest.generate_submission"],
        "Generate submission bundle", dry
    )
    if rc != 0:
        sys.exit(rc)

    logger.info("=== Extended pipeline complete ===")
    logger.info("Results: %s", BACKTEST_DIR.resolve())
    logger.info("Submission: outputs/submission/")


if __name__ == "__main__":
    main()
