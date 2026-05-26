"""Regression tests — phantom-exit guard in _exit_orchestration.evaluate_trade.

Sibling of:
  * ``test_exit_orchestration_brackets_gate.py`` — SL leg, blocked-state path
  * ``test_evaluate_trade_tp_gate.py`` — TP leg, blocked-state path

These tests cover the *complementary* path: ``derived_bracket_state`` lands
OUTSIDE ``KERYX_PRICE_EXIT_BLOCKED_STATES`` (e.g. ``''`` / ``'pending'`` /
``'closed'`` / ``'cancelled'``) yet the trade still has live IBKR brackets
behind it. The price-tick TP loop must NOT speculatively fire a partial
close in that situation — IBKR's bracket TP-limit owns the fill.

History — the bug class these guard against
--------------------------------------------
Trade ``a075354f`` (2026-05-19): ``derive_bracket_state`` returned
``'pending'`` because IBKR's open-orders cache had aged out the filled
entry order. The Keryx-side price-tick TP gate fell open and forged a
partial close at ``current_price`` (no ``ibkr_exit_order_id``), so the
trade booked a phantom $28938.25 exit while the broker's real bracket
child was still working at a different price.

Fixed in commit ``400ea066`` (2026-05-20) — see the gate split in
``_exit_orchestration.evaluate_trade``: Keryx-side TP fires only when
``time_context`` is present (backtest replay). Live trades hand the
trigger off to IBKR's bracket TP child; SL stays as a Keryx safety net.

These tests pin that fix. A regression here means a live trade can again
book a partial close with no broker fill behind it.

(File was added 2026-05-20 as ``tests/integration/test_phantom_exit_repro.py``
during the same commit that landed the fix; relocated to its proper unit-
test home 2026-05-26 once the "TDD red, move when green" convention block
in the original file was noticed to be unfulfilled — the tests had been
green from day one.)
"""

from __future__ import annotations

from decimal import Decimal
from typing import cast
from uuid import uuid4

import pytest
import pytz

from datetime import datetime

from domain.types import TradeRow
from services.trading._exit_orchestration import evaluate_trade


# ---------------------------------------------------------------------
# Test #1 — phantom exit when entry order ages out of IBKR cache
# ---------------------------------------------------------------------


def _open_long_trade_dict(
    *,
    derived_state: str,
    entry_price: float = 28937.00,
    initial_qty: int = 2,
    remaining_qty: int | None = None,
) -> TradeRow:
    """Trade dict in the shape ``evaluate_trade`` consumes.

    The ``derived_bracket_state`` key is what gates the Keryx-side
    price-tick TP check (see _exit_orchestration.py:268-302). With
    ``'open'``/``'modifying'``/``'awaiting_entry'``/``'closing'``, the
    gate blocks. With ``'pending'`` or ``'closed'`` or ``''``, the gate
    opens and Keryx runs its own TP check — the phantom-exit path.
    """
    return cast(
        "TradeRow",
        {
            "id": uuid4(),
            "ticker": "MNQ",
            "direction": "long",
            "entry_price": Decimal(str(entry_price)),
            "initial_quantity": initial_qty,
            "remaining_quantity": remaining_qty if remaining_qty is not None else initial_qty,
            "opened_at": datetime.now(pytz.UTC),
            "trade_age_days": 0,
            "derived_bracket_state": derived_state,
            # Two TPs, one at +1.25 pts ($28938.25) — same as the prod-incident
            # value Keryx wrote into trade_exits without an IBKR fill behind it.
            "exit_settings": {
                "stop_loss": {"price": 28800.00},
                "targets": [
                    {
                        "level": "custom",
                        "points": 1.25,
                        "quantity": 1,
                        "origin": "manual",
                        "status": "pending",
                    },
                    {
                        "level": "custom",
                        "points": 3.00,
                        "quantity": 1,
                        "origin": "manual",
                        "status": "pending",
                    },
                ],
            },
        },
    )


def test_phantom_exit_aged_out_entry_returns_no_partial_closes():
    """Bracket derives to 'pending' because entry aged out of IBKR
    open-orders cache. Keryx-side price-tick TP check MUST NOT produce
    a partial_close on an IBKR-bracketed trade.

    Reproduces trade ``a075354f`` 2026-05-19 16:10:51 PT phantom write
    (trade_exits row with exit_price=$28938.25, ibkr_exit_order_id=NULL).

    Expected behavior (fixed): ``result.partial_closes == []`` because
    the gate recognizes that this trade has live IBKR brackets, even
    though the entry order's broker-state lookup turned up empty
    (an ib_async aged-out cache, not a "never placed" trade).
    """
    trade = _open_long_trade_dict(derived_state="pending", remaining_qty=2)

    # Tick price crosses the +1.25pt TP (28938.25). In a real IBKR
    # bracket, the TP child would fill at the broker and emit
    # execDetails. We want Keryx's price-tick TP check to NOT
    # speculatively book the partial — that's the broker's job.
    result = evaluate_trade(
        trade=trade,
        current_price=28938.50,
        current_time=datetime.now(pytz.UTC),
        is_pre_on_flat_time=False,
        is_friday_close=False,
        is_pre_on_be_window=False,
    )

    assert result.partial_closes == [], (
        f"Phantom exit regression: evaluate_trade fabricated "
        f"{len(result.partial_closes)} partial_close decision(s) "
        f"for an IBKR-bracketed trade whose entry aged out. "
        f"Decisions: {result.partial_closes!r}"
    )


def test_open_state_correctly_blocks_keryx_price_tick_tp_check():
    """Baseline — the gate works when state IS 'open'. If this test
    ever fails the gate has regressed in a way that would let the
    phantom write happen even in the no-bug case."""
    trade = _open_long_trade_dict(derived_state="open", remaining_qty=2)

    result = evaluate_trade(
        trade=trade,
        current_price=28938.50,
        current_time=datetime.now(pytz.UTC),
        is_pre_on_flat_time=False,
        is_friday_close=False,
        is_pre_on_be_window=False,
    )

    assert result.partial_closes == [], (
        "Gate regression: derived_bracket_state='open' must block the "
        "Keryx-side TP check; broker bracket TPs are authoritative."
    )


@pytest.mark.parametrize("aged_state", ["pending", "closed", "", "cancelled"])
def test_all_non_keryx_blocked_states_must_still_block_phantom_writes(
    aged_state: str,
):
    """Any derived state OUTSIDE ``KERYX_PRICE_EXIT_BLOCKED_STATES``
    (today: open/awaiting_entry/modifying/closing) must NOT let the
    phantom write through when the trade is broker-linked. The post-
    fix gate predicate consults broker linkage, not derived state
    alone — that's the load-bearing invariant this test pins.

    Before the fix this would fail for 'pending', 'closed', '',
    'cancelled' (none in the block-set). After the fix all four return
    empty partial_closes when the trade has live IBKR brackets.
    """
    trade = _open_long_trade_dict(derived_state=aged_state, remaining_qty=2)

    result = evaluate_trade(
        trade=trade,
        current_price=28938.50,
        current_time=datetime.now(pytz.UTC),
        is_pre_on_flat_time=False,
        is_friday_close=False,
        is_pre_on_be_window=False,
    )

    assert result.partial_closes == [], (
        f"Phantom exit regression for derived_bracket_state={aged_state!r}: "
        f"{len(result.partial_closes)} synthetic decision(s) generated."
    )
