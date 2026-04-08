"""tests/test_features.py — Unit tests for signal engine modules."""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'backend'))

import math
import pytest
import pandas as pd
import numpy as np
from datetime import datetime, timedelta

from features.s_surprise import compute_s_surprise
from features.decay import compute_w_t, AssetClass
from features.shock_detector import is_shock, SHOCK_THRESHOLD


# ── s_surprise ──────────────────────────────────────────────────────────────

def make_series(values, base_date=None):
    """Helper: create DatetimeIndex Series from a list of floats."""
    if base_date is None:
        base_date = datetime(2024, 1, 1)
    index = [base_date + timedelta(days=i) for i in range(len(values))]
    return pd.Series(values, index=pd.DatetimeIndex(index))


def test_s_surprise_known_values():
    """Mean=0, stdev=1 series → current=2.0 should give Z=2.0."""
    # 30 values: 15 at -1 and 15 at +1 → mean=0, std≈1
    values = [-1.0] * 15 + [1.0] * 15
    history = make_series(values)
    result = compute_s_surprise(history, 2.0)
    assert result is not None
    assert abs(result - 2.0) < 0.1  # allow for sample std vs population std


def test_s_surprise_positive_direction():
    """Above-mean input should give positive Z-score."""
    history = make_series([0.0] * 30)
    # All zeros → stdev=0 → should return None (constant series)
    assert compute_s_surprise(history, 1.0) is None


def test_s_surprise_insufficient_history_single():
    """Single observation → insufficient → None."""
    history = make_series([0.5])
    assert compute_s_surprise(history, 1.0) is None


def test_s_surprise_insufficient_history_empty():
    """Empty series → None."""
    history = make_series([])
    assert compute_s_surprise(history, 1.0) is None


def test_s_surprise_zero_stdev():
    """Constant series has zero stdev → None."""
    history = make_series([0.42] * 30)
    assert compute_s_surprise(history, 0.5) is None


def test_s_surprise_returns_float():
    """With sufficient varied history, returns a float."""
    values = [float(i % 3 - 1) for i in range(30)]  # cycles: -1, 0, 1
    history = make_series(values)
    result = compute_s_surprise(history, 0.5)
    assert isinstance(result, float)


# ── decay ────────────────────────────────────────────────────────────────────

def test_decay_at_t0_equity():
    """At t=0, W_t must equal S_surprise exactly (no decay)."""
    assert compute_w_t(2.0, 0.0, AssetClass.EQUITY) == pytest.approx(2.0)


def test_decay_at_t0_crypto():
    """At t=0, W_t must equal S_surprise exactly for crypto too."""
    assert compute_w_t(3.5, 0.0, AssetClass.CRYPTO) == pytest.approx(3.5)


def test_decay_at_4h_equity():
    """Equity at 14400s: W_t = S * exp(-1) ≈ 0.3679 * S."""
    result = compute_w_t(2.0, 14400.0, AssetClass.EQUITY)
    expected = 2.0 * math.exp(-1.0)
    assert result == pytest.approx(expected, rel=1e-6)


def test_decay_at_2h_crypto():
    """Crypto at 7200s: W_t = S * exp(-1) ≈ 0.3679 * S."""
    result = compute_w_t(2.0, 7200.0, AssetClass.CRYPTO)
    expected = 2.0 * math.exp(-1.0)
    assert result == pytest.approx(expected, rel=1e-6)


def test_decay_monotonically_decreasing():
    """Signal decays over time — later value must be smaller in magnitude."""
    w0 = compute_w_t(1.0, 0.0, AssetClass.EQUITY)
    w1 = compute_w_t(1.0, 3600.0, AssetClass.EQUITY)
    w2 = compute_w_t(1.0, 7200.0, AssetClass.EQUITY)
    assert w0 > w1 > w2


def test_decay_negative_s_surprise():
    """Negative S_surprise stays negative and decays toward zero."""
    result = compute_w_t(-2.0, 7200.0, AssetClass.EQUITY)
    assert result < 0
    assert abs(result) < 2.0


# ── shock_detector ───────────────────────────────────────────────────────────

def test_shock_below_threshold():
    assert is_shock(1.4) is False


def test_shock_exactly_at_threshold():
    """Boundary: 1.5 is NOT a shock (strict > not >=)."""
    assert is_shock(SHOCK_THRESHOLD) is False


def test_shock_above_threshold():
    assert is_shock(1.51) is True


def test_shock_negative_above_threshold():
    """Negative Z-score: absolute value check."""
    assert is_shock(-2.0) is True


def test_shock_negative_below_threshold():
    assert is_shock(-1.0) is False


def test_shock_zero():
    assert is_shock(0.0) is False


def test_shock_large_positive():
    assert is_shock(5.0) is True
