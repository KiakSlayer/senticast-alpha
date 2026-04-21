"""
backtest/entities.py — asset → entity name map and event shorthand presets.

Hard-coded for the Phase 1 asset universe. A persisted alias resolver
(ADR TBD for Phase 1.1) will replace this at the next sprint.

RULE: sentiment extracted relative to named entity only — never ticker
symbol broadly. (CLAUDE.md rule 1) The entity_filter.filter_for_entity()
call uses this map to check text for the entity name before FinBERT runs.
"""
from __future__ import annotations

# ── Asset → entity name map ──────────────────────────────────────────────

ASSET_TO_ENTITY: dict[str, str] = {
    # Equities — CEO name (Phase 0 G1 gate assets first)
    "GM":   "Mary Barra",
    "F":    "Jim Farley",
    "STLA": "Carlos Tavares",
    "TSLA": "Elon Musk",
    "MSFT": "Satya Nadella",
    "AAPL": "Tim Cook",
    "AMZN": "Andy Jassy",
    "GOOGL": "Sundar Pichai",
    "META":  "Mark Zuckerberg",
    "NVDA":  "Jensen Huang",
    "MSTR":  "Michael Saylor",
    # Crypto — asset name itself is the entity for NER purposes
    "BTC":  "Bitcoin",
    "ETH":  "Ethereum",
    "SOL":  "Solana",
    # Metals + macro — asset display name
    "Gold":   "Gold",
    "Silver": "Silver",
    "GLD":    "Gold",
    "SLV":    "Silver",
    "SPY":    "S&P 500",
    "VIX":    "VIX",
}


# ── Event shorthand presets (used by --event CLI flag) ───────────────────

# Dates are inclusive UTC YYYY-MM-DD strings. Asset lists are seeded with
# the most obvious market for each event. The user can still override via
# explicit --assets even when --event is set.
EVENT_SHORTHAND: dict[str, dict] = {
    "svb": {
        "assets": ["SPY", "F", "GM"],
        "from":   "2023-03-08",
        "to":     "2023-03-17",
    },
    "gm_earnings": {
        "assets": ["GM"],
        "from":   "2024-04-20",
        "to":     "2024-05-05",
    },
    "btc_ath": {
        "assets": ["BTC"],
        "from":   "2024-03-10",
        "to":     "2024-03-18",
    },
    "flash_crash": {
        "assets": ["BTC"],
        "from":   "2024-08-01",
        "to":     "2024-08-10",
    },
}


# ── Benchmark selection by asset class ───────────────────────────────────

# BTC uses ETH as benchmark (can't use itself). Other crypto uses BTC.
# Everything else (equity, metals ETFs, macro) uses SPY.
def benchmark_for(asset_symbol: str, asset_class: str) -> str:
    """
    Return the benchmark ticker for CAR beta estimation.

    Rules (D4 in the plan file):
        BTC           → ETH
        crypto (non-BTC) → BTC
        equity / metals / macro → SPY
    """
    if asset_symbol == "BTC":
        return "ETH"
    if asset_class == "crypto":
        return "BTC"
    return "SPY"
