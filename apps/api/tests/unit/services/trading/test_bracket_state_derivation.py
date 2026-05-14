"""Pure-function unit tests for `derive_bracket_state`.

Post-migration 145 the per-bracket lifecycle moved off `trade_brackets.bracket_state`
(stored) onto a derivation over `trade_orders_keryx` (intent) joined to broker
truth (`trade_orders_ibkr` rows or live `IBKRClient.get_order_status` results).
The function is intentionally pure so it can be unit-tested against synthetic
inputs without a database; this file is the contract.

The seven canonical state values mirror the pre-migration vocabulary so
downstream callers transitioned without renaming:

    pending          — no entry intent or entry order not yet at broker
    awaiting_entry   — entry order live at broker, not yet filled
    open             — entry filled; SL or TP still alive at broker
    modifying        — any intent row has `pending_since` set (modify in flight)
    closing          — a Keryx-issued direct-close (`order_role='exit'`) leg is alive
    closed           — entry filled and every exit leg is terminal at broker
    cancelled        — entry order terminal-cancelled before any fill landed

The decision-order priorities (modifying > closing > pending > cancelled >
awaiting_entry > open > closed) are pinned by the tests below.
"""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID, uuid4

import pytest

from domain.types import BracketRow
from services.trading.bracket_state_derivation import (
    BracketIntent,
    BrokerOrderState,
    derive_bracket_state,
)


# =============================================================================
# Helpers
# =============================================================================


def _bracket(
    *,
    bracket_id: UUID | None = None,
    tp_rank: int = 1,
    quantity: int = 1,
    entry_oid: int | None = 100,
    stop_oid: int | None = 200,
    tp_oid: int | None = 300,
) -> BracketRow:
    """Build a minimal BracketRow. The derivation only reads `id` for diagnostics."""
    return {
        "id": bracket_id or uuid4(),
        "trade_id": uuid4(),
        "tp_rank": tp_rank,
        "quantity": quantity,
        "ibkr_entry_order_id": entry_oid,
        "ibkr_stop_order_id": stop_oid,
        "ibkr_tp_order_id": tp_oid,
        "created_at": datetime(2026, 5, 13, tzinfo=timezone.utc),
        "updated_at": datetime(2026, 5, 13, tzinfo=timezone.utc),
    }


def _intent(
    *,
    role: str,
    ibkr_order_id: int | None,
    pending_since: object | None = None,
    bracket_id: UUID | None = None,
) -> BracketIntent:
    """Build a minimal trade_orders_keryx-shaped intent row."""
    return {
        "id": uuid4(),
        "bracket_id": bracket_id or uuid4(),
        "order_role": role,
        "ibkr_order_id": ibkr_order_id,
        "pending_since": pending_since,
    }


def _broker(status: str, *, filled: float = 0.0, remaining: float = 1.0) -> BrokerOrderState:
    return {"status": status, "filled": filled, "remaining": remaining}


def _entry_intent(
    oid: int | None = 100,
    *,
    pending_since: object | None = None,
    bracket_id: UUID | None = None,
) -> BracketIntent:
    return _intent(
        role="entry", ibkr_order_id=oid, pending_since=pending_since, bracket_id=bracket_id
    )


def _sl_intent(
    oid: int | None = 200,
    *,
    pending_since: object | None = None,
    bracket_id: UUID | None = None,
) -> BracketIntent:
    return _intent(
        role="stop_loss", ibkr_order_id=oid, pending_since=pending_since, bracket_id=bracket_id
    )


def _tp_intent(
    oid: int | None = 300,
    *,
    pending_since: object | None = None,
    bracket_id: UUID | None = None,
) -> BracketIntent:
    return _intent(
        role="take_profit", ibkr_order_id=oid, pending_since=pending_since, bracket_id=bracket_id
    )


def _exit_intent(
    oid: int | None = 400,
    *,
    pending_since: object | None = None,
    bracket_id: UUID | None = None,
) -> BracketIntent:
    return _intent(
        role="exit", ibkr_order_id=oid, pending_since=pending_since, bracket_id=bracket_id
    )


