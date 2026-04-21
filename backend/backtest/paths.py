"""
backtest/paths.py — Canonical output-path registry for the Senticast backtest pipeline.

All scripts must import paths from this module. Never construct
outputs/ paths inline — that is what caused the drift this module fixes.

Corpus keys:
    gdelt    (2023-01-04 → 2026-04)
    benzinga (2025-01 → 2026-01)

Usage:
    from backtest.paths import gdelt, benzinga, shared

    gdelt.events_jsonl          # Path(".../gdelt/2023_2026/events/backtest_events.jsonl")
    gdelt.fired_shocks_unique   # Path(".../events/fired_shocks.unique.jsonl")
    gdelt.ic_results            # Path(".../results/ic_results.json")
    gdelt.ablation_dir("alias") # Path(".../ablation/alias")
    gdelt.charts_asset_dir("BTC")
    gdelt.extended_events("tail")

    benzinga.car_results
    benzinga.fired_shocks_unique

    shared.direction_audit
    shared.cache_fill_errors_log
"""
from __future__ import annotations

from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]


class _CorpusPaths:
    """Namespace holding all paths for one corpus × date-range slice."""

    def __init__(self, base: Path) -> None:
        self._base = base

    # ── Top-level dirs ────────────────────────────────────────────────────
    @property
    def base(self) -> Path:
        return self._base

    @property
    def events_dir(self) -> Path:
        return self._base / "events"

    @property
    def results_dir(self) -> Path:
        return self._base / "results"

    @property
    def charts_dir(self) -> Path:
        return self._base / "charts"

    @property
    def ablation_base(self) -> Path:
        return self._base / "ablation"

    @property
    def extended_base(self) -> Path:
        return self._base / "extended"

    # ── Event stream files ────────────────────────────────────────────────
    @property
    def events_jsonl(self) -> Path:
        return self.events_dir / "backtest_events.jsonl"

    @property
    def fired_shocks(self) -> Path:
        return self.events_dir / "fired_shocks.jsonl"

    @property
    def fired_shocks_dedup(self) -> Path:
        return self.events_dir / "fired_shocks.dedup.jsonl"

    @property
    def fired_shocks_unique(self) -> Path:
        return self.events_dir / "fired_shocks.unique.jsonl"

    # ── Result files ──────────────────────────────────────────────────────
    @property
    def ic_results(self) -> Path:
        return self.results_dir / "ic_results.json"

    @property
    def granger_results(self) -> Path:
        return self.results_dir / "granger_results.json"

    @property
    def ablation_results(self) -> Path:
        return self.results_dir / "ablation_results.json"

    @property
    def car_results(self) -> Path:
        return self.results_dir / "car_results.csv"

    @property
    def best_events(self) -> Path:
        return self.results_dir / "best_events.json"

    @property
    def fixture_parquet(self) -> Path:
        return self.results_dir / "fixture_market.parquet"

    # ── Chart helpers ─────────────────────────────────────────────────────
    @property
    def chart_aggregate_car(self) -> Path:
        return self.charts_dir / "chart_aggregate_car.png"

    def charts_asset_dir(self, asset: str) -> Path:
        return self.charts_dir / asset

    def chart_event_path(self, asset: str, ts_str: str) -> Path:
        return self.charts_asset_dir(asset) / f"chart_{asset}_{ts_str}.png"

    # ── Phase 3 chart bundle (cohort forest, per-asset, per-event, timeline, monotonicity) ──
    @property
    def cohort_dir(self) -> Path:
        return self.charts_dir / "cohort"

    @property
    def cohort_forest_png(self) -> Path:
        return self.cohort_dir / "01_cohort_forest.png"

    @property
    def cohort_forest_csv(self) -> Path:
        return self.cohort_dir / "01_cohort_forest.csv"

    @property
    def per_asset_forest_png(self) -> Path:
        return self.cohort_dir / "02_per_asset_forest.png"

    @property
    def events_chart_dir(self) -> Path:
        return self.charts_dir / "events"

    @property
    def timeline_dir(self) -> Path:
        return self.charts_dir / "timeline"

    @property
    def monotonicity_dir(self) -> Path:
        return self.charts_dir / "monotonicity"

    def monotonicity_png(self, horizon: str) -> Path:
        return self.monotonicity_dir / f"05_monotonicity_{horizon}.png"

    # ── Ablation helpers ──────────────────────────────────────────────────
    def ablation_dir(self, layer_config: str) -> Path:
        slug = layer_config.replace(",", "_")
        return self.ablation_base / slug

    def ablation_events(self, layer_config: str) -> Path:
        return self.ablation_dir(layer_config) / "backtest_events.jsonl"

    def ablation_ic(self, layer_config: str) -> Path:
        return self.ablation_dir(layer_config) / "ic_results.json"

    # ── Extended-run helpers ──────────────────────────────────────────────
    def extended_dir(self, variant: str = "primary") -> Path:
        """variant: 'primary', 'tail', 'test'"""
        return self.extended_base / variant

    def extended_events(self, variant: str = "primary") -> Path:
        return self.extended_dir(variant) / "backtest_events.jsonl"

    def extended_shocks(self, variant: str = "primary") -> Path:
        return self.extended_dir(variant) / "fired_shocks.jsonl"


class _SharedPaths:
    audit      = _ROOT / "outputs" / "audit"
    logs       = _ROOT / "outputs" / "logs"
    archive    = _ROOT / "outputs" / "archive"
    submission = _ROOT / "outputs" / "submission"

    direction_audit       = audit / "direction_audit.csv"
    permutation_result    = audit / "permutation_asset_class.json"
    cache_fill_errors_log = logs / "cache_fill_errors.log"

    ablation_table_png = submission / "ablation_table.png"
    ablation_table_tex = submission / "ablation_table.tex"


# ── Public singletons ─────────────────────────────────────────────────────

gdelt    = _CorpusPaths(_ROOT / "outputs" / "gdelt"    / "2023_2026")
benzinga = _CorpusPaths(_ROOT / "outputs" / "benzinga" / "2025_2026")
shared   = _SharedPaths()

# Legacy aliases — match old variable names used in callers.
BACKTEST_DIR   = gdelt.base
EVENTS_PATH    = gdelt.events_jsonl
SUBMISSION_DIR = shared.submission
