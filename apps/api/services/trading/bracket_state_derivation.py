"""Derive per-bracket lifecycle state from trade_orders_keryx + trade_orders_ibkr.

Operator-approved 5th design decision 2026-05-13. The migration-145 schema
drops `trade_brackets.bracket_state` (and the per-leg `parent_status`,
`stop_status`, `tp_status` columns). Under the IBKR-truth model, per-bracket
state is no longer a stored column — it is *derived* from the join of:

    trade_orders_keryx (Keryx-side intent) on (bracket_id, order_role)
    trade_orders_ibkr  (broker-side state)  on (ibkr_order_id, status, filled)

This module is the single source of truth for the derivation. Every former
call site that branched on `bracket["bracket_state"]` now calls
`derive_bracket_state(bracket, intents, broker_orders)` and gets the same
canonical enum value back — without the column lying about reality (the
failure class where a stored bracket_state diverged from join-derived truth).

Vocabulary (matches the pre-migration values for downstream compatibility
during the transition):

    pending          — no entry intent or entry order not yet at broker
    awaiting_entry   — entry order live at broker, not yet filled
    open             — entry filled; SL/TP active (or pending placement)
    modifying        — any leg has a pending modify in flight
    closing          — exit-direct order in flight (Keryx-issued close)
    closed           — all legs terminal (filled or cancelled)
    cancelled        — entry terminal-cancelled before fill (no fills landed)
"""

from __future__ import annotations

from typing import Iterable, Literal, Optional, TypedDict
from uuid import UUID

from domain.types import BracketRow

BracketStateValue = Literal[
    "pending",
    "awaiting_entry",
    "open",
    "modifying",
    "closing",
    "closed",
    "cancelled",
]


# IBKR-side status vocabulary. Mirrors the broker constants used elsewhere
# in the codebase (see bracket_controller._ALIVE_STATUSES /
# _TERMINAL_STATUSES). Kept here as a stable contract so the derivation
# never disagrees with the controller's gating logic.
_ALIVE_BROKER_STATUSES: frozenset[str] = frozenset(
    {"Submitted", "PreSubmitted", "PendingSubmit", "ApiPending"}
)
_TERMINAL_BROKER_STATUSES: frozenset[str] = frozenset({"Cancelled", "ApiCancelled", "Inactive"})
_FILLED_BROKER_STATUS: str = "Filled"


class BracketIntent(TypedDict, total=False):
    """A row from trade_orders_keryx — Keryx-side intent for one bracket leg."""

    id: UUID
    bracket_id: UUID
    order_role: str  # 'entry' | 'stop_loss' | 'take_profit' | 'exit'
    ibkr_order_id: Optional[int]
    pending_since: Optional[object]  # timestamptz; truthy = modify in flight


class BrokerOrderState(TypedDict, total=False):
    """A row from trade_orders_ibkr (or the equivalent IBKRClient.get_order_status)."""

    ibkr_order_id: int
    status: str
    filled: float
    remaining: float


def derive_bracket_state(
    bracket: BracketRow,
    intents: Iterable[BracketIntent],
    broker_orders: dict[int, BrokerOrderState],
) -> BracketStateValue:
    """Compute the canonical per-bracket state from intent + broker rows.

    Args:
        bracket: the trade_brackets row (only needs `id` and the
            `ibkr_entry/stop/tp_order_id` columns for fast-path checks).
        intents: trade_orders_keryx rows for this bracket. The caller
            usually pre-filters to `bracket_id == bracket["id"]`.
        broker_orders: lookup of `ibkr_order_id -> broker-side state`.
            Source is normally `IBKRClient.get_open_orders()` plus
            `trade_orders_ibkr` rows for completed/terminal orders the
            broker no longer reports.

    Returns:
        One of the seven canonical state strings (see module docstring).

    Decision order matches the priority each former call site applied:
        1. Any intent has `pending_since` → 'modifying' (a modify is in
           flight; gating logic must wait it out before drift checks).
        2. There is an `exit` (Keryx-issued direct close) leg, not
           terminal → 'closing'.
        3. No entry intent or no broker state → 'pending' (pre-placement).
        4. Entry broker status terminal but no fill → 'cancelled'.
        5. Entry alive at broker, not yet filled → 'awaiting_entry'.
        6. Entry filled; any SL/TP still alive → 'open'.
        7. Entry filled and all exit legs terminal → 'closed'.

    The function is intentionally pure — passing the dicts in keeps it
    cheap to call inside hot paths (e.g., the price-tick exit gates) and
    trivial to unit-test against synthetic inputs.
    """
    intents_list = list(intents)
    if not intents_list:
        return "pending"

    # 1. Any leg with a pending modify takes precedence — drift checks must
    #    wait, and the bracket controller's queue serializes these.
    if any(i.get("pending_since") for i in intents_list):
        return "modifying"

    by_role: dict[str, BracketIntent] = {}
    for intent in intents_list:
        role = intent.get("order_role")
        if role:
            by_role[role] = intent

    # 2. Direct-close (exit) leg presence and state.
    exit_intent = by_role.get("exit")
    if exit_intent is not None:
        broker = _broker_for(exit_intent, broker_orders)
        if broker is None or broker.get("status") not in _TERMINAL_BROKER_STATUSES | {
            _FILLED_BROKER_STATUS
        }:
            return "closing"

    # 3. Pre-placement: no entry intent or no broker state yet.
    entry_intent = by_role.get("entry")
    if entry_intent is None:
        return "pending"
    entry_broker = _broker_for(entry_intent, broker_orders)
    if entry_broker is None:
        return "pending"

    entry_status = entry_broker.get("status", "")
    entry_filled = float(entry_broker.get("filled", 0) or 0)

    # 4. Entry terminal (Cancelled/Inactive) with zero fill → cancelled.
    if entry_status in _TERMINAL_BROKER_STATUSES and entry_filled <= 0:
        return "cancelled"

    # 5. Entry alive but not yet filled.
    if entry_status in _ALIVE_BROKER_STATUSES and entry_filled <= 0:
        return "awaiting_entry"

    # 6/7. Entry filled (either fully filled, or partial with TP/SL armed):
    #      check SL/TP state to decide open vs closed.
    sl = by_role.get("stop_loss")
    tp = by_role.get("take_profit")

    sl_broker = _broker_for(sl, broker_orders) if sl else None
    tp_broker = _broker_for(tp, broker_orders) if tp else None

    sl_alive = sl_broker is not None and sl_broker.get("status") in _ALIVE_BROKER_STATUSES
    tp_alive = tp_broker is not None and tp_broker.get("status") in _ALIVE_BROKER_STATUSES

    if sl_alive or tp_alive:
        return "open"

    # Neither SL nor TP alive: either both terminal (closed) or both
    # missing-at-broker (we know entry filled, so the IBKR primitive
    # auto-cancelled the loser when the winner filled — still closed).
    return "closed"


def _broker_for(
    intent: Optional[BracketIntent],
    broker_orders: dict[int, BrokerOrderState],
) -> Optional[BrokerOrderState]:
    """Resolve the broker-side row for an intent, if its order id is bound."""
    if intent is None:
        return None
    oid = intent.get("ibkr_order_id")
    if oid is None:
        return None
    return broker_orders.get(int(oid))
