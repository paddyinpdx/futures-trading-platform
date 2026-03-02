"""
Unit tests for IBKRExecutionService._reconcile_exit_fill().

Tests that stop, exit, and entry order fills are correctly handled:

Closed trades (slippage reconciliation):
- Stop fills → reconcile_exit_price (captures slippage)
- Exit fills → reconcile_exit_price
- Entry fills → skip
- Unknown orders → skip
- Uses avg_price when available, falls back to fill_price

Closing/open trades (fill-driven finalization):
- Full fill (cumQty >= remaining) → finalize_callback called
- Partial fill → no finalize, logs progress
- No finalize_callback set → no crash
- Uses avg_price when available, falls back to fill_price
- Open trades handled same as closing (race condition fix)

Edge cases:
- Trade not found → graceful return
- Exception → caught, does not crash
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
    status="closed",
    entry_order_id="100",
    stop_order_id="101",
    exit_order_ids=None,
    exit_price=6050.0,
    pnl_points=10.0,
    quantity=1,
    remaining_quantity=1,
):
    return {
        "id": trade_id or uuid4(),
        "status": status,
        "entry_order_id": entry_order_id,
        "stop_order_id": stop_order_id,
        "exit_order_ids": exit_order_ids or [],
        "exit_price": exit_price,
        "pnl_points": pnl_points,
        "quantity": quantity,
        "remaining_quantity": remaining_quantity,
    }


# =============================================================================
# Closed trades — slippage reconciliation (existing behavior)
# =============================================================================


class TestReconcileExitFillClosed:
    """Tests for _reconcile_exit_fill() with status='closed' (slippage reconciliation)."""

    @pytest.mark.asyncio
    async def test_reconciles_stop_order_fill(self, service):
        """Stop order fill on closed trade → reconcile_exit_price called."""
        trade_id = uuid4()
        trade = make_trade_row(trade_id=trade_id, status="closed", stop_order_id="101")
        updated = {**trade, "exit_price": 6054.00, "pnl_points": -4.0}
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._trade_repo.reconcile_exit_price = AsyncMock(return_value=updated)

        await service._reconcile_exit_fill(trade_id, 101, 6054.00)

        service._trade_repo.reconcile_exit_price.assert_called_once_with(trade_id, 6054.00)

    @pytest.mark.asyncio
    async def test_reconciles_exit_order_fill(self, service):
        """Exit order fill on closed trade → reconcile_exit_price called."""
        trade_id = uuid4()
        trade = make_trade_row(trade_id=trade_id, status="closed", exit_order_ids=["200"])
        updated = {**trade, "exit_price": 6055.00, "pnl_points": 5.0}
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._trade_repo.reconcile_exit_price = AsyncMock(return_value=updated)

        await service._reconcile_exit_fill(trade_id, 200, 6055.00)

        service._trade_repo.reconcile_exit_price.assert_called_once_with(trade_id, 6055.00)

    @pytest.mark.asyncio
    async def test_closed_uses_avg_price_when_available(self, service):
        """Closed trade with avg_price > 0 → reconcile uses avg_price."""
        trade_id = uuid4()
        trade = make_trade_row(trade_id=trade_id, status="closed", stop_order_id="101")
        updated = {**trade, "exit_price": 6035.25, "pnl_points": -14.75}
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._trade_repo.reconcile_exit_price = AsyncMock(return_value=updated)

        await service._reconcile_exit_fill(trade_id, 101, 6035.00, cum_qty=1.0, avg_price=6035.25)

        service._trade_repo.reconcile_exit_price.assert_called_once_with(trade_id, 6035.25)

    @pytest.mark.asyncio
    async def test_closed_falls_back_to_fill_price_when_avg_zero(self, service):
        """Closed trade with avg_price=0 → reconcile uses fill_price."""
        trade_id = uuid4()
        trade = make_trade_row(trade_id=trade_id, status="closed", stop_order_id="101")
        updated = {**trade, "exit_price": 6035.00, "pnl_points": -15.0}
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._trade_repo.reconcile_exit_price = AsyncMock(return_value=updated)

        await service._reconcile_exit_fill(trade_id, 101, 6035.00, cum_qty=1.0, avg_price=0.0)

        service._trade_repo.reconcile_exit_price.assert_called_once_with(trade_id, 6035.00)

    @pytest.mark.asyncio
    async def test_skips_entry_order_fill(self, service):
        """Entry order fill → no reconciliation (handled by check_live_orders)."""
        trade_id = uuid4()
        trade = make_trade_row(trade_id=trade_id, status="closed", entry_order_id="100")
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)

        await service._reconcile_exit_fill(trade_id, 100, 6050.00)

        service._trade_repo.reconcile_exit_price.assert_not_called()

    @pytest.mark.asyncio
    async def test_skips_unknown_order(self, service):
        """Order not matching entry, stop, or exit_order_ids → no reconciliation."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id,
            status="closed",
            entry_order_id="100",
            stop_order_id="101",
            exit_order_ids=["200"],
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)

        await service._reconcile_exit_fill(trade_id, 999, 6050.00)

        service._trade_repo.reconcile_exit_price.assert_not_called()


