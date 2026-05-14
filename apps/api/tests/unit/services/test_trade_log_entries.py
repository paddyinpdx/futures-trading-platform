"""
Unit tests for trade_log entries added to trade lifecycle events.

Verifies that new trade_log entries are written for:
- Pending order lifecycle (created, expired, invalidated, triggered)
- Circuit breaker trigger (per-trade entry)
- Exit fill reconciliation (slippage logging)

Uses db fixture (testcontainers) for real DB state (pending trades, open trades).
TradeLogger is patched at the import site to verify correct calls since
TradeLogRepository.insert() requires a pool, not a connection.
"""

from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest

from constants.market import PT_TZ
from context import TimeContext
from schemas.system_config import SystemConfig
from services.ibkr_execution_service import IBKRExecutionService
from services.trading.trade_logger import enable_skip_mode, disable_skip_mode
from services.trading.trade_monitoring_service import TradeMonitoringService
from services.trading.trade_service import TradeService
from tests.unit.conftest import insert_test_trade

PT = PT_TZ

_CONFIG = SystemConfig()


def _make_mock_logger():
    """Create a mock TradeLogger whose .log() is an AsyncMock."""
    mock_logger = MagicMock()
    mock_logger.log = AsyncMock(return_value=None)
    return mock_logger


def _attach_bracket_synth(service: IBKRExecutionService, trade: dict) -> None:
    """Wire `service._trade_repo.find_bracket_by_order_id` to return a synthesized
    bracket dict when the queried order_id matches the trade's stop.

    Mirrors the new exec_service fill-routing path (find_bracket_by_order_id →
    is_bracket_stop / is_bracket_entry / is_bracket_tp) without requiring a
    real DB. Tests that already mock `_trade_repo` should call this after
    setting up `get_trade_by_id`.

    Post-migration 145: the bracket order-id columns are bigint, so callers
    pass ints; the synthesized stop id on the trade dict may still be a
    string from older fixtures — coerce both sides for the comparison.
    """

    async def _fake_find_bracket(ibkr_order_id):
        stop_oid_raw = trade.get("ibkr_stop_order_id")
        try:
            stop_oid = int(stop_oid_raw) if stop_oid_raw is not None else None
            requested = int(ibkr_order_id)
        except (TypeError, ValueError):
            return None
        if stop_oid is not None and stop_oid == requested:
            return {
                "id": uuid4(),
                "trade_id": trade["id"],
                "tp_rank": 1,
                "quantity": int(trade.get("quantity") or 1),
                "ibkr_entry_order_id": (
                    int(trade["ibkr_entry_order_id"])
                    if trade.get("ibkr_entry_order_id") is not None
                    else None
                ),
                "ibkr_stop_order_id": stop_oid,
                "ibkr_tp_order_id": None,
            }
        return None

    service._trade_repo.find_bracket_by_order_id = AsyncMock(side_effect=_fake_find_bracket)  # type: ignore[method-assign]


# =============================================================================
# Tests: Pending Order Lifecycle Logging
# =============================================================================


class TestPendingOrderLogs:
    """Verify trade_log entries for pending order lifecycle events."""

    @pytest.fixture(autouse=True)
    def _skip_trade_logs(self):
        """Skip trade log writes for non-test-target log calls."""
        enable_skip_mode()
        yield
        disable_skip_mode()

    @pytest.mark.asyncio
    async def test_pending_triggered_writes_log(self, db):
        """When a pending order triggers, TradeLogger.log is called with PENDING TRIGGERED."""
        service = TradeService(db, _CONFIG)

        trade_id = await insert_test_trade(
            db,
            direction="long",
            entry_price=6950.0,
            limit_price=6945.0,
            status="pending",
            exit_settings="{}",
        )

        service._create_trade = AsyncMock(return_value={"id": "new", "status": "open"})
        mock_logger = _make_mock_logger()
        service._trade_logger = mock_logger

        with patch("services.trading.trade_service.get_event_bus") as mock_bus:
            mock_bus.return_value = AsyncMock()
            await service.trigger_pending_orders(
                ticker="MES", current_price=6940.0, time_context=None
            )

        # The triggered log should be one of the calls
        triggered_calls = [
            c
            for c in mock_logger.log.call_args_list
            if len(c[0]) >= 2 and "PENDING TRIGGERED" in str(c[0][1])
        ]
        assert len(triggered_calls) == 1, (
            f"Expected one PENDING TRIGGERED call, got {len(triggered_calls)}"
        )
        # Verify correct trade ID was logged
        assert triggered_calls[0][0][0] == UUID(trade_id)
        msg = triggered_calls[0][0][1]
        assert "$6940.00" in msg
        assert "$6945.00" in msg

    @pytest.mark.asyncio
    async def test_pending_not_triggered_no_log(self, db):
        """When price doesn't reach limit, no PENDING log is written."""
        service = TradeService(db, _CONFIG)

        await insert_test_trade(
            db,
            direction="long",
            entry_price=6950.0,
            limit_price=6945.0,
            status="pending",
            exit_settings="{}",
        )

        service._create_trade = AsyncMock()
        mock_logger = _make_mock_logger()
        service._trade_logger = mock_logger

        await service.trigger_pending_orders(ticker="MES", current_price=6950.0, time_context=None)

        mock_logger.log.assert_not_called()


