"""
Integration tests for broker order wiring in TradeService.

Uses real database (testcontainers via db_pool) with IBKRClient mocked
at the boundary. Verifies that broker operations flow through to correct
DB state changes.
"""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID

import pytest

from schemas.system_config import AccountConfig, SystemConfig
from services.trading.trade_service import TradeService


def _broker_config() -> SystemConfig:
    """SystemConfig for broker tests."""
    return SystemConfig(
        accounts=[AccountConfig(name="Test", type="demo", enabled=True, default_ticker="MES")],
        active_account="Test",
    )


def _mock_ibkr() -> MagicMock:
    """IBKRClient mock with default success responses."""
    ibkr = MagicMock()
    ibkr.is_connected = MagicMock(return_value=True)
    ibkr.place_market_order = AsyncMock(return_value=100)
    ibkr.place_stop_order = AsyncMock(return_value=101)
    ibkr.modify_stop_order = AsyncMock(return_value=True)
    ibkr.cancel_order = AsyncMock(return_value=True)
    ibkr.get_order_status = AsyncMock(return_value=None)
    ibkr.get_positions = AsyncMock(return_value=[])
    return ibkr


# =============================================================================
# close_trade() — DB state after broker-assisted close
# =============================================================================


class TestCloseTradeDBState:
    """Verify close_trade creates trade_exits record and updates trade status."""

    @pytest.mark.asyncio
    async def test_close_trade_creates_exit_record(self, db_pool, test_data):
        """close_trade() writes trade_exits row with correct P&L in real DB."""
        trade_id = await test_data.create_trade(direction="long", entry_price=6050.0)
        trade_uuid = UUID(trade_id)

        # Set broker order IDs (test_data doesn't set these)
        await db_pool.execute(
            "UPDATE trades SET entry_order_id = $1, stop_order_id = $2 WHERE id = $3",
            "100",
            "101",
            trade_uuid,
        )

        ibkr = _mock_ibkr()
        svc = TradeService(db_pool, _broker_config(), ibkr_client=ibkr, ibkr_mode="live")

        result = await svc.close_trade(trade_uuid, 6060.0, "take_profit")

        assert result is not None

        # Verify trade is closed in DB
        row = await db_pool.fetchrow("SELECT * FROM trades WHERE id = $1", trade_uuid)
        assert row["status"] == "closed"
        assert float(row["exit_price"]) == 6060.0
        # Long: (6060 - 6050) = 10 pts; MES multiplier=5, qty=1 → $50 / (5*1) = 10.0
        assert float(row["pnl_points"]) == 10.0

        # Verify trade_exits record exists with correct values
        exit_row = await db_pool.fetchrow(
            "SELECT * FROM trade_exits WHERE trade_id = $1", trade_uuid
        )
        assert exit_row is not None
        assert float(exit_row["exit_price"]) == 6060.0
        assert exit_row["exit_reason"] == "take_profit"
        assert float(exit_row["pnl_points"]) == 10.0
        assert exit_row["quantity"] == 1

        # Verify broker: stop cancelled + exit order placed
        ibkr.cancel_order.assert_called_once_with(101)
        ibkr.place_market_order.assert_called_once_with("MES", "SELL", 1)

    @pytest.mark.asyncio
    async def test_close_short_trade_pnl(self, db_pool, test_data):
        """Short trade P&L: entry 6050 exit 6040 = +10 points."""
        trade_id = await test_data.create_trade(direction="short", entry_price=6050.0)
        trade_uuid = UUID(trade_id)

        await db_pool.execute(
            "UPDATE trades SET entry_order_id = $1, stop_order_id = $2 WHERE id = $3",
            "100",
            "101",
            trade_uuid,
        )

        ibkr = _mock_ibkr()
        svc = TradeService(db_pool, _broker_config(), ibkr_client=ibkr, ibkr_mode="live")

        result = await svc.close_trade(trade_uuid, 6040.0, "stop_loss")

        assert result is not None
        row = await db_pool.fetchrow("SELECT * FROM trades WHERE id = $1", trade_uuid)
        assert row["status"] == "closed"
        # Short: (6050 - 6040) = 10 pts
        assert float(row["pnl_points"]) == 10.0

        exit_row = await db_pool.fetchrow(
            "SELECT * FROM trade_exits WHERE trade_id = $1", trade_uuid
        )
        assert exit_row["exit_reason"] == "stop_loss"
        assert float(exit_row["pnl_points"]) == 10.0

    @pytest.mark.asyncio
    @patch("services.trading.trade_service.asyncio.sleep", new_callable=AsyncMock)
    @patch("services.trading.trade_service.notify")
    async def test_close_trade_returns_none_on_broker_failure(
        self, mock_notify, mock_sleep, db_pool, test_data
    ):
        """Broker exit fails → trade stays open in DB, close_trade returns None."""
        trade_id = await test_data.create_trade(direction="long", entry_price=6050.0)
        trade_uuid = UUID(trade_id)

        await db_pool.execute(
            "UPDATE trades SET entry_order_id = $1, stop_order_id = $2 WHERE id = $3",
            "100",
            "101",
            trade_uuid,
        )

        ibkr = _mock_ibkr()
        ibkr.place_market_order = AsyncMock(return_value=None)  # Exit fails
        svc = TradeService(db_pool, _broker_config(), ibkr_client=ibkr, ibkr_mode="live")

        result = await svc.close_trade(trade_uuid, 6060.0, "take_profit")

        assert result is None

        # Trade must still be open in DB
        row = await db_pool.fetchrow("SELECT * FROM trades WHERE id = $1", trade_uuid)
        assert row["status"] == "open"
        assert row["exit_price"] is None

        # No trade_exits record should exist
        exit_row = await db_pool.fetchrow(
            "SELECT * FROM trade_exits WHERE trade_id = $1", trade_uuid
        )
        assert exit_row is None