# =============================================================================
# Pre-placement (pending)
# =============================================================================


class TestPending:
    def test_no_intents_returns_pending(self):
        """A bracket with no intent rows is pre-placement: 'pending'."""
        result = derive_bracket_state(_bracket(), intents=[], broker_orders={})
        assert result == "pending"

    def test_entry_intent_with_no_broker_state_returns_pending(self):
        """Intent row exists but ibkr_order_id is None → entry hasn't been bound at broker."""
        intents = [_entry_intent(oid=None)]
        result = derive_bracket_state(_bracket(entry_oid=None), intents, {})
        assert result == "pending"

    def test_entry_intent_with_oid_but_no_broker_row_returns_pending(self):
        """ibkr_order_id is set but the broker dict has no matching row →
        we have not yet observed the broker's response to the placement."""
        intents = [_entry_intent(oid=100)]
        result = derive_bracket_state(_bracket(), intents, broker_orders={})
        assert result == "pending"


# =============================================================================
# Modifying (highest priority)
# =============================================================================


class TestModifying:
    def test_pending_since_on_any_leg_dominates_open(self):
        """An in-flight modify on the SL leg short-circuits even when the
        bracket would otherwise derive as 'open'. Drift checks must wait."""
        intents = [
            _entry_intent(oid=100),
            _sl_intent(oid=200, pending_since=datetime(2026, 5, 13, tzinfo=timezone.utc)),
            _tp_intent(oid=300),
        ]
        broker = {
            100: _broker("Filled", filled=1.0, remaining=0.0),
            200: _broker("Submitted"),
            300: _broker("Submitted"),
        }
        assert derive_bracket_state(_bracket(), intents, broker) == "modifying"

    def test_pending_since_on_tp_leg(self):
        intents = [
            _entry_intent(oid=100),
            _sl_intent(oid=200),
            _tp_intent(oid=300, pending_since=datetime(2026, 5, 13, tzinfo=timezone.utc)),
        ]
        broker = {
            100: _broker("Filled", filled=1.0, remaining=0.0),
            200: _broker("Submitted"),
            300: _broker("Submitted"),
        }
        assert derive_bracket_state(_bracket(), intents, broker) == "modifying"

    def test_modifying_wins_over_closing(self):
        """An exit leg is in flight AND a modify is in flight: modify wins.

        The choice is deliberate — drift checks must wait out a confirmed
        modify before considering the bracket's other state. The close path
        does its own broker-side coordination.
        """
        intents = [
            _entry_intent(oid=100),
            _sl_intent(oid=200, pending_since=datetime(2026, 5, 13, tzinfo=timezone.utc)),
            _exit_intent(oid=400),
        ]
        broker = {
            100: _broker("Filled", filled=1.0, remaining=0.0),
            200: _broker("Submitted"),
            400: _broker("Submitted"),
        }
        assert derive_bracket_state(_bracket(), intents, broker) == "modifying"


# =============================================================================
# Closing (direct-close exit leg)
# =============================================================================


