#!/usr/bin/env bash
# scripts/reproduce.sh — Senticast Phase 1 backtest reproducibility driver.
#
# Runs end-to-end from a fresh clone: environment verification, dependencies,
# migrations, corpus replay, intraday prefill, chart regeneration, audit
# gates, and reference byte-check. Every step prints its declared output
# path so a watcher can see progress.
#
# Expected wall-clock: ~30 minutes (Polygon intraday prefill dominates).
set -euo pipefail

# Colourless status banner — portable across CI logs.
banner() {
    printf '\n[%s] %s\n' "$(date +%H:%M:%S)" "$*"
}

banner "=== Senticast reproducibility script ==="
banner "Expected wall-clock: ~30 minutes (Polygon prefill dominates)"

# ── 1. Environment check ──────────────────────────────────────────────────
banner "[1/10] environment check"
if [[ ! -f .env ]]; then
    echo "  ERROR: .env missing — copy from .env.example" >&2
    exit 1
fi
if ! grep -q '^POLYGON_API_KEY=' .env; then
    echo "  ERROR: POLYGON_API_KEY not set in .env" >&2
    exit 1
fi
echo "  .env OK"

# ── 2. Dependencies ───────────────────────────────────────────────────────
banner "[2/10] install python dependencies"
pip install -r requirements.txt

# ── 3. Database migrations ────────────────────────────────────────────────
banner "[3/10] apply database migrations"
# Through 004_latency_timestamps.sql (shock_events latency audit columns).
if command -v alembic >/dev/null 2>&1; then
    alembic upgrade head
else
    echo "  alembic not on PATH — assuming migrations already applied to the running DB"
fi

# ── 4. Continuous data checksum verification ──────────────────────────────
banner "[4/10] verify continuous price data"
# data/prices/{asset}_{1wk|1d|4h|1h}.parquet are yfinance-backed and tracked
# out-of-band. If a checksum script exists, invoke it; else skip with warning.
if [[ -f scripts/verify_data_checksums.py ]]; then
    python scripts/verify_data_checksums.py data/prices/
else
    echo "  scripts/verify_data_checksums.py not found — skipping (non-blocking)"
fi

# ── 5. Event replay ───────────────────────────────────────────────────────
banner "[5/10] replay corpus through pipeline"
# Reads the Benzinga snapshot and emits outputs/benzinga/2025_2026/events/*
if [[ -f backend/replay.py && -f data/benzinga_snapshot.jsonl ]]; then
    python backend/replay.py --corpus data/benzinga_snapshot.jsonl
    echo "  replay -> outputs/benzinga/2025_2026/events/backtest_events.jsonl"
else
    echo "  replay prerequisites absent — assuming event stream already committed"
fi

# ── 6. Deduplication ──────────────────────────────────────────────────────
banner "[6/10] cooldown dedup"
python scripts/redup_backfill.py \
    --input outputs/benzinga/2025_2026/events/fired_shocks.jsonl
echo "  dedup -> outputs/benzinga/2025_2026/events/fired_shocks.unique.jsonl"

# ── 7. Polygon intraday prefill ───────────────────────────────────────────
banner "[7/10] prefill Polygon intraday cache (~20 min on free tier)"
python scripts/prefill_intraday_cache.py --yes
echo "  cache -> data/prices/intraday_cache/"

# ── 8. Regenerate all charts ──────────────────────────────────────────────
banner "[8/10] regenerate Phase 3 chart bundle"
python scripts/regenerate_all_charts.py
echo "  charts -> outputs/benzinga/2025_2026/charts/"

# ── 9. Audit gates ────────────────────────────────────────────────────────
banner "[9/10] audit gates (lookahead + robustness)"
python scripts/audit_lookahead.py
echo "  -> outputs/audit/lookahead_audit.csv"
python scripts/robustness_sweep.py
echo "  -> outputs/benzinga/2025_2026/charts/cohort/06_robustness.{csv,png}"

# ── 10. Reference byte-check ──────────────────────────────────────────────
banner "[10/10] pinned reference byte-check"
python scripts/verify_reference_outputs.py
echo "  reference matched: docs/reference/01_cohort_forest_ref.csv"

banner "=== Reproduction complete ==="
echo "  Charts       : outputs/benzinga/2025_2026/charts/"
echo "  Audit results: outputs/audit/"
echo "  Methodology  : docs/backtest_methodology.md"
