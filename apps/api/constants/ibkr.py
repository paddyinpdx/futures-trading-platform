"""IBKR-side numeric tolerances and helpers shared across services.

These live here (rather than on any one service) because reconciliation,
execution, and bracket-modify confirmation paths all compare broker
prices against intent and need to agree on the threshold and role→field
mapping.
"""

from typing import Optional

# Orders are tick-rounded on placement; sub-tick diffs are float jitter,
# not real drift.
DRIFT_TOLERANCE = 0.005

# IBKR order statuses where the order has no remaining qty and won't fill
# again. Source of truth for "terminal at the broker" across Python and SQL
# callers — duplicate string-literal sets had drifted to 5+ locations.
# When this set changes (e.g. a transient status graduates to terminal),
# update here once.
IBKR_TERMINAL_ORDER_STATUSES: frozenset[str] = frozenset(
    {"Filled", "Cancelled", "ApiCancelled", "Inactive"}
)

# SQL ARRAY literal form, sorted for stable plan caching. Use directly in
# query strings — never bound as a parameter, since the set is closed and
# the values are not user input.
IBKR_TERMINAL_ORDER_STATUSES_SQL = (
    "ARRAY[" + ",".join(f"'{s}'" for s in sorted(IBKR_TERMINAL_ORDER_STATUSES)) + "]"
)

# Settle window after a modify_order acknowledgment before reading the
# broker-side projection. ib_async updates its local trade cache from
# IB API messages that arrive a beat after the synchronous modify ack;
# 200ms is empirically enough headroom in the TWS suite (per
# test_modify_stop_price_only_updates_all_bracket_sls) without being
# operator-perceptible.
MODIFY_SETTLE_DELAY_S = 0.2

# Ceiling on a single reqOpenOrders round-trip. The broker query has no
# native timeout — when IBKR is slow to answer (routinely right after a
# burst of order activity, e.g. the modify we just sent), an un-bounded
# await hangs the caller. This is fatal on the modify path: the
# synchronous broker-truth confirm (_confirm_modify_against_broker) runs
# inside request_modify's MODIFY_TOTAL_TIMEOUT_MS budget, so a hung
# reqOpenOrders turns an already-submitted modify into an operator-facing
# 504 and wedges the per-trade modify worker (prod trade 9726d926,
# 2026-06-08). The confirm is best-effort — on timeout the leg stays
# pending and the reconciler retries — so bounding it well under the 5s
# request budget is strictly safe. Must stay < MODIFY_TOTAL_TIMEOUT_MS
# minus MODIFY_SETTLE_DELAY_S.
OPEN_ORDERS_QUERY_TIMEOUT_S = 2.0

# Per-instrument slippage threshold for the entry-fill reconciler.
# Slippage at or below the threshold auto-corrects silently; above the
# threshold still auto-corrects (the fill happened, can't be undone) but
# fires a Pushover alert so the operator can decide whether to flatten.
# Calibrated for normal slippage tolerances on liquid futures.
ENTRY_SLIPPAGE_THRESHOLD_BY_TICKER: dict[str, float] = {
    "MES": 5.0,
    "MNQ": 15.0,
}


def entry_slippage_threshold_for_ticker(ticker: str) -> float:
    """Lookup threshold; falls back to MES if ticker not registered."""
    return ENTRY_SLIPPAGE_THRESHOLD_BY_TICKER.get(ticker, ENTRY_SLIPPAGE_THRESHOLD_BY_TICKER["MES"])


def broker_price_for_role(
    role: Optional[str],
    *,
    aux: Optional[float],
    limit: Optional[float],
) -> Optional[float]:
    """Which IBKR price field carries a Keryx leg's intent.

    stop_loss legs ride STP orders (aux); entry / take_profit / exit are
    LMT or MKT (limit). Returns None for unknown roles or when the
    relevant field isn't present on the broker projection.
    """
    if role == "stop_loss":
        return aux
    if role in ("entry", "take_profit", "exit"):
        return limit
    return None