class TestClosing:
    def test_exit_leg_alive_returns_closing(self):
        """A Keryx-issued direct-close (order_role='exit') with a non-terminal
        broker state → 'closing'. The entry being filled doesn't override this
        because the close path is what we're tracking."""
        intents = [
            _entry_intent(oid=100),
            _sl_intent(oid=200),
            _tp_intent(oid=300),
            _exit_intent(oid=400),
        ]
        broker = {
            100: _broker("Filled", filled=1.0, remaining=0.0),
            200: _broker("Cancelled"),
            300: _broker("Cancelled"),
            400: _broker("Submitted"),
        }
        assert derive_bracket_state(_bracket(), intents, broker) == "closing"

    def test_exit_leg_without_broker_state_still_closing(self):
        """Exit intent exists, broker hasn't responded yet → still 'closing'
        (Keryx has issued the close; broker just hasn't ack'd)."""
        intents = [
            _entry_intent(oid=100),
            _exit_intent(oid=400),
        ]
        broker = {100: _broker("Filled", filled=1.0, remaining=0.0)}
        assert derive_bracket_state(_bracket(), intents, broker) == "closing"

    def test_exit_leg_terminal_filled_falls_through_to_closed(self):
        """Once the exit leg is Filled at broker, 'closing' no longer applies;
        the derivation continues to evaluate entry/SL/TP and returns 'closed'."""
        intents = [
            _entry_intent(oid=100),
            _sl_intent(oid=200),
            _tp_intent(oid=300),
            _exit_intent(oid=400),
        ]
        broker = {
            100: _broker("Filled", filled=1.0, remaining=0.0),
            200: _broker("Cancelled"),
            300: _broker("Cancelled"),
            400: _broker("Filled", filled=1.0, remaining=0.0),
        }
        assert derive_bracket_state(_bracket(), intents, broker) == "closed"

    def test_exit_leg_terminal_cancelled_falls_through(self):
        """Exit Cancelled (e.g., operator cancelled the close request) →
        derivation moves past the closing branch and evaluates SL/TP."""
        intents = [
            _entry_intent(oid=100),
            _sl_intent(oid=200),
            _tp_intent(oid=300),
            _exit_intent(oid=400),
        ]
        broker = {
            100: _broker("Filled", filled=1.0, remaining=0.0),
            200: _broker("Submitted"),
            300: _broker("Submitted"),
            400: _broker("Cancelled"),
        }
        assert derive_bracket_state(_bracket(), intents, broker) == "open"


# =============================================================================
# Awaiting entry
# =============================================================================


class TestAwaitingEntry:
    def test_entry_alive_no_fill_returns_awaiting_entry(self):
        intents = [_entry_intent(oid=100), _sl_intent(oid=200), _tp_intent(oid=300)]
        broker = {100: _broker("Submitted", filled=0.0, remaining=1.0)}
        assert derive_bracket_state(_bracket(), intents, broker) == "awaiting_entry"

    def test_presubmitted_entry_is_alive(self):
        intents = [_entry_intent(oid=100)]
        broker = {100: _broker("PreSubmitted")}
        assert derive_bracket_state(_bracket(), intents, broker) == "awaiting_entry"


# =============================================================================
# Cancelled (entry terminal before fill)
# =============================================================================


class TestCancelled:
    def test_entry_cancelled_zero_fill_returns_cancelled(self):
        intents = [_entry_intent(oid=100)]
        broker = {100: _broker("Cancelled", filled=0.0, remaining=1.0)}
        assert derive_bracket_state(_bracket(), intents, broker) == "cancelled"

    def test_entry_inactive_zero_fill_returns_cancelled(self):
        """IBKR uses 'Inactive' for rejected or expired entries."""
        intents = [_entry_intent(oid=100)]
        broker = {100: _broker("Inactive", filled=0.0, remaining=1.0)}
        assert derive_bracket_state(_bracket(), intents, broker) == "cancelled"

    def test_entry_apicancelled_returns_cancelled(self):
        intents = [_entry_intent(oid=100)]
        broker = {100: _broker("ApiCancelled", filled=0.0, remaining=1.0)}
        assert derive_bracket_state(_bracket(), intents, broker) == "cancelled"

    def test_entry_cancelled_with_partial_fill_is_open_not_cancelled(self):
        """A cancelled entry that landed any fill is no longer 'cancelled' —
        the position exists. With SL/TP alive it derives as 'open'."""
        intents = [_entry_intent(oid=100), _sl_intent(oid=200), _tp_intent(oid=300)]
        broker = {
            100: _broker("Cancelled", filled=1.0, remaining=0.0),
            200: _broker("Submitted"),
            300: _broker("Submitted"),
        }
        assert derive_bracket_state(_bracket(), intents, broker) == "open"


# =============================================================================
# Open (entry filled, at least one exit leg alive)
# =============================================================================


