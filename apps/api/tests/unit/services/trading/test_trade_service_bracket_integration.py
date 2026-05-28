"""Integration smoke tests for TradeService → BracketController wiring.

The detailed BracketController behavior tests live in
test_bracket_controller.py. This file pins the much smaller integration
contract: trade_service-level callers (tighter-stop, manual close,
partial-close) actually delegate to controller.request_modify /
request_close and the controller drives the right mocked-broker path.

Under parallel-native-brackets, the OCA cancel-and-replace pattern no
longer exists. Each bracket's SL is modified in place via modify_order;
the trade's close path is shape (a): cancel TPs, MKT exit, cancel SLs.
The previous tests in this file asserted against the legacy OCA flow and
have been removed wholesale — their behavioral equivalents in the new
design are covered by TestRequestModify / TestRequestClose in
test_bracket_controller.py.
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest

from repositories import Repositories
from repositories.trades import TradeRepository
from services.trading.bracket_controller import BracketController
from services.trading.trade_logger import (
    TradeLogger,
    disable_skip_mode,
    enable_skip_mode,
)


@pytest.fixture(autouse=True)
def _skip_trade_logs():
    enable_skip_mode()
    yield
    disable_skip_mode()


@pytest.fixture
def mock_ibkr():
    """IBKR mock for the native-bracket flow.

    place_native_bracket assigns sequential IDs per call so multi-bracket
    setups don't collide. modify_order and cancel_order succeed by default.
    """
    ibkr = MagicMock()
    ibkr.is_connected = MagicMock(return_value=True)

    counter = {"n": 1000}

    async def _place_native_bracket(**_kwargs: Any) -> dict[str, Any]:
        n = counter["n"]
        counter["n"] += 10
        return {
            "ok": True,
            "ibkr_entry_order_id": n,
            "ibkr_stop_order_id": n + 1,
            "ibkr_tp_order_id": n + 2,
            "error": None,
        }

    ibkr.place_native_bracket = AsyncMock(side_effect=_place_native_bracket)
    ibkr.modify_order = AsyncMock(return_value=True)

    cancelled_oids: set[int] = set()

    async def _cancel_order(oid):
        cancelled_oids.add(int(oid))
        return True

    ibkr.cancel_order = AsyncMock(side_effect=_cancel_order)

    # Entry orders are (counter + 0): 1000, 1010, ...
    # SL orders are (counter + 1): 1001, 1011, ...
    # TP orders are (counter + 2): 1002, 1012, ...
    # Derive 'open' state requires entry Filled and at least one of SL/TP alive.
    # Cancelled orders flip to 'Cancelled' so request_close's cancel-await
    # observes the broker ack and proceeds without timing out.
    def _status_for(oid: int):
        oid = int(oid)
        if oid in cancelled_oids:
            return {"status": "Cancelled", "filled": 0, "remaining": 1, "avgFillPrice": 0.0}
        if oid % 10 == 0:
            return {"status": "Filled", "filled": 1, "remaining": 0, "avgFillPrice": 6050.0}
        return {"status": "Submitted", "filled": 0, "remaining": 1, "avgFillPrice": 0.0}

    ibkr.get_order_status = AsyncMock(side_effect=_status_for)
    ibkr.place_market_order = AsyncMock(return_value=99999)
    ibkr.find_orders_by_ref = AsyncMock(return_value=[])
    ibkr.get_price = MagicMock(return_value=6050.0)
    # Default: IBKR reports a position large enough to satisfy any close path.
    ibkr.get_positions = AsyncMock(return_value=[{"ticker": "MES", "quantity": 10}])
    return ibkr


@pytest.fixture
async def controller(db, mock_ibkr):
    repo = TradeRepository(db)
    repos = Repositories(db)
    logger = TradeLogger(repos)
    return BracketController(
        mock_ibkr,
        repo,
        logger,
        exec_repo=repos.ibkr_executions,
        keryx_orders_repo=repos.keryx_orders,
        ibkr_orders_repo=repos.ibkr_orders,
    )


async def _open_trade_with_brackets(controller, mock_ibkr, db) -> UUID:
    """Insert a pending trade and drive it to fully-open via submit_bracket
    + on_entry_fill on each bracket. Mirrors live entry."""
    trade_id = uuid4()
    targets = [
        {
            "level": "tp1",
            "points": 10.0,
            "level_price": 6060.0,
            "quantity": 1,
            "status": "pending",
        },
        {
            "level": "tp2",
            "points": 25.0,
            "level_price": 6075.0,
            "quantity": 1,
            "status": "pending",
        },
    ]
    exit_settings = json.dumps({"stop_loss": {"price": 6040.0}, "targets": targets})
    await db.execute(
        """
        INSERT INTO keryx_trades (
            id, ticker, direction, entry_price, trading_account, status,
            remaining_quantity, initial_quantity,
            opened_at, exit_settings
        ) VALUES (
            $1, 'MES', 'long', $2, 'Test', 'pending',
            2, 2, NOW(), $3::jsonb
        )
        """,
        trade_id,
        Decimal("6050.0"),
        exit_settings,
    )
    repo = TradeRepository(db)
    trade = await repo.get_trade_by_id(trade_id)
    assert trade is not None
    # submit_bracket gates on status ∈ {pending, closed}; on_entry_fill →
    # _maybe_promote_trade_to_open flips the trade to 'open' once both
    # brackets' derived state is past-open (entry Filled + SL/TP alive
    # per the mock_ibkr.get_order_status above).
    await controller.submit_bracket(trade, stop_price=6040.0)
    brackets = await repo.get_brackets_for_trade(trade_id)
    for b in brackets:
        await controller.on_entry_fill(trade_id, b["ibkr_entry_order_id"], 1, 6050.0)
    return trade_id


class TestTraderServiceWiring:
    """Smoke tests covering the surface that trade_service actually calls."""

    async def test_request_modify_routes_to_modify_order_per_bracket(
        self, controller, mock_ibkr, db
    ):
        """tighter-stop / dynamic-level subscriber both call request_modify
        with new_stop_price; the controller must hit modify_order once per
        live bracket (not cancel-and-replace)."""
        trade_id = await _open_trade_with_brackets(controller, mock_ibkr, db)

        ok, err = await controller.request_modify(trade_id, new_stop_price=6045.0)

        assert ok is True, f"unexpected modify error: {err!r}"
        # 2 brackets → 2 modify_order calls with the new aux.
        aux_calls = [
            c
            for c in mock_ibkr.modify_order.await_args_list
            if c.kwargs.get("new_aux_price") == 6045.0
        ]
        assert len(aux_calls) == 2

    async def test_request_close_routes_to_shape_a(self, controller, mock_ibkr, db):
        """Manual close path: cancel TPs, MKT exit at remaining qty, cancel SLs."""
        trade_id = await _open_trade_with_brackets(controller, mock_ibkr, db)
        repo = TradeRepository(db)
        trade = await repo.get_trade_by_id(trade_id)
        assert trade is not None

        ok = await controller.request_close(trade, exit_reason="test_close")

        assert ok is True
        mock_ibkr.place_market_order.assert_awaited_once()
        # 2 brackets × 2 children (TP + SL) → 4 cancel_order calls.
        assert mock_ibkr.cancel_order.await_count >= 4

        after = await repo.get_trade_by_id(trade_id)
        assert after is not None
        # Post-migration 145: bracket_state is folded into trades.status. The
        # close path leaves status='closing' until the IBKR market exit fills
        # (then finalize_close → 'closed'). In this test the place_market_order
        # mock returns an orderId but no fill event is delivered, so we stop at
        # 'closing'.
        assert after["status"] == "closing"
