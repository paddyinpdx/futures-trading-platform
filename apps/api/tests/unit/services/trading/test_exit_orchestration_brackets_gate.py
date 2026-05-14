"""Unit tests for the price-tick exit gate in _exit_orchestration.evaluate_trade.

Post-migration 145: trades.bracket_state is gone; per-bracket lifecycle is
derived from trade_orders_keryx + trade_orders_ibkr. Callers pass the
derived value into evaluate_trade via the `derived_bracket_state` key on
the trade dict so the gate logic can still suppress price-tick stop checks
when the bracket is in an IBKR-owned or closing state.

These tests pin that contract: feed the various derived-state values into
evaluate_trade and confirm the SL gate either fires or stays quiet.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import cast
from uuid import uuid4

import pytest

from domain.types import TradeRow
from services.trading._exit_orchestration import evaluate_trade


def _make_trade(
    *,
    derived_bracket_state: str = "",
    direction: str = "long",
    entry_price: float = 6050.0,
    stop_price: float = 6040.0,
    backtest_run_id=None,
) -> dict:
    """Minimal trade row exercising the stop-loss code path."""
    exit_settings = {
        "stop_loss": {"price": stop_price},
        "targets": [],
    }
    return {
        "id": uuid4(),
        "ticker": "MES",
        "direction": direction,
        "entry_price": entry_price,
        "initial_quantity": 1,
        "remaining_quantity": 1,
        "exit_settings": json.dumps(exit_settings),
        "derived_bracket_state": derived_bracket_state,
        "tighter_stop_triggered": False,
        "peak_pnl_pts": 0,
        "max_drawdown_pts": 0,
        "alert_source": "FVGREV",
        "backtest_run_id": backtest_run_id,
    }


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


@pytest.mark.parametrize(
    "derived_bracket_state",
    ["open", "awaiting_entry", "modifying", "closing"],
)
def test_stop_check_skipped_when_price_exit_blocked(derived_bracket_state: str):
    """For each KERYX_PRICE_EXIT_BLOCKED_STATES value, the price-tick stop
    check must NOT generate a stop_loss exit decision. IBKR's bracket SL
    fires in IBKR-owned states; in 'closing' state a market exit is already
    in flight in _send_market_exit and a Keryx-side decision would race it.
    """
    trade = _make_trade(derived_bracket_state=derived_bracket_state)

    eval_ = evaluate_trade(
        trade=cast(TradeRow, trade),
        current_price=6035.0,
        current_time=_now_utc(),
        is_pre_on_flat_time=False,
        prev_price=6045.0,
    )

    assert eval_.exit is None, (
        f"derived_bracket_state={derived_bracket_state!r} must suppress price-based "
        f"stop_loss exit; got exit={eval_.exit!r}"
    )


@pytest.mark.parametrize(
    "derived_bracket_state",
    ["pending", "closed", "cancelled", ""],
)
def test_stop_check_runs_when_price_exit_not_blocked(derived_bracket_state: str):
    """When derived_bracket_state is NOT in KERYX_PRICE_EXIT_BLOCKED_STATES,
    the price-tick stop check must continue to fire — backtest, recovery,
    and post-close paths rely on this fallback.
    """
    trade = _make_trade(derived_bracket_state=derived_bracket_state)

    eval_ = evaluate_trade(
        trade=cast(TradeRow, trade),
        current_price=6035.0,
        current_time=_now_utc(),
        is_pre_on_flat_time=False,
        prev_price=6045.0,
    )

    assert eval_.exit is not None, (
        f"derived_bracket_state={derived_bracket_state!r} must NOT suppress the "
        f"price-based stop check (Keryx is the only path that can close)"
    )
    assert eval_.exit.reason == "stop_loss"


def test_backtest_trade_with_no_derived_state_runs_stop_check():
    """Backtest trades have no broker placement and no derived state;
    the gate must be transparent for them so legacy stop logic works.
    """
    backtest_run_id = uuid4()
    trade = _make_trade(derived_bracket_state="", backtest_run_id=backtest_run_id)

    eval_ = evaluate_trade(
        trade=cast(TradeRow, trade),
        current_price=6035.0,
        current_time=_now_utc(),
        is_pre_on_flat_time=False,
        prev_price=6045.0,
    )

    assert eval_.exit is not None
    assert eval_.exit.reason == "stop_loss"