# =============================================================================
# check_live_orders() — Fill price correction in DB
# =============================================================================


class TestCheckLiveOrdersDB:
    """Verify check_live_orders updates entry_price in real DB."""

    @pytest.mark.asyncio
    async def test_fill_price_correction_updates_db(self, db_pool, test_data):
        """Fill price differs from entry → DB entry_price updated."""
        trade_id = await test_data.create_trade(direction="long", entry_price=6050.0)
        trade_uuid = UUID(trade_id)

        await db_pool.execute(
            "UPDATE trades SET entry_order_id = $1, stop_order_id = $2 WHERE id = $3",
            "500",
            "501",
            trade_uuid,
        )

        def status_side_effect(order_id):
            if order_id == 500:
                return {"status": "Filled", "avgFillPrice": 6050.50, "filled": 1, "remaining": 0}
            if order_id == 501:
                return {"status": "Submitted", "avgFillPrice": 0.0, "filled": 0, "remaining": 1}
            return None

        ibkr = _mock_ibkr()
        ibkr.get_order_status = AsyncMock(side_effect=status_side_effect)
        svc = TradeService(db_pool, _broker_config(), ibkr_client=ibkr, ibkr_mode="live")

        result = await svc.check_live_orders("MES")

        assert len(result) == 1

        # Verify DB was updated to fill price
        row = await db_pool.fetchrow("SELECT entry_price FROM trades WHERE id = $1", trade_uuid)
        assert float(row["entry_price"]) == 6050.50

    @pytest.mark.asyncio
    async def test_fill_price_correction_modifies_broker_stop(self, db_pool, test_data):
        """Fill price correction recalculates and modifies broker stop order."""
        trade_id = await test_data.create_trade(direction="long", entry_price=6050.0)
        trade_uuid = UUID(trade_id)

        await db_pool.execute(
            "UPDATE trades SET entry_order_id = $1, stop_order_id = $2 WHERE id = $3",
            "500",
            "501",
            trade_uuid,
        )

        def status_side_effect(order_id):
            if order_id == 500:
                return {"status": "Filled", "avgFillPrice": 6050.50, "filled": 1, "remaining": 0}
            if order_id == 501:
                return {"status": "Submitted", "avgFillPrice": 0.0, "filled": 0, "remaining": 1}
            return None

        ibkr = _mock_ibkr()
        ibkr.get_order_status = AsyncMock(side_effect=status_side_effect)
        svc = TradeService(db_pool, _broker_config(), ibkr_client=ibkr, ibkr_mode="live")

        await svc.check_live_orders("MES")

        # exit_settings has stop_loss_points=15.0; new stop = 6050.50 - 15 = 6035.50
        ibkr.modify_stop_order.assert_called_once_with(501, 6035.50)

    @pytest.mark.asyncio
    async def test_stop_filled_closes_trade_in_db(self, db_pool, test_data):
        """IBKR stop order filled → trade closed in DB with correct exit price."""
        trade_id = await test_data.create_trade(direction="long", entry_price=6050.0)
        trade_uuid = UUID(trade_id)

        await db_pool.execute(
            "UPDATE trades SET entry_order_id = $1, stop_order_id = $2 WHERE id = $3",
            "500",
            "501",
            trade_uuid,
        )

        def status_side_effect(order_id):
            if order_id == 500:
                # Entry filled at same price (no correction needed)
                return {"status": "Filled", "avgFillPrice": 6050.0, "filled": 1, "remaining": 0}
            if order_id == 501:
                # Stop filled at 6035.0
                return {"status": "Filled", "avgFillPrice": 6035.0, "filled": 1, "remaining": 0}
            return None

        ibkr = _mock_ibkr()
        ibkr.get_order_status = AsyncMock(side_effect=status_side_effect)
        svc = TradeService(db_pool, _broker_config(), ibkr_client=ibkr, ibkr_mode="live")

        result = await svc.check_live_orders("MES")

        assert len(result) == 1

        # Verify trade is closed in DB
        row = await db_pool.fetchrow("SELECT * FROM trades WHERE id = $1", trade_uuid)
        assert row["status"] == "closed"
        assert float(row["exit_price"]) == 6035.0
        # Long: (6035 - 6050) = -15 pts
        assert float(row["pnl_points"]) == -15.0

        # Verify trade_exits record
        exit_row = await db_pool.fetchrow(
            "SELECT * FROM trade_exits WHERE trade_id = $1", trade_uuid
        )
        assert exit_row is not None
        assert exit_row["exit_reason"] == "stop_loss"
        assert float(exit_row["exit_price"]) == 6035.0


