"""
shock_detector.py — Shock gate.

Threshold: |S_surprise| > 1.5
Source: docs/architecture.md key formulas.

Pure function, no side effects, no imports beyond stdlib.
"""

SHOCK_THRESHOLD: float = 1.5


def is_shock(z_score: float) -> bool:
    """
    Return True if the absolute Z-score strictly exceeds the shock threshold.

    Args:
        z_score: S_surprise value from s_surprise.compute_s_surprise()

    Returns:
        True  if |z_score| > 1.5
        False if |z_score| <= 1.5
    """
    return abs(z_score) > SHOCK_THRESHOLD
