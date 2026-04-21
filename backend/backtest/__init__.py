"""
backend/backtest — Phase 1 backtest replay + event study + IC.

Modules:
    entities      — asset_symbol → entity_name map + event shorthand presets
    fetch_prices  — one-shot Polygon.io historical OHLCV cache runner
    car           — event-study Cumulative Abnormal Return computation
    ic            — Spearman Information Coefficient (Z vs forward 1h return)
    charts        — per-event Z-vs-price + aggregate CAR matplotlib charts

CLI entry point lives at backend/replay.py (not inside this package).
"""
