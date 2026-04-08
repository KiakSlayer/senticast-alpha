"""
decay.py — W_t time-decay for sentiment signals.

Formula (docs/architecture.md key formulas):
    W_t = S_surprise × exp(−λ × Δt_seconds)

Lambda values (project-calibrated — matches Phase 0 implementation):
    Equities: λ = 1/14400  (4h calibration window, produces exp(-1) ≈ 36.8% at T)
    Crypto:   λ = 1/7200   (2h calibration window, produces exp(-1) ≈ 36.8% at T)

Pure function — no DB calls, no external dependencies.
"""
from __future__ import annotations

import math
from enum import Enum


class AssetClass(str, Enum):
    EQUITY = "equity"
    CRYPTO = "crypto"


LAMBDA: dict[AssetClass, float] = {
    AssetClass.EQUITY: 1.0 / 14400.0,
    AssetClass.CRYPTO: 1.0 / 7200.0,
}


def compute_w_t(
    s_surprise: float,
    delta_seconds: float,
    asset_class: AssetClass,
) -> float:
    """
    Compute time-decayed signal weight W_t.

    Args:
        s_surprise:    Z-score from s_surprise.compute_s_surprise()
        delta_seconds: Seconds elapsed since signal was generated (t − t₀).
                       Pass 0.0 to get the undecayed signal.
        asset_class:   Determines the decay rate lambda.

    Returns:
        float W_t = s_surprise × exp(−λ × delta_seconds)
    """
    lam = LAMBDA[asset_class]
    return s_surprise * math.exp(-lam * delta_seconds)