# =============================================================================
# Tests: Circuit Breaker Logging
# =============================================================================


class TestCircuitBreakerLogs:
    """Verify trade_log entries when circuit breaker fires."""

    @pytest.fixture(autouse=True)
    def _skip_trade_logs(self):
        """Skip trade log writes for non-test-target log calls."""
        enable_skip_mode()
        yield
        disable_skip_mode()

    @pytest.mark.asyncio
    async def test_circuit_breaker_writes_log_per_trade(self, db):
        """Each open trade gets a CIRCUIT BREAKER log call when CB fires."""
        monitoring = TradeMonitoringService(db, _CONFIG)

        now = datetime(2026, 2, 10, 10, 0, tzinfo=PT)

        # Insert two open trades
        trade_id_1 = await insert_test_trade(
            db,
            direction="long",
            entry_price=6000.0,
            status="open",
            opened_at=now - timedelta(minutes=30),
        )
        trade_id_2 = await insert_test_trade(
            db,
            direction="short",
            entry_price=6010.0,
            status="open",
            opened_at=now - timedelta(minutes=15),
        )

        # Insert a closed losing trade to push realized P&L negative
        await insert_test_trade(
            db,
            direction="long",
            entry_price=6050.0,
            status="closed",
            pnl_points=-200.0,
            opened_at=now - timedelta(hours=1),
            closed_at=now - timedelta(minutes=5),
        )

        mock_logger = _make_mock_logger()
        monitoring._trade_logger = mock_logger

        time_context = MagicMock(spec=TimeContext)
        time_context.current_time = now
        result = await monitoring.check_exits(
            ticker="MES",
            current_price=5990.0,
            time_context=time_context,
            daily_loss_limit=100.0,
        )

        assert result.circuit_breaker_triggered is True

        # Verify two CIRCUIT BREAKER log calls (one per open trade)
        cb_calls = [
            c
            for c in mock_logger.log.call_args_list
            if len(c[0]) >= 2 and "CIRCUIT BREAKER" in str(c[0][1])
        ]
        assert len(cb_calls) == 2, f"Expected 2 CB log calls, got {len(cb_calls)}"

        # Verify both trade IDs appear
        logged_trade_ids = {str(c[0][0]) for c in cb_calls}
        assert trade_id_1 in logged_trade_ids
        assert trade_id_2 in logged_trade_ids

        # Verify message content
        assert "exceeded limit $100" in cb_calls[0][0][1]

    @pytest.mark.asyncio
    async def test_no_circuit_breaker_when_within_limit(self, db):
        """No CIRCUIT BREAKER log when P&L is within limit."""
        monitoring = TradeMonitoringService(db, _CONFIG)

        now = datetime(2026, 2, 10, 10, 0, tzinfo=PT)

        await insert_test_trade(
            db,
            direction="long",
            entry_price=6000.0,
            status="open",
            opened_at=now - timedelta(minutes=30),
        )

        mock_logger = _make_mock_logger()
        monitoring._trade_logger = mock_logger

        time_context = MagicMock(spec=TimeContext)
        time_context.current_time = now
        result = await monitoring.check_exits(
            ticker="MES",
            current_price=6005.0,
            time_context=time_context,
            daily_loss_limit=1000.0,
        )

        assert result.circuit_breaker_triggered is False
        cb_calls = [
            c
            for c in mock_logger.log.call_args_list
            if len(c[0]) >= 2 and "CIRCUIT BREAKER" in str(c[0][1])
        ]
        assert len(cb_calls) == 0


# =============================================================================
# Tests: Exit Fill Reconciliation Logging
# =============================================================================


