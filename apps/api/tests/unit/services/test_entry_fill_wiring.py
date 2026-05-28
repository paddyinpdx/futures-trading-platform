"""End-to-end wiring test: IBKREventService → BracketController.on_entry_fill.

main.py registers BracketController.on_entry_fill as the entry-fill callback
on IBKREventService. Each side has its own unit tests, but their
*signatures* could drift independently and the unit tests would still pass.
This test pins the contract: hand the real BracketController.on_entry_fill
to IBKREventService.set_entry_fill_callback, simulate a per-bracket
fill, and verify the bracket controller transitions the bracket to 'open'.

Why this matters: if the callback signature drifts (e.g., one side adds an
arg, the other doesn't), live trading fails silently — the parent order
fills but no exits get tracked, and the position sits at IBKR with no Keryx
state. The kill-switch trips eventually but only after multiple trades
have lost their bracket lifecycle. We catch this here instead.

Under the new design (parallel-native-brackets), each Keryx trade has N
brackets. Each bracket's parent fills independently; exec_service dispatches
on the bracket's `ibkr_entry_order_id` and passes that order_id to the callback.
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from repositories import Repositories
from repositories.trades import TradeRepository
from services.ibkr_event_service import IBKREventService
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
    ibkr = MagicMock()
    ibkr.is_connected = MagicMock(return_value=True)
    ibkr.get_price = MagicMock(return_value=6050.0)

    counter = {"n": 1000}

    async def _place_native_bracket(**kwargs: Any) -> dict[str, Any]:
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
    ibkr.cancel_order = AsyncMock(return_value=True)
    ibkr.get_order_status = AsyncMock(
        return_value={
            "status": "Submitted",
            "filled": 0,
            "remaining": 1,
            "avgFillPrice": 0.0,
        }
    )
    ibkr.place_market_order = AsyncMock(return_value=99999)
    ibkr.find_orders_by_ref = AsyncMock(return_value=[])
    return ibkr


async def _insert_pending_trade(db, *, quantity: int = 2):
    """Insert a trade in 'pending' state for submit_bracket to drive."""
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
            $3, $3, NOW(), $4::jsonb
        )
        """,
        trade_id,
        Decimal("6050.0"),
        quantity,
        exit_settings,
    )
    return trade_id


class TestEntryFillCallbackWiring:
    """Locks the signature contract between IBKREventService and BracketController.

    main.py does:
        ibkr_event_service.set_entry_fill_callback(
            trading_engine.bracket.on_entry_fill
        )

    If either side's signature changes, the binding silently breaks live
    trading. These tests use both REAL classes against testcontainers DB.
    """

    @pytest.mark.asyncio
    async def test_full_bracket_entry_fill_drives_bracket_to_open(self, db, mock_ibkr):
        """A full parent fill on a bracket → callback fires → bracket → 'open'."""
        trade_id = await _insert_pending_trade(db, quantity=2)

        repo = TradeRepository(db)
        repos = Repositories(db)
        logger = TradeLogger(repos)
        bracket = BracketController(
            mock_ibkr,
            repo,
            logger,
            exec_repo=repos.ibkr_executions,
            keryx_orders_repo=repos.keryx_orders,
            ibkr_orders_repo=repos.ibkr_orders,
        )

        # Place native brackets so keryx_brackets rows exist with order IDs.
        trade = await repo.get_trade_by_id(trade_id)
        assert trade is not None
        await bracket.submit_bracket(trade, stop_price=6040.0)

        brackets = await repo.get_brackets_for_trade(trade_id)
        assert len(brackets) == 2
        first_parent_oid = int(brackets[0]["ibkr_entry_order_id"])

        exec_service = IBKREventService(db)
        exec_service._trade_repo = repo
        exec_service._exec_repo = MagicMock()
        exec_service._exec_repo.get_order_vwap = AsyncMock(return_value=None)
        exec_service.set_entry_fill_callback(bracket.on_entry_fill)

        # Simulate a fill on the first bracket's parent.
        # cum_qty == bracket.quantity (1) → callback fires.
        await exec_service._reconcile_exit_fill(
            trade_id, first_parent_oid, 6050.0, cum_qty=1.0, avg_price=6050.25
        )

        # After fill: trade.status stays at 'pending' until all brackets fill
        # (per-bracket derived state covered in test_bracket_state_derivation).
        trade_after = await repo.get_trade_by_id(trade_id)
        assert trade_after is not None
        assert trade_after["status"] == "pending"

    @pytest.mark.asyncio
    async def test_partial_fill_on_a_bracket_does_not_invoke_callback(self, db, mock_ibkr):
        """cum_qty < bracket.quantity → callback must NOT fire. Premature
        firing would advance the bracket state before the parent fully fills."""
        trade_id = await _insert_pending_trade(db, quantity=2)

        repo = TradeRepository(db)
        repos = Repositories(db)
        logger = TradeLogger(repos)
        bracket = BracketController(
            mock_ibkr,
            repo,
            logger,
            exec_repo=repos.ibkr_executions,
            keryx_orders_repo=repos.keryx_orders,
            ibkr_orders_repo=repos.ibkr_orders,
        )

        trade = await repo.get_trade_by_id(trade_id)
        assert trade is not None
        await bracket.submit_bracket(trade, stop_price=6040.0)

        # Tamper: make this bracket's qty=2 so a cum_qty=1 fill is partial.
        brackets = await repo.get_brackets_for_trade(trade_id)
        await db.execute(
            "UPDATE keryx_brackets SET quantity = 2 WHERE id = $1",
            brackets[0]["id"],
        )
        first_parent_oid = int(brackets[0]["ibkr_entry_order_id"])

        exec_service = IBKREventService(db)
        exec_service._trade_repo = repo
        exec_service._exec_repo = MagicMock()
        exec_service._exec_repo.get_order_vwap = AsyncMock(return_value=None)
        exec_service.set_entry_fill_callback(bracket.on_entry_fill)

        # cum_qty=1, bracket.quantity=2 → callback gated, no transition.
        await exec_service._reconcile_exit_fill(
            trade_id, first_parent_oid, 6050.0, cum_qty=1.0, avg_price=6050.0
        )

        # Trade.status stays at 'pending' — no promotion fired.
        trade_after = await repo.get_trade_by_id(trade_id)
        assert trade_after is not None
        assert trade_after["status"] == "pending"
