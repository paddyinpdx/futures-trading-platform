"""
Unit tests for IBKRExecutionService._reconcile_exit_fill().

Tests that stop, exit, and entry order fills are correctly handled:
- Stop fills → reconcile (captures slippage)
- Exit fills → reconcile
- Entry fills → skip
- Unknown orders → skip
"""

from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from services.ibkr_execution_service import IBKRExecutionService


@pytest.fixture
def mock_db():
    return MagicMock()


@pytest.fixture
def service(mock_db):
    svc = IBKRExecutionService(mock_db)
    svc._trade_repo = MagicMock()
    svc._trade_repo.get_trade_by_id = AsyncMock()
    svc._trade_repo.reconcile_exit_price = AsyncMock()
    return svc


def make_trade_row(
    *,
    trade_id=None,
    entry_order_id="100",
    stop_order_id="101",
    exit_order_ids=None,
    exit_price=6050.0,
    pnl_points=10.0,
):
    return {
        "id": trade_id or uuid4(),
        "entry_order_id": entry_order_id,
        "stop_order_id": stop_order_id,
        "exit_order_ids": exit_order_ids or [],
        "exit_price": exit_price,
        "pnl_points": pnl_points,
    }


class TestReconcileExitFill:
    """Tests for _reconcile_exit_fill()."""

    @pytest.mark.asyncio
    async def test_reconciles_stop_order_fill(self, service):
        """Stop order fill → reconcile_exit_price called (captures slippage)."""
        trade_id = uuid4()
        trade = make_trade_row(trade_id=trade_id, stop_order_id="101")
        updated = {**trade, "exit_price": 6054.00, "pnl_points": -4.0}
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._trade_repo.reconcile_exit_price = AsyncMock(return_value=updated)

        await service._reconcile_exit_fill(trade_id, 101, 6054.00)

        service._trade_repo.reconcile_exit_price.assert_called_once_with(trade_id, 6054.00)

    @pytest.mark.asyncio
    async def test_reconciles_exit_order_fill(self, service):
        """Exit order fill → reconcile_exit_price called."""
        trade_id = uuid4()
        trade = make_trade_row(trade_id=trade_id, exit_order_ids=["200"])
        updated = {**trade, "exit_price": 6055.00, "pnl_points": 5.0}
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._trade_repo.reconcile_exit_price = AsyncMock(return_value=updated)

        await service._reconcile_exit_fill(trade_id, 200, 6055.00)

        service._trade_repo.reconcile_exit_price.assert_called_once_with(trade_id, 6055.00)

    @pytest.mark.asyncio
    async def test_skips_entry_order_fill(self, service):
        """Entry order fill → no reconciliation."""
        trade_id = uuid4()
        trade = make_trade_row(trade_id=trade_id, entry_order_id="100")
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)

        await service._reconcile_exit_fill(trade_id, 100, 6050.00)

        service._trade_repo.reconcile_exit_price.assert_not_called()

    @pytest.mark.asyncio
    async def test_skips_unknown_order(self, service):
        """Order not matching entry, stop, or exit_order_ids → no reconciliation."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id,
            entry_order_id="100",
            stop_order_id="101",
            exit_order_ids=["200"],
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)

        await service._reconcile_exit_fill(trade_id, 999, 6050.00)

        service._trade_repo.reconcile_exit_price.assert_not_called()

    @pytest.mark.asyncio
    async def test_skips_when_trade_not_found(self, service):
        """Trade not found → graceful return, no reconciliation."""
        trade_id = uuid4()
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=None)

        await service._reconcile_exit_fill(trade_id, 101, 6050.00)

        service._trade_repo.reconcile_exit_price.assert_not_called()

    @pytest.mark.asyncio
    async def test_exception_does_not_propagate(self, service):
        """Reconciliation error → caught, does not crash."""
        trade_id = uuid4()
        trade = make_trade_row(trade_id=trade_id, stop_order_id="101")
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._trade_repo.reconcile_exit_price = AsyncMock(side_effect=Exception("DB error"))

        # Should not raise
        await service._reconcile_exit_fill(trade_id, 101, 6054.00)
