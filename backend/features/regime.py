"""
features/regime.py — VIX-based shock threshold and market regime classifier.

Pure functions, no external dependencies, no DB calls, no config reads.
Source: docs/architecture.md key signal formulas.

Shock threshold interpolation:
  - VIX < 20  → risk-on  → threshold 1.5
  - VIX > 30  → risk-off → threshold 2.0
  - 20 ≤ VIX ≤ 30 → linear interpolation: 1.5 + 0.5 * (vix - 20) / 10
  - VIX unavailable → default to risk-on threshold 1.5 (safe fallback)
"""
from __future__ import annotations

from typing import Optional


def get_shock_threshold(vix: Optional[float]) -> float:
    """
    Return the shock detection Z-score threshold for the current VIX level.

    Args:
        vix: Most recent VIX close price, or None if unavailable.

    Returns:
        Threshold as a float. The shock gate fires when |S_surprise| > threshold.
    """
    if vix is None:
        return 1.5          # default to risk-on when VIX data is unavailable

    if vix < 20:
        return 1.5          # risk-on regime

    if vix > 30:
        return 2.0          # risk-off regime

    # Linear interpolation for 20 <= vix <= 30
    return 1.5 + 0.5 * (vix - 20) / 10


def classify_regime(vix: Optional[float]) -> str:
    """
    Classify the current market regime based on VIX level.

    Returns:
        'risk_on'    — VIX < 20
        'transition' — 20 <= VIX <= 30
        'risk_off'   — VIX > 30
        'unknown'    — VIX unavailable
    """
    if vix is None:
        return "unknown"

    if vix < 20:
        return "risk_on"

    if vix > 30:
        return "risk_off"

    return "transition"
