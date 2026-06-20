"""
Unit tests for IBKREventService._reconcile_exit_fill().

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

from services.ibkr_event_service import IBKREventService


@pytest.fixture
def mock_db():
    return MagicMock()


@pytest.fixture
def service(mock_db):
    svc = IBKREventService(mock_db)
    svc._trade_repo = MagicMock()
    svc._trade_repo.get_trade_by_id = AsyncMock()
    svc._trade_repo.reconcile_exit_by_order_id = AsyncMock()
    svc._trade_repo.recalculate_trade_pnl = AsyncMock()
    svc._trade_repo.set_closing = AsyncMock()
    # Post-migration 145: the exit-vs-manual-close gate now reads
    # keryx_orders. Synthesize the lookup from the trade's legacy
    # exit_order_ids list so tests can continue to express "this is a
    # Keryx-issued exit" without per-test repo wiring.
    svc._keryx_orders_repo = MagicMock()

    async def _fake_get_by_ibkr_order_id(oid: int):
        cur_trade = svc._trade_repo.get_trade_by_id.return_value
        if cur_trade is None:
            return None
        exit_ids = cur_trade.get("exit_order_ids") or []
        if str(oid) in {str(x) for x in exit_ids}:
            return {"order_role": "exit", "ibkr_order_id": oid}
        return None

    svc._keryx_orders_repo.get_by_ibkr_order_id = AsyncMock(side_effect=_fake_get_by_ibkr_order_id)
    # Keep old methods as mocks for assert_not_called checks
    svc._trade_repo.reconcile_exit_price = AsyncMock()
    svc._trade_repo.reconcile_latest_partial_exit = AsyncMock()
    svc._exec_repo = MagicMock()
    svc._exec_repo.get_order_vwap = AsyncMock(return_value=None)

    # Default: synthesize a bracket lookup from the active trade. Tests that
    # set get_trade_by_id with a trade whose ibkr_stop_order_id matches the queried
    # orderId get a bracket back; otherwise None. This mirrors what the real
    # repository does for trades placed through the new BracketController.
    async def _fake_find_bracket_by_order_id(order_id):
        # Post-migration 145: ibkr_*_order_id columns are bigint; the repo
        # signature takes int. Accept either int or str for legacy tests.
        cur_trade = svc._trade_repo.get_trade_by_id.return_value
        if cur_trade is None:
            return None
        order_id_int = int(order_id)

        def _as_int(v):
            return None if v is None else int(v)

        bracket_qty = int(cur_trade.get("quantity") or 1)
        if _as_int(cur_trade.get("ibkr_entry_order_id")) == order_id_int:
            return {
                "id": uuid4(),
                "trade_id": cur_trade["id"],
                "tp_rank": 1,
                "quantity": bracket_qty,
                "ibkr_entry_order_id": order_id_int,
                "ibkr_stop_order_id": _as_int(cur_trade.get("ibkr_stop_order_id")),
                "ibkr_tp_order_id": None,
            }
        if _as_int(cur_trade.get("ibkr_stop_order_id")) == order_id_int:
            return {
                "id": uuid4(),
                "trade_id": cur_trade["id"],
                "tp_rank": 1,
                "quantity": bracket_qty,
                "ibkr_entry_order_id": _as_int(cur_trade.get("ibkr_entry_order_id")),
                "ibkr_stop_order_id": order_id_int,
                "ibkr_tp_order_id": None,
            }
        tp_oids = cur_trade.get("ibkr_tp_order_ids") or {}
        for k, meta in tp_oids.items():
            if int(k) == order_id_int:
                return {
                    "id": uuid4(),
                    "trade_id": cur_trade["id"],
                    "tp_rank": int(meta.get("tp_rank", 1)),
                    "quantity": int(meta.get("quantity", 1)),
                    "ibkr_entry_order_id": None,
                    "ibkr_stop_order_id": None,
                    "ibkr_tp_order_id": order_id_int,
                }
        return None

    svc._trade_repo.find_bracket_by_order_id = AsyncMock(side_effect=_fake_find_bracket_by_order_id)
    return svc


def make_trade_row(
    *,
    trade_id=None,
    status="closed",
    ibkr_entry_order_id=100,
    ibkr_stop_order_id=101,
    exit_order_ids=None,
    exit_price=6050.0,
    pnl_points=10.0,
    quantity=1,
    remaining_quantity=1,
):
    return {
        "id": trade_id or uuid4(),
        "status": status,
        "ibkr_entry_order_id": ibkr_entry_order_id,
        "ibkr_stop_order_id": ibkr_stop_order_id,
        "exit_order_ids": exit_order_ids or [],
        "exit_price": exit_price,
        "pnl_points": pnl_points,
        "quantity": quantity,
        "remaining_quantity": remaining_quantity,
        "ibkr_tp_order_ids": {},
    }


# =============================================================================
# Closed trades — slippage reconciliation
# =============================================================================


class TestReconcileExitFillClosed:
    """Tests for _reconcile_exit_fill() with status='closed' (slippage reconciliation).

    NOTE: Tests for bracket-SL fills on closed trades were removed when the
    SL-fill path was redesigned. With parallel native brackets, bracket SL
    fills route through _sl_fill_callback (handle_sl_fill), which is
    exhaustively tested in test_handle_sl_fill.py.
    Late-arriving bracket SL fills on already-closed trades are no-op'd in
    handle_sl_fill (status != 'open' guard) — slippage correction for those
    is no longer exercised here. See the routing tests in TestReconcileBracketSlFill.
    """

    @pytest.mark.asyncio
    async def test_reconciles_exit_order_fill(self, service):
        """Exit order fill on closed trade → reconcile via order_id.

        exit_order_ids[] are Keryx-issued market exits (manual close, EOD,
        direction change), distinct from bracket SLs. These still go through
        the legacy reconcile path because there's no per-bracket structure to
        them — they're the "I sent a SELL N market" close.
        """
        trade_id = uuid4()
        trade = make_trade_row(trade_id=trade_id, status="closed", exit_order_ids=["200"])
        updated = {**trade, "exit_price": 6055.00, "pnl_points": 5.0}
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._trade_repo.reconcile_exit_by_order_id = AsyncMock(return_value=Decimal("6050.00"))
        service._trade_repo.recalculate_trade_pnl = AsyncMock(return_value=updated)

        await service._reconcile_exit_fill(trade_id, 200, 6055.00)

        service._trade_repo.reconcile_exit_by_order_id.assert_called_once_with(
            trade_id, 200, 6055.00
        )

    @pytest.mark.asyncio
    async def test_entry_fill_routes_to_callback_when_set(self, service):
        """Entry parent fill → triggers entry_fill_callback (BracketController.on_entry_fill).

        Cumulative qty must reach the trade's quantity before the callback fires
        — partial fills are not actionable for placing exits.
        """
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id, status="open", ibkr_entry_order_id=100, quantity=2
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        callback = AsyncMock()
        service.set_entry_fill_callback(callback)

        # Full fill (cum=2, expected=2) → callback fires with avg fill price.
        await service._reconcile_exit_fill(trade_id, 100, 6050.00, cum_qty=2.0, avg_price=6050.25)

        # Post-migration 145 callback signature: (trade_id, ibkr_entry_order_id, fill_qty, fill_price).
        # ibkr_*_order_id columns are bigint, so the callback receives an int.
        callback.assert_awaited_once_with(trade_id, 100, 2, 6050.25)
        # Entry fill must not also try to reconcile as an exit.
        service._trade_repo.reconcile_exit_by_order_id.assert_not_called()

    async def test_entry_fill_partial_does_not_invoke_callback(self, service):
        """Cumulative qty < expected → callback not fired yet (waits for full fill)."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id, status="open", ibkr_entry_order_id=100, quantity=2
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        callback = AsyncMock()
        service.set_entry_fill_callback(callback)

        # Partial fill (cum=1, expected=2) → no callback yet.
        await service._reconcile_exit_fill(trade_id, 100, 6050.00, cum_qty=1.0, avg_price=6050.0)

        callback.assert_not_awaited()

    async def test_entry_fill_no_callback_set_is_noop(self, service):
        """No callback registered → entry fills are skipped silently (legacy mode)."""
        trade_id = uuid4()
        trade = make_trade_row(trade_id=trade_id, status="closed", ibkr_entry_order_id=100)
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
            ibkr_entry_order_id=100,
            ibkr_stop_order_id=101,
            exit_order_ids=["200"],
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)

        await service._reconcile_exit_fill(trade_id, 999, 6050.00)

        service._trade_repo.reconcile_exit_by_order_id.assert_not_called()


