"""
verify_benzinga_news.py — Go/no-go probe for the Benzinga Newsfeed v2 API.

Four probes to answer the committal questions before a multi-hour pull:

    1. Auth — does BENZINGA_API_KEY in .env authenticate?
    2. Depth — can we reach 2025-01-01 on the free tier?
    3. Crypto mapping — what ticker does Benzinga use for BTC / ETH?
    4. Volume — estimate 15-month corpus size for the 7-asset universe.

Endpoint: https://api.benzinga.com/api/v2/news
Free tier constraints (per their public docs): limited history, rate-
capped — we surface failures verbatim so the caller sees what the API
actually enforces on this key.

No writes. Purely a probe.

Usage:
    python scripts/verify_benzinga_news.py
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "backend"))

from config import get_settings  # noqa: E402

NEWS_URL = "https://api.benzinga.com/api/v2/news"

EQUITY_TICKERS = ["GM", "F", "STLA", "GLD", "SLV"]
CRYPTO_CANDIDATES = {
    "BTC": ["BTCUSD", "BTC/USD", "BTC"],
    "ETH": ["ETHUSD", "ETH/USD", "ETH"],
}


def _call(token: str, params: dict[str, Any]) -> tuple[int, Any]:
    """
    Benzinga v2 quirk: scalar `tickers=GM` silently returns empty; only
    the bracketed array form `tickers[]=GM` actually filters. We build
    the param list as tuples so callers can pass `tickers` in a dict and
    we convert to the bracketed form here.
    """
    param_list: list[tuple[str, Any]] = [("token", token)]
    for k, v in params.items():
        if k == "tickers":
            # Accept "GM" or ["GM","F"]; emit as repeated tickers[] entries
            vals = v if isinstance(v, (list, tuple)) else [v]
            for vv in vals:
                param_list.append(("tickers[]", vv))
        else:
            param_list.append((k, v))
    try:
        r = requests.get(
            NEWS_URL,
            headers={"accept": "application/json"},
            params=param_list,
            timeout=20,
        )
    except requests.RequestException as e:
        return 0, f"network error: {e!r}"
    ct = r.headers.get("content-type", "")
    if "json" in ct:
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, r.text[:400]
    return r.status_code, r.text[:400]


def _probe_auth(token: str) -> tuple[bool, str]:
    code, body = _call(
        token,
        {
            "tickers": "GM",
            "dateFrom": (datetime.now(timezone.utc) - timedelta(days=7))
            .strftime("%Y-%m-%d"),
            "pageSize": 1,
        },
    )
    if code == 200 and isinstance(body, list):
        return True, f"HTTP 200, {len(body)} article(s) returned"
    if code == 200 and isinstance(body, dict):
        # Sometimes wrapped
        n = len(body.get("news", body.get("data", [])))
        return True, f"HTTP 200 (dict), {n} article(s)"
    if code == 401:
        return False, "HTTP 401 — token rejected. Check BENZINGA_API_KEY in .env."
    if code == 403:
        return False, f"HTTP 403 — token present but forbidden. Body: {str(body)[:200]}"
    if code == 429:
        return False, f"HTTP 429 — rate limited immediately: {str(body)[:200]}"
    return False, f"HTTP {code}: {str(body)[:300]}"


def _probe_depth(token: str) -> tuple[bool, str]:
    code, body = _call(
        token,
        {
            "tickers": "GM",
            "dateFrom": "2025-01-01",
            "dateTo":   "2025-01-15",
            "pageSize": 5,
            "sort": "created:asc",
        },
    )
    if code != 200:
        return False, f"HTTP {code}: {str(body)[:300]}"
    items = body if isinstance(body, list) else body.get("news", [])
    if not items:
        return False, "2025-01 returned 0 articles for GM — free tier likely date-capped"
    first = items[0]
    ts = first.get("created") or first.get("updated") or "?"
    title = (first.get("title") or "")[:80]
    has_body = bool((first.get("body") or "").strip())
    return True, (
        f"earliest 2025-01 article: {ts} | title='{title}' | "
        f"body_present={has_body} | n_in_first_2wk={len(items)}"
    )


def _probe_crypto(token: str) -> dict[str, str]:
    out: dict[str, str] = {}
    start = (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%d")
    for asset, candidates in CRYPTO_CANDIDATES.items():
        winner = None
        for candidate in candidates:
            code, body = _call(
                token,
                {"tickers": candidate, "dateFrom": start, "pageSize": 3},
            )
            if code == 200:
                items = body if isinstance(body, list) else body.get("news", [])
                if items:
                    stocks = items[0].get("stocks") or []
                    tags = [s.get("name") for s in stocks]
                    winner = f"{candidate} — n={len(items)}, first stocks={tags[:3]}"
                    break
        out[asset] = winner or "NONE of the candidates returned articles"
    return out


def _probe_volume(token: str) -> dict[str, int]:
    out: dict[str, int] = {}
    start = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
    for sym in EQUITY_TICKERS:
        code, body = _call(token, {"tickers": sym, "dateFrom": start, "pageSize": 100})
        if code == 200:
            items = body if isinstance(body, list) else body.get("news", [])
            out[sym] = len(items)
        else:
            out[sym] = -1
    return out


def main() -> int:
    s = get_settings()
    token = s.benzinga_api_key
    if not token:
        print("BENZINGA_API_KEY missing from .env.")
        return 1

    print("=" * 70)
    print(" Benzinga Newsfeed v2 — verification probe")
    print("=" * 70)
    print(f" token: {token[:4]}... (len={len(token)})")

    print("\n[1/4] auth probe (GM, last 7d, pageSize=1)")
    ok, msg = _probe_auth(token)
    print(f"     {'PASS' if ok else 'FAIL'} — {msg}")
    if not ok:
        return 1

    print("\n[2/4] historical depth probe (GM, 2025-01-01 → 2025-01-15)")
    depth_ok, msg = _probe_depth(token)
    print(f"     {'PASS' if depth_ok else 'FAIL'} — {msg}")

    print("\n[3/4] crypto ticker probe (BTC, ETH)")
    crypto_map = _probe_crypto(token)
    crypto_ok = True
    for k, v in crypto_map.items():
        print(f"     {k}: {v}")
        if "NONE" in v:
            crypto_ok = False

    print("\n[4/4] 7-day volume per equity (proxy for 15-month corpus)")
    vol = _probe_volume(token)
    for sym, n in vol.items():
        tag = f"{n} articles in 7d (capped at 100/page)" if n >= 0 else "failed"
        print(f"     {sym}: {tag}")
    good = [n for n in vol.values() if n > 0]
    if good:
        avg_per_day = sum(good) / len(good) / 7
        # 2025-01-01 to 2026-03-31 = 455 days
        est_per_asset = avg_per_day * 455
        est_total = est_per_asset * 7
        # pagesize=100, 5 req/min free tier guess
        est_requests = est_total / 100
        est_minutes_5rpm = est_requests / 5
        print(
            f"     estimate: ~{int(est_per_asset):,} articles/asset over 15mo, "
            f"~{int(est_total):,} total, ~{int(est_requests):,} requests, "
            f"~{int(est_minutes_5rpm)} min at 5 req/min"
        )

    print("\n" + "=" * 70)
    verdict = depth_ok and crypto_ok
    print(f" VERDICT: {'GO' if verdict else 'PARTIAL — see failures above'}")
    print("=" * 70)
    return 0 if verdict else 2


if __name__ == "__main__":
    sys.exit(main())
