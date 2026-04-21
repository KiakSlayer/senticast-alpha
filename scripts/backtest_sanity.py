"""
backtest_sanity.py — Reconcile event counts across the five pipeline stages.

Walks one event definition, end to end, and prints how many events
survive at each filter:

    1. total_bar_level_fires
         Raw output of replay.py — every article whose |Z| > threshold
         (outputs/backtest/fired_shocks.jsonl).

    2. unique_events_post_dedup
         Cluster heads from scripts/redup_backfill.py
         (outputs/backtest/fired_shocks.unique.jsonl).

    3. events_passing_confidence_gate (>= 0.55)
         Rows whose NLP confidence meets the gate.
         Per CLAUDE.md, the live finbert path stores confidence; the
         gdelt_tone backtest path does not. When no confidence field is
         present the stage is labelled "n/a (gdelt_tone mode)" and the
         count passes through unchanged.

    4. events_passing_entity_filter
         Rows whose entity_matched_layer is set (non-null). The ingest
         filter already excludes articles without a persons/orgs match
         in gdelt_tone mode; this stage checks that invariant survived.

    5. events_in_aggregate_car
         Rows that made it into outputs/backtest/car_results.csv and
         have a non-null signed_CAR at the 1h horizon (the hit-rate
         denominator). car_results.csv carries per-horizon n in its
         aggregate footer — we reconcile the per-row count here.

Rule: the drop-off between consecutive stages should be < 5%. A larger
gap means a silent filter is active somewhere and must be surfaced.

Usage:
    python scripts/backtest_sanity.py
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("backtest_sanity")

CONFIDENCE_GATE = 0.55


def _count_jsonl(path: Path) -> int:
    if not path.exists():
        return 0
    n = 0
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                n += 1
    return n


def _iter_jsonl(path: Path):
    if not path.exists():
        return
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                yield json.loads(line)


def _count_car_rows_with_signed_1h(path: Path) -> int:
    """Count rows in car_results.csv where signed_CAR_1h is non-null."""
    if not path.exists():
        return 0
    n = 0
    with path.open("r", encoding="utf-8") as f:
        for raw in f:
            raw = raw.strip()
            if not raw or raw.startswith("#"):
                continue
            # Header and aggregate footer sections use different columns;
            # the per-event section has 12 comma-separated fields.
            parts = raw.split(",")
            if len(parts) < 12:
                continue
            if parts[0] == "event_id":
                continue
            val = parts[8]  # signed_CAR_1h
            if val not in ("", "None"):
                n += 1
    return n


def _confidence_stage(unique_path: Path) -> tuple[int, str]:
    """
    Apply the confidence gate. Returns (count, note).
    Backtest corpus used gdelt_tone (no confidence field) → pass-through,
    noted explicitly so reconciliation doesn't pretend the gate fired.
    """
    total = 0
    with_conf = 0
    passing = 0
    for row in _iter_jsonl(unique_path):
        total += 1
        c = row.get("confidence")
        if c is None:
            continue
        with_conf += 1
        if float(c) >= CONFIDENCE_GATE:
            passing += 1

    if with_conf == 0:
        return total, "n/a (gdelt_tone mode — no confidence field; pass-through)"
    return passing, f"finbert mode — gate @ {CONFIDENCE_GATE:.2f} on {with_conf} rows"


def _entity_stage(unique_path: Path) -> int:
    """Rows with entity_matched_layer set (non-null, non-empty)."""
    n = 0
    for row in _iter_jsonl(unique_path):
        layer = row.get("entity_matched_layer")
        if layer is not None and str(layer).strip():
            n += 1
    return n


def run(
    fired_path: Path,
    unique_path: Path,
    car_path: Path,
) -> dict:
    # Stage 1
    s1 = _count_jsonl(fired_path)
    # Stage 2
    s2 = _count_jsonl(unique_path)
    # Stage 3
    s3, conf_note = _confidence_stage(unique_path)
    # Stage 4
    s4 = _entity_stage(unique_path)
    # Stage 5
    s5 = _count_car_rows_with_signed_1h(car_path)

    stages = [
        ("total_bar_level_fires",             s1, ""),
        ("unique_events_post_dedup",          s2, ""),
        ("events_passing_confidence_gate",    s3, conf_note),
        ("events_passing_entity_filter",      s4, ""),
        ("events_in_aggregate_car",           s5, "rows with signed_CAR_1h"),
    ]

    # Format with drop-off percentages
    print("")
    print("=" * 80)
    print(" Five-stage event count reconciliation")
    print("=" * 80)
    prev = None
    violations: list[str] = []
    for name, n, note in stages:
        if prev is None or prev == 0:
            drop = ""
        else:
            pct = (prev - n) / prev * 100.0
            drop = f"  (Δ −{pct:.1f}%)"
            if pct > 5.0:
                violations.append(f"{name}: drop-off {pct:.1f}% exceeds 5% ceiling")
        extra = f"    [{note}]" if note else ""
        print(f"  {name:<36} {n:>10,}{drop}{extra}")
        prev = n
    print("=" * 80)

    if violations:
        print("")
        print("DROP-OFF > 5% — silent filters to investigate:")
        for v in violations:
            print(f"  - {v}")
        print("")
    else:
        print("")
        print("All stage transitions within 5% tolerance.")
        print("")

    return {
        "stages": {name: n for name, n, _ in stages},
        "drop_offs_over_5pct": violations,
        "confidence_note": conf_note,
    }


def main() -> None:
    parser = argparse.ArgumentParser(prog="backtest_sanity")
    parser.add_argument(
        "--fired",
        default=str(REPO_ROOT / "outputs" / "backtest" / "fired_shocks.jsonl"),
    )
    parser.add_argument(
        "--unique",
        default=str(REPO_ROOT / "outputs" / "backtest" / "fired_shocks.unique.jsonl"),
    )
    parser.add_argument(
        "--car",
        default=str(REPO_ROOT / "outputs" / "backtest" / "car_results.csv"),
    )
    args = parser.parse_args()
    summary = run(Path(args.fired), Path(args.unique), Path(args.car))
    print(json.dumps(summary, indent=2, default=str))


if __name__ == "__main__":
    main()
