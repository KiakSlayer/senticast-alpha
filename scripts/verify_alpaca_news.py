"""
verify_alpaca_news.py — Go/no-go probe for the Alpaca News API.

Runs three cheap calls to answer the four things we need to know before
committing to a full backfill:

  1. Do the keys in .env authenticate?               (sanity)
  2. Does the archive reach 2023-01-01?              (historical depth)
  3. What ticker does Alpaca use for BTC and ETH?    (mapping)
  4. How many articles/day/asset roughly?            (corpus sizing)

If all four are green → proceed with scripts/fetch_alpaca_news.py
(next commit). If any red → surface the specific failure so we don't
waste ~50 min on a broken pull.

No data is written. No Mongo writes. Purely a probe.

Usage:
    python scripts/verify_alpaca_news.py
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import requests

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "backend"))

from config import get_settings  # noqa: E402

NEWS_URL = "https://data.alpaca.markets/v1beta1/news"

# Assets from the backtest universe. Equity tickers map 1:1. Crypto we
# probe under both naked ("BTC") and dash-suffixed ("BTCUSD") forms so
# the script can report which one Alpaca accepts.
EQUITY_TICKERS = ["GM", "F", "STLA", "GLD", "SLV"]
CRYPTO_CANDIDATES = {
    "BTC": ["BTCUSD", "BTC/USD", "BTC"],
    "ETH": ["ETHUSD", "ETH/USD", "ETH"],
}


def _headers(settings) -> dict[str, str]:
    return {
        "APCA-API-KEY-ID": settings.alpaca_key_id,
        "APCA-API-SECRET-KEY": settings.alpaca_secret_key,
        "Accept": "application/json",
    }


def _call(headers: dict[str, str], params: dict[str, Any]) -> tuple[int, dict | str]:
    try:
        r = requests.get(NEWS_URL, headers=headers, params=params, timeout=15)
    except requests.RequestException as e:
        return 0, f"network error: {e!r}"
    if r.headers.get("content-type", "").startswith("application/json"):
        return r.status_code, r.json()
    return r.status_code, r.text[:400]


def _probe_auth(headers) -> tuple[bool, str]:
    """Call 1: 1 recent article for GM. Confirms keys + basic reachability."""
    code, body = _call(
        headers,
        {
            "symbols": "GM",
            "start": (datetime.now(timezone.utc) - timedelta(days=7)).isoformat(),
            "limit": 1,
        },
    )
    if code == 200 and isinstance(body, dict):
        n = len(body.get("news", []))
        return True, f"HTTP 200, {n} article(s) returned"
    if code == 403:
        return False, f"HTTP 403 — keys rejected. Check .env ALPACA_KEY_ID/SECRET."
    if code == 401:
        return False, f"HTTP 401 — auth header format wrong."
    return False, f"HTTP {code}: {str(body)[:200]}"


def _probe_depth(headers) -> tuple[bool, str]:
    """Call 2: 1 article from 2023-01 for GM. Confirms archive reaches our start."""
    code, body = _call(
        headers,
        {
            "symbols": "GM",
            "start": "2023-01-01T00:00:00Z",
            "end":   "2023-01-15T00:00:00Z",
            "limit": 5,
            "sort":  "ASC",
        },
    )
    if code != 200 or not isinstance(body, dict):
        return False, f"HTTP {code}: {str(body)[:200]}"
    items = body.get("news", [])
    if not items:
        return False, "archive returned no articles for GM in 2023-01 — depth insufficient"
    ts = items[0].get("created_at") or items[0].get("updated_at") or "?"
    return True, f"earliest 2023-01 article: {ts} (n={len(items)} in first 2 weeks)"


def _probe_crypto(headers) -> dict[str, str]:
    """Call 3+: try each crypto ticker candidate, report which one works."""
    out: dict[str, str] = {}
    for asset, candidates in CRYPTO_CANDIDATES.items():
        picked = None
        for candidate in candidates:
            code, body = _call(
                headers,
                {
                    "symbols": candidate,
                    "start": (datetime.now(timezone.utc) - timedelta(days=7)).isoformat(),
                    "limit": 3,
                },
            )
            if code == 200 and isinstance(body, dict) and body.get("news"):
                # Verify the returned article actually carries this symbol.
                first = body["news"][0]
                tagged = first.get("symbols") or []
                hit = any(candidate in s or s in candidate for s in tagged)
                picked = f"{candidate} — OK, n={len(body['news'])}, tags={tagged[:3]}"
                if hit:
                    picked = f"{candidate} (matches tag)"
                break
            out[f"{asset}:{candidate}:raw"] = f"HTTP {code}, body={str(body)[:80]}"
        out[asset] = picked or "NONE of the candidates returned articles"
    return out


def _probe_volume(headers) -> dict[str, int]:
    """
    Call 4: 7-day article count per equity. Gives a rough estimate of
    corpus size for the full 3-year pull.
    """
    out: dict[str, int] = {}
    start = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    for sym in EQUITY_TICKERS:
        code, body = _call(headers, {"symbols": sym, "start": start, "limit": 50})
        if code == 200 and isinstance(body, dict):
            out[sym] = len(body.get("news", []))
        else:
            out[sym] = -1  # sentinel: failed
    return out


def main() -> int:
    settings = get_settings()
    if not settings.alpaca_key_id or not settings.alpaca_secret_key:
        print(
            "❌ ALPACA_KEY_ID / ALPACA_SECRET_KEY missing from .env.\n"
            "   Add them to C:\\Users\\TUWADON\\Documents\\A WORK\\senticast-alpha\\.env,\n"
            "   then re-run this script."
        )
        return 1

    headers = _headers(settings)

    print("=" * 70)
    print(" Alpaca News API — verification probe")
    print("=" * 70)

    # 1. Auth
    print("\n[1/4] auth probe (GM, last 7d, limit=1)")
    ok, msg = _probe_auth(headers)
    print(f"     {'PASS' if ok else 'FAIL'} — {msg}")
    if not ok:
        return 1

    # 2. Depth
    print("\n[2/4] historical depth probe (GM, 2023-01-01 → 2023-01-15)")
    ok, msg = _probe_depth(headers)
    print(f"     {'PASS' if ok else 'FAIL'} — {msg}")
    depth_ok = ok

    # 3. Crypto mapping
    print("\n[3/4] crypto ticker probe (BTC, ETH)")
    crypto_map = _probe_crypto(headers)
    crypto_ok = True
    for k, v in crypto_map.items():
        if k in ("BTC", "ETH"):
            print(f"     {k}: {v}")
            if "NONE" in v:
                crypto_ok = False

    # 4. Volume estimate
    print("\n[4/4] 7-day volume per equity (proxies 3-year corpus size)")
    vol = _probe_volume(headers)
    for sym, n in vol.items():
        n_str = f"{n} articles in 7d" if n >= 0 else "failed"
        print(f"     {sym}: {n_str}")
    # Extrapolate total: 7 assets × (avg/day) × 365 × 3
    good_vols = [n for n in vol.values() if n > 0]
    if good_vols:
        avg_7d = sum(good_vols) / len(good_vols)
        est_3y_per_asset = (avg_7d / 7) * 365 * 3
        est_total = est_3y_per_asset * 7  # 7 assets incl crypto
        # 50 articles/page → requests needed
        est_requests = est_total / 50
        # 200 req/min free tier → minutes
        est_minutes = est_requests / 200
        print(
            f"     estimate: ~{int(est_3y_per_asset):,} articles/asset over 3yr, "
            f"~{int(est_total):,} total, ~{int(est_minutes)} min to pull"
        )

    # Go/no-go
    print("\n" + "=" * 70)
    all_green = depth_ok and crypto_ok
    print(f" VERDICT: {'GO — proceed with fetch_alpaca_news.py' if all_green else 'NO-GO — see failures above'}")
    print("=" * 70)
    return 0 if all_green else 1


if __name__ == "__main__":
    sys.exit(main())