# =============================================================================
# Closing trades — fill-driven finalization
# =============================================================================


class TestReconcileExitFillClosing:
    """Tests for _reconcile_exit_fill() with status='closing' (fill confirmation).

    Closing-state finalization fires only on Keryx-issued market exit fills
    (exit_order_ids[]) — NOT on bracket SLs. Bracket SL fills route through
    _sl_fill_callback regardless of trade status. See TestReconcileBracketSlFill.
    """

    @pytest.mark.asyncio
    async def test_partial_fill_does_not_finalize(self, service):
        """Closing trade + cumQty < remaining → no finalize, logs progress.

        Uses an exit_order_id (Keryx-issued market exit), not a bracket SL —
        this is the path that survives in the new architecture.
        """
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id,
            status="closing",
            ibkr_stop_order_id=None,
            exit_order_ids=["200"],
            remaining_quantity=3,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(trade_id, 200, 6035.00, cum_qty=1.0, avg_price=6035.00)

        finalize.assert_not_called()

    @pytest.mark.asyncio
    async def test_closing_exit_order_fill_finalizes(self, service):
        """Exit order on closing trade → triggers finalize.

        The finalize-on-closing path is now exclusive to Keryx-issued market
        exits (manual close, EOD, direction change, etc.). Bracket SLs never
        reach this branch.
        """
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id,
            status="closing",
            ibkr_stop_order_id=None,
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

    @pytest.mark.asyncio
    async def test_full_fill_finalizes_when_order_status_stale(self, service):
        """A full cumulative MKT-exit fill finalizes even when _is_order_done
        returns False from a stale/undelivered orderStatus.

        Regression for the 2026-06-18 beee1aa5 orphan: the exit's execDetails
        carried cum_qty=2/2, but the Filled orderStatus never arrived (mirror
        stuck PreSubmitted), so _is_order_done returned False and vetoed the
        authoritative cum_qty. finalize was never called, the trade stuck in
        'closing', and was later cancelled with no exit row / no P&L. A
        definite-but-stale 'not done' must NOT override a full cumulative fill.
        """
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id,
            status="closing",
            ibkr_stop_order_id=None,
            exit_order_ids=["200"],
            quantity=2,
            remaining_quantity=2,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._exec_repo.get_order_vwap = AsyncMock(
            return_value={"vwap": 6060.00, "total_qty": 2.0}
        )
        service._is_order_done = AsyncMock(return_value=False)
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(trade_id, 200, 6060.00, cum_qty=2.0, avg_price=6060.00)

        finalize.assert_called_once_with(trade_id, 6060.00)

    @pytest.mark.asyncio
    async def test_partial_fill_with_stale_status_does_not_finalize(self, service):
        """Guard: a partial fill must still not finalize when _is_order_done
        returns False. cum_qty < remaining keeps the trade open even though the
        stale-status fallback now also fires on a definite 'not done'."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id,
            status="closing",
            ibkr_stop_order_id=None,
            exit_order_ids=["200"],
            quantity=2,
            remaining_quantity=2,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._exec_repo.get_order_vwap = AsyncMock(
            return_value={"vwap": 6060.00, "total_qty": 1.0}
        )
        service._is_order_done = AsyncMock(return_value=False)
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(trade_id, 200, 6060.00, cum_qty=1.0, avg_price=6060.00)

        finalize.assert_not_called()


# =============================================================================
# Per-bracket SL fill routing (the parallel-native-brackets fix)
# =============================================================================


class TestReconcileBracketSlFill:
    """Per-bracket SL fills route through _sl_fill_callback (handle_sl_fill).

    This replaces the legacy `set_closing → finalize_callback` path that
    over-closed on the 2026-05-08 trade 3dc801cd incident. The callback is
    responsible for ALL bookkeeping; this test class only verifies routing.
    Per-bracket close semantics live in test_handle_sl_fill.py.
    """

    @pytest.mark.asyncio
    async def test_routes_bracket_sl_fill_to_callback(self, service):
        """Bracket stop fill on open trade → _sl_fill_callback invoked. NO finalize_callback."""
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id,
            status="open",
            ibkr_stop_order_id=101,
            remaining_quantity=1,
            quantity=1,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._exec_repo.get_order_vwap = AsyncMock(
            return_value={"vwap": 6035.25, "total_qty": 1.0}
        )
        sl_callback = AsyncMock()
        finalize = AsyncMock()
        service.set_sl_fill_callback(sl_callback)
        service.set_finalize_callback(finalize)

        await service._reconcile_exit_fill(
            trade_id, 101, 6035.00, cum_qty=1.0, avg_price=6035.25, slice_qty=1.0
        )

        # SL callback receives (trade_id, vwap_or_fill, order_id_str, slice)
        sl_callback.assert_called_once()
        args = sl_callback.call_args[0]
        assert args[0] == trade_id
        assert args[1] == 6035.25  # VWAP wins over avg_price/fill_price
        assert args[2] == "101"
        assert args[3] == 1  # slice_qty as passed (rounded)
        # CRITICAL: legacy finalize path is NEVER taken on a bracket SL fill.
        finalize.assert_not_called()
        service._trade_repo.set_closing.assert_not_called()
        service._trade_repo.reconcile_exit_by_order_id.assert_not_called()

    @pytest.mark.asyncio
    async def test_bracket_sl_fill_with_no_callback_logs_error_no_oversell(self, service):
        """Misconfiguration: bracket SL fill but no _sl_fill_callback wired.
        MUST NOT fall back to legacy close-trade — that would risk oversell.
        Logs error and returns silently.
        """
        trade_id = uuid4()
        trade = make_trade_row(
            trade_id=trade_id, status="open", ibkr_stop_order_id=101, remaining_quantity=1
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        finalize = AsyncMock()
        service.set_finalize_callback(finalize)
        # NO sl_fill_callback set.

        await service._reconcile_exit_fill(trade_id, 101, 6035.00, cum_qty=1.0, avg_price=6035.00)

        # Critical: legacy close path NOT taken.
        finalize.assert_not_called()
        service._trade_repo.set_closing.assert_not_called()
        service._trade_repo.reconcile_exit_by_order_id.assert_not_called()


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
            trade_id, 200, 6764.25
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
            trade_id, 200, 6764.50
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
            trade_id, 200, 6764.25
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
            trade_id, 201, 6770.50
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
        """KL TP partial close fill → reconcile. Then bracket SL fires → routes to sl_callback.

        After Chunk 7-followup: bracket SL fills NEVER fire finalize_callback.
        They route to _sl_fill_callback (handle_sl_fill), which does its own
        bookkeeping including finalize-when-remaining-zero. The legacy
        finalize-on-bracket-stop path was removed because it caused over-close
        on top of IBKR's already-completed native bracket cleanup
        (2026-05-08 trade 3dc801cd incident).
        """
        trade_id = uuid4()
        finalize = AsyncMock()
        sl_callback = AsyncMock()
        service.set_finalize_callback(finalize)
        service.set_sl_fill_callback(sl_callback)

        # Step 1: Partial close fill arrives while trade is open (Keryx-issued exit)
        trade_open = make_trade_row(
            trade_id=trade_id,
            status="open",
            exit_order_ids=["200"],
            ibkr_stop_order_id=None,  # exit_order, not bracket SL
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

        # Step 2: Bracket SL fires on the remaining contract — routes to
        # _sl_fill_callback, NOT finalize. The callback (handle_sl_fill) is
        # responsible for finalizing the trade when remaining hits 0.
        trade_open_after = make_trade_row(
            trade_id=trade_id,
            status="open",
            exit_order_ids=["200"],
            ibkr_stop_order_id=101,
            remaining_quantity=1,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade_open_after)
        service._exec_repo.get_order_vwap = AsyncMock(
            return_value={"vwap": 6740.50, "total_qty": 1.0}
        )

        await service._reconcile_exit_fill(trade_id, 101, 6740.00, cum_qty=1.0, avg_price=6740.50)

        # Bracket SL fill MUST go to sl_callback, NEVER finalize_callback.
        sl_callback.assert_called_once()
        finalize.assert_not_called()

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
            ibkr_stop_order_id=101,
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
            ibkr_stop_order_id=101,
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
        """Two partial close fills → reconcile each. Bracket SL fires → routes to sl_callback.

        Stop fills do not trigger finalize_callback after the SL-fill redesign.
        See test_partial_close_then_stop_close for context.
        """
        trade_id = uuid4()
        finalize = AsyncMock()
        sl_callback = AsyncMock()
        service.set_finalize_callback(finalize)
        service.set_sl_fill_callback(sl_callback)

        # Step 1: First partial close (Keryx-issued exit)
        trade_3_remaining = make_trade_row(
            trade_id=trade_id,
            status="open",
            exit_order_ids=["200"],
            ibkr_stop_order_id=None,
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
            ibkr_stop_order_id=None,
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

        # Step 3: Bracket SL fires on the last contract — routes to sl_callback.
        trade_open_last = make_trade_row(
            trade_id=trade_id,
            status="open",
            exit_order_ids=["200", "201"],
            ibkr_stop_order_id=101,
            remaining_quantity=1,
            quantity=3,
        )
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade_open_last)
        service._exec_repo.get_order_vwap = AsyncMock(
            return_value={"vwap": 6740.00, "total_qty": 1.0}
        )

        await service._reconcile_exit_fill(trade_id, 101, 6740.00, cum_qty=1.0, avg_price=6740.00)

        sl_callback.assert_called_once()
        finalize.assert_not_called()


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
        trade = make_trade_row(trade_id=trade_id, status="closed", ibkr_stop_order_id=101)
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
        trade = make_trade_row(trade_id=trade_id, status="open", ibkr_entry_order_id=100)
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
            ibkr_entry_order_id=100,
            ibkr_stop_order_id=101,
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
        trade = make_trade_row(trade_id=trade_id, status="pending", ibkr_stop_order_id=101)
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
    """Exit-order vs bracket-SL distinction on open trades.

    The legacy "stop fill on open trade calls set_closing+finalize" path
    was removed when the SL-fill redesign landed. set_closing is no longer
    fired by exit-fill reconciliation at all — it is only called explicitly
    via close_trade() / set_closing() at the start of a Keryx-initiated
    exit. These tests now just verify exit-order fills on open trades do
    partial-close reconciliation, not finalize.
    """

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
            ibkr_entry_order_id=100,
            ibkr_stop_order_id=101,
            exit_order_ids=[],
        )

        # orderId=999 doesn't match any bracket role and isn't in exit_order_ids.
        await service._reconcile_exit_fill(
            trade_id, 999, 6050.00, slice_qty=1.0, eager_attributed=True
        )

        cb.assert_awaited_once_with(trade_id, 6050.0, 1, 999)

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
            ibkr_entry_order_id=100,
            ibkr_stop_order_id=101,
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
            "ibkr_tp_order_ids": {tp_oid: {"tp_rank": 0, "quantity": 1}},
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


# =============================================================================
# Finding B — finalize-failure surfacing (plans/ibkr-airtight-structural-fix.md §2)
# =============================================================================


class TestReconcileExitFillFinalizeFailureSurfacing:
    """When `_finalize_callback` raises (or any other branch raises inside
    _reconcile_exit_fill), the outer except MUST:
      - log the exception class + traceback (so we know what failed)
      - fire a priority-2 Pushover (so the operator knows the live path failed)
      - not propagate (the bus must keep flowing)

    Pre-fix behavior was a single-line `log_error(f"...: {e}")` which masked
    every stuck-closing incident on 2026-05-12 (a6004633, 18dc93c6).
    """

    @pytest.mark.asyncio
    async def test_finalize_callback_raises_logs_class_and_sends_priority2_push(
        self, service, monkeypatch
    ):
        trade_id = uuid4()
        service._trade_repo.get_trade_by_id.return_value = make_trade_row(
            trade_id=trade_id,
            status="closing",
            exit_order_ids=["200"],
            remaining_quantity=2,
        )

        class FinalizeBoom(RuntimeError):
            pass

        async def _boom(*_args, **_kwargs):
            raise FinalizeBoom("simulated FK violation in trade_exits insert")

        service.set_finalize_callback(_boom)
        # Force the _is_order_done branch to return True so finalize fires.
        service._is_order_done = AsyncMock(return_value=True)

        captured_pushes: list[dict[str, object]] = []

        async def _capture_push(*, title, message, priority=0, **_kwargs):
            captured_pushes.append({"title": title, "message": message, "priority": priority})

        monkeypatch.setattr("services.ibkr_event_service.send_push", _capture_push)

        # Should NOT raise — the outer except catches.
        await service._reconcile_exit_fill(trade_id, 200, 6050.00, cum_qty=2.0, avg_price=6050.0)

        assert len(captured_pushes) == 1, "expected exactly one Pushover on finalize failure"
        push = captured_pushes[0]
        assert push["priority"] == 2, "must be emergency-priority so operator wakes up"
        assert "FinalizeBoom" in push["title"], (
            "title must name the exception class so the operator can grep prod logs"
        )

    @pytest.mark.asyncio
    async def test_push_failure_does_not_mask_original_error(self, service, monkeypatch):
        """If send_push itself raises (network blip, Pushover quota), the
        log line for the ORIGINAL finalize error must still land. The push
        failure is logged separately and the function returns normally.
        """
        trade_id = uuid4()
        service._trade_repo.get_trade_by_id.return_value = make_trade_row(
            trade_id=trade_id,
            status="closing",
            exit_order_ids=["200"],
            remaining_quantity=2,
        )

        async def _boom(*_args, **_kwargs):
            raise ValueError("finalize FK error")

        service.set_finalize_callback(_boom)
        service._is_order_done = AsyncMock(return_value=True)

        async def _push_blows_up(**_kwargs):
            raise RuntimeError("pushover quota exceeded")

        monkeypatch.setattr("services.ibkr_event_service.send_push", _push_blows_up)

        # Original ValueError must not propagate; push failure must not propagate.
        await service._reconcile_exit_fill(trade_id, 200, 6050.00, cum_qty=2.0, avg_price=6050.0)


def _make_commission_report(
    *,
    exec_id: str = "exec-abc",
    commission: float | None = 5.25,
    realized_pnl: float | None = 17.50,
    currency: str | None = "USD",
):
    """Build a SimpleNamespace mimicking ib_async's CommissionReport."""
    from types import SimpleNamespace

    return SimpleNamespace(
        execId=exec_id,
        commission=commission,
        realizedPNL=realized_pnl,
        currency=currency,
    )


