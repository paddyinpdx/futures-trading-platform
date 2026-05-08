"""
Unit tests for IBKRExecutionService._reconcile_exit_fill().

Tests that stop, exit, and entry order fills are correctly handled:

Closed trades (slippage reconciliation):
- Stop fills → reconcile_exit_by_order_id + recalculate_trade_pnl
- Exit fills → reconcile_exit_by_order_id + recalculate_trade_pnl
- Entry fills → skip
- Unknown orders → skip
- Uses VWAP from all stored fills (via get_order_vwap)

Closing trades (fill-driven finalization):
- Full fill (cumQty >= remaining) → finalize_callback called with VWAP
- Partial fill → no finalize, logs progress
- No finalize_callback set → no crash

Open trades — stop fills (race condition safety net):
- Stop fills on open trades → finalize when fully filled
- Exit fills on open trades → reconcile partial close only, NEVER finalize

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
    svc._trade_repo.reconcile_exit_by_order_id = AsyncMock()
    svc._trade_repo.recalculate_trade_pnl = AsyncMock()
    svc._trade_repo.set_closing = AsyncMock()
    # Keep old methods as mocks for assert_not_called checks
    svc._trade_repo.reconcile_exit_price = AsyncMock()
    svc._trade_repo.reconcile_latest_partial_exit = AsyncMock()
    svc._exec_repo = MagicMock()
    svc._exec_repo.get_order_vwap = AsyncMock(return_value=None)

    # Default: synthesize a bracket lookup from the active trade. Tests that
    # set get_trade_by_id with a trade whose stop_order_id matches the queried
    # orderId get a bracket back; otherwise None. This mirrors what the real
    # repository does for trades placed through the new BracketController.
    async def _fake_find_bracket_by_order_id(order_id_str: str):
        # AsyncMock.return_value is the resolved value; pull it directly so
        # the synthesized bracket reflects whatever trade the test set up.
        cur_trade = svc._trade_repo.get_trade_by_id.return_value
        if cur_trade is None:
            return None
        # Entry brackets reflect the original trade quantity; tests that need
        # finer-grained slicing should override find_bracket_by_order_id directly.
        bracket_qty = int(cur_trade.get("quantity") or 1)
        if cur_trade.get("entry_order_id") == order_id_str:
            return {
                "id": uuid4(),
                "trade_id": cur_trade["id"],
                "target_index": 0,
                "quantity": bracket_qty,
                "entry_order_id": order_id_str,
                "stop_order_id": cur_trade.get("stop_order_id"),
                "tp_order_id": None,
                "bracket_state": "awaiting_entry",
            }
        if cur_trade.get("stop_order_id") == order_id_str:
            return {
                "id": uuid4(),
                "trade_id": cur_trade["id"],
                "target_index": 0,
                "quantity": bracket_qty,
                "entry_order_id": cur_trade.get("entry_order_id"),
                "stop_order_id": order_id_str,
                "tp_order_id": None,
                "bracket_state": "open",
            }
        tp_oids = cur_trade.get("tp_order_ids") or {}
        if order_id_str in tp_oids:
            return {
                "id": uuid4(),
                "trade_id": cur_trade["id"],
                "target_index": int(tp_oids[order_id_str].get("target_index", 0)),
                "quantity": int(tp_oids[order_id_str].get("quantity", 1)),
                "entry_order_id": None,
                "stop_order_id": None,
                "tp_order_id": order_id_str,
                "bracket_state": "open",
            }
        return None

    svc._trade_repo.find_bracket_by_order_id = AsyncMock(side_effect=_fake_find_bracket_by_order_id)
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
        "tp_order_ids": {},
    }


# =============================================================================
# Closed trades — slippage reconciliation
# =============================================================================


class TestReconcileExitFillClosed:
    """Tests for _reconcile_exit_fill() with status='closed' (slippage reconciliation)."""

    @pytest.mark.asyncio
    async def test_reconciles_stop_order_fill(self, service):
        """Stop order fill on closed trade → reconcile_exit_by_order_id + recalculate_trade_pnl."""
        trade_id = uuid4()
        trade = make_trade_row(trade_id=trade_id, status="closed", stop_order_id="101")
        updated = {**trade, "exit_price": 6054.00, "pnl_points": -4.0}
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._trade_repo.reconcile_exit_by_order_id = AsyncMock(return_value=Decimal("6050.00"))
        service._trade_repo.recalculate_trade_pnl = AsyncMock(return_value=updated)

        await service._reconcile_exit_fill(trade_id, 101, 6054.00)

        service._trade_repo.reconcile_exit_by_order_id.assert_called_once_with(
            trade_id, "101", 6054.00
        )
        service._trade_repo.recalculate_trade_pnl.assert_called_once_with(trade_id)

    @pytest.mark.asyncio
    async def test_reconciles_exit_order_fill(self, service):
        """Exit order fill on closed trade → reconcile via order_id."""
        trade_id = uuid4()
        trade = make_trade_row(trade_id=trade_id, status="closed", exit_order_ids=["200"])
        updated = {**trade, "exit_price": 6055.00, "pnl_points": 5.0}
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._trade_repo.reconcile_exit_by_order_id = AsyncMock(return_value=Decimal("6050.00"))
        service._trade_repo.recalculate_trade_pnl = AsyncMock(return_value=updated)

        await service._reconcile_exit_fill(trade_id, 200, 6055.00)

        service._trade_repo.reconcile_exit_by_order_id.assert_called_once_with(
            trade_id, "200", 6055.00
        )

    @pytest.mark.asyncio
    async def test_closed_uses_vwap_from_stored_fills(self, service):
        """Closed trade with multiple fills → uses VWAP from get_order_vwap."""
        trade_id = uuid4()
        trade = make_trade_row(trade_id=trade_id, status="closed", stop_order_id="101")
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        # VWAP computed from all stored fills differs from this fill's avg_price
        service._exec_repo.get_order_vwap = AsyncMock(
            return_value={"vwap": 6035.25, "total_qty": 3.0}
        )
        service._trade_repo.reconcile_exit_by_order_id = AsyncMock(return_value=Decimal("6050.00"))
        service._trade_repo.recalculate_trade_pnl = AsyncMock(return_value=trade)

        await service._reconcile_exit_fill(trade_id, 101, 6035.00, cum_qty=1.0, avg_price=6034.00)

        # VWAP query must be scoped by trade_id (IBKR Paper reuses order IDs)
        service._exec_repo.get_order_vwap.assert_called_once_with(101, trade_id)
        # Should use VWAP (6035.25) not avg_price (6034.00) or fill_price (6035.00)
        service._trade_repo.reconcile_exit_by_order_id.assert_called_once_with(
            trade_id, "101", 6035.25
        )

    @pytest.mark.asyncio
    async def test_closed_falls_back_when_no_vwap(self, service):
        """No stored fills → falls back to avg_price, then fill_price."""
        trade_id = uuid4()
        trade = make_trade_row(trade_id=trade_id, status="closed", stop_order_id="101")
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._exec_repo.get_order_vwap = AsyncMock(return_value=None)
        service._trade_repo.reconcile_exit_by_order_id = AsyncMock(return_value=Decimal("6050.00"))
        service._trade_repo.recalculate_trade_pnl = AsyncMock(return_value=trade)

        await service._reconcile_exit_fill(trade_id, 101, 6035.00, cum_qty=1.0, avg_price=6035.25)

        # Fallback to avg_price
        service._trade_repo.reconcile_exit_by_order_id.assert_called_once_with(
            trade_id, "101", 6035.25
        )

    @pytest.mark.asyncio
    async def test_closed_falls_back_to_fill_price_when_avg_zero(self, service):
        """No VWAP and avg_price=0 → uses fill_price."""
        trade_id = uuid4()
        trade = make_trade_row(trade_id=trade_id, status="closed", stop_order_id="101")
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._exec_repo.get_order_vwap = AsyncMock(return_value=None)
        service._trade_repo.reconcile_exit_by_order_id = AsyncMock(return_value=Decimal("6050.00"))
        service._trade_repo.recalculate_trade_pnl = AsyncMock(return_value=trade)

        await service._reconcile_exit_fill(trade_id, 101, 6035.00, cum_qty=1.0, avg_price=0.0)

        service._trade_repo.reconcile_exit_by_order_id.assert_called_once_with(
            trade_id, "101", 6035.00
        )

    @pytest.mark.asyncio
    async def test_entry_fill_routes_to_callback_when_set(self, service):
        """Entry parent fill → triggers entry_fill_callback (BracketController.on_entry_fill).

        Cumulative qty must reach the trade's quantity before the callback fires
        — partial fills are not actionable for placing exits.
        """
        trade_id = uuid4()
        trade = make_trade_row(trade_id=trade_id, status="open", entry_order_id="100", quantity=2)
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        callback = AsyncMock()
        service.set_entry_fill_callback(callback)

        # Full fill (cum=2, expected=2) → callback fires with avg fill price.
        await service._reconcile_exit_fill(trade_id, 100, 6050.00, cum_qty=2.0, avg_price=6050.25)

        # New callback signature: (trade_id, entry_order_id, fill_qty, fill_price)
        callback.assert_awaited_once_with(trade_id, "100", 2, 6050.25)
        # Entry fill must not also try to reconcile as an exit.
        service._trade_repo.reconcile_exit_by_order_id.assert_not_called()

    async def test_entry_fill_partial_does_not_invoke_callback(self, service):
        """Cumulative qty < expected → callback not fired yet (waits for full fill)."""
        trade_id = uuid4()
        trade = make_trade_row(trade_id=trade_id, status="open", entry_order_id="100", quantity=2)
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        callback = AsyncMock()
        service.set_entry_fill_callback(callback)

        # Partial fill (cum=1, expected=2) → no callback yet.
        await service._reconcile_exit_fill(trade_id, 100, 6050.00, cum_qty=1.0, avg_price=6050.0)

        callback.assert_not_awaited()

    async def test_entry_fill_no_callback_set_is_noop(self, service):
        """No callback registered → entry fills are skipped silently (legacy mode)."""
        trade_id = uuid4()
        trade = make_trade_row(trade_id=trade_id, status="closed", entry_order_id="100")
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)

        # No callback set; should not raise.
        await service._reconcile_exit_fill(trade_id, 100, 6050.00)

        service._trade_repo.reconcile_exit_by_order_id.assert_not_called()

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

        service._trade_repo.reconcile_exit_by_order_id.assert_not_called()


# =============================================================================
# Closing trades — fill-driven finalization
# =============================================================================


class TestReconcileExitFillClosing:
    """Tests for _reconcile_exit_fill() with status='closing' (fill confirmation)."""

    @pytest.mark.asyncio
    async def test_full_fill_calls_finalize_with_vwap(self, service):
        """Closing trade + cumQty >= remaining → finalize_callback called with VWAP."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id,
            status="closing",
            stop_order_id="101",
            remaining_quantity=1,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._exec_repo.get_order_vwap = AsyncMock(
            return_value={"vwap": 6035.25, "total_qty": 1.0}
        )
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(trade_id, 101, 6035.00, cum_qty=1.0, avg_price=6035.25)

        finalize.assert_called_once_with(trade_id, 6035.25)

    @pytest.mark.asyncio
    async def test_full_fill_uses_fill_price_when_no_vwap(self, service):
        """No VWAP and avg_price=0 → falls back to fill_price."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id,
            status="closing",
            stop_order_id="101",
            remaining_quantity=1,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._exec_repo.get_order_vwap = AsyncMock(return_value=None)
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

    @pytest.mark.asyncio
    async def test_full_fill_multi_contract(self, service):
        """Multi-contract trade: cumQty reaches remaining_quantity → finalize with VWAP."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id,
            status="closing",
            stop_order_id="101",
            remaining_quantity=3,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._exec_repo.get_order_vwap = AsyncMock(
            return_value={"vwap": 6035.50, "total_qty": 3.0}
        )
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
        service._exec_repo.get_order_vwap = AsyncMock(
            return_value={"vwap": 6035.25, "total_qty": 0.0}
        )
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
        service._exec_repo.get_order_vwap = AsyncMock(
            return_value={"vwap": 6035.50, "total_qty": 2.0}
        )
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
        service._exec_repo.get_order_vwap = AsyncMock(
            return_value={"vwap": 6060.00, "total_qty": 1.0}
        )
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
        """Open trade with stop fill → set_closing('stop_loss') then finalize with VWAP."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id, status="open", stop_order_id="101", remaining_quantity=1
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)

        service._exec_repo.get_order_vwap = AsyncMock(
            return_value={"vwap": 6035.25, "total_qty": 1.0}
        )
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(trade_id, 101, 6035.00, cum_qty=1.0, avg_price=6035.25)

        # set_closing stashes exit reason before finalize reads it
        service._trade_repo.set_closing.assert_called_once()
        assert service._trade_repo.set_closing.call_args[0][0] == trade_id
        assert service._trade_repo.set_closing.call_args[0][2] == "stop_loss"
        finalize.assert_called_once_with(trade_id, 6035.25)
        service._trade_repo.reconcile_exit_by_order_id.assert_not_called()

    @pytest.mark.asyncio
    async def test_stop_fill_uses_fill_price_when_no_vwap(self, service):
        """No VWAP and avg_price=0 → falls back to fill_price for stop finalization."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id, status="open", stop_order_id="101", remaining_quantity=1
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)

        service._exec_repo.get_order_vwap = AsyncMock(return_value=None)
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(trade_id, 101, 6035.00, cum_qty=1.0, avg_price=0.0)

        finalize.assert_called_once_with(trade_id, 6035.00)

    @pytest.mark.asyncio
    async def test_stop_partial_fill_does_not_finalize(self, service):
        """Open trade, cumQty < remaining → no set_closing, no finalize."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id, status="open", stop_order_id="101", remaining_quantity=3
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(trade_id, 101, 6035.00, cum_qty=1.0, avg_price=6035.00)

        service._trade_repo.set_closing.assert_not_called()
        finalize.assert_not_called()

    @pytest.mark.asyncio
    async def test_stop_fill_multi_contract(self, service):
        """Open trade, cumQty=3, remaining=3 → set_closing then finalize."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id, status="open", stop_order_id="101", remaining_quantity=3
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)

        service._exec_repo.get_order_vwap = AsyncMock(
            return_value={"vwap": 6035.50, "total_qty": 3.0}
        )
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(trade_id, 101, 6035.00, cum_qty=3.0, avg_price=6035.50)

        service._trade_repo.set_closing.assert_called_once()
        assert service._trade_repo.set_closing.call_args[0][2] == "stop_loss"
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
# Open trades — partial close exit fills
# =============================================================================


