"""
Unit tests for IBKRExecutionService._reconcile_exit_fill().

Tests that stop, exit, and entry order fills are correctly handled:

Closed trades (slippage reconciliation):
- Stop fills → reconcile_exit_price (captures slippage)
- Exit fills → reconcile_exit_price
- Entry fills → skip
- Unknown orders → skip
- Uses avg_price when available, falls back to fill_price

Closing trades (fill-driven finalization):
- Full fill (cumQty >= remaining) → finalize_callback called
- Partial fill → no finalize, logs progress
- No finalize_callback set → no crash
- Uses avg_price when available, falls back to fill_price

Open trades — stop fills (race condition safety net):
- Stop fills on open trades → finalize when fully filled
- Exit fills on open trades → reconcile scale-out only, NEVER finalize

Edge cases:
- Trade not found → graceful return
- Exception → caught, does not crash
"""

from decimal import Decimal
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
    svc._trade_repo.reconcile_latest_partial_exit = AsyncMock()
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
    async def test_zero_remaining_quantity_calls_finalize(self, service):
        """remaining_quantity=0 (all contracts scaled out) + cum_qty=0 → finalize fires.

        Bug regression: Python's `0 or quantity` evaluates to `quantity` (falsy 0),
        so the old code `remaining or quantity` would use quantity instead of 0,
        making `cum_qty >= remaining` fail. The fix uses `is not None` check.
        """
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id,
            status="closing",
            stop_order_id="101",
            remaining_quantity=0,
            quantity=3,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(trade_id, 101, 6035.00, cum_qty=0.0, avg_price=6035.25)

        finalize.assert_called_once_with(trade_id, 6035.25)

    @pytest.mark.asyncio
    async def test_none_remaining_quantity_falls_back_to_quantity(self, service):
        """remaining_quantity=None → falls back to quantity field."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id,
            status="closing",
            stop_order_id="101",
            remaining_quantity=None,
            quantity=2,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        # cum_qty=2 >= quantity=2 → finalize
        await service._reconcile_exit_fill(trade_id, 101, 6035.00, cum_qty=2.0, avg_price=6035.50)

        finalize.assert_called_once_with(trade_id, 6035.50)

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
# Open trades — stop fills (race condition safety net)
# =============================================================================


class TestReconcileOpenStop:
    """Stop fills on open trades should finalize (fill arrived before set_closing)."""

    @pytest.mark.asyncio
    async def test_stop_fill_finalizes(self, service):
        """Open trade with stop fill → finalize called with avg_price."""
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
    async def test_stop_fill_uses_fill_price_when_avg_zero(self, service):
        """avg_price=0 → falls back to fill_price for stop finalization."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id, status="open", stop_order_id="101", remaining_quantity=1
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(trade_id, 101, 6035.00, cum_qty=1.0, avg_price=0.0)

        finalize.assert_called_once_with(trade_id, 6035.00)

    @pytest.mark.asyncio
    async def test_stop_partial_fill_does_not_finalize(self, service):
        """Open trade, cumQty < remaining → no finalize."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id, status="open", stop_order_id="101", remaining_quantity=3
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(trade_id, 101, 6035.00, cum_qty=1.0, avg_price=6035.00)

        finalize.assert_not_called()

    @pytest.mark.asyncio
    async def test_stop_fill_multi_contract(self, service):
        """Open trade, cumQty=3, remaining=3 → finalize."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id, status="open", stop_order_id="101", remaining_quantity=3
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(trade_id, 101, 6035.00, cum_qty=3.0, avg_price=6035.50)

        finalize.assert_called_once_with(trade_id, 6035.50)

    @pytest.mark.asyncio
    async def test_stop_fill_no_callback(self, service):
        """Open trade, stop fill, no callback → no crash."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id, status="open", stop_order_id="101", remaining_quantity=1
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        # No finalize callback set

        await service._reconcile_exit_fill(trade_id, 101, 6035.00, cum_qty=1.0, avg_price=6035.00)


# =============================================================================
# Open trades — scale-out exit fills (core bug fix)
# =============================================================================


class TestReconcileOpenScaleOut:
    """Scale-out exit fills on open trades must NEVER finalize."""

    @pytest.mark.asyncio
    async def test_scale_out_fill_does_not_finalize(self, service):
        """Exit order fill on open trade → reconcile, never finalize."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id,
            status="open",
            exit_order_ids=["200"],
            remaining_quantity=1,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._trade_repo.reconcile_latest_partial_exit = AsyncMock(
            return_value=Decimal("6764.00")
        )
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(trade_id, 200, 6764.25, cum_qty=2.0, avg_price=6764.25)

        finalize.assert_not_called()
        service._trade_repo.reconcile_latest_partial_exit.assert_called_once_with(trade_id, 6764.25)

    @pytest.mark.asyncio
    async def test_cum_qty_exceeds_remaining_does_not_finalize(self, service):
        """Exact bug regression: cumQty > remaining but trade is open → no finalize."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id,
            status="open",
            exit_order_ids=["200"],
            remaining_quantity=1,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._trade_repo.reconcile_latest_partial_exit = AsyncMock(
            return_value=Decimal("6764.00")
        )
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(trade_id, 200, 6764.25, cum_qty=5.0, avg_price=6764.25)

        finalize.assert_not_called()

    @pytest.mark.asyncio
    async def test_reconciles_with_avg_price(self, service):
        """Scale-out fill uses avg_price for reconciliation."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id,
            status="open",
            exit_order_ids=["200"],
            remaining_quantity=1,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._trade_repo.reconcile_latest_partial_exit = AsyncMock(
            return_value=Decimal("6764.00")
        )
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(trade_id, 200, 6764.00, cum_qty=2.0, avg_price=6764.25)

        service._trade_repo.reconcile_latest_partial_exit.assert_called_once_with(trade_id, 6764.25)

    @pytest.mark.asyncio
    async def test_reconciles_with_fill_price_when_avg_zero(self, service):
        """avg_price=0 → reconcile uses fill_price."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id,
            status="open",
            exit_order_ids=["200"],
            remaining_quantity=1,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._trade_repo.reconcile_latest_partial_exit = AsyncMock(
            return_value=Decimal("6764.00")
        )
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(trade_id, 200, 6764.25, cum_qty=2.0, avg_price=0.0)

        service._trade_repo.reconcile_latest_partial_exit.assert_called_once_with(trade_id, 6764.25)

    @pytest.mark.asyncio
    async def test_after_prior_scale_out(self, service):
        """Second scale-out fill (order 201) still does NOT finalize."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id,
            status="open",
            exit_order_ids=["200", "201"],
            remaining_quantity=1,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._trade_repo.reconcile_latest_partial_exit = AsyncMock(
            return_value=Decimal("6770.00")
        )
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(trade_id, 201, 6770.50, cum_qty=1.0, avg_price=6770.50)

        finalize.assert_not_called()
        service._trade_repo.reconcile_latest_partial_exit.assert_called_once_with(trade_id, 6770.50)

    @pytest.mark.asyncio
    async def test_first_of_multiple_exit_orders(self, service):
        """First exit order fill with remaining=2 → no finalize."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id,
            status="open",
            exit_order_ids=["200", "201"],
            remaining_quantity=2,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._trade_repo.reconcile_latest_partial_exit = AsyncMock(
            return_value=Decimal("6764.00")
        )
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(trade_id, 200, 6764.25, cum_qty=2.0, avg_price=6764.25)

        finalize.assert_not_called()

    @pytest.mark.asyncio
    async def test_reconcile_exception_does_not_crash(self, service):
        """Exception in _reconcile_scale_out_fill → caught, no crash."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id,
            status="open",
            exit_order_ids=["200"],
            remaining_quantity=1,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._trade_repo.reconcile_latest_partial_exit = AsyncMock(
            side_effect=Exception("DB error")
        )
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        # Should not raise
        await service._reconcile_exit_fill(trade_id, 200, 6764.25, cum_qty=2.0, avg_price=6764.25)

        finalize.assert_not_called()