class TestStoreCommission:
    """``IBKREventService._store_commission`` is the persistence half
    of the ``commissionReportEvent`` chain. IBKR sends commission +
    realized P&L asynchronously, separately from the original
    execDetails fill — so we have to UPDATE the previously-inserted
    ``ibkr_executions`` row by ``ibkr_exec_id``.

    Branches under test:
      - Commission present (float) → row updated, currency forwarded.
      - Commission None or NaN → early return, no DB write.
      - realized_pnl None or NaN → row still updated, pnl=None.
      - report.currency=None → "USD" default applied.
      - update_commission raises → exception swallowed.
    """

    @pytest.mark.asyncio
    async def test_persists_commission_currency_and_pnl(self, service):
        service._exec_repo.update_commission = AsyncMock(return_value=True)
        report = _make_commission_report(
            exec_id="exec-1", commission=5.25, realized_pnl=17.50, currency="USD"
        )

        await service._store_commission(report)

        service._exec_repo.update_commission.assert_awaited_once_with(
            ibkr_exec_id="exec-1",
            commission=5.25,
            commission_currency="USD",
            realized_pnl=17.50,
        )

    @pytest.mark.asyncio
    async def test_skips_when_commission_is_none(self, service):
        service._exec_repo.update_commission = AsyncMock(return_value=True)
        report = _make_commission_report(commission=None, realized_pnl=17.50)

        await service._store_commission(report)

        service._exec_repo.update_commission.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_skips_when_commission_is_nan(self, service):
        service._exec_repo.update_commission = AsyncMock(return_value=True)
        report = _make_commission_report(commission=float("nan"), realized_pnl=17.50)

        await service._store_commission(report)

        service._exec_repo.update_commission.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_realized_pnl_none_persists_with_null_pnl(self, service):
        service._exec_repo.update_commission = AsyncMock(return_value=True)
        report = _make_commission_report(commission=5.25, realized_pnl=None)

        await service._store_commission(report)

        kwargs = service._exec_repo.update_commission.await_args.kwargs
        assert kwargs["realized_pnl"] is None
        assert kwargs["commission"] == 5.25

    @pytest.mark.asyncio
    async def test_realized_pnl_nan_persists_with_null_pnl(self, service):
        service._exec_repo.update_commission = AsyncMock(return_value=True)
        report = _make_commission_report(commission=5.25, realized_pnl=float("nan"))

        await service._store_commission(report)

        kwargs = service._exec_repo.update_commission.await_args.kwargs
        assert kwargs["realized_pnl"] is None

    @pytest.mark.asyncio
    async def test_missing_currency_defaults_to_usd(self, service):
        service._exec_repo.update_commission = AsyncMock(return_value=True)
        report = _make_commission_report(commission=5.25, currency=None)

        await service._store_commission(report)

        kwargs = service._exec_repo.update_commission.await_args.kwargs
        assert kwargs["commission_currency"] == "USD"

    @pytest.mark.asyncio
    async def test_non_usd_currency_forwarded(self, service):
        service._exec_repo.update_commission = AsyncMock(return_value=True)
        report = _make_commission_report(commission=5.25, currency="CAD")

        await service._store_commission(report)

        kwargs = service._exec_repo.update_commission.await_args.kwargs
        assert kwargs["commission_currency"] == "CAD"

    @pytest.mark.asyncio
    async def test_repo_exception_is_swallowed(self, service):
        async def _raise(**_kwargs):
            raise RuntimeError("FK violation")

        service._exec_repo.update_commission = AsyncMock(side_effect=_raise)
        report = _make_commission_report(exec_id="exec-boom")

        # Must not propagate — the asyncio event loop would die otherwise.
        await service._store_commission(report)

    @pytest.mark.asyncio
    async def test_missing_row_returns_false_no_error(self, service):
        """update_commission returns False when no row matches the execId
        (commission arrived before the execution was stored, or row was
        cleaned up). Handler logs but does not raise."""
        service._exec_repo.update_commission = AsyncMock(return_value=False)
        report = _make_commission_report(exec_id="exec-orphan")

        await service._store_commission(report)

        service._exec_repo.update_commission.assert_awaited_once()
