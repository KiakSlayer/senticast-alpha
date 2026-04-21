"""
scripts/audit_lookahead.py — Ship-gate: point-in-time Z recomputation.

Picks 10 seeded random primary events, independently recomputes s_surprise
using only prior-dated per-article raw_scores, and compares to the value
stored in fired_shocks.unique.jsonl. A delta greater than 0.01 means a
lookahead leak has contaminated the event stream — HALT and surface, do
NOT auto-patch.

Common leak shapes this audit will catch:
  - pd.rolling() without closed='left' (current point in its own window)
  - baseline filter ts <= event.ts instead of strict ts < event.ts
  - forward-fill / interpolation on sentiment or price before Z computation
  - cached baseline mean/std reused across the full series at startup

Inputs:
    outputs/benzinga/2025_2026/events/backtest_events.jsonl   (per-article raw scores)
    outputs/benzinga/2025_2026/events/fired_shocks.unique.jsonl  (101 primary events)

Output:
    outputs/audit/lookahead_audit.csv
        event_id, asset, ts, stored_z, recomputed_z, delta, pass_flag

Exit code:
    0 — every event within tolerance (pass)
    1 — one or more events outside tolerance (leak detected; HALT the pipeline)
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
import math
import random
import sys
from pathlib import Path

import pandas as pd

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "backend"))

from features.s_surprise import compute_s_surprise, WINDOW_DAYS  # noqa: E402
from backtest.paths import benzinga as _bz, shared as _s  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("audit_lookahead")

TOLERANCE = 0.01
SEED = 42
N_EVENTS = 10


def _load_jsonl(path: Path) -> list[dict]:
    rows: list[dict] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def _build_histories(backtest_events: list[dict]) -> dict[str, pd.Series]:
    """Per-asset sorted Series of (ts -> raw_score) over the full corpus."""
    by_asset: dict[str, list[tuple[pd.Timestamp, float]]] = {}
    for row in backtest_events:
        ts = pd.to_datetime(row["ts"], utc=True)
        score = row.get("raw_score")
        if score is None:
            continue
        by_asset.setdefault(row["asset_symbol"], []).append((ts, float(score)))

    histories: dict[str, pd.Series] = {}
    for asset, pairs in by_asset.items():
        pairs.sort(key=lambda p: p[0])
        idx = pd.DatetimeIndex([p[0] for p in pairs], tz="UTC")
        vals = [p[1] for p in pairs]
        histories[asset] = pd.Series(vals, index=idx, name=asset)
    return histories


def _likely_source_files_for_leak() -> list[str]:
    """Files that are most likely to contain the lookahead bug if detected."""
    return [
        "backend/features/s_surprise.py    (compute_s_surprise — check replay_ts filter)",
        "backend/replay.py                 (check how history is constructed per event)",
        "backend/features/shock_detector.py(check Z cutoff semantics)",
        "backend/workers/nlp_tasks.py      (check if scoring caches baseline across events)",
    ]


def audit(
    shocks_path: Path,
    events_path: Path,
    out_path: Path,
    n_events: int = N_EVENTS,
    seed: int = SEED,
) -> int:
    if not shocks_path.exists():
        log.error("shocks file missing: %s", shocks_path)
        return 1
    if not events_path.exists():
        log.error("backtest events file missing: %s", events_path)
        return 1

    shocks = _load_jsonl(shocks_path)
    backtest_events = _load_jsonl(events_path)
    log.info(
        "loaded %d primary shocks and %d per-article events",
        len(shocks),
        len(backtest_events),
    )

    histories = _build_histories(backtest_events)
    log.info("built per-asset history for %d assets", len(histories))

    # Only shocks with a stored z_score are auditable (others were null-Z,
    # i.e. thresholds weren't crossed — not in the primary set anyway, but defend).
    candidates = [
        s for s in shocks
        if s.get("z_score") is not None and s["asset_symbol"] in histories
    ]
    if len(candidates) < n_events:
        log.warning("only %d auditable shocks available (requested %d)", len(candidates), n_events)
        n_events = len(candidates)

    rng = random.Random(seed)
    sample = rng.sample(candidates, n_events)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    rows: list[dict] = []
    all_pass = True
    max_abs_delta = 0.0
    worst: dict | None = None

    for s in sample:
        asset = s["asset_symbol"]
        ts = pd.to_datetime(s["ts"], utc=True)
        stored_z = float(s["z_score"])
        raw = float(s["raw_score"])

        history = histories[asset]
        recomputed = compute_s_surprise(history, raw, replay_ts=ts)

        if recomputed is None:
            # Shouldn't happen on primary events — the pipeline fired Z for this one.
            # Treat as hard fail.
            delta = float("nan")
            pass_flag = False
            log.error(
                "audit recompute returned None for event %s %s %s — "
                "history has insufficient prior observations or zero stdev; "
                "the fact the pipeline produced a stored Z here implies a leak.",
                s.get("cluster_id", "?")[:8], asset, ts.isoformat(),
            )
        else:
            delta = recomputed - stored_z
            abs_delta = abs(delta)
            pass_flag = abs_delta <= TOLERANCE
            if abs_delta > max_abs_delta:
                max_abs_delta = abs_delta
                worst = {
                    "event_id": s.get("cluster_id", "?"),
                    "asset": asset,
                    "ts": ts.isoformat(),
                    "stored_z": stored_z,
                    "recomputed_z": recomputed,
                    "delta": delta,
                }

        all_pass = all_pass and pass_flag
        rows.append({
            "event_id": s.get("cluster_id", "?"),
            "asset": asset,
            "ts": ts.isoformat(),
            "stored_z": f"{stored_z:.6f}",
            "recomputed_z": (f"{recomputed:.6f}" if recomputed is not None else ""),
            "delta": (f"{delta:.6e}" if recomputed is not None else ""),
            "pass_flag": pass_flag,
        })

    # Persist CSV regardless of pass/fail — auditable trail
    fields = ["event_id", "asset", "ts", "stored_z", "recomputed_z", "delta", "pass_flag"]
    with out_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for r in rows:
            writer.writerow(r)
    log.info("wrote %s (%d rows)", out_path, len(rows))

    print("\n" + "=" * 72)
    print("  Lookahead Audit — point-in-time Z recomputation")
    print("=" * 72)
    print(f"  Events audited     : {len(rows)}")
    print(f"  Tolerance          : {TOLERANCE} (absolute delta)")
    print(f"  Baseline window    : {WINDOW_DAYS} days strict-less-than event.ts")
    print(f"  Seed               : {seed}")
    print(f"  Max |delta|        : {max_abs_delta:.6e}")
    print(f"  Overall result     : {'PASS' if all_pass else 'FAIL'}")
    print(f"  CSV                : {out_path}")
    print("-" * 72)
    for r in rows:
        flag = "ok" if r["pass_flag"] else "FAIL"
        print(f"  {flag}  {r['asset']:<5} {r['ts']}  stored={r['stored_z']:>12}  "
              f"recomputed={(r['recomputed_z'] or '-'):>12}  delta={r['delta'] or '-'}")

    if not all_pass:
        print("\n  *** LOOKAHEAD LEAK DETECTED — do NOT ship ***")
        if worst is not None:
            print(f"  Worst event: {worst['event_id'][:8]}  {worst['asset']}  "
                  f"{worst['ts']}  stored={worst['stored_z']:.4f}  "
                  f"recomputed={worst['recomputed_z']:.4f}  delta={worst['delta']:+.4f}")
        print("\n  Likely source files to inspect:")
        for hint in _likely_source_files_for_leak():
            print(f"    - {hint}")
        print("\n  This audit does NOT auto-patch. Investigate, then commit a fix "
              "that also ships a regression test.")
        print("=" * 72)
        return 1

    print("=" * 72)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="audit_lookahead")
    parser.add_argument("--shocks", default=str(_bz.fired_shocks_unique))
    parser.add_argument("--events", default=str(_bz.events_jsonl))
    parser.add_argument("--out", default=str(_s.audit / "lookahead_audit.csv"))
    parser.add_argument("--n", type=int, default=N_EVENTS)
    parser.add_argument("--seed", type=int, default=SEED)
    args = parser.parse_args()
    return audit(
        Path(args.shocks),
        Path(args.events),
        Path(args.out),
        n_events=args.n,
        seed=args.seed,
    )


if __name__ == "__main__":
    sys.exit(main())
