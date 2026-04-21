"""
tests/test_regime.py — unit tests for features/regime.py.

Pure function tests: no external dependencies, no DB calls, no fixtures.

Run from project root:
    PYTHONPATH=backend python -m pytest tests/test_regime.py -v
"""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

from features.regime import classify_regime, get_shock_threshold


# ── get_shock_threshold ──────────────────────────────────────────────────────


def test_threshold_vix_none_defaults_to_risk_on():
    """VIX unavailable → safe fallback is risk-on threshold 1.5."""
    result = get_shock_threshold(None)
    assert result == 1.5


def test_threshold_vix_below_20_risk_on():
    """VIX=15 is firmly risk-on → threshold 1.5."""
    result = get_shock_threshold(15.0)
    assert result == 1.5


def test_threshold_vix_exactly_20_lower_boundary():
    """VIX=20 is the lower interpolation boundary → threshold 1.5."""
    result = get_shock_threshold(20.0)
    assert result == pytest.approx(1.5)


def test_threshold_vix_midpoint_interpolation():
    """VIX=25 is the midpoint → 1.5 + 0.5*(25-20)/10 = 1.75."""
    result = get_shock_threshold(25.0)
    assert result == pytest.approx(1.75)


def test_threshold_vix_exactly_30_upper_boundary():
    """VIX=30 is the upper interpolation boundary → 1.5 + 0.5*(30-20)/10 = 2.0."""
    result = get_shock_threshold(30.0)
    assert result == pytest.approx(2.0)


def test_threshold_vix_above_30_risk_off():
    """VIX=35 is risk-off → threshold 2.0."""
    result = get_shock_threshold(35.0)
    assert result == 2.0


def test_threshold_returns_float_for_all_branches():
    """Return type is always float regardless of VIX input."""
    assert isinstance(get_shock_threshold(None), float)
    assert isinstance(get_shock_threshold(10.0), float)
    assert isinstance(get_shock_threshold(25.0), float)
    assert isinstance(get_shock_threshold(40.0), float)


def test_threshold_interpolation_is_monotone():
    """Threshold increases monotonically as VIX increases through the transition band."""
    thresholds = [get_shock_threshold(float(v)) for v in range(20, 31)]
    for i in range(len(thresholds) - 1):
        assert thresholds[i] <= thresholds[i + 1]


# ── classify_regime ──────────────────────────────────────────────────────────


def test_regime_vix_none_returns_unknown():
    assert classify_regime(None) == "unknown"


def test_regime_vix_15_risk_on():
    assert classify_regime(15.0) == "risk_on"


def test_regime_vix_exactly_20_transition():
    """VIX=20 is at the lower boundary — inclusive, so transition."""
    assert classify_regime(20.0) == "transition"


def test_regime_vix_25_transition():
    assert classify_regime(25.0) == "transition"


def test_regime_vix_exactly_30_transition():
    """VIX=30 is at the upper boundary — inclusive, so transition."""
    assert classify_regime(30.0) == "transition"


def test_regime_vix_35_risk_off():
    assert classify_regime(35.0) == "risk_off"


def test_regime_returns_str_for_all_branches():
    """Return type is always str regardless of VIX input."""
    assert isinstance(classify_regime(None), str)
    assert isinstance(classify_regime(10.0), str)
    assert isinstance(classify_regime(25.0), str)
    assert isinstance(classify_regime(40.0), str)