# =============================================================================
# Multi-step scale-out sequences
# =============================================================================


class TestReconcileScaleOutSequence:
    """Multi-step scenarios testing realistic fill sequences."""

    @pytest.mark.asyncio
    async def test_scale_out_then_stop_close(self, service):
        """KL TP scale-out fill → reconcile. Then stop fill on closing trade → finalize."""
        trade_id = uuid4()
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        # Step 1: Scale-out fill arrives while trade is open
        trade_open = make_trade_row(
            trade_id=trade_id,
            status="open",
            exit_order_ids=["200"],
            stop_order_id="101",
            remaining_quantity=1,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade_open)
        service._trade_repo.reconcile_latest_partial_exit = AsyncMock(
            return_value=Decimal("6764.00")
        )

        await service._reconcile_exit_fill(trade_id, 200, 6764.25, cum_qty=2.0, avg_price=6764.25)

        finalize.assert_not_called()
        service._trade_repo.reconcile_latest_partial_exit.assert_called_once()

        # Step 2: Trade enters closing, stop fills
        trade_closing = make_trade_row(
            trade_id=trade_id,
            status="closing",
            exit_order_ids=["200"],
            stop_order_id="101",
            remaining_quantity=1,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade_closing)

        await service._reconcile_exit_fill(trade_id, 101, 6740.00, cum_qty=1.0, avg_price=6740.50)

        finalize.assert_called_once_with(trade_id, 6740.50)

    @pytest.mark.asyncio
    async def test_scale_out_then_full_close_exit(self, service):
        """Scale-out fill → reconcile. Then close_trade exit fill → finalize."""
        trade_id = uuid4()
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        # Step 1: Scale-out fill
        trade_open = make_trade_row(
            trade_id=trade_id,
            status="open",
            exit_order_ids=["200"],
            stop_order_id="101",
            remaining_quantity=1,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade_open)
        service._trade_repo.reconcile_latest_partial_exit = AsyncMock(
            return_value=Decimal("6764.00")
        )

        await service._reconcile_exit_fill(trade_id, 200, 6764.25, cum_qty=2.0, avg_price=6764.25)
        finalize.assert_not_called()

        # Step 2: Full close via exit order (closing status)
        trade_closing = make_trade_row(
            trade_id=trade_id,
            status="closing",
            exit_order_ids=["200", "201"],
            stop_order_id="101",
            remaining_quantity=1,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade_closing)

        await service._reconcile_exit_fill(trade_id, 201, 6780.00, cum_qty=1.0, avg_price=6780.00)

        finalize.assert_called_once_with(trade_id, 6780.00)

    @pytest.mark.asyncio
    async def test_multiple_scale_outs_then_stop(self, service):
        """Two scale-out fills → reconcile each. Stop fills remaining → finalize."""
        trade_id = uuid4()
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        # Step 1: First scale-out
        trade_3_remaining = make_trade_row(
            trade_id=trade_id,
            status="open",
            exit_order_ids=["200"],
            stop_order_id="101",
            remaining_quantity=2,
            quantity=3,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade_3_remaining)
        service._trade_repo.reconcile_latest_partial_exit = AsyncMock(
            return_value=Decimal("6764.00")
        )

        await service._reconcile_exit_fill(trade_id, 200, 6764.25, cum_qty=1.0, avg_price=6764.25)
        finalize.assert_not_called()

        # Step 2: Second scale-out
        trade_2_remaining = make_trade_row(
            trade_id=trade_id,
            status="open",
            exit_order_ids=["200", "201"],
            stop_order_id="101",
            remaining_quantity=1,
            quantity=3,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade_2_remaining)
        service._trade_repo.reconcile_latest_partial_exit = AsyncMock(
            return_value=Decimal("6770.00")
        )

        await service._reconcile_exit_fill(trade_id, 201, 6770.50, cum_qty=1.0, avg_price=6770.50)
        finalize.assert_not_called()

        # Step 3: Stop fills remaining
        trade_closing = make_trade_row(
            trade_id=trade_id,
            status="closing",
            exit_order_ids=["200", "201"],
            stop_order_id="101",
            remaining_quantity=1,
            quantity=3,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade_closing)

        await service._reconcile_exit_fill(trade_id, 101, 6740.00, cum_qty=1.0, avg_price=6740.00)

        finalize.assert_called_once_with(trade_id, 6740.00)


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

    @pytest.mark.asyncio
    async def test_entry_order_skip_on_open_trade(self, service):
        """Entry order fill on open trade → skip, no finalize or reconcile."""
        trade_id = uuid4()
        trade = make_trade_row(trade_id=trade_id, status="open", entry_order_id="100")
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(trade_id, 100, 6050.00)

        finalize.assert_not_called()
        service._trade_repo.reconcile_exit_price.assert_not_called()
        service._trade_repo.reconcile_latest_partial_exit.assert_not_called()

    @pytest.mark.asyncio
    async def test_unknown_order_skip_on_open_trade(self, service):
        """Unknown order on open trade → no action."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id,
            status="open",
            entry_order_id="100",
            stop_order_id="101",
            exit_order_ids=["200"],
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(trade_id, 999, 6050.00)

        finalize.assert_not_called()
        service._trade_repo.reconcile_exit_price.assert_not_called()
        service._trade_repo.reconcile_latest_partial_exit.assert_not_called()

    @pytest.mark.asyncio
    async def test_pending_trade_ignored(self, service):
        """Pending trade with stop fill → no action (not open/closing/closed)."""
        trade_id = uuid4()
        trade = make_trade_row(trade_id=trade_id, status="pending", stop_order_id="101")
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(trade_id, 101, 6035.00, cum_qty=1.0, avg_price=6035.00)

        finalize.assert_not_called()
        service._trade_repo.reconcile_exit_price.assert_not_called()
        service._trade_repo.reconcile_latest_partial_exit.assert_not_called()
