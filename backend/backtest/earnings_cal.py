"""
backtest/earnings_cal.py — Earnings date calendar for backtest contamination filtering.

Fetches quarterly earnings dates for the equity universe and provides a single
helper to check whether a given event date falls within an earnings blackout window.

Crypto assets (BTC, ETH) and commodity proxies (GLD, SLV) have no earnings —
is_earnings_blackout() returns False immediately for those.

Cache: data/entity/earnings_dates.json  (refreshed if > 7 days old)

Usage:
    from backtest.earnings_cal import is_earnings_blackout

    if is_earnings_blackout("F", "2024-07-16", window_days=7):
        # skip this event — earnings within 7-day window

# yfinance: backtesting only. Replace with Polygon.io for production.
"""
from __future__ import annotations

import json
import logging
import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

logger = logging.getLogger("backtest.earnings_cal")

# Assets that have quarterly earnings reports
EQUITY_ASSETS = {"GM", "F", "STLA"}
# Assets with no earnings — blackout never applies
NO_EARNINGS_ASSETS = {"BTC", "ETH", "GLD", "SLV"}

# Hardcoded 2023–2026 quarterly earnings dates as a reliable fallback.
# Used when yfinance fails (e.g., lxml not installed) or returns partial data.
# GM + F dates sourced from yfinance (verified 2026-04-21).
# STLA historical dates sourced from public filings / investor relations pages;
# STLA 2025+ actuals not present here because yfinance doesn't return them
# and this fallback refuses to guess. See load_calendar merge logic.
_FALLBACK_DATES: dict[str, list[str]] = {
    "GM": [
        "2023-01-31", "2023-04-25", "2023-07-25", "2023-10-24",
        "2024-01-30", "2024-04-23", "2024-07-23", "2024-10-22",
        "2025-01-28", "2025-04-29", "2025-07-22", "2025-10-21",
        "2026-01-27",
    ],
    "F": [
        "2023-02-02", "2023-05-02", "2023-07-27", "2023-10-26",
        "2024-02-06", "2024-04-24", "2024-07-24", "2024-10-28",
        "2025-02-05", "2025-05-05", "2025-07-30", "2025-10-23",
        "2026-02-10",
    ],
    "STLA": [
        "2023-02-23", "2023-07-27", "2023-10-26",
        "2024-02-15", "2024-04-30", "2024-07-31", "2024-10-30",
        "2025-02-26",
        # 2025+ sourced from stellantis.com investor press releases
        # (H1 2025 announcement; 2026 corporate calendar).
        # STLA was semi-annual through 2025; transitions to quarterly
        # with Q1 2026 results on 2026-04-30.
        "2025-07-29",  # H1 2025 Results
        "2026-02-06",  # Preliminary Financial Results H2 2025
        "2026-02-26",  # Full Year 2025 Results (management call)
        "2026-04-30",  # Q1 2026 Results (first quarterly)
    ],
}

CACHE_PATH = Path("data/entity/earnings_dates.json")
CACHE_MAX_AGE_DAYS = 7

# In-memory store after first load
_calendar: dict[str, list[str]] | None = None


def _fetch_from_yfinance(assets: list[str]) -> dict[str, list[str]]:
    """Fetch earnings dates via yfinance for the given equity assets."""
    import yfinance as yf  # yfinance: backtesting only. Replace with Polygon.io for production.
    import pandas as pd

    result: dict[str, list[str]] = {}
    for asset in assets:
        try:
            ticker = yf.Ticker(asset)
            df = ticker.get_earnings_dates(limit=40)
            if df is None or df.empty:
                logger.warning("no earnings dates for %s", asset)
                result[asset] = []
                continue
            dates = []
            for idx in df.index:
                try:
                    d = pd.Timestamp(idx).date()
                    dates.append(str(d))
                except Exception:
                    pass
            result[asset] = sorted(set(dates))
            logger.info("fetched %d earnings dates for %s", len(result[asset]), asset)
        except Exception as exc:
            logger.warning("earnings fetch failed for %s: %s", asset, exc)
            result[asset] = []
    return result


def _cache_is_fresh() -> bool:
    if not CACHE_PATH.exists():
        return False
    mtime = datetime.fromtimestamp(CACHE_PATH.stat().st_mtime)
    return (datetime.now() - mtime).days < CACHE_MAX_AGE_DAYS


def load_calendar(force_refresh: bool = False) -> dict[str, list[str]]:
    """Load earnings calendar, using cache when fresh."""
    global _calendar
    if _calendar is not None and not force_refresh:
        return _calendar

    if not force_refresh and _cache_is_fresh():
        try:
            _calendar = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
            logger.info("loaded earnings calendar from cache (%s)", CACHE_PATH)
            return _calendar
        except Exception as exc:
            logger.warning("cache read failed: %s — re-fetching", exc)

    try:
        import pandas as pd  # noqa: F401 — needed inside _fetch_from_yfinance
    except ImportError:
        logger.error("pandas not available — returning empty calendar")
        _calendar = {a: [] for a in EQUITY_ASSETS}
        return _calendar

    logger.info("fetching earnings dates from yfinance for %s", sorted(EQUITY_ASSETS))
    calendar = _fetch_from_yfinance(sorted(EQUITY_ASSETS))

    # Union yfinance results with the hardcoded fallback rather than
    # replace-on-empty. yfinance coverage of STLA (European issuer,
    # semi-annual reports) is sparse and often returns only a future
    # estimate — replacing would wipe historical dates. Union preserves
    # the fallback while picking up any fresh dates yfinance provides.
    for asset in sorted(EQUITY_ASSETS):
        yf_dates = set(calendar.get(asset, []))
        fallback_dates = set(_FALLBACK_DATES.get(asset, []))
        merged = sorted(yf_dates | fallback_dates)
        if not yf_dates:
            logger.warning(
                "yfinance returned no dates for %s — using hardcoded fallback only",
                asset,
            )
        elif not yf_dates <= fallback_dates and not fallback_dates <= yf_dates:
            logger.info(
                "merged %d yfinance + %d fallback dates for %s → %d unique",
                len(yf_dates), len(fallback_dates), asset, len(merged),
            )
        calendar[asset] = merged

    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    CACHE_PATH.write_text(json.dumps(calendar, indent=2), encoding="utf-8")
    logger.info("earnings calendar cached to %s", CACHE_PATH)

    _calendar = calendar
    return _calendar


def is_earnings_blackout(
    asset: str,
    event_date: str | date,
    window_days: int = 5,
) -> bool:
    """
    Return True if event_date is within window_days of any earnings date for asset.

    Crypto and commodity assets always return False (no earnings).
    window_days=0 disables the filter (always returns False).
    """
    if window_days <= 0:
        return False
    if asset in NO_EARNINGS_ASSETS:
        return False
    if asset not in EQUITY_ASSETS:
        return False

    if isinstance(event_date, str):
        try:
            event_date = date.fromisoformat(event_date[:10])
        except ValueError:
            return False

    calendar = load_calendar()
    earnings_dates = calendar.get(asset, [])
    delta = timedelta(days=window_days)

    for ed_str in earnings_dates:
        try:
            ed = date.fromisoformat(ed_str)
        except ValueError:
            continue
        if abs((event_date - ed).days) <= window_days:
            return True
    return False


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cal = load_calendar(force_refresh=True)
    for asset, dates in cal.items():
        print(f"{asset}: {dates}")


if __name__ == "__main__":
    main()
