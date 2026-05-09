"""Tests for the price-exit-blocked gate in _exit_orchestration.evaluate_trade.

When the trade's bracket_state is in KERYX_PRICE_EXIT_BLOCKED_STATES (IBKR-
owned + "closing"), Keryx's price-tick stop check MUST NOT fire a stop_loss
exit decision — IBKR's server-side SL is the authoritative trigger and
Keryx racing it caused the 2026-05-08 trade 3dc801cd naked-position
incident. The "closing" state is also blocked because a market exit for
the full remaining qty is in flight in _send_market_exit (F11 in
plans/naked-position-structural-fix.md).

This file covers backtest mode (no brackets, gate transparent) and live mode
(brackets alive or closing, gate active).
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import cast
from uuid import uuid4

import pytest

from domain.types import TradeRow
from services.trading._exit_orchestration import evaluate_trade


def _make_trade(
    *,
    bracket_state: str = "pending",
    direction: str = "long",
    entry_price: float = 6050.0,
    stop_price: float = 6040.0,
    backtest_run_id=None,
) -> dict:
    """Minimal trade row exercising the stop-loss code path."""
    import json

    exit_settings = {
        "stop_loss": {"price": stop_price},
        "targets": [],
    }
    return {
        "id": uuid4(),
        "ticker": "MES",
        "direction": direction,
        "entry_price": entry_price,
        "quantity": 1,
        "remaining_quantity": 1,
        "exit_settings": json.dumps(exit_settings),
        "bracket_state": bracket_state,
        "tighter_stop_triggered": False,
        "peak_pnl_pts": 0,
        "max_drawdown_pts": 0,
        "alert_source": "FVGREV",
        "backtest_run_id": backtest_run_id,
    }


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


# =============================================================================
# Tests
# =============================================================================


@pytest.mark.parametrize(
    "bracket_state",
    ["open", "awaiting_entry", "modifying", "degraded", "closing"],
)
def test_stop_check_skipped_when_price_exit_blocked(bracket_state: str):
    """For each KERYX_PRICE_EXIT_BLOCKED_STATES value, the price-tick stop
    check must NOT generate a stop_loss exit decision. IBKR's bracket SL
    fires in IBKR-owned states; in "closing" state a market exit is already
    in flight in _send_market_exit and a Keryx-side decision would race it.
    """
    # Long trade entered at 6050 with stop at 6040. Current price 6035 has
    # crossed the stop — would trigger a stop_loss exit if the gate were off.
    trade = _make_trade(bracket_state=bracket_state)

    eval_ = evaluate_trade(
        trade=cast(TradeRow, trade),
        current_price=6035.0,
        current_time=_now_utc(),
        is_pre_on_flat_time=False,
        prev_price=6045.0,  # clean cross
    )

    assert eval_.exit is None, (
        f"bracket_state={bracket_state!r} must suppress price-based stop_loss "
        f"exit; got exit={eval_.exit!r}"
    )


@pytest.mark.parametrize(
    "bracket_state",
    ["pending", "closed", "cancelled", ""],
)
def test_stop_check_runs_when_price_exit_not_blocked(bracket_state: str):
    """When bracket_state is NOT in KERYX_PRICE_EXIT_BLOCKED_STATES, the
    price-tick stop check must continue to fire — backtest, recovery, and
    post-close paths rely on this fallback. Note: "closing" is now blocked
    (see test above), unlike pre-2026-05-08 structural-fix behavior.
    """
    trade = _make_trade(bracket_state=bracket_state)

    eval_ = evaluate_trade(
        trade=cast(TradeRow, trade),
        current_price=6035.0,
        current_time=_now_utc(),
        is_pre_on_flat_time=False,
        prev_price=6045.0,
    )

    assert eval_.exit is not None, (
        f"bracket_state={bracket_state!r} must NOT suppress the price-based "
        f"stop check (Keryx is the only path that can close)"
    )
    assert eval_.exit.reason == "stop_loss"


def test_backtest_trade_with_no_bracket_state_runs_stop_check():
    """Backtest trades typically have no bracket_state (no IBKR placement);
    the gate must be transparent for them so legacy stop logic works.
    """
    backtest_run_id = uuid4()
    trade = _make_trade(bracket_state="", backtest_run_id=backtest_run_id)

    eval_ = evaluate_trade(
        trade=cast(TradeRow, trade),
        current_price=6035.0,
        current_time=_now_utc(),
        is_pre_on_flat_time=False,
        prev_price=6045.0,
    )

    assert eval_.exit is not None
    assert eval_.exit.reason == "stop_loss"
    assert eval_.exit.exit_underlying == Decimal("6040.0")  # clean cross fills at stop
