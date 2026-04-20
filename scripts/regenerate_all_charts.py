"""
scripts/regenerate_all_charts.py — Orchestrator for the Phase 3 chart bundle.

Runs the loader test suite, then all five chart scripts, then prints an
inventory + acceptance-loop verification. Guarantees no live Polygon
calls by patching backtest.price_fetch.fetch_polygon_1m to a raise-guard
for the duration of the run.
"""
from __future__ import annotations

import logging
import subprocess
import sys
from pathlib import Path
from unittest import mock

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "backend"))

from backtest.paths import benzinga as _bz  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("orchestrator")


class LivePolygonCallError(RuntimeError):
    """Raised if any chart script attempts a live Polygon fetch."""


def _run_pytest() -> bool:
    log.info("=== Stage 1: pytest tests/test_loader.py ===")
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/test_loader.py", "-v"],
        cwd=str(_ROOT),
        capture_output=True,
        text=True,
    )
    print(result.stdout[-3000:] if len(result.stdout) > 3000 else result.stdout)
    if result.returncode != 0:
        log.error("loader tests FAILED — halting pipeline")
        return False
    log.info("loader tests PASSED")
    return True


def _run_chart(module: str) -> bool:
    log.info("=== running %s ===", module)
    try:
        __import__(module)
        mod = sys.modules[module]
        mod.main()
        return True
    except LivePolygonCallError:
        log.error("LIVE POLYGON CALL DETECTED in %s — chart generation must be offline", module)
        raise
    except Exception as exc:
        log.error("%s failed: %s", module, exc, exc_info=True)
        return False


def _count(path: Path, pattern: str = "*.png") -> int:
    if not path.exists():
        return 0
    return len(list(path.glob(pattern)))


def _inventory() -> dict:
    inv = {
        "cohort_png":        _bz.cohort_forest_png.exists(),
        "cohort_csv":        _bz.cohort_forest_csv.exists(),
        "per_asset_png":     _bz.per_asset_forest_png.exists(),
        "events_png_count":  _count(_bz.events_chart_dir, "*.png"),
        "timeline_png_count": _count(_bz.timeline_dir, "*.png"),
        "monotonicity_1h":   _bz.monotonicity_png("1h").exists(),
        "monotonicity_4h":   _bz.monotonicity_png("4h").exists(),
    }
    return inv


def _check_cohort_csv() -> dict:
    import csv
    path = _bz.cohort_forest_csv
    if not path.exists():
        return {"ok": False, "reason": "missing"}
    with path.open("r", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    if len(rows) != 6:
        return {"ok": False, "reason": f"expected 6 rows got {len(rows)}", "rows": rows}
    for r in rows:
        if int(r["n"]) <= 0:
            return {"ok": False, "reason": f"n=0 at {r['horizon']}", "rows": rows}
    return {"ok": True, "rows": rows}


def main() -> int:
    # Guard: fail-loud if any chart path tries a live Polygon fetch
    with mock.patch(
        "backtest.price_fetch.fetch_polygon_1m",
        side_effect=LivePolygonCallError(
            "fetch_polygon_1m invoked during chart generation — offline only"
        ),
    ):
        if not _run_pytest():
            return 1

        # Run the five chart scripts in sequence (shared module state =>
        # price_loader caches survive across modules for speed).
        ok = True
        for mod in (
            "chart_cohort_forest",
            "chart_per_asset",
            "chart_per_event",
            "chart_timeline",
            "chart_monotonicity",
        ):
            # Prepend scripts/ to path so the modules can be imported by name
            scripts_dir = str(_ROOT / "scripts")
            if scripts_dir not in sys.path:
                sys.path.insert(0, scripts_dir)
            ok_step = _run_chart(mod)
            ok = ok and ok_step

    # Inventory + acceptance checks
    inv = _inventory()
    cohort_check = _check_cohort_csv()

    print("\n" + "=" * 72)
    print("  Phase 3 chart inventory")
    print("=" * 72)
    print(f"  cohort/01_cohort_forest.png      : {'OK' if inv['cohort_png'] else 'MISSING'}")
    print(f"  cohort/01_cohort_forest.csv      : {'OK' if inv['cohort_csv'] else 'MISSING'}")
    print(f"  cohort/02_per_asset_forest.png   : {'OK' if inv['per_asset_png'] else 'MISSING'}")
    print(f"  events/*.png                     : {inv['events_png_count']} files")
    print(f"  timeline/*.png                   : {inv['timeline_png_count']} files")
    print(f"  monotonicity/05_monotonicity_1h  : {'OK' if inv['monotonicity_1h'] else 'MISSING'}")
    print(f"  monotonicity/05_monotonicity_4h  : {'OK' if inv['monotonicity_4h'] else 'MISSING'}")

    print("\n  cohort CSV check                 : ", end="")
    if cohort_check["ok"]:
        print("OK (6 horizons, all n>0)")
        for r in cohort_check["rows"]:
            print(f"     {r['horizon']:>5}  n={r['n']:>3}  mean={float(r['mean_bps']):+7.2f} bps  t={float(r['t_stat']):+5.2f}")
    else:
        print(f"FAILED: {cohort_check['reason']}")

    if not ok:
        print("\n  Status: FAILED")
        return 1

    print("\n" + "=" * 72)
    print("  Acceptance: all chart scripts returned ok")
    print("  Zero Polygon API calls during run: ENFORCED by mock guard")
    print("  Output root: outputs/benzinga/2025_2026/charts/")
    print("=" * 72)
    return 0


if __name__ == "__main__":
    sys.exit(main())