# =============================================================================
# reconcile_positions() — Discrepancy detection with real DB
# =============================================================================


class TestReconcilePositionsDB:
    """Verify reconcile_positions reads real DB state."""

    @pytest.mark.asyncio
    @patch("services.trading.trade_service.notify")
    async def test_no_discrepancy(self, mock_notify, db_pool, test_data):
        """IBKR=1 long, DB=1 long → discrepancy=0."""
        trade_id = await test_data.create_trade(direction="long", entry_price=6050.0)
        await db_pool.execute(
            "UPDATE trades SET entry_order_id = $1 WHERE id = $2",
            "100",
            UUID(trade_id),
        )

        ibkr = _mock_ibkr()
        ibkr.get_positions = AsyncMock(
            return_value=[{"ticker": "MES", "quantity": 1, "avg_cost": 6050.0}]
        )
        svc = TradeService(db_pool, _broker_config(), ibkr_client=ibkr, ibkr_mode="live")

        result = await svc.reconcile_positions("MES")

        assert result == 0
        mock_notify.assert_not_called()

    @pytest.mark.asyncio
    @patch("services.trading.trade_service.notify")
    async def test_discrepancy_detected(self, mock_notify, db_pool, test_data):
        """IBKR=2, DB=1 → discrepancy=1, notify called."""
        trade_id = await test_data.create_trade(direction="long", entry_price=6050.0)
        await db_pool.execute(
            "UPDATE trades SET entry_order_id = $1 WHERE id = $2",
            "100",
            UUID(trade_id),
        )

        ibkr = _mock_ibkr()
        ibkr.get_positions = AsyncMock(
            return_value=[{"ticker": "MES", "quantity": 2, "avg_cost": 6050.0}]
        )
        svc = TradeService(db_pool, _broker_config(), ibkr_client=ibkr, ibkr_mode="live")

        result = await svc.reconcile_positions("MES")

        assert result == 1
        mock_notify.assert_called_once()
        assert "mismatch" in mock_notify.call_args[0][0].lower()

    @pytest.mark.asyncio
    @patch("services.trading.trade_service.notify")
    async def test_ignores_non_broker_trades(self, mock_notify, db_pool, test_data):
        """Paper trades (no entry_order_id) are not counted in DB position."""
        # Create a paper trade (no entry_order_id)
        await test_data.create_trade(direction="long", entry_price=6050.0)

        ibkr = _mock_ibkr()
        ibkr.get_positions = AsyncMock(return_value=[])
        svc = TradeService(db_pool, _broker_config(), ibkr_client=ibkr, ibkr_mode="live")

        result = await svc.reconcile_positions("MES")

        # IBKR=0, DB=0 (paper trade not counted) → no discrepancy
        assert result == 0
        mock_notify.assert_not_called()
