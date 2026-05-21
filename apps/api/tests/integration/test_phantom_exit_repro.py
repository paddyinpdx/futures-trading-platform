"""TDD red tests — reproductions of unfixed prod bugs.

These tests are EXPECTED TO FAIL on the current ``main`` HEAD. Each one
encodes a specific bug from the 2026-05-19 trade ``a075354f`` incident:

- ``test_phantom_exit_aged_out_entry`` — root cause: ``derive_bracket_state``
  returns ``'pending'`` once IBKR's open-orders cache ages out the filled
  entry order. That defeats ``KERYX_PRICE_EXIT_BLOCKED_STATES`` in
  ``_exit_orchestration.evaluate_trade``, which then forges a partial
  close at ``current_price`` with ``ibkr_exit_order_id=NULL``.

- ``test_exit_reason_matches_ibkr_child_that_filled`` — root cause:
  Keryx labels exits from ``tp_target.exit_reason`` (the original
  intent's label) instead of inferring from which IBKR child actually
  filled. In prod a real SL fill at $28937.25 got labeled
  ``"tp:custom"`` because the writer never consulted broker truth.

- ``test_exit_price_matches_ibkr_fill_not_current_price`` — root cause:
  the Keryx-side partial close uses ``current_price`` (the price-tick
  sample) rather than the IBKR execution price. When the bracket child
  fills at IBKR with broker-side slippage / a price different from the
  tick that triggered it, Keryx books the wrong value.

CONVENTION: a test in this file passing means the underlying bug is
fixed. Move it out of this file and into the appropriate stable suite
once the fix lands.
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
    """RED — bracket derives to 'pending' because entry aged out of IBKR
    open-orders cache. Keryx-side price-tick TP check MUST NOT produce
    a partial_close on an IBKR-bracketed trade.

    Reproduces trade ``a075354f`` 2026-05-19 16:10:51 PT phantom write
    (trade_exits row with exit_price=$28938.25, ibkr_exit_order_id=NULL).

    Expected behavior after fix: ``result.partial_closes == []`` because
    the gate recognizes that this trade has live IBKR brackets, even
    though the entry order's broker-state lookup turned up empty
    (an ib_async aged-out cache, not a "never placed" trade).

    Current behavior: the gate fails open, evaluate_trade fires a
    PartialCloseDecision at the tick price.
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
        f"Phantom exit bug repro: evaluate_trade fabricated "
        f"{len(result.partial_closes)} partial_close decision(s) "
        f"for an IBKR-bracketed trade whose entry aged out. "
        f"Decisions: {result.partial_closes!r}"
    )


def test_open_state_correctly_blocks_keryx_price_tick_tp_check():
    """GREEN baseline — the gate works when state IS 'open'. If this
    test ever fails the gate has regressed in a way that would let the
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
    """RED (variant) — any derived state OUTSIDE
    ``KERYX_PRICE_EXIT_BLOCKED_STATES`` (today: open/awaiting_entry/
    modifying/closing) currently lets the phantom write through. The
    fix should add a stronger predicate: if the trade has any IBKR
    bracket linkage at all, block — regardless of derived state.

    Currently fails for 'pending', 'closed', '', 'cancelled' because
    none of them are in the block-set. After the fix, all four must
    return empty partial_closes when the trade is broker-linked.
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