class TestReconcileOpenPartialClose:
    """Partial close exit fills on open trades must NEVER finalize."""

    @pytest.mark.asyncio
    async def test_partial_close_fill_does_not_finalize(self, service):
        """Exit order fill on open trade → reconcile via order_id, never finalize."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id,
            status="open",
            exit_order_ids=["200"],
            remaining_quantity=1,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._trade_repo.reconcile_exit_by_order_id = AsyncMock(return_value=Decimal("6764.00"))
        service._exec_repo.get_order_vwap = AsyncMock(
            return_value={"vwap": 6764.25, "total_qty": 2.0}
        )
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(trade_id, 200, 6764.25, cum_qty=2.0, avg_price=6764.25)

        finalize.assert_not_called()
        service._trade_repo.reconcile_exit_by_order_id.assert_called_once_with(
            trade_id, "200", 6764.25
        )
        service._trade_repo.recalculate_trade_pnl.assert_called_once_with(trade_id)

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
        service._trade_repo.reconcile_exit_by_order_id = AsyncMock(return_value=Decimal("6764.00"))
        service._exec_repo.get_order_vwap = AsyncMock(
            return_value={"vwap": 6764.25, "total_qty": 5.0}
        )
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(trade_id, 200, 6764.25, cum_qty=5.0, avg_price=6764.25)

        finalize.assert_not_called()

    @pytest.mark.asyncio
    async def test_reconciles_with_vwap(self, service):
        """Scale-out fill uses VWAP from all stored fills for reconciliation."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id,
            status="open",
            exit_order_ids=["200"],
            remaining_quantity=1,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        # VWAP differs from individual fill avg_price
        service._exec_repo.get_order_vwap = AsyncMock(
            return_value={"vwap": 6764.50, "total_qty": 3.0}
        )
        service._trade_repo.reconcile_exit_by_order_id = AsyncMock(return_value=Decimal("6764.00"))
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(trade_id, 200, 6764.00, cum_qty=2.0, avg_price=6764.25)

        # Should use VWAP (6764.50) not avg_price (6764.25)
        service._trade_repo.reconcile_exit_by_order_id.assert_called_once_with(
            trade_id, "200", 6764.50
        )

    @pytest.mark.asyncio
    async def test_reconciles_with_fill_price_when_no_vwap(self, service):
        """No VWAP and avg_price=0 → reconcile uses fill_price."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id,
            status="open",
            exit_order_ids=["200"],
            remaining_quantity=1,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._exec_repo.get_order_vwap = AsyncMock(return_value=None)
        service._trade_repo.reconcile_exit_by_order_id = AsyncMock(return_value=Decimal("6764.00"))
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(trade_id, 200, 6764.25, cum_qty=2.0, avg_price=0.0)

        service._trade_repo.reconcile_exit_by_order_id.assert_called_once_with(
            trade_id, "200", 6764.25
        )

    @pytest.mark.asyncio
    async def test_after_prior_partial_close(self, service):
        """Second partial close fill (order 201) still does NOT finalize."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id,
            status="open",
            exit_order_ids=["200", "201"],
            remaining_quantity=1,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._exec_repo.get_order_vwap = AsyncMock(
            return_value={"vwap": 6770.50, "total_qty": 1.0}
        )
        service._trade_repo.reconcile_exit_by_order_id = AsyncMock(return_value=Decimal("6770.00"))
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(trade_id, 201, 6770.50, cum_qty=1.0, avg_price=6770.50)

        finalize.assert_not_called()
        service._trade_repo.reconcile_exit_by_order_id.assert_called_once_with(
            trade_id, "201", 6770.50
        )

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
        service._exec_repo.get_order_vwap = AsyncMock(
            return_value={"vwap": 6764.25, "total_qty": 2.0}
        )
        service._trade_repo.reconcile_exit_by_order_id = AsyncMock(return_value=Decimal("6764.00"))
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(trade_id, 200, 6764.25, cum_qty=2.0, avg_price=6764.25)

        finalize.assert_not_called()

    @pytest.mark.asyncio
    async def test_reconcile_exception_does_not_crash(self, service):
        """Exception in _reconcile_exit_order → caught, no crash."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id,
            status="open",
            exit_order_ids=["200"],
            remaining_quantity=1,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._exec_repo.get_order_vwap = AsyncMock(
            return_value={"vwap": 6764.25, "total_qty": 2.0}
        )
        service._trade_repo.reconcile_exit_by_order_id = AsyncMock(
            side_effect=Exception("DB error")
        )
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        # Should not raise
        await service._reconcile_exit_fill(trade_id, 200, 6764.25, cum_qty=2.0, avg_price=6764.25)

        finalize.assert_not_called()


# =============================================================================
# Multi-step partial close sequences
# =============================================================================


class TestReconcilePartialCloseSequence:
    """Multi-step scenarios testing realistic fill sequences."""

    @pytest.mark.asyncio
    async def test_partial_close_then_stop_close(self, service):
        """KL TP partial close fill → reconcile. Then stop fill on closing trade → finalize."""
        trade_id = uuid4()
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        # Step 1: Partial close fill arrives while trade is open
        trade_open = make_trade_row(
            trade_id=trade_id,
            status="open",
            exit_order_ids=["200"],
            stop_order_id="101",
            remaining_quantity=1,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade_open)
        service._exec_repo.get_order_vwap = AsyncMock(
            return_value={"vwap": 6764.25, "total_qty": 2.0}
        )
        service._trade_repo.reconcile_exit_by_order_id = AsyncMock(return_value=Decimal("6764.00"))

        await service._reconcile_exit_fill(trade_id, 200, 6764.25, cum_qty=2.0, avg_price=6764.25)

        finalize.assert_not_called()
        service._trade_repo.reconcile_exit_by_order_id.assert_called_once()

        # Step 2: Trade enters closing, stop fills
        trade_closing = make_trade_row(
            trade_id=trade_id,
            status="closing",
            exit_order_ids=["200"],
            stop_order_id="101",
            remaining_quantity=1,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade_closing)
        service._exec_repo.get_order_vwap = AsyncMock(
            return_value={"vwap": 6740.50, "total_qty": 1.0}
        )

        await service._reconcile_exit_fill(trade_id, 101, 6740.00, cum_qty=1.0, avg_price=6740.50)

        finalize.assert_called_once_with(trade_id, 6740.50)

    @pytest.mark.asyncio
    async def test_partial_close_then_full_close_exit(self, service):
        """Partial close fill → reconcile. Then close_trade exit fill → finalize."""
        trade_id = uuid4()
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        # Step 1: Partial close fill
        trade_open = make_trade_row(
            trade_id=trade_id,
            status="open",
            exit_order_ids=["200"],
            stop_order_id="101",
            remaining_quantity=1,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade_open)
        service._exec_repo.get_order_vwap = AsyncMock(
            return_value={"vwap": 6764.25, "total_qty": 2.0}
        )
        service._trade_repo.reconcile_exit_by_order_id = AsyncMock(return_value=Decimal("6764.00"))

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
        service._exec_repo.get_order_vwap = AsyncMock(
            return_value={"vwap": 6780.00, "total_qty": 1.0}
        )

        await service._reconcile_exit_fill(trade_id, 201, 6780.00, cum_qty=1.0, avg_price=6780.00)

        finalize.assert_called_once_with(trade_id, 6780.00)

    @pytest.mark.asyncio
    async def test_multiple_partial_closes_then_stop(self, service):
        """Two partial close fills → reconcile each. Stop fills remaining → finalize."""
        trade_id = uuid4()
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        # Step 1: First partial close
        trade_3_remaining = make_trade_row(
            trade_id=trade_id,
            status="open",
            exit_order_ids=["200"],
            stop_order_id="101",
            remaining_quantity=2,
            quantity=3,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade_3_remaining)
        service._exec_repo.get_order_vwap = AsyncMock(
            return_value={"vwap": 6764.25, "total_qty": 1.0}
        )
        service._trade_repo.reconcile_exit_by_order_id = AsyncMock(return_value=Decimal("6764.00"))

        await service._reconcile_exit_fill(trade_id, 200, 6764.25, cum_qty=1.0, avg_price=6764.25)
        finalize.assert_not_called()

        # Step 2: Second partial close
        trade_2_remaining = make_trade_row(
            trade_id=trade_id,
            status="open",
            exit_order_ids=["200", "201"],
            stop_order_id="101",
            remaining_quantity=1,
            quantity=3,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade_2_remaining)
        service._exec_repo.get_order_vwap = AsyncMock(
            return_value={"vwap": 6770.50, "total_qty": 1.0}
        )
        service._trade_repo.reconcile_exit_by_order_id = AsyncMock(return_value=Decimal("6770.00"))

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
        service._exec_repo.get_order_vwap = AsyncMock(
            return_value={"vwap": 6740.00, "total_qty": 1.0}
        )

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

        service._trade_repo.reconcile_exit_by_order_id.assert_not_called()

    @pytest.mark.asyncio
    async def test_exception_does_not_propagate(self, service):
        """Reconciliation error → caught, does not crash."""
        trade_id = uuid4()
        trade = make_trade_row(trade_id=trade_id, status="closed", stop_order_id="101")
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._trade_repo.reconcile_exit_by_order_id = AsyncMock(
            side_effect=Exception("DB error")
        )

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
        service._trade_repo.reconcile_exit_by_order_id.assert_not_called()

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
        service._trade_repo.reconcile_exit_by_order_id.assert_not_called()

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
        service._trade_repo.reconcile_exit_by_order_id.assert_not_called()


# =============================================================================
# Open trades — stop fill race condition: set_closing before finalize
# =============================================================================


class TestReconcileOpenStopSetClosing:
    """Additional set_closing tests for the stop fill race condition fix.

    Regression: IBKR stop fills arrive before TradeMonitoringService calls
    set_closing(), leaving ibkr_pending_exit_reason NULL → 'Unknown' exit reason.
    The fix stashes the exit reason via set_closing before finalize_close reads it.

    Core set_closing assertions are merged into TestReconcileOpenStop above.
    These tests cover timestamp correctness and exit-order exclusion.
    """

    @pytest.mark.asyncio
    async def test_set_closing_called_with_utc_timestamp(self, service):
        """set_closing receives a UTC datetime (not naive)."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id, status="open", stop_order_id="101", remaining_quantity=1
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)

        service._exec_repo.get_order_vwap = AsyncMock(
            return_value={"vwap": 6035.25, "total_qty": 1.0}
        )
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(trade_id, 101, 6035.00, cum_qty=1.0, avg_price=6035.25)

        call_args = service._trade_repo.set_closing.call_args
        ts = call_args[0][1]
        from datetime import timezone

        assert ts.tzinfo is not None
        assert ts.tzinfo == timezone.utc

    @pytest.mark.asyncio
    async def test_set_closing_not_called_for_exit_order(self, service):
        """Exit order fill on open trade → reconcile, not set_closing/finalize."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id, status="open", exit_order_ids=["200"], remaining_quantity=1
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)

        service._exec_repo.get_order_vwap = AsyncMock(
            return_value={"vwap": 6764.25, "total_qty": 2.0}
        )
        service._trade_repo.reconcile_exit_by_order_id = AsyncMock(return_value=Decimal("6764.00"))
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(trade_id, 200, 6764.25, cum_qty=2.0, avg_price=6764.25)

        service._trade_repo.set_closing.assert_not_called()
        finalize.assert_not_called()


# =============================================================================
# Eager fallback: _resolve_trade_id_from_fill
# =============================================================================


class TestResolveTradeIdFromFill:
    """Manual TWS exits arrive without a Keryx orderRef so the orderId-based
    resolver can't match them. ``_resolve_trade_id_from_fill`` is the safety
    net that uses ticker + closing-side + qty fit to attribute the fill to
    a unique open trade.
    """

    @pytest.mark.asyncio
    async def test_resolves_unique_long_trade_for_sell_fill(self, service):
        """One open MES long, manual SLD fill with matching qty → resolved."""
        trade_id = uuid4()
        service._trade_repo.get_open_trades_by_ticker = AsyncMock(
            return_value=[
                {"id": trade_id, "direction": "long", "remaining_quantity": 2, "quantity": 2}
            ]
        )

        result = await service._resolve_trade_id_from_fill(ticker="MES", side="SLD", quantity=2.0)
        assert result == trade_id

    @pytest.mark.asyncio
    async def test_resolves_unique_short_trade_for_buy_fill(self, service):
        """One open MNQ short, manual BOT fill with matching qty → resolved."""
        trade_id = uuid4()
        service._trade_repo.get_open_trades_by_ticker = AsyncMock(
            return_value=[
                {"id": trade_id, "direction": "short", "remaining_quantity": 1, "quantity": 1}
            ]
        )

        result = await service._resolve_trade_id_from_fill(ticker="MNQ", side="BOT", quantity=1.0)
        assert result == trade_id

    @pytest.mark.asyncio
    async def test_returns_none_when_no_open_trade(self, service):
        """Zero open trades on this ticker → None (cannot attribute)."""
        service._trade_repo.get_open_trades_by_ticker = AsyncMock(return_value=[])

        result = await service._resolve_trade_id_from_fill(ticker="MES", side="SLD", quantity=1.0)
        assert result is None

    @pytest.mark.asyncio
    async def test_returns_none_when_ambiguous(self, service):
        """Two open longs on this ticker → None; reconciler must handle.

        Eagerly attributing here would risk closing the wrong trade. The
        reconciler's auto_close_ambiguous path surfaces this as an alert.
        """
        service._trade_repo.get_open_trades_by_ticker = AsyncMock(
            return_value=[
                {"id": uuid4(), "direction": "long", "remaining_quantity": 1, "quantity": 1},
                {"id": uuid4(), "direction": "long", "remaining_quantity": 1, "quantity": 1},
            ]
        )

        result = await service._resolve_trade_id_from_fill(ticker="MES", side="SLD", quantity=1.0)
        assert result is None

    @pytest.mark.asyncio
    async def test_returns_none_for_opposite_side_open_trade(self, service):
        """Long trade open + BOT fill → None (BOT is the OPENING side for a long).

        Without this guard, a manual BOT fill (e.g., a stacked-direction
        manual order at TWS) would be misattributed to the existing long.
        """
        service._trade_repo.get_open_trades_by_ticker = AsyncMock(
            return_value=[
                {"id": uuid4(), "direction": "long", "remaining_quantity": 1, "quantity": 1}
            ]
        )

        result = await service._resolve_trade_id_from_fill(ticker="MES", side="BOT", quantity=1.0)
        assert result is None

    @pytest.mark.asyncio
    async def test_returns_none_when_qty_exceeds_remaining(self, service):
        """Fill qty > trade remaining → None (qty mismatch is unsafe)."""
        service._trade_repo.get_open_trades_by_ticker = AsyncMock(
            return_value=[
                {"id": uuid4(), "direction": "long", "remaining_quantity": 1, "quantity": 1}
            ]
        )

        result = await service._resolve_trade_id_from_fill(ticker="MES", side="SLD", quantity=2.0)
        assert result is None

    @pytest.mark.asyncio
    async def test_partial_qty_resolves(self, service):
        """Fill qty ≤ remaining → resolved (partial close attribution).

        A 1-of-2 partial manual close is still safely attributable to the
        unique candidate; the reconciler will wait for the full position
        to flatten before driving the close.
        """
        trade_id = uuid4()
        service._trade_repo.get_open_trades_by_ticker = AsyncMock(
            return_value=[
                {"id": trade_id, "direction": "long", "remaining_quantity": 2, "quantity": 2}
            ]
        )

        result = await service._resolve_trade_id_from_fill(ticker="MES", side="SLD", quantity=1.0)
        assert result == trade_id

    @pytest.mark.asyncio
    async def test_returns_none_for_zero_quantity(self, service):
        """Defensive: zero or negative qty → None."""
        service._trade_repo.get_open_trades_by_ticker = AsyncMock(
            return_value=[
                {"id": uuid4(), "direction": "long", "remaining_quantity": 1, "quantity": 1}
            ]
        )

        result = await service._resolve_trade_id_from_fill(ticker="MES", side="SLD", quantity=0.0)
        assert result is None


class TestManualCloseFillDispatch:
    """``_reconcile_exit_fill`` routes eagerly-attributed fills (no orderRef
    matched a Keryx-tracked order) through the manual-close callback when
    they look like a user-placed flatten from the IBKR app.
    """

    @pytest.mark.asyncio
    async def test_dispatches_when_eager_attributed_and_no_bracket_role(self, service):
        """Eager match + status=open + no bracket role + no exit_order_id =
        manual fill from the IBKR app. Drive the callback with the fill qty.
        """
        trade_id = uuid4()
        cb = AsyncMock()
        service.set_manual_close_fill_callback(cb)
        service._trade_repo.get_trade_by_id.return_value = make_trade_row(
            trade_id=trade_id,
            status="open",
            quantity=2,
            remaining_quantity=2,
            entry_order_id="100",
            stop_order_id="101",
            exit_order_ids=[],
        )

        # orderId=999 doesn't match any bracket role and isn't in exit_order_ids.
        await service._reconcile_exit_fill(
            trade_id, 999, 6050.00, slice_qty=1.0, eager_attributed=True
        )

        cb.assert_awaited_once_with(trade_id, 6050.0, 1)

    @pytest.mark.asyncio
    async def test_does_not_dispatch_when_primary_attributed(self, service):
        """If the orderId resolved via the primary path (Keryx-placed order),
        eager_attributed is False and the manual-close callback must not fire
        even when other conditions look manual-shaped.
        """
        trade_id = uuid4()
        cb = AsyncMock()
        service.set_manual_close_fill_callback(cb)
        service._trade_repo.get_trade_by_id.return_value = make_trade_row(
            trade_id=trade_id,
            status="open",
            quantity=2,
            remaining_quantity=2,
            entry_order_id="100",
            stop_order_id="101",
        )

        await service._reconcile_exit_fill(
            trade_id, 999, 6050.00, slice_qty=1.0, eager_attributed=False
        )

        cb.assert_not_called()

    @pytest.mark.asyncio
    async def test_does_not_dispatch_for_bracket_tp_fill(self, service):
        """A TP fill carries an orderRef → primary attribution. Even if a
        future bug set eager_attributed=True for a real TP order, the
        bracket-role check must take precedence so the TP path runs."""
        trade_id = uuid4()
        cb = AsyncMock()
        service.set_manual_close_fill_callback(cb)
        tp_oid = "777"
        service._trade_repo.get_trade_by_id.return_value = {
            **make_trade_row(trade_id=trade_id, status="open", quantity=2),
            "tp_order_ids": {tp_oid: {"target_index": 0, "quantity": 1}},
        }
        service._tp_fill_callback = AsyncMock()

        await service._reconcile_exit_fill(
            trade_id, int(tp_oid), 6050.0, slice_qty=1.0, eager_attributed=True
        )

        cb.assert_not_called()
        service._tp_fill_callback.assert_awaited()

    @pytest.mark.asyncio
    async def test_does_not_dispatch_for_closed_trade(self, service):
        """Trade already finalized — manual fill is just a ledger entry; do
        not drive a state change."""
        trade_id = uuid4()
        cb = AsyncMock()
        service.set_manual_close_fill_callback(cb)
        service._trade_repo.get_trade_by_id.return_value = make_trade_row(
            trade_id=trade_id, status="closed"
        )

        await service._reconcile_exit_fill(
            trade_id, 999, 6050.00, slice_qty=1.0, eager_attributed=True
        )

        cb.assert_not_called()

    @pytest.mark.asyncio
    async def test_does_not_dispatch_for_backtest_trade(self, service):
        """Backtest trades must never see real-fill callbacks — they're
        replayed from the DB and shouldn't be driven by IBKR events."""
        trade_id = uuid4()
        cb = AsyncMock()
        service.set_manual_close_fill_callback(cb)
        trade = make_trade_row(trade_id=trade_id, status="open")
        trade["backtest_run_id"] = uuid4()
        service._trade_repo.get_trade_by_id.return_value = trade

        await service._reconcile_exit_fill(
            trade_id, 999, 6050.00, slice_qty=1.0, eager_attributed=True
        )

        cb.assert_not_called()

    @pytest.mark.asyncio
    async def test_does_not_dispatch_when_no_callback_registered(self, service):
        """If no callback is wired (e.g., during startup race), the dispatch
        path silently skips rather than raising."""
        trade_id = uuid4()
        service._manual_close_fill_callback = None
        service._trade_repo.get_trade_by_id.return_value = make_trade_row(
            trade_id=trade_id, status="open"
        )

        # Must not raise.
        await service._reconcile_exit_fill(
            trade_id, 999, 6050.00, slice_qty=1.0, eager_attributed=True
        )

    @pytest.mark.asyncio
    async def test_skips_dispatch_for_zero_qty_slice(self, service):
        """Defensive: a zero-qty slice could only come from a malformed fill
        — don't drive a partial close with qty=0."""
        trade_id = uuid4()
        cb = AsyncMock()
        service.set_manual_close_fill_callback(cb)
        service._trade_repo.get_trade_by_id.return_value = make_trade_row(
            trade_id=trade_id, status="open"
        )

        await service._reconcile_exit_fill(
            trade_id, 999, 6050.00, slice_qty=0.0, eager_attributed=True
        )

        cb.assert_not_called()

    @pytest.mark.asyncio
    async def test_does_not_dispatch_when_orderid_in_exit_order_ids(self, service):
        """If the orderId is in exit_order_ids, it's a Keryx-placed exit
        (e.g., manual close via Keryx UI). Do not double-route as manual."""
        trade_id = uuid4()
        cb = AsyncMock()
        service.set_manual_close_fill_callback(cb)
        service._trade_repo.get_trade_by_id.return_value = make_trade_row(
            trade_id=trade_id,
            status="open",
            quantity=2,
            remaining_quantity=2,
            exit_order_ids=["999"],
        )

        await service._reconcile_exit_fill(
            trade_id, 999, 6050.00, slice_qty=1.0, eager_attributed=True
        )

        cb.assert_not_called()
