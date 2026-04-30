"""End-to-end wiring test: IBKRExecutionService → BracketController.on_entry_fill.

main.py registers BracketController.on_entry_fill as the entry-fill callback
on IBKRExecutionService. Each side has its own unit tests, but their
*signatures* could drift independently and the unit tests would still pass.
This test pins the contract: hand the real BracketController.on_entry_fill
to IBKRExecutionService.set_entry_fill_callback, simulate a fill, and verify
the bracket controller actually places exits.

Why this matters: if the callback signature drifts (e.g., one side adds an
arg, the other doesn't), live trading fails silently — the parent order
fills but no exits get placed, and the position sits at IBKR with no stop.
The kill-switch trips eventually but only after 3 trades have lost their
brackets. We catch this here instead.
"""

from __future__ import annotations

import json
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from repositories import Repositories
from repositories.trades import TradeRepository
from services.ibkr_execution_service import IBKRExecutionService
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
    # get_price is consulted by the marketability check; must return a real number,
    # not a MagicMock, to avoid TypeError on comparisons.
    ibkr.get_price = MagicMock(return_value=6050.0)
    ibkr.place_oca_exits = AsyncMock(
        return_value={
            "ok": True,
            "stop_order_id": 200,
            "tp_order_ids": {
                "201": {"target_index": 0, "level": "tp1", "quantity": 1},
                "202": {"target_index": 1, "level": "tp2", "quantity": 1},
            },
            "error": None,
        }
    )
    ibkr.place_emergency_stop = AsyncMock(return_value=999)
    # verify-after-place: every queried order reports alive with remaining > 0.
    ibkr.get_order_status = AsyncMock(
        return_value={
            "status": "Submitted",
            "filled": 0,
            "remaining": 1,
            "avgFillPrice": 0.0,
        }
    )
    ibkr.cancel_order = AsyncMock(return_value=True)
    return ibkr


async def _insert_awaiting_entry_trade(db, *, entry_order_id: str = "100", quantity: int = 2):
    """Insert a trade in 'awaiting_entry' state — parent placed, waiting for fill."""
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
        INSERT INTO trades (
            id, ticker, direction, entry_price, trading_account, status,
            quantity, remaining_quantity, initial_quantity,
            opened_at, exit_settings, bracket_state,
            entry_order_id
        ) VALUES (
            $1, 'MES', 'long', $2, 'Test', 'open',
            $3, $3, $3, NOW(), $4::jsonb, 'awaiting_entry', $5
        )
        """,
        trade_id,
        Decimal("6050.0"),
        quantity,
        exit_settings,
        entry_order_id,
    )
    return trade_id


# =============================================================================
# Wiring contract
# =============================================================================


class TestEntryFillCallbackWiring:
    """The signature contract between IBKRExecutionService and BracketController.

    main.py does:
        ibkr_execution_service.set_entry_fill_callback(
            trading_engine.bracket.on_entry_fill
        )

    If either side's signature changes, this binding silently breaks live
    trading. These tests use both REAL classes to lock the contract.
    """

    @pytest.mark.asyncio
    async def test_full_entry_fill_drives_bracket_to_open(self, db, mock_ibkr):
        """A full parent fill → callback fires → bracket places OCA + transitions to 'open'."""
        trade_id = await _insert_awaiting_entry_trade(db, entry_order_id="100", quantity=2)

        # Real BracketController; mock the broker only.
        repo = TradeRepository(db)
        repos = Repositories(db)
        logger = TradeLogger(repos)
        bracket = BracketController(mock_ibkr, repo, logger)

        # Real IBKRExecutionService; bracket on_entry_fill is the registered callback.
        exec_service = IBKRExecutionService(db)
        exec_service._trade_repo = repo
        exec_service._exec_repo = MagicMock()
        exec_service._exec_repo.get_order_vwap = AsyncMock(return_value=None)
        exec_service.set_entry_fill_callback(bracket.on_entry_fill)

        # Simulate a fill arriving from IBKR for the parent order (id=100).
        # cum_qty == quantity → callback fires.
        await exec_service._reconcile_exit_fill(
            trade_id, 100, 6050.0, cum_qty=2.0, avg_price=6050.25
        )

        # The full chain: callback → bracket.on_entry_fill → place_oca_exits → DB update.
        mock_ibkr.place_oca_exits.assert_awaited_once()

        row = await db.fetchrow("SELECT * FROM trades WHERE id = $1", trade_id)
        assert row["bracket_state"] == "open", (
            "After the callback fires, bracket should have transitioned out of "
            "awaiting_entry into 'open' (exits placed)"
        )
        assert row["stop_order_id"] == "200"
        tp_ids = row["tp_order_ids"]
        if isinstance(tp_ids, str):
            tp_ids = json.loads(tp_ids)
        assert set(tp_ids.keys()) == {"201", "202"}

    @pytest.mark.asyncio
    async def test_partial_fill_does_not_invoke_bracket(self, db, mock_ibkr):
        """Partial fill (cum_qty < quantity) → no callback → bracket stays 'awaiting_entry'.

        Premature exit placement on partial fills would create a smaller-than-position
        OCA group; remaining contracts would be unprotected.
        """
        trade_id = await _insert_awaiting_entry_trade(db, entry_order_id="100", quantity=2)

        repo = TradeRepository(db)
        repos = Repositories(db)
        logger = TradeLogger(repos)
        bracket = BracketController(mock_ibkr, repo, logger)

        exec_service = IBKRExecutionService(db)
        exec_service._trade_repo = repo
        exec_service._exec_repo = MagicMock()
        exec_service._exec_repo.get_order_vwap = AsyncMock(return_value=None)
        exec_service.set_entry_fill_callback(bracket.on_entry_fill)

        # Partial: cum=1 of 2. Callback must NOT fire.
        await exec_service._reconcile_exit_fill(
            trade_id, 100, 6050.0, cum_qty=1.0, avg_price=6050.0
        )

        mock_ibkr.place_oca_exits.assert_not_awaited()
        row = await db.fetchrow("SELECT bracket_state FROM trades WHERE id = $1", trade_id)
        assert row["bracket_state"] == "awaiting_entry"