# =============================================================================
# Closing trades — fill-driven finalization
# =============================================================================


class TestReconcileExitFillClosing:
    """Tests for _reconcile_exit_fill() with status='closing' (fill confirmation)."""

    @pytest.mark.asyncio
    async def test_full_fill_calls_finalize(self, service):
        """Closing trade + cumQty >= remaining → finalize_callback called with avg_price."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id,
            status="closing",
            stop_order_id="101",
            remaining_quantity=1,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(trade_id, 101, 6035.00, cum_qty=1.0, avg_price=6035.25)

        finalize.assert_called_once_with(trade_id, 6035.25)

    @pytest.mark.asyncio
    async def test_full_fill_uses_fill_price_when_avg_price_zero(self, service):
        """avg_price=0 (not available) → falls back to fill_price."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id,
            status="closing",
            stop_order_id="101",
            remaining_quantity=1,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(trade_id, 101, 6035.00, cum_qty=1.0, avg_price=0.0)

        finalize.assert_called_once_with(trade_id, 6035.00)

    @pytest.mark.asyncio
    async def test_partial_fill_does_not_finalize(self, service):
        """Closing trade + cumQty < remaining → no finalize, logs progress."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id,
            status="closing",
            stop_order_id="101",
            remaining_quantity=3,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(trade_id, 101, 6035.00, cum_qty=1.0, avg_price=6035.00)

        finalize.assert_not_called()
        # reconcile_exit_price should also NOT be called (trade is still closing)
        service._trade_repo.reconcile_exit_price.assert_not_called()

    @pytest.mark.asyncio
    async def test_full_fill_multi_contract(self, service):
        """Multi-contract trade: cumQty reaches remaining_quantity → finalize."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id,
            status="closing",
            stop_order_id="101",
            remaining_quantity=3,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(trade_id, 101, 6035.00, cum_qty=3.0, avg_price=6035.50)

        finalize.assert_called_once_with(trade_id, 6035.50)

    @pytest.mark.asyncio
    async def test_closing_trade_no_callback_set(self, service):
        """Closing trade fully filled but no finalize_callback → no crash."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id,
            status="closing",
            stop_order_id="101",
            remaining_quantity=1,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        # Don't set finalize_callback — it defaults to None

        # Should not raise
        await service._reconcile_exit_fill(trade_id, 101, 6035.00, cum_qty=1.0, avg_price=6035.00)

    @pytest.mark.asyncio
    async def test_closing_exit_order_fill_finalizes(self, service):
        """Exit order (not stop) on closing trade → also triggers finalize."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id,
            status="closing",
            exit_order_ids=["200"],
            remaining_quantity=1,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(trade_id, 200, 6060.00, cum_qty=1.0, avg_price=6060.00)

        finalize.assert_called_once_with(trade_id, 6060.00)


# =============================================================================
# Open trades — treated same as closing (race condition fix)
# =============================================================================


class TestReconcileExitFillOpen:
    """Open trades with exit fills should finalize (fill arrived before set_closing)."""

    @pytest.mark.asyncio
    async def test_open_trade_stop_fill_finalizes(self, service):
        """Open trade with stop fill → finalize called (race: fill before set_closing)."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id, status="open", stop_order_id="101", remaining_quantity=1
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(trade_id, 101, 6035.00, cum_qty=1.0, avg_price=6035.25)

        finalize.assert_called_once_with(trade_id, 6035.25)
        service._trade_repo.reconcile_exit_price.assert_not_called()

    @pytest.mark.asyncio
    async def test_open_trade_exit_order_fill_finalizes(self, service):
        """Open trade with exit order fill → finalize called."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id,
            status="open",
            exit_order_ids=["200"],
            remaining_quantity=1,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(trade_id, 200, 6060.00, cum_qty=1.0, avg_price=6060.00)

        finalize.assert_called_once_with(trade_id, 6060.00)


# =============================================================================
# Edge cases
# =============================================================================


class TestReconcileExitFillEdgeCases:
    """Edge cases for _reconcile_exit_fill()."""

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
        trade = make_trade_row(trade_id=trade_id, status="closed", stop_order_id="101")
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._trade_repo.reconcile_exit_price = AsyncMock(side_effect=Exception("DB error"))

        # Should not raise
        await service._reconcile_exit_fill(trade_id, 101, 6054.00)