class TestOpen:
    def test_entry_filled_sl_and_tp_alive_returns_open(self):
        intents = [_entry_intent(oid=100), _sl_intent(oid=200), _tp_intent(oid=300)]
        broker = {
            100: _broker("Filled", filled=1.0, remaining=0.0),
            200: _broker("Submitted"),
            300: _broker("Submitted"),
        }
        assert derive_bracket_state(_bracket(), intents, broker) == "open"

    def test_entry_filled_only_sl_alive_returns_open(self):
        """TP cancelled, SL still alive → 'open' (race window before OCO completes)."""
        intents = [_entry_intent(oid=100), _sl_intent(oid=200), _tp_intent(oid=300)]
        broker = {
            100: _broker("Filled", filled=1.0, remaining=0.0),
            200: _broker("Submitted"),
            300: _broker("Cancelled"),
        }
        assert derive_bracket_state(_bracket(), intents, broker) == "open"

    def test_entry_filled_only_tp_alive_returns_open(self):
        intents = [_entry_intent(oid=100), _sl_intent(oid=200), _tp_intent(oid=300)]
        broker = {
            100: _broker("Filled", filled=1.0, remaining=0.0),
            200: _broker("Cancelled"),
            300: _broker("Submitted"),
        }
        assert derive_bracket_state(_bracket(), intents, broker) == "open"


# =============================================================================
# Closed (entry filled, all exit legs terminal)
# =============================================================================


class TestClosed:
    def test_entry_filled_both_exit_legs_terminal_returns_closed(self):
        intents = [_entry_intent(oid=100), _sl_intent(oid=200), _tp_intent(oid=300)]
        broker = {
            100: _broker("Filled", filled=1.0, remaining=0.0),
            200: _broker("Filled", filled=1.0, remaining=0.0),
            300: _broker("Cancelled"),
        }
        assert derive_bracket_state(_bracket(), intents, broker) == "closed"

    def test_entry_filled_both_exits_cancelled_returns_closed(self):
        """Both exit legs cancelled (manual close path, after OCO cleanup)."""
        intents = [_entry_intent(oid=100), _sl_intent(oid=200), _tp_intent(oid=300)]
        broker = {
            100: _broker("Filled", filled=1.0, remaining=0.0),
            200: _broker("Cancelled"),
            300: _broker("Cancelled"),
        }
        assert derive_bracket_state(_bracket(), intents, broker) == "closed"

    def test_entry_filled_no_exit_intents_returns_closed(self):
        """Entry filled but no SL/TP intents at all — broker primitive auto-
        cancelled both children (we just observe entry Filled). Treat as closed
        rather than open, since neither protective order is alive."""
        intents = [_entry_intent(oid=100)]
        broker = {100: _broker("Filled", filled=1.0, remaining=0.0)}
        assert derive_bracket_state(_bracket(), intents, broker) == "closed"

    def test_exit_leg_filled_with_sl_tp_terminal_returns_closed(self):
        """Direct-close fill plus protective legs terminal → 'closed'."""
        intents = [
            _entry_intent(oid=100),
            _sl_intent(oid=200),
            _tp_intent(oid=300),
            _exit_intent(oid=400),
        ]
        broker = {
            100: _broker("Filled", filled=1.0, remaining=0.0),
            200: _broker("Cancelled"),
            300: _broker("Cancelled"),
            400: _broker("Filled", filled=1.0, remaining=0.0),
        }
        assert derive_bracket_state(_bracket(), intents, broker) == "closed"


# =============================================================================
# Decision-order priority pinning
# =============================================================================


