"""
scripts/verify_reference_outputs.py — Reproducibility pin check.

Compares the live cohort forest CSV against the committed reference at
docs/reference/01_cohort_forest_ref.csv. A divergence means either:

    (a) a reproducibility bug has been introduced upstream, OR
    (b) a code change legitimately moved a cohort number and the
        reference needs to be updated (in a SEPARATE commit, with a
        written justification — never bundle).

Tolerance:
    - exact match on 'horizon' and 'n'
    - |delta| <= 1e-6 on all numeric cells

Exit code:
    0 — match within tolerance
    1 — mismatch; surface offending cell and halt
"""
from __future__ import annotations

import argparse
import csv
import logging
import math
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "backend"))

from backtest.paths import benzinga as _bz  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("verify_reference")

TOLERANCE = 1e-6
REFERENCE_PATH = _ROOT / "docs" / "reference" / "01_cohort_forest_ref.csv"
NUMERIC_COLS = [
    "mean_bps", "se_bps", "ci_low_bps", "ci_high_bps",
    "t_stat", "p_value", "hit_rate", "median_bps",
]


def _read_csv(path: Path) -> list[dict]:
    with path.open("r", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def verify(live_path: Path, ref_path: Path) -> int:
    if not ref_path.exists():
        log.error("reference missing: %s", ref_path)
        log.error("bootstrap: cp %s %s  (once, then commit)", live_path, ref_path)
        return 1
    if not live_path.exists():
        log.error("live cohort CSV missing: %s", live_path)
        log.error("regenerate: python scripts/chart_cohort_forest.py")
        return 1

    live = _read_csv(live_path)
    ref = _read_csv(ref_path)

    if len(live) != len(ref):
        log.error("row count mismatch: live=%d ref=%d", len(live), len(ref))
        return 1

    all_ok = True
    for i, (lr, rr) in enumerate(zip(live, ref)):
        if lr["horizon"] != rr["horizon"]:
            log.error("row %d horizon mismatch: live=%r ref=%r", i, lr["horizon"], rr["horizon"])
            all_ok = False
            continue
        if int(lr["n"]) != int(rr["n"]):
            log.error("row %d (%s) n mismatch: live=%s ref=%s",
                      i, lr["horizon"], lr["n"], rr["n"])
            all_ok = False
            continue
        for col in NUMERIC_COLS:
            lv = float(lr[col])
            rv = float(rr[col])
            if math.isnan(lv) and math.isnan(rv):
                continue
            if abs(lv - rv) > TOLERANCE:
                log.error(
                    "row %d (%s) %s diverges: live=%.12f ref=%.12f delta=%.3e",
                    i, lr["horizon"], col, lv, rv, lv - rv,
                )
                all_ok = False

    if all_ok:
        print(f"reference match OK: {len(live)} rows within tolerance {TOLERANCE}")
        return 0
    print("reference mismatch — investigate before shipping")
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(prog="verify_reference_outputs")
    parser.add_argument(
        "live",
        nargs="?",
        default=str(_bz.cohort_forest_csv),
        help="live cohort forest CSV (default: the canonical path)",
    )
    parser.add_argument(
        "--reference",
        default=str(REFERENCE_PATH),
        help="committed reference CSV",
    )
    args = parser.parse_args()
    return verify(Path(args.live), Path(args.reference))


if __name__ == "__main__":
    sys.exit(main())
