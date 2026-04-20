"""
redup_backfill.py — Idempotent cooldown dedup for fired_shocks.jsonl.

Reads outputs/backtest/fired_shocks.jsonl (which is written without
cooldown by replay.py), applies the policy from
backend/features/dedup.py, and writes two artifacts:

    outputs/backtest/fired_shocks.dedup.jsonl
        Full annotated stream — every input row, with two added fields:
            suppressed_by_cooldown: bool
            cluster_id: str (hex uuid4)

    outputs/backtest/fired_shocks.unique.jsonl
        Cluster-head rows only (the non-suppressed subset). This is the
        stream downstream CAR/IC/charts should consume.

Running this twice produces the same unique count (idempotent): the
second pass re-reads fired_shocks.jsonl, not the prior output.

Usage:
    python scripts/redup_backfill.py
    python scripts/redup_backfill.py --input outputs/backtest/extended/fired_shocks.jsonl
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from collections import Counter
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "backend"))

from features.dedup import dedup_shocks  # noqa: E402
from backtest.paths import gdelt as _g  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("redup_backfill")


def _read_jsonl(path: Path) -> list[dict]:
    rows: list[dict] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, default=str) + "\n")


def run(input_path: Path) -> dict:
    if not input_path.exists():
        raise SystemExit(f"input not found: {input_path}")

    shocks = _read_jsonl(input_path)
    logger.info("loaded %d bar-level shocks from %s", len(shocks), input_path)

    annotated = dedup_shocks(shocks)
    non_suppressed = [r for r in annotated if not r["suppressed_by_cooldown"]]

    dedup_path = input_path.with_suffix(".dedup.jsonl")
    unique_path = input_path.with_suffix(".unique.jsonl")
    _write_jsonl(dedup_path, annotated)
    _write_jsonl(unique_path, non_suppressed)

    per_asset = Counter(r["asset_symbol"] for r in non_suppressed)
    logger.info(
        "dedup done | total=%d unique=%d suppressed=%d",
        len(annotated),
        len(non_suppressed),
        len(annotated) - len(non_suppressed),
    )
    logger.info("per-asset unique: %s", dict(per_asset))
    logger.info("wrote %s", dedup_path)
    logger.info("wrote %s", unique_path)
    return {
        "total": len(annotated),
        "unique": len(non_suppressed),
        "suppressed": len(annotated) - len(non_suppressed),
        "per_asset_unique": dict(per_asset),
    }


def main() -> None:
    parser = argparse.ArgumentParser(prog="redup_backfill")
    parser.add_argument(
        "--input",
        default=str(_g.fired_shocks),
        help="Path to fired_shocks.jsonl.",
    )
    args = parser.parse_args()
    run(Path(args.input))


if __name__ == "__main__":
    main()