class TestDecisionOrder:
    """Pin the priority ordering between the seven canonical states.

    The decision order is: modifying > closing > pending > cancelled >
    awaiting_entry > open > closed. These cross-cutting tests fail loudly
    if a future refactor re-orders the branches.
    """

    def test_modifying_dominates_awaiting_entry(self):
        """Even on a fresh, unfilled entry, an in-flight modify wins."""
        intents = [
            _entry_intent(oid=100, pending_since=datetime(2026, 5, 13, tzinfo=timezone.utc)),
        ]
        broker = {100: _broker("Submitted")}
        assert derive_bracket_state(_bracket(), intents, broker) == "modifying"

    def test_closing_dominates_open(self):
        """Exit leg alive while SL/TP are also alive → 'closing'."""
        intents = [
            _entry_intent(oid=100),
            _sl_intent(oid=200),
            _tp_intent(oid=300),
            _exit_intent(oid=400),
        ]
        broker = {
            100: _broker("Filled", filled=1.0, remaining=0.0),
            200: _broker("Submitted"),
            300: _broker("Submitted"),
            400: _broker("Submitted"),
        }
        assert derive_bracket_state(_bracket(), intents, broker) == "closing"

    def test_cancelled_does_not_apply_when_fill_landed(self):
        """Terminal entry status with non-zero filled qty → derives past
        'cancelled'. With SL/TP alive, the result is 'open'."""
        intents = [_entry_intent(oid=100), _sl_intent(oid=200), _tp_intent(oid=300)]
        broker = {
            100: _broker("Cancelled", filled=1.0, remaining=0.0),
            200: _broker("Submitted"),
            300: _broker("Submitted"),
        }
        assert derive_bracket_state(_bracket(), intents, broker) == "open"


# =============================================================================
# Defensive parsing
# =============================================================================


class TestDefensiveParsing:
    def test_filled_value_none_is_treated_as_zero(self):
        """Some broker shapes omit 'filled' or set it to None — must not crash."""
        intents = [_entry_intent(oid=100), _sl_intent(oid=200), _tp_intent(oid=300)]
        broker = {
            100: {"status": "Submitted"},  # no 'filled' key
            200: _broker("Submitted"),
            300: _broker("Submitted"),
        }
        assert derive_bracket_state(_bracket(), intents, broker) == "awaiting_entry"

    def test_unknown_broker_status_treated_as_neither_alive_nor_terminal(self):
        """A status outside the alive/terminal sets means we can't make a
        confident statement. With entry filled, the SL/TP being neither alive
        nor terminal collapses to 'closed' (no protective order alive)."""
        intents = [_entry_intent(oid=100), _sl_intent(oid=200), _tp_intent(oid=300)]
        broker = {
            100: _broker("Filled", filled=1.0, remaining=0.0),
            200: {"status": "WhoKnows"},
            300: {"status": "WhoKnows"},
        }
        assert derive_bracket_state(_bracket(), intents, broker) == "closed"

    def test_intent_role_without_ibkr_order_id_skipped(self):
        """An intent row whose order_id is None contributes nothing to the
        broker lookup — treated as missing for derivation purposes."""
        intents = [_entry_intent(oid=100), _sl_intent(oid=None), _tp_intent(oid=300)]
        broker = {
            100: _broker("Filled", filled=1.0, remaining=0.0),
            300: _broker("Submitted"),
        }
        # TP alive → 'open'.
        assert derive_bracket_state(_bracket(), intents, broker) == "open"

    @pytest.mark.parametrize(
        "alive_status",
        ["Submitted", "PreSubmitted", "PendingSubmit", "ApiPending"],
    )
    def test_all_alive_statuses_count_for_entry_awaiting(self, alive_status: str):
        intents = [_entry_intent(oid=100)]
        broker = {100: _broker(alive_status, filled=0.0, remaining=1.0)}
        assert derive_bracket_state(_bracket(), intents, broker) == "awaiting_entry"

    @pytest.mark.parametrize(
        "terminal_status",
        ["Cancelled", "ApiCancelled", "Inactive"],
    )
    def test_all_terminal_statuses_count_for_cancelled(self, terminal_status: str):
        intents = [_entry_intent(oid=100)]
        broker = {100: _broker(terminal_status, filled=0.0, remaining=1.0)}
        assert derive_bracket_state(_bracket(), intents, broker) == "cancelled"
