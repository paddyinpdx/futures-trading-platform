"""Tests for the TP-leg gate in _exit_orchestration.evaluate_trade.

Symmetric twin of test_exit_orchestration_brackets_gate.py for the TP leg.
When bracket_state is in KERYX_PRICE_EXIT_BLOCKED_STATES, the TP price-tick
loop must NOT generate partial-close decisions — IBKR's bracket TP-limit is
the authoritative trigger and Keryx racing it would over-close (the
symmetric twin of the 2026-05-08 trade 3dc801cd SL incident).

See plans/naked-position-structural-fix.md F1 + F11.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import cast
from uuid import uuid4

import pytest

from domain.types import TradeRow
from services.trading._exit_orchestration import evaluate_trade


def _make_trade_with_tp(
    *,
    bracket_state: str = "pending",
    direction: str = "long",
    entry_price: float = 6050.0,
    tp_points: float = 10.0,
    backtest_run_id=None,
) -> dict:
    """Trade row with one TP target ready to fire when current_price hits it."""
    exit_settings = {
        "stop_loss": {"price": 6000.0},
        "targets": [
            {
                "level": "tp1",
                "points": tp_points,
                "level_price": entry_price + tp_points,
                "quantity": 1,
                "origin": "manual",
                "status": "pending",
            }
        ],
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


@pytest.mark.parametrize(
    "bracket_state",
    ["open", "awaiting_entry", "modifying", "degraded", "closing"],
)
def test_tp_partial_close_skipped_when_price_exit_blocked(bracket_state: str):
    """For each KERYX_PRICE_EXIT_BLOCKED_STATES value, hitting the TP price
    must NOT generate a partial-close decision. IBKR's bracket TP-limit is
    the authoritative trigger; handle_tp_fill on the actual fill event is
    the only path permitted to close a TP slice.
    """
    trade = _make_trade_with_tp(bracket_state=bracket_state, tp_points=10.0)

    eval_ = evaluate_trade(
        trade=cast(TradeRow, trade),
        current_price=6065.0,  # past the +10 TP target
        current_time=_now_utc(),
        is_pre_on_flat_time=False,
        prev_price=6058.0,
    )

    assert eval_.partial_closes == [], (
        f"bracket_state={bracket_state!r} must suppress price-tick TP partial "
        f"close; got {eval_.partial_closes!r}"
    )


@pytest.mark.parametrize(
    "bracket_state",
    ["pending", "closed", "cancelled", ""],
)
def test_tp_partial_close_runs_when_price_exit_not_blocked(bracket_state: str):
    """When bracket_state is NOT in KERYX_PRICE_EXIT_BLOCKED_STATES, the TP
    loop continues to fire — backtest, recovery, and post-close paths rely
    on this fallback.
    """
    trade = _make_trade_with_tp(bracket_state=bracket_state, tp_points=10.0)

    eval_ = evaluate_trade(
        trade=cast(TradeRow, trade),
        current_price=6065.0,
        current_time=_now_utc(),
        is_pre_on_flat_time=False,
        prev_price=6058.0,
    )

    assert len(eval_.partial_closes) == 1, (
        f"bracket_state={bracket_state!r} must NOT suppress the price-tick "
        f"TP loop; got {eval_.partial_closes!r}"
    )
    pc = eval_.partial_closes[0]
    assert pc.exit_reason == "tp:tp1"
    assert pc.quantity == 1


def test_backtest_trade_with_no_bracket_state_runs_tp_check():
    """Backtest trades have empty bracket_state; the gate must be transparent
    so backtest TP exits work as designed.
    """
    backtest_run_id = uuid4()
    trade = _make_trade_with_tp(bracket_state="", backtest_run_id=backtest_run_id)

    eval_ = evaluate_trade(
        trade=cast(TradeRow, trade),
        current_price=6065.0,
        current_time=_now_utc(),
        is_pre_on_flat_time=False,
        prev_price=6058.0,
    )

    assert len(eval_.partial_closes) == 1
    assert eval_.partial_closes[0].exit_reason == "tp:tp1"
