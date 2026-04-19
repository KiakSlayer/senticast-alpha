"""
test_dedup.py — Cooldown dedup policy.

Covers the five cases from the /debugger spec:
    1. same-sign-within-window   → suppressed, shared cluster_id
    2. sign-flip-within-window   → new event, new cluster_id
    3. outside-window            → new event, new cluster_id
    4. crypto=900s               → BTC/ETH use the 900s cooldown
    5. VIX never dedupped        → cooldown_seconds('VIX') returns None
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

from features.dedup import cooldown_seconds, dedup_shocks  # noqa: E402


def _mk(asset: str, minutes_from_base: float, z: float) -> dict:
    base = datetime(2024, 1, 1, tzinfo=timezone.utc)
    return {
        "ts": (base + timedelta(minutes=minutes_from_base)).isoformat(),
        "asset_symbol": asset,
        "z_score": z,
        "shock_flag": True,
        "source_url": f"https://test/{asset}/{minutes_from_base}",
    }


# ── cooldown_seconds() policy ────────────────────────────────────────────


def test_cooldown_equities_1800():
    for sym in ("GM", "F", "STLA", "GLD", "SLV"):
        assert cooldown_seconds(sym) == 1800, sym


def test_cooldown_crypto_900():
    assert cooldown_seconds("BTC") == 900
    assert cooldown_seconds("ETH") == 900


def test_cooldown_vix_never_dedupped():
    assert cooldown_seconds("VIX") is None


# ── dedup_shocks() behaviour ─────────────────────────────────────────────


def test_same_sign_within_window_is_suppressed():
    rows = [
        _mk("GM", 0, 2.0),   # cluster head
        _mk("GM", 5, 2.5),   # inside 30-min, same sign → suppressed
        _mk("GM", 20, 3.0),  # still inside 30-min, same sign → suppressed
    ]
    out = dedup_shocks(rows)
    assert out[0]["suppressed_by_cooldown"] is False
    assert out[1]["suppressed_by_cooldown"] is True
    assert out[2]["suppressed_by_cooldown"] is True
    # All three share the head's cluster_id.
    assert out[0]["cluster_id"] == out[1]["cluster_id"] == out[2]["cluster_id"]


def test_sign_flip_within_window_starts_new_cluster():
    rows = [
        _mk("GM", 0, 2.0),    # up
        _mk("GM", 5, -2.5),   # down inside window → new cluster, not suppressed
    ]
    out = dedup_shocks(rows)
    assert out[0]["suppressed_by_cooldown"] is False
    assert out[1]["suppressed_by_cooldown"] is False
    assert out[0]["cluster_id"] != out[1]["cluster_id"]


def test_outside_window_starts_new_cluster():
    rows = [
        _mk("GM", 0, 2.0),
        # 1800s = 30 min exactly → at boundary counts as outside (>=)
        _mk("GM", 30, 2.1),
    ]
    out = dedup_shocks(rows)
    assert out[0]["suppressed_by_cooldown"] is False
    assert out[1]["suppressed_by_cooldown"] is False
    assert out[0]["cluster_id"] != out[1]["cluster_id"]


def test_crypto_uses_900s_cooldown():
    # 10 minutes = 600s — inside 900s crypto cooldown → suppressed
    rows_inside = [
        _mk("BTC", 0, 2.0),
        _mk("BTC", 10, 2.5),
    ]
    out_inside = dedup_shocks(rows_inside)
    assert out_inside[1]["suppressed_by_cooldown"] is True

    # 16 minutes = 960s — outside 900s crypto cooldown → new cluster
    rows_outside = [
        _mk("BTC", 0, 2.0),
        _mk("BTC", 16, 2.5),
    ]
    out_outside = dedup_shocks(rows_outside)
    assert out_outside[1]["suppressed_by_cooldown"] is False
    assert out_outside[0]["cluster_id"] != out_outside[1]["cluster_id"]


def test_vix_rows_never_suppressed():
    # VIX should never appear in the real shock stream (it's the regime
    # filter), but if it does, every row must pass through un-suppressed
    # so no genuine signal is silently dropped.
    rows = [
        _mk("VIX", 0, 2.0),
        _mk("VIX", 1, 2.1),
        _mk("VIX", 2, 2.2),
    ]
    out = dedup_shocks(rows)
    assert all(r["suppressed_by_cooldown"] is False for r in out)
    ids = {r["cluster_id"] for r in out}
    assert len(ids) == 3  # each its own cluster


def test_different_assets_are_independent():
    # GM shock and BTC shock at the same time must not share a cluster.
    rows = [
        _mk("GM", 0, 2.0),
        _mk("BTC", 0, 2.0),
        _mk("GM", 5, 2.1),   # suppressed under GM head
        _mk("BTC", 5, 2.1),  # suppressed under BTC head
    ]
    out = dedup_shocks(rows)
    # GM head and BTC head have distinct clusters.
    gm_head = next(r for r in out if r["asset_symbol"] == "GM" and not r["suppressed_by_cooldown"])
    btc_head = next(r for r in out if r["asset_symbol"] == "BTC" and not r["suppressed_by_cooldown"])
    assert gm_head["cluster_id"] != btc_head["cluster_id"]

    gm_rows = [r for r in out if r["asset_symbol"] == "GM"]
    btc_rows = [r for r in out if r["asset_symbol"] == "BTC"]
    assert gm_rows[1]["suppressed_by_cooldown"] is True
    assert btc_rows[1]["suppressed_by_cooldown"] is True


def test_dedup_is_order_preserving():
    # Input order is preserved in output even though internal sort is
    # by (asset, ts) — callers writing JSONL rely on this.
    rows = [
        _mk("BTC", 0, 2.0),
        _mk("GM", 0, 2.0),
        _mk("BTC", 1, 2.1),
        _mk("GM", 1, 2.1),
    ]
    out = dedup_shocks(rows)
    assert [r["asset_symbol"] for r in out] == ["BTC", "GM", "BTC", "GM"]


def test_idempotent_on_rerun():
    # Running twice on the same input yields the same suppression pattern.
    rows = [
        _mk("GM", 0, 2.0),
        _mk("GM", 5, 2.5),
        _mk("GM", 35, 3.0),
        _mk("BTC", 0, 2.0),
        _mk("BTC", 20, 2.5),
    ]
    first = dedup_shocks(rows)
    second = dedup_shocks(rows)
    assert [r["suppressed_by_cooldown"] for r in first] == [
        r["suppressed_by_cooldown"] for r in second
    ]
