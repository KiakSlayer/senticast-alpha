"""
s_surprise.py — S_surprise Z-score computation.

Formula (unchanged from Phase 0 PoC, docs/architecture.md key formulas):
    S_surprise = (S_current - mean(S_30d)) / stdev(S_30d)

Input:  pandas Series with DatetimeIndex — 30-day history of sentiment scores.
        pandas is permitted here — this is batch-layer baseline computation only.
        Per CLAUDE.md rule 6: pandas batch-layer only, never per-signal path.
Output: float Z-score, or None if baseline is insufficient or stdev is zero.

Point-in-time guard (CLAUDE.md rule 9 · architecture.md §rule 10):
    When `replay_ts` is supplied, the history is filtered to entries strictly
    before replay_ts BEFORE any window computation. "Strictly less than" is
    deliberate — an entry observed AT replay_ts is the article we are about
    to score and MUST NOT be part of its own baseline. Any replay that reads
    future data is a backtest contamination bug.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

import numpy as np
import pandas as pd

WINDOW_DAYS = 30


def compute_s_surprise(
    history: pd.Series,
    current_score: float,
    replay_ts: Optional[datetime] = None,
) -> Optional[float]:
    """
    Compute the Z-score of current_score against the rolling 30-day baseline.

    Args:
        history:       DatetimeIndex Series of past sentiment scores (batch layer).
        current_score: The newly arrived raw sentiment score to evaluate.
        replay_ts:     Optional point-in-time cutoff for backtest replays.
                       When set, history is filtered to entries strictly before
                       replay_ts. Production callers leave this None.

    Returns:
        float Z-score, or None if:
        - fewer than 2 observations in the (optionally filtered) 30-day window
        - standard deviation is zero or NaN (constant series)
    """
    if replay_ts is not None:
        # strictly less than — no future data (lookahead-bias prevention)
        history = history[history.index < replay_ts]

    if len(history) < 2:
        return None

    cutoff = history.index.max() - pd.Timedelta(days=WINDOW_DAYS)
    window = history[history.index >= cutoff]

    if len(window) < 2:
        return None

    mu = float(window.mean())
    sigma = float(window.std())

    if sigma == 0.0 or np.isnan(sigma):
        return None

    return (current_score - mu) / sigma
