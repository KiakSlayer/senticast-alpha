"""
backtest/symbols.py — Canonical asset symbol → Polygon.io ticker mapping.

Used by price_fetch.py to translate internal asset identifiers to the
correct Polygon API ticker format. Crypto uses the "X:" prefix convention.
"""
from __future__ import annotations

POLYGON_MAP: dict[str, str] = {
    "GM":   "GM",
    "STLA": "STLA",
    "F":    "F",
    "GLD":  "GLD",
    "SLV":  "SLV",
    "SPY":  "SPY",
    "BTC":  "X:BTCUSD",
    "ETH":  "X:ETHUSD",
    "VIX":  "VIX",
}


def canonical_to_polygon(symbol: str) -> str:
    """Map canonical asset symbol to Polygon ticker.

    Raises ValueError on unknown symbol — add to POLYGON_MAP to extend.
    """
    if symbol not in POLYGON_MAP:
        raise ValueError(
            f"Unknown asset symbol: {symbol!r}. Add to POLYGON_MAP in symbols.py"
        )
    return POLYGON_MAP[symbol]
