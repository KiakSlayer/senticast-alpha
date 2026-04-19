"""
backtest/run_final_pipeline.py — Run post-merge pipeline without per-event charts.

Assumes outputs/backtest/backtest_events.jsonl and fired_shocks.jsonl already
contain the full Jan 2023 → Apr 2026 dataset (merged from main + tail).

Stages: IC → Granger → CAR → Aggregate chart → Ablation → Submission.
Skips the per-event discovery chart loop (285K images unused by submission).
"""
from __future__ import annotations

import argparse
import logging
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

logger = logging.getLogger("final_pipeline")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

BACKTEST_DIR = Path("outputs/backtest")
EVENTS_PATH  = BACKTEST_DIR / "backtest_events.jsonl"

ENV = {
    **os.environ,
    "MONGODB_URI": "mongodb://localhost:27017",
    "TIMESCALE_DSN": "postgresql://senticast:senticast@localhost:5432/senticast",
}
PYTHON = sys.executable


def run(cmd: list[str], label: str) -> int:
    logger.info("=== %s ===", label)
    logger.info("cmd: %s", " ".join(str(c) for c in cmd))
    rc = subprocess.run(cmd, env=ENV).returncode
    logger.info("%s %s", label, "DONE" if rc == 0 else f"FAILED ({rc})")
    return rc


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--skip-car", action="store_true")
    p.add_argument("--skip-ablation", action="store_true")
    args = p.parse_args()

    if not EVENTS_PATH.exists():
        logger.error("Missing %s", EVENTS_PATH)
        sys.exit(1)
    logger.info("Events file: %.1f MB", EVENTS_PATH.stat().st_size / 1_048_576)

    steps = [
        ([PYTHON, "-m", "backtest.ic",
          "--events", str(EVENTS_PATH),
          "--output", str(BACKTEST_DIR / "ic_results.json"),
          "--intervals", "1h", "4h", "1d"], "IC"),
        ([PYTHON, "-m", "backtest.granger",
          "--events", str(EVENTS_PATH),
          "--output", str(BACKTEST_DIR / "granger_results.json")], "Granger"),
    ]
    if not args.skip_car:
        steps.append(([PYTHON, "-m", "backtest.car", "--earnings-blackout", "5"], "CAR"))
    if not args.skip_ablation:
        steps.append(([PYTHON, "-m", "backtest.ablation",
                       "--from", "2023-01-04", "--to", "2026-04-01"], "Ablation"))
    steps.append(([PYTHON, "-m", "backtest.generate_submission"], "Submission"))

    for cmd, label in steps:
        rc = run(cmd, label)
        if rc != 0 and label != "Ablation":
            sys.exit(rc)

    logger.info("=== Final pipeline complete ===")


if __name__ == "__main__":
    main()