class TestExitReconciliationLogs:
    """Verify trade_log entry when exit fill has slippage.

    NOTE: After the SL-fill redesign (plans/sl-fill-naked-position-fix.md),
    bracket SL fills route through _sl_fill_callback (handle_sl_fill) and do
    NOT go through _reconcile_exit_fill's slippage-reconciliation branch.
    Slippage on bracket SL fills is captured in trade_exits at handle_sl_fill
    time, not via after-the-fact reconciliation. The exit-order slippage
    path tested below (Keryx-issued market exit) is unchanged.
    """

    @pytest.mark.asyncio
    async def test_reconcile_exit_order_fill_with_slippage(self):
        """Exit order fill with slippage also writes EXIT RECONCILED log.

        Post-migration 145: the Keryx-issued exit orderId is no longer stored
        on `trades.exit_order_ids[]`; it lives on a `trade_orders_keryx` row
        with `order_role='exit'`. The exec service detects "is this an exit
        order?" via `get_by_ibkr_order_id`, so the mock wires that path.
        """
        mock_db = MagicMock()
        service = IBKRExecutionService(mock_db)

        trade_id = uuid4()
        trade = {
            "id": trade_id,
            "status": "closed",
            "ibkr_entry_order_id": 100,
            "ibkr_stop_order_id": 101,
            "exit_price": Decimal("6060.00"),
            "pnl_points": Decimal("10.0"),
        }
        updated = {
            **trade,
            "exit_price": Decimal("6058.00"),
            "pnl_points": Decimal("8.0"),
        }

        service._trade_repo = MagicMock()
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._trade_repo.reconcile_exit_by_order_id = AsyncMock(return_value=Decimal("6060.00"))
        service._trade_repo.recalculate_trade_pnl = AsyncMock(return_value=updated)
        _attach_bracket_synth(service, trade)
        service._exec_repo = MagicMock()
        service._exec_repo.get_order_vwap = AsyncMock(return_value=None)
        service._keryx_orders_repo = MagicMock()
        service._keryx_orders_repo.get_by_ibkr_order_id = AsyncMock(
            return_value={"order_role": "exit", "ibkr_order_id": 200}
        )

        mock_logger = _make_mock_logger()

        with patch(
            "services.ibkr_execution_service.TradeLogger",
            return_value=mock_logger,
        ):
            await service._reconcile_exit_fill(trade_id, 200, 6058.00)

        mock_logger.log.assert_called_once()
        msg = mock_logger.log.call_args[0][1]
        assert "EXIT RECONCILED" in msg
        assert "exit" in msg  # fill_type is "exit", not "stop"

    @pytest.mark.asyncio
    async def test_reconcile_no_slippage_no_log(self):
        """When fill price matches expected, no EXIT RECONCILED log is written."""
        mock_db = MagicMock()
        service = IBKRExecutionService(mock_db)

        trade_id = uuid4()
        fill_price = 6050.00
        # Use exit_order_id (Keryx-issued exit), not bracket SL — bracket
        # stops go through handle_sl_fill, not slippage reconciliation.
        trade = {
            "id": trade_id,
            "status": "closed",
            "ibkr_entry_order_id": 100,
            "ibkr_stop_order_id": None,
            "exit_price": Decimal("6050.00"),
            "pnl_points": Decimal("10.0"),
        }

        service._trade_repo = MagicMock()
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        # Return same price → no slippage
        service._trade_repo.reconcile_exit_by_order_id = AsyncMock(return_value=Decimal("6050.00"))
        service._trade_repo.recalculate_trade_pnl = AsyncMock(return_value=trade)
        _attach_bracket_synth(service, trade)
        service._exec_repo = MagicMock()
        service._exec_repo.get_order_vwap = AsyncMock(return_value=None)
        service._keryx_orders_repo = MagicMock()
        service._keryx_orders_repo.get_by_ibkr_order_id = AsyncMock(
            return_value={"order_role": "exit", "ibkr_order_id": 200}
        )

        mock_logger = _make_mock_logger()

        with patch(
            "services.ibkr_execution_service.TradeLogger",
            return_value=mock_logger,
        ):
            await service._reconcile_exit_fill(trade_id, 200, fill_price)

        # No slippage = no log
        mock_logger.log.assert_not_called()

    @pytest.mark.asyncio
    async def test_reconcile_entry_fill_no_log(self):
        """Entry order fills should not produce any EXIT RECONCILED log."""
        mock_db = MagicMock()
        service = IBKRExecutionService(mock_db)

        trade_id = uuid4()
        trade = {
            "id": trade_id,
            "status": "closed",
            "ibkr_entry_order_id": "100",
            "ibkr_stop_order_id": "101",
            "exit_order_ids": [],
            "exit_price": Decimal("6050.00"),
            "pnl_points": Decimal("10.0"),
        }

        service._trade_repo = MagicMock()
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._exec_repo = MagicMock()
        service._exec_repo.get_order_vwap = AsyncMock(return_value=None)

        mock_logger = _make_mock_logger()

        with patch(
            "services.ibkr_execution_service.TradeLogger",
            return_value=mock_logger,
        ):
            await service._reconcile_exit_fill(trade_id, 100, 6050.00)

        # Entry fills are skipped entirely
        mock_logger.log.assert_not_called()
        service._trade_repo.reconcile_exit_by_order_id.assert_not_called()
