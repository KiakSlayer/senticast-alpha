"""
dedup.py — Cooldown-based shock deduplication.

Problem: the replay pipeline fires a bar-level shock for every GDELT
article whose |Z| > threshold. A single news spike typically produces
dozens of near-duplicate articles in the same 15-min window, so the
fired_shocks stream reports ~1 fire per article rather than ~1 fire
per real event.

Policy (single source of truth for both live shock_detector and the
backtest replay):

    cooldown_seconds(asset):
        BTC, ETH            → 900   (15 min — crypto moves faster)
        GM, F, STLA,
        GLD, SLV            → 1800  (30 min — equity/metals cadence)
        VIX                 → None  (never a shock target; regime filter only)
        anything else       → 1800  (default conservative)

    For each shock in chronological order, per asset:
        - If no prior non-suppressed shock OR (t - t_prev) >= cooldown
            → new event, new cluster_id
        - Elif direction == prior direction
            → suppressed_by_cooldown=True, reuse prior cluster_id
        - Elif direction flipped
            → new event, new cluster_id (genuine reversal)

This matches the user spec in /debugger: same-sign-within-window
suppressed + clustered, sign-flip creates a new event, outside-window
starts a new cluster. VIX is explicitly never deduped because VIX is
regime-filter only and MUST not appear as a shock target.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional
from uuid import UUID, uuid4

# ── Cooldown policy ──────────────────────────────────────────────────────

_CRYPTO_COOLDOWN_S: int = 900
_EQUITY_COOLDOWN_S: int = 1800

_CRYPTO_ASSETS: frozenset[str] = frozenset({"BTC", "ETH", "SOL"})
_EQUITY_ASSETS: frozenset[str] = frozenset(
    {"GM", "F", "STLA", "GLD", "SLV", "TSLA", "SPY"}
)


def cooldown_seconds(symbol: str) -> Optional[int]:
    """
    Return the cooldown window in seconds for `symbol`, or None if the
    symbol must never be deduped (VIX).

    Unknown symbols default to the equity cooldown (1800s) rather than
    falling through to "no cooldown" — safer default for the backtest.
    """
    if symbol == "VIX":
        return None
    if symbol in _CRYPTO_ASSETS:
        return _CRYPTO_COOLDOWN_S
    if symbol in _EQUITY_ASSETS:
        return _EQUITY_COOLDOWN_S
    return _EQUITY_COOLDOWN_S


# ── Pure in-memory dedup (used by scripts/redup_backfill.py) ────────────


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _parse_ts(value) -> datetime:
    if isinstance(value, datetime):
        return _ensure_utc(value)
    return _ensure_utc(datetime.fromisoformat(str(value)))


def _direction_from_row(row: dict) -> str:
    d = row.get("direction")
    if d in ("up", "down"):
        return d
    z = row.get("z_score") or 0.0
    return "up" if float(z) > 0 else "down"


def dedup_shocks(shocks: list[dict]) -> list[dict]:
    """
    Annotate each row with:
        - suppressed_by_cooldown: bool
        - cluster_id:             str (UUID4 hex)

    Input rows are returned as NEW dicts (original list is not mutated in
    place beyond the shallow copy) in the same chronological order they
    were given. Rows are grouped by asset for cooldown comparison; VIX
    rows pass through un-annotated-suppressed (always new cluster).

    The function is deterministic for fixed input: it uses per-row
    cluster_ids derived from uuid4() so two runs produce different IDs,
    but WITHIN one run every suppressed row correctly points at the
    cluster-head's id.
    """
    # Sort stable-ish: by (asset_symbol, ts). We restore original order at
    # the end so callers writing JSONL preserve file layout.
    indexed = list(enumerate(shocks))
    indexed.sort(
        key=lambda pair: (
            pair[1].get("asset_symbol", ""),
            _parse_ts(pair[1].get("ts") or pair[1].get("timestamp")),
        )
    )

    # Per-asset state: (last_non_suppressed_ts, last_direction, cluster_id)
    last: dict[str, tuple[datetime, str, str]] = {}

    annotated: list[tuple[int, dict]] = []
    for orig_idx, raw in indexed:
        row = dict(raw)  # shallow copy — preserve input
        asset = row.get("asset_symbol") or row.get("asset") or ""
        ts = _parse_ts(row.get("ts") or row.get("timestamp"))
        direction = _direction_from_row(row)

        cd = cooldown_seconds(asset)
        if cd is None:
            # VIX or other never-deduped asset: every row is its own cluster.
            row["suppressed_by_cooldown"] = False
            row["cluster_id"] = uuid4().hex
            annotated.append((orig_idx, row))
            continue

        prev = last.get(asset)
        if prev is None or (ts - prev[0]).total_seconds() >= cd:
            new_cid = uuid4().hex
            row["suppressed_by_cooldown"] = False
            row["cluster_id"] = new_cid
            last[asset] = (ts, direction, new_cid)
        else:
            prev_ts, prev_dir, prev_cid = prev
            if direction == prev_dir:
                row["suppressed_by_cooldown"] = True
                row["cluster_id"] = prev_cid
                # Do NOT advance last[asset] — cooldown is measured from
                # the cluster head, not the suppressed tail. This matches
                # the spec: "check most-recent shock for same asset
                # within cooldown; same direction → suppress".
            else:
                # Genuine sign flip inside the cooldown window — treat as
                # new event and reset the cooldown clock.
                new_cid = uuid4().hex
                row["suppressed_by_cooldown"] = False
                row["cluster_id"] = new_cid
                last[asset] = (ts, direction, new_cid)

        annotated.append((orig_idx, row))

    # Restore original input order.
    annotated.sort(key=lambda pair: pair[0])
    return [row for _, row in annotated]


# ── Live-path helper (shock_detector integration) ───────────────────────


async def check_cooldown(
    *, asset_symbol: str, timestamp: datetime, direction: str, pool
) -> tuple[bool, Optional[UUID]]:
    """
    Return (suppressed, cluster_id_to_reuse) for a live shock insert.

    Queries the most recent non-suppressed shock for this asset and
    applies the same policy as `dedup_shocks`:

      - no prior or outside window         → (False, None)   → new cluster
      - inside window, same direction      → (True,  cid)    → suppress + reuse
      - inside window, direction flipped   → (False, None)   → new cluster

    VIX is never shock-eligible; callers should not invoke this for VIX.
    """
    cd = cooldown_seconds(asset_symbol)
    if cd is None:
        return False, None

    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)

    row = await pool.fetchrow(
        """
        SELECT timestamp, direction, cluster_id
        FROM shock_events
        WHERE asset_symbol = $1
          AND suppressed_by_cooldown = FALSE
        ORDER BY timestamp DESC
        LIMIT 1
        """,
        asset_symbol,
    )
    if row is None:
        return False, None

    delta = (timestamp - row["timestamp"]).total_seconds()
    if delta >= cd:
        return False, None

    if row["direction"] == direction:
        return True, row["cluster_id"]

    return False, None
