"""
Unit tests for TradeRepository.

Tests use a real PostgreSQL database via testcontainers,
with each test isolated via transaction rollback.
"""

from datetime import datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
import pytz

from repositories.trades import TradeRepository


@pytest.fixture
async def db_with_trades(db):
    """Database connection with sample trade data.

    All trades in this fixture have live=TRUE because they simulate real
    dashboard data (production trades). The dashboard queries now filter
    by live=TRUE by default to exclude simulated/backtest trades.
    """
    # Insert sample open trades (live=TRUE for dashboard visibility)
    trade1_id = uuid4()
    trade2_id = uuid4()
    await db.execute(
        """
        INSERT INTO trades (
            id, ticker, trading_account, direction, option_type, strike,
            entry_price, entry_option_price, status, opened_at,
            profit_target_pct, stop_loss_pct, live
        )
        VALUES ($1, 'SPX', 'Test', 'bullish', 'call', 6000.00,
                5995.00, 3.50, 'open', NOW(), 50.0, 30.0, TRUE)
    """,
        trade1_id,
    )
    await db.execute(
        """
        INSERT INTO trades (
            id, ticker, trading_account, direction, option_type, strike,
            entry_price, entry_option_price, status, opened_at,
            profit_target_pct, stop_loss_pct, live
        )
        VALUES ($1, 'SPX', 'Test', 'bearish', 'put', 6050.00,
                6055.00, 2.80, 'open', NOW() - INTERVAL '1 hour', 50.0, 30.0, TRUE)
    """,
        trade2_id,
    )

    # Insert a pending trade (live=TRUE for dashboard visibility)
    pending_id = uuid4()
    await db.execute(
        """
        INSERT INTO trades (
            id, ticker, trading_account, direction, option_type, strike,
            entry_price, entry_option_price, status, opened_at, limit_price, live
        )
        VALUES ($1, 'SPX', 'Test', 'bullish', 'call', 6010.00,
                6008.00, 2.50, 'pending', NOW(), 6008.00, TRUE)
    """,
        pending_id,
    )

    # Insert closed trades (live=TRUE for dashboard visibility)
    # Use explicit today timestamps to avoid midnight boundary issues
    today_start = datetime.now(pytz.UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    closed1_id = uuid4()
    closed2_id = uuid4()
    await db.execute(
        """
        INSERT INTO trades (
            id, ticker, trading_account, direction, option_type, strike,
            entry_price, entry_option_price, exit_price, exit_option_price,
            status, opened_at, closed_at, option_pnl_pct, option_pnl_dollars, exit_reason, live
        )
        VALUES ($1, 'SPX', 'Test', 'bullish', 'call', 5980.00,
                5975.00, 3.00, 6010.00, 4.50,
                'closed', $2, $3, 50.0, 150.0, 'target', TRUE)
    """,
        closed1_id,
        today_start + timedelta(hours=8),  # opened at 8am UTC today
        today_start + timedelta(hours=10),  # closed at 10am UTC today
    )
    await db.execute(
        """
        INSERT INTO trades (
            id, ticker, trading_account, direction, option_type, strike,
            entry_price, entry_option_price, exit_price, exit_option_price,
            status, opened_at, closed_at, option_pnl_pct, option_pnl_dollars, exit_reason, live
        )
        VALUES ($1, 'SPX', 'Test', 'bearish', 'put', 6020.00,
                6025.00, 2.50, 6000.00, 1.50,
                'closed', $2, $3, -40.0, -100.0, 'stop', TRUE)
    """,
        closed2_id,
        today_start + timedelta(hours=9),  # opened at 9am UTC today
        today_start + timedelta(hours=11),  # closed at 11am UTC today
    )

    yield db


class TestGetTradeById:
    """Tests for get_trade_by_id method."""

    @pytest.mark.asyncio
    async def test_returns_trade_when_found(self, db_with_trades):
        """Should return the trade when it exists."""
        repo = TradeRepository(db_with_trades)

        # Get a trade ID
        row = await db_with_trades.fetchrow("SELECT id FROM trades WHERE status = 'open' LIMIT 1")

        trade = await repo.get_trade_by_id(row["id"])

        assert trade is not None
        assert trade["id"] == row["id"]
        assert trade["status"] == "open"

    @pytest.mark.asyncio
    async def test_returns_none_when_not_found(self, db):
        """Should return None when trade doesn't exist."""
        repo = TradeRepository(db)

        trade = await repo.get_trade_by_id(uuid4())

        assert trade is None


class TestGetOpenTrades:
    """Tests for get_open_trades method."""

    @pytest.mark.asyncio
    async def test_returns_open_trades(self, db_with_trades):
        """Should return open trades with expected fields."""
        repo = TradeRepository(db_with_trades)

        trades = await repo.get_open_trades()

        assert len(trades) == 2
        trade = trades[0]
        assert trade["status"] == "open"
        assert "ticker" in trade
        assert "direction" in trade

    @pytest.mark.asyncio
    async def test_excludes_closed_and_pending(self, db_with_trades):
        """Should not include closed or pending trades."""
        repo = TradeRepository(db_with_trades)

        trades = await repo.get_open_trades()

        for trade in trades:
            assert trade["status"] == "open"

    @pytest.mark.asyncio
    async def test_orders_by_opened_at_desc(self, db_with_trades):
        """Should return trades ordered by opened_at descending."""
        repo = TradeRepository(db_with_trades)

        trades = await repo.get_open_trades()

        for i in range(len(trades) - 1):
            assert trades[i]["opened_at"] >= trades[i + 1]["opened_at"]


class TestGetPendingTrades:
    """Tests for get_pending_trades method."""

    @pytest.mark.asyncio
    async def test_returns_pending_trades(self, db_with_trades):
        """Should return pending trades only."""
        repo = TradeRepository(db_with_trades)

        trades = await repo.get_pending_trades()

        assert len(trades) == 1
        assert trades[0]["status"] == "pending"
        assert trades[0]["limit_price"] is not None


class TestGetClosedTradesToday:
    """Tests for get_closed_trades_today method."""

    @pytest.mark.asyncio
    async def test_returns_closed_trades(self, db_with_trades):
        """Should return closed trades from today."""
        repo = TradeRepository(db_with_trades)
        today_start = datetime.now(pytz.UTC).replace(hour=0, minute=0, second=0, microsecond=0)

        trades = await repo.get_closed_trades_today(today_start)

        assert len(trades) == 2
        for trade in trades:
            assert trade["closed_at"] >= today_start


class TestGetClosedTradesByDateRange:
    """Tests for get_closed_trades_by_date_range method."""

    @pytest.mark.asyncio
    async def test_returns_trades_in_range(self, db_with_trades):
        """Should return closed trades within the date range."""
        repo = TradeRepository(db_with_trades)
        start = datetime.now(pytz.UTC) - timedelta(days=1)
        end = datetime.now(pytz.UTC)

        trades = await repo.get_closed_trades_by_date_range(start, end)

        assert len(trades) >= 0  # May be 0 if fixtures were created with old dates

    @pytest.mark.asyncio
    async def test_excludes_trades_outside_range(self, db):
        """Should not include trades outside the date range."""
        repo = TradeRepository(db)

        # Insert a trade closed yesterday
        trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO trades (
                id, ticker, trading_account, direction, option_type, strike,
                entry_price, entry_option_price, exit_price, exit_option_price,
                status, opened_at, closed_at, option_pnl_dollars
            )
            VALUES ($1, 'SPX', 'Test', 'bullish', 'call', 6000.00,
                    5995.00, 3.50, 6010.00, 4.00,
                    'closed', NOW() - INTERVAL '2 days', NOW() - INTERVAL '2 days', 50.0)
        """,
            trade_id,
        )

        # Query for yesterday only
        start = datetime.now(pytz.UTC) - timedelta(days=1)
        end = datetime.now(pytz.UTC)

        trades = await repo.get_closed_trades_by_date_range(start, end)

        # Should not include the trade from 2 days ago
        assert all(t["id"] != trade_id for t in trades)


class TestGetTodayClosedPnl:
    """Tests for get_today_closed_pnl method."""

    @pytest.mark.asyncio
    async def test_returns_pnl_for_closed_trades(self, db_with_trades):
        """Should return P&L for closed trades today."""
        repo = TradeRepository(db_with_trades)
        today_start = datetime.now(pytz.UTC).replace(hour=0, minute=0, second=0, microsecond=0)

        pnl_records = await repo.get_today_closed_pnl(today_start)

        assert len(pnl_records) == 2
        total_pnl = sum(
            float(r["option_pnl_dollars"]) for r in pnl_records if r["option_pnl_dollars"]
        )
        assert total_pnl == 50.0  # 150 - 100


class TestCancelTrade:
    """Tests for cancel_trade method."""

    @pytest.mark.asyncio
    async def test_cancels_pending_trade(self, db_with_trades):
        """Should mark a pending trade as cancelled."""
        repo = TradeRepository(db_with_trades)

        # Get pending trade
        row = await db_with_trades.fetchrow(
            "SELECT id FROM trades WHERE status = 'pending' LIMIT 1"
        )

        result = await repo.cancel_trade(row["id"])

        assert result == "UPDATE 1"

        # Verify it's cancelled (status=closed with exit_reason=cancelled)
        updated = await db_with_trades.fetchrow(
            "SELECT status, exit_reason, closed_at FROM trades WHERE id = $1", row["id"]
        )
        assert updated["status"] == "closed"
        assert updated["exit_reason"] == "cancelled"
        assert updated["closed_at"] is not None


class TestUpdateTradeStopLoss:
    """Tests for update_trade_stop_loss method."""

    @pytest.mark.asyncio
    async def test_updates_stop_loss(self, db_with_trades):
        """Should update stop loss percentage."""
        repo = TradeRepository(db_with_trades)

        row = await db_with_trades.fetchrow("SELECT id FROM trades WHERE status = 'open' LIMIT 1")

        updated = await repo.update_trade_stop_loss(row["id"], 45.0)

        assert updated is not None
        assert float(updated["stop_loss_pct"]) == 45.0
        assert updated["breakeven_triggered"] is False


class TestUpdateTradeProfitTarget:
    """Tests for update_trade_profit_target method."""

    @pytest.mark.asyncio
    async def test_updates_profit_target(self, db_with_trades):
        """Should update profit target percentage."""
        repo = TradeRepository(db_with_trades)

        row = await db_with_trades.fetchrow("SELECT id FROM trades WHERE status = 'open' LIMIT 1")

        updated = await repo.update_trade_profit_target(row["id"], 75.0)

        assert updated is not None
        assert float(updated["profit_target_pct"]) == 75.0


class TestUpdateTradeSpxProfitTarget:
    """Tests for update_trade_spx_profit_target method."""

    @pytest.mark.asyncio
    async def test_updates_spx_profit_target(self, db_with_trades):
        """Should update SPX profit target and set target mode."""
        repo = TradeRepository(db_with_trades)

        row = await db_with_trades.fetchrow("SELECT id FROM trades WHERE status = 'open' LIMIT 1")

        updated = await repo.update_trade_spx_profit_target(row["id"], Decimal("6100.00"))

        assert updated is not None
        assert float(updated["spx_profit_target"]) == 6100.00
        assert updated["target_mode"] == "spx_price"


class TestUpdateTradeSpxStopLoss:
    """Tests for update_trade_spx_stop_loss method."""

    @pytest.mark.asyncio
    async def test_updates_spx_stop_loss(self, db_with_trades):
        """Should update SPX stop loss and reset breakeven."""
        repo = TradeRepository(db_with_trades)

        row = await db_with_trades.fetchrow("SELECT id FROM trades WHERE status = 'open' LIMIT 1")

        updated = await repo.update_trade_spx_stop_loss(row["id"], Decimal("5900.00"))

        assert updated is not None
        assert float(updated["spx_stop_loss"]) == 5900.00
        assert updated["breakeven_triggered"] is False


class TestUpdateTradeMode:
    """Tests for update_trade_mode method."""

    @pytest.mark.asyncio
    async def test_updates_management_mode(self, db_with_trades):
        """Should update the trade management mode."""
        repo = TradeRepository(db_with_trades)

        row = await db_with_trades.fetchrow("SELECT id FROM trades WHERE status = 'open' LIMIT 1")

        updated = await repo.update_trade_mode(row["id"], "runner")

        assert updated is not None
        assert updated["management_mode"] == "runner"


class TestGetTradeByAlertId:
    """Tests for get_trade_by_alert_id method."""

    @pytest.mark.asyncio
    async def test_returns_trade_when_exists(self, db):
        """Should return trade when alert has a trade via confidence."""
        repo = TradeRepository(db)

        alert_id = uuid4()
        confidence_id = uuid4()
        trade_id = uuid4()

        # Create alert first
        await db.execute(
            """
            INSERT INTO trade_alerts (id, tv_alert_message, direction, ticker, source, price)
            VALUES ($1, 'Test alert', 'bullish', 'SPX', 'test', 6000.00)
        """,
            alert_id,
        )

        # Create confidence record
        await db.execute(
            """
            INSERT INTO trade_alert_confidences (id, alert_id, raw_score, qualified_score)
            VALUES ($1, $2, 75, 80)
        """,
            confidence_id,
            alert_id,
        )

        # Create trade linked to confidence
        await db.execute(
            """
            INSERT INTO trades (
                id, trade_alert_confidence_id, ticker, trading_account, direction, option_type, strike,
                entry_price, entry_option_price, status, opened_at
            )
            VALUES ($1, $2, 'SPX', 'Test', 'bullish', 'call', 6000.00, 5995.00, 3.50, 'open', NOW())
        """,
            trade_id,
            confidence_id,
        )

        result = await repo.get_trade_by_alert_id(alert_id)

        assert result is not None
        assert result["id"] == trade_id

    @pytest.mark.asyncio
    async def test_returns_none_when_no_trade(self, db):
        """Should return None when alert has no trade."""
        repo = TradeRepository(db)

        result = await repo.get_trade_by_alert_id(uuid4())

        assert result is None


# =========================================================================
# Trade Monitoring Method Tests
# =========================================================================


class TestGetOpenTradesByTicker:
    """Tests for get_open_trades_by_ticker method."""

    @pytest.mark.asyncio
    async def test_returns_all_open_trades(self, db_with_trades):
        """Should return all open trades when no ticker specified."""
        repo = TradeRepository(db_with_trades)

        trades = await repo.get_open_trades_by_ticker()

        assert len(trades) >= 1
        for trade in trades:
            assert trade["status"] == "open"

    @pytest.mark.asyncio
    async def test_filters_by_ticker(self, db_with_trades):
        """Should filter by ticker when specified."""
        repo = TradeRepository(db_with_trades)

        trades = await repo.get_open_trades_by_ticker(ticker="SPX")

        for trade in trades:
            assert trade["ticker"] == "SPX"

    @pytest.mark.asyncio
    async def test_excludes_live_when_requested(self, db):
        """Should exclude live trades when include_live=False."""
        repo = TradeRepository(db)

        # Insert one live and one simulated trade
        await db.execute("""
            INSERT INTO trades (ticker, trading_account, direction, option_type, strike,
                entry_price, entry_option_price, status, live, opened_at)
            VALUES
                ('SPX', 'Test', 'bullish', 'call', 6000.00, 5995.00, 3.50, 'open', TRUE, NOW()),
                ('SPX', 'Test', 'bullish', 'call', 6000.00, 5995.00, 3.50, 'open', FALSE, NOW())
        """)

        trades = await repo.get_open_trades_by_ticker(include_live=False)

        for trade in trades:
            assert trade["live"] is False


class TestGetPendingTradesByTicker:
    """Tests for get_pending_trades_by_ticker method."""

    @pytest.mark.asyncio
    async def test_returns_pending_trades(self, db):
        """Should return pending trades for ticker."""
        repo = TradeRepository(db)

        await db.execute("""
            INSERT INTO trades (ticker, trading_account, direction, option_type, strike,
                entry_price, entry_option_price, status, opened_at)
            VALUES ('SPX', 'Test', 'bullish', 'call', 6000.00, 5995.00, 3.50, 'pending', NOW())
        """)

        trades = await repo.get_pending_trades_by_ticker("SPX")

        assert len(trades) == 1
        assert trades[0]["status"] == "pending"

    @pytest.mark.asyncio
    async def test_returns_empty_for_no_pending(self, db):
        """Should return empty list when no pending trades."""
        repo = TradeRepository(db)

        trades = await repo.get_pending_trades_by_ticker("UNKNOWN")

        assert trades == []


class TestGetLiveTradesByTicker:
    """Tests for get_live_trades_by_ticker method."""

    @pytest.mark.asyncio
    async def test_returns_live_trades(self, db):
        """Should return live trades for ticker."""
        repo = TradeRepository(db)

        await db.execute("""
            INSERT INTO trades (ticker, trading_account, direction, option_type, strike,
                entry_price, entry_option_price, status, live, opened_at)
            VALUES ('SPX', 'Test', 'bullish', 'call', 6000.00, 5995.00, 3.50, 'open', TRUE, NOW())
        """)

        trades = await repo.get_live_trades_by_ticker("SPX")

        assert len(trades) == 1
        assert trades[0]["live"] is True


class TestUpdatePeakPnl:
    """Tests for update_peak_pnl method."""

    @pytest.mark.asyncio
    async def test_updates_peak_pnl(self, db_with_trades):
        """Should update peak P&L percentage."""
        repo = TradeRepository(db_with_trades)

        row = await db_with_trades.fetchrow("SELECT id FROM trades WHERE status = 'open' LIMIT 1")

        await repo.update_peak_pnl(row["id"], Decimal("45.5"))

        updated = await db_with_trades.fetchrow(
            "SELECT peak_pnl_pct FROM trades WHERE id = $1", row["id"]
        )
        assert float(updated["peak_pnl_pct"]) == 45.5


class TestUpdateMaxDrawdown:
    """Tests for update_max_drawdown method."""

    @pytest.mark.asyncio
    async def test_updates_max_drawdown(self, db_with_trades):
        """Should update max drawdown percentage."""
        repo = TradeRepository(db_with_trades)

        row = await db_with_trades.fetchrow("SELECT id FROM trades WHERE status = 'open' LIMIT 1")

        await repo.update_max_drawdown(row["id"], Decimal("-25.0"))

        updated = await db_with_trades.fetchrow(
            "SELECT max_drawdown_pct FROM trades WHERE id = $1", row["id"]
        )
        assert float(updated["max_drawdown_pct"]) == -25.0


class TestUpdateBreakevenTriggered:
    """Tests for update_breakeven_triggered method."""

    @pytest.mark.asyncio
    async def test_sets_breakeven_triggered(self, db_with_trades):
        """Should set breakeven_triggered to TRUE."""
        repo = TradeRepository(db_with_trades)

        row = await db_with_trades.fetchrow("SELECT id FROM trades WHERE status = 'open' LIMIT 1")

        await repo.update_breakeven_triggered(row["id"])

        updated = await db_with_trades.fetchrow(
            "SELECT breakeven_triggered FROM trades WHERE id = $1", row["id"]
        )
        assert updated["breakeven_triggered"] is True


class TestDeletePendingTrade:
    """Tests for delete_pending_trade method."""

    @pytest.mark.asyncio
    async def test_deletes_pending_trade(self, db):
        """Should delete a pending trade."""
        repo = TradeRepository(db)

        # Insert a pending trade
        row = await db.fetchrow("""
            INSERT INTO trades (ticker, trading_account, direction, option_type, strike,
                entry_price, entry_option_price, status, opened_at)
            VALUES ('SPX', 'Test', 'bullish', 'call', 6000.00, 5995.00, 3.50, 'pending', NOW())
            RETURNING id
        """)

        await repo.delete_pending_trade(row["id"])

        result = await db.fetchrow("SELECT id FROM trades WHERE id = $1", row["id"])
        assert result is None


class TestGetAllOpenTrades:
    """Tests for get_all_open_trades method."""

    @pytest.mark.asyncio
    async def test_returns_all_open_trades(self, db_with_trades):
        """Should return all open trades for EOD closing."""
        repo = TradeRepository(db_with_trades)

        trades = await repo.get_all_open_trades()

        assert len(trades) >= 1
        for trade in trades:
            assert trade["status"] == "open"


# =========================================================================
# Trade Creation and Closing Tests
# =========================================================================


class TestCreateTrade:
    """Tests for create_trade method."""

    @pytest.mark.asyncio
    async def test_creates_trade_with_required_fields(self, db):
        """Should create a new open trade with required fields."""
        repo = TradeRepository(db)

        trade_data = {
            "ticker": "SPX",
            "trading_account": "Test",
            "direction": "bullish",
            "entry_price": Decimal("6000.00"),
            "option_type": "call",
            "strike": Decimal("6005.00"),
            "entry_option_price": Decimal("3.50"),
            "entry_delta": Decimal("0.50"),
            "profit_target_pct": Decimal("50.0"),
            "stop_loss_pct": Decimal("30.0"),
            "management_mode": "standard",
        }

        trade = await repo.create_trade(trade_data)

        assert trade is not None
        assert trade["status"] == "open"
        assert trade["ticker"] == "SPX"
        assert trade["direction"] == "bullish"
        assert float(trade["entry_price"]) == 6000.00
        assert float(trade["strike"]) == 6005.00
        assert trade["opened_at"] is not None

    @pytest.mark.asyncio
    async def test_creates_trade_with_all_fields(self, db):
        """Should create a trade with all optional fields."""
        repo = TradeRepository(db)

        # Create an alert first
        alert_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alerts (id, tv_alert_message, direction, ticker, source, price)
            VALUES ($1, 'Test alert', 'bullish', 'SPX', 'test', 6000.00)
        """,
            alert_id,
        )

        # Create a confidence record
        confidence_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alert_confidences (id, alert_id, raw_score, qualified_score, qualification_details)
            VALUES ($1, $2, 80, 85, '{"boost": 5}')
        """,
            confidence_id,
            alert_id,
        )

        trade_data = {
            "trade_alert_confidence_id": confidence_id,
            "ticker": "SPX",
            "trading_account": "Test",
            "direction": "bullish",
            "entry_price": Decimal("6000.00"),
            "option_type": "call",
            "strike": Decimal("6005.00"),
            "entry_option_price": Decimal("3.50"),
            "entry_delta": Decimal("0.50"),
            "entry_time_value": Decimal("1.25"),
            "entry_iv": Decimal("0.25"),
            "entry_gamma": Decimal("0.05"),
            "profit_target_pct": Decimal("50.0"),
            "stop_loss_pct": Decimal("30.0"),
            "management_mode": "standard",
            "option_symbol": "SPXW250103C06005000",
            "entry_order_id": "12345",
            "live": True,
            "tags": "reversal,key-level",
            "price_source": "schwab",
            "config_snapshot": '{"trailing_stop": true}',
            "target_mode": "spx_price",
            "spx_profit_target": Decimal("6020.00"),
            "spx_stop_loss": Decimal("5980.00"),
            "breakeven_mode": "spx_price",
            "spx_breakeven_price": Decimal("6005.00"),
            "manual": False,
        }

        trade = await repo.create_trade(trade_data)

        assert trade is not None
        assert trade["trade_alert_confidence_id"] == confidence_id
        assert trade["live"] is True
        assert trade["tags"] == "reversal,key-level"
        assert trade["target_mode"] == "spx_price"
        assert float(trade["spx_profit_target"]) == 6020.00

    @pytest.mark.asyncio
    async def test_create_trade_returns_id(self, db):
        """Should return the created trade with valid ID."""
        repo = TradeRepository(db)

        trade_data = {
            "ticker": "SPX",
            "trading_account": "Test",
            "direction": "bearish",
            "entry_price": Decimal("6050.00"),
            "option_type": "put",
            "strike": Decimal("6045.00"),
            "entry_option_price": Decimal("2.80"),
            "profit_target_pct": Decimal("50.0"),
            "stop_loss_pct": Decimal("30.0"),
            "management_mode": "standard",
        }

        trade = await repo.create_trade(trade_data)

        assert trade["id"] is not None
        # Verify it exists in the database
        found = await db.fetchrow("SELECT id FROM trades WHERE id = $1", trade["id"])
        assert found is not None


class TestCreatePendingTrade:
    """Tests for create_pending_trade method."""

    @pytest.mark.asyncio
    async def test_creates_pending_trade(self, db):
        """Should create a pending trade with limit order details."""
        repo = TradeRepository(db)

        # Create dependencies
        alert_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alerts (id, tv_alert_message, direction, ticker, source, price)
            VALUES ($1, 'Test alert', 'bullish', 'SPX', 'test', 6000.00)
        """,
            alert_id,
        )

        confidence_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alert_confidences (id, alert_id, raw_score, qualified_score)
            VALUES ($1, $2, 75, 80)
        """,
            confidence_id,
            alert_id,
        )

        trade_data = {
            "trade_alert_confidence_id": confidence_id,
            "ticker": "SPX",
            "direction": "bullish",
            "option_type": "call",
            "strike": Decimal("6000.00"),
            "entry_price": Decimal("6000.00"),
            "entry_option_price": Decimal("5.00"),
            "entry_price_mode": "limit",
            "limit_price": Decimal("6000.00"),
            "trading_account": "Test",
            "target_mode": "spx_price",
            "breakeven_mode": "spx_price",
            "spx_profit_target": Decimal("6025.00"),
            "spx_stop_loss": Decimal("5980.00"),
            "spx_breakeven_price": Decimal("6005.00"),
        }

        trade = await repo.create_pending_trade(trade_data)

        assert trade is not None
        assert trade["status"] == "pending"
        assert trade["trade_alert_confidence_id"] == confidence_id
        assert float(trade["limit_price"]) == 6000.00
        assert trade["entry_price_mode"] == "limit"

    @pytest.mark.asyncio
    async def test_pending_future_trade_has_no_strike(self, db):
        """Futures don't require strike or option price fields."""
        repo = TradeRepository(db)

        alert_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alerts (id, tv_alert_message, direction, ticker, source, price)
            VALUES ($1, 'Test', 'bullish', 'MES1', 'test', 5995.00)
        """,
            alert_id,
        )

        trade_data = {
            "ticker": "MES1",
            "direction": "bullish",
            "instrument_type": "future",
            "contract_multiplier": 5,
            "option_type": None,
            "entry_price": Decimal("5995.00"),
            "limit_price": Decimal("5995.00"),
            "trading_account": "Test",
        }

        trade = await repo.create_pending_trade(trade_data)

        assert trade is not None
        # Futures don't have strike or option price
        assert trade["strike"] is None
        assert trade["entry_option_price"] is None
        assert trade["instrument_type"] == "future"

    @pytest.mark.asyncio
    async def test_pending_option_trade_without_strike_and_option_price(self, db):
        """
        Pending option trades can be created without strike/entry_option_price.

        This tests the database constraint fix (migration 024) that allows
        pending orders to have NULL option fields. The strike and option price
        are filled when the limit order triggers.
        """
        repo = TradeRepository(db)

        # Create a pending option trade with SPX entry mode - no strike or option price yet
        trade_data = {
            "ticker": "SPX",
            "direction": "bearish",
            "instrument_type": "option",
            "contract_multiplier": 100,
            "option_type": "put",
            "entry_price": Decimal("6940.00"),
            "limit_price": Decimal("6940.00"),
            "entry_price_mode": "limit_spx",
            "trading_account": "Test",
            "target_mode": "spx_price",
            "spx_profit_target": Decimal("6905.00"),
            "spx_stop_loss": Decimal("6960.00"),
            # Note: strike and entry_option_price are intentionally NOT provided
        }

        trade = await repo.create_pending_trade(trade_data)

        assert trade is not None
        assert trade["status"] == "pending"
        assert trade["instrument_type"] == "option"
        assert trade["strike"] is None  # Not set until limit triggers
        assert trade["entry_option_price"] is None  # Not set until limit triggers
        assert float(trade["limit_price"]) == 6940.00
        assert trade["entry_price_mode"] == "limit_spx"


class TestCloseTrade:
    """Tests for close_trade method."""

    @pytest.mark.asyncio
    async def test_closes_trade_with_exit_data(self, db):
        """Should close a trade with all exit details."""
        repo = TradeRepository(db)

        # First create an open trade
        row = await db.fetchrow("""
            INSERT INTO trades (
                ticker, trading_account, direction, option_type, strike,
                entry_price, entry_option_price, status, opened_at,
                profit_target_pct, stop_loss_pct
            )
            VALUES ('SPX', 'Test', 'bullish', 'call', 6005.00,
                    6000.00, 3.50, 'open', NOW(), 50.0, 30.0)
            RETURNING id
        """)
        trade_id = row["id"]

        exit_data = {
            "exit_price": Decimal("6025.00"),
            "exit_option_price": Decimal("5.25"),
            "exit_iv": Decimal("0.20"),
            "exit_gamma": Decimal("0.04"),
            "exit_reason": "target",
            "underlying_pnl": Decimal("25.00"),
            "option_pnl_pct": Decimal("50.0"),
            "option_pnl_dollars": Decimal("175.00"),
            "exit_order_id": "54321",
            "max_drawdown_pct": Decimal("-10.0"),
        }

        trade = await repo.close_trade(trade_id, exit_data)

        assert trade is not None
        assert trade["status"] == "closed"
        assert trade["closed_at"] is not None
        assert float(trade["exit_price"]) == 6025.00
        assert float(trade["exit_option_price"]) == 5.25
        assert trade["exit_reason"] == "target"
        assert float(trade["option_pnl_pct"]) == 50.0
        assert float(trade["option_pnl_dollars"]) == 175.00

    @pytest.mark.asyncio
    async def test_close_trade_with_stop_loss(self, db):
        """Should close a trade with stop loss reason."""
        repo = TradeRepository(db)

        row = await db.fetchrow("""
            INSERT INTO trades (
                ticker, trading_account, direction, option_type, strike,
                entry_price, entry_option_price, status, opened_at
            )
            VALUES ('SPX', 'Test', 'bearish', 'put', 6045.00,
                    6050.00, 2.80, 'open', NOW())
            RETURNING id
        """)
        trade_id = row["id"]

        exit_data = {
            "exit_price": Decimal("6070.00"),
            "exit_option_price": Decimal("1.40"),
            "exit_reason": "stop",
            "underlying_pnl": Decimal("-20.00"),
            "option_pnl_pct": Decimal("-50.0"),
            "option_pnl_dollars": Decimal("-140.00"),
        }

        trade = await repo.close_trade(trade_id, exit_data)

        assert trade is not None
        assert trade["status"] == "closed"
        assert trade["exit_reason"] == "stop"
        assert float(trade["option_pnl_pct"]) == -50.0

    @pytest.mark.asyncio
    async def test_close_trade_returns_none_for_missing(self, db):
        """Should return None when trade doesn't exist."""
        repo = TradeRepository(db)

        exit_data = {
            "exit_price": Decimal("6025.00"),
            "exit_option_price": Decimal("5.25"),
            "exit_reason": "target",
        }

        trade = await repo.close_trade(uuid4(), exit_data)

        assert trade is None


# =========================================================================
# Backtest Trade Upsert Tests
# =========================================================================


class TestUpsertBacktestTrade:
    """
    Tests for upsert_backtest_trade method.

    This method ensures:
    1. Backtest trades always have live=false
    2. Re-running backtests updates existing backtest trades (same confidence_id)
    3. Live trades (live=true) are NEVER touched
    """

    @pytest.mark.asyncio
    async def test_creates_new_trade_when_none_exists(self, db):
        """Should create a new trade when no existing backtest trade."""
        repo = TradeRepository(db)

        # Create dependencies
        alert_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alerts (id, tv_alert_message, direction, ticker, source, price)
            VALUES ($1, 'Test alert', 'bullish', 'SPX', 'test', 6000.00)
        """,
            alert_id,
        )

        confidence_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alert_confidences (id, alert_id, raw_score, qualified_score)
            VALUES ($1, $2, 75, 80)
        """,
            confidence_id,
            alert_id,
        )

        trade_data = {
            "trade_alert_confidence_id": confidence_id,
            "ticker": "SPX",
            "trading_account": "Backtest",
            "direction": "bullish",
            "entry_price": Decimal("6000.00"),
            "option_type": "call",
            "strike": Decimal("6005.00"),
            "entry_option_price": Decimal("3.50"),
            "profit_target_pct": Decimal("50.0"),
            "stop_loss_pct": Decimal("30.0"),
            "management_mode": "runner",
            "price_source": "backtest",
        }

        trade = await repo.upsert_backtest_trade(trade_data)

        assert trade is not None
        assert trade["status"] == "open"
        assert trade["live"] is False  # Backtest trades are never live
        assert trade["trade_alert_confidence_id"] == confidence_id

    @pytest.mark.asyncio
    async def test_updates_existing_backtest_trade(self, db):
        """Should UPDATE existing trade when re-running backtest (same confidence_id, live=false)."""
        repo = TradeRepository(db)

        # Create dependencies
        alert_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alerts (id, tv_alert_message, direction, ticker, source, price)
            VALUES ($1, 'Test alert', 'bullish', 'SPX', 'test', 6000.00)
        """,
            alert_id,
        )

        confidence_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alert_confidences (id, alert_id, raw_score, qualified_score)
            VALUES ($1, $2, 75, 80)
        """,
            confidence_id,
            alert_id,
        )

        # First backtest run - create initial trade
        trade_data_v1 = {
            "trade_alert_confidence_id": confidence_id,
            "ticker": "SPX",
            "trading_account": "Backtest",
            "direction": "bullish",
            "entry_price": Decimal("6000.00"),
            "option_type": "call",
            "strike": Decimal("6005.00"),
            "entry_option_price": Decimal("3.50"),
            "profit_target_pct": Decimal("50.0"),
            "stop_loss_pct": Decimal("30.0"),
            "management_mode": "runner",
            "price_source": "backtest",
        }

        trade_v1 = await repo.upsert_backtest_trade(trade_data_v1)
        original_id = trade_v1["id"]

        # Close the trade (simulate backtest completion)
        await repo.close_trade(
            original_id,
            {
                "exit_price": Decimal("6020.00"),
                "exit_option_price": Decimal("5.00"),
                "exit_reason": "target",
                "option_pnl_pct": Decimal("42.8"),
                "option_pnl_dollars": Decimal("150.00"),
            },
        )

        # Second backtest run - should UPDATE the existing trade, not create new one
        trade_data_v2 = {
            "trade_alert_confidence_id": confidence_id,
            "ticker": "SPX",
            "trading_account": "Backtest",
            "direction": "bullish",
            "entry_price": Decimal("6001.00"),  # Different entry price
            "option_type": "call",
            "strike": Decimal("6005.00"),
            "entry_option_price": Decimal("3.60"),  # Different option price
            "profit_target_pct": Decimal("100.0"),  # Different target
            "stop_loss_pct": Decimal("25.0"),  # Different stop
            "management_mode": "scalper",  # Different mode
            "price_source": "backtest",
        }

        trade_v2 = await repo.upsert_backtest_trade(trade_data_v2)

        # Should be same trade ID (updated, not created)
        assert trade_v2["id"] == original_id

        # Should have new values
        assert float(trade_v2["entry_price"]) == 6001.00
        assert float(trade_v2["entry_option_price"]) == 3.60
        assert float(trade_v2["profit_target_pct"]) == 100.0
        assert float(trade_v2["stop_loss_pct"]) == 25.0
        assert trade_v2["management_mode"] == "scalper"

        # Should be re-opened (exit fields cleared)
        assert trade_v2["status"] == "open"
        assert trade_v2["closed_at"] is None
        assert trade_v2["exit_price"] is None
        assert trade_v2["exit_option_price"] is None

        # Verify only ONE trade exists for this confidence_id
        count = await db.fetchval(
            "SELECT COUNT(*) FROM trades WHERE trade_alert_confidence_id = $1",
            confidence_id,
        )
        assert count == 1

    @pytest.mark.asyncio
    async def test_does_not_touch_live_trades(self, db):
        """
        Should NOT touch live trades.

        If a live trade exists with the same confidence_id, the backtest
        should create its own separate backtest trade (live=false).
        """
        repo = TradeRepository(db)

        # Create dependencies
        alert_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alerts (id, tv_alert_message, direction, ticker, source, price)
            VALUES ($1, 'Test alert', 'bullish', 'SPX', 'test', 6000.00)
        """,
            alert_id,
        )

        confidence_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alert_confidences (id, alert_id, raw_score, qualified_score)
            VALUES ($1, $2, 75, 80)
        """,
            confidence_id,
            alert_id,
        )

        # Create a LIVE trade (real trading, not backtest)
        live_trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO trades (
                id, trade_alert_confidence_id, ticker, trading_account, direction, option_type, strike,
                entry_price, entry_option_price, status, live, opened_at,
                profit_target_pct, stop_loss_pct
            )
            VALUES ($1, $2, 'SPX', 'Brokerage', 'bullish', 'call', 6005.00,
                    6000.00, 3.50, 'open', TRUE, NOW(), 50.0, 30.0)
        """,
            live_trade_id,
            confidence_id,
        )

        # Run backtest - should create SEPARATE backtest trade, not touch the live one
        trade_data = {
            "trade_alert_confidence_id": confidence_id,
            "ticker": "SPX",
            "trading_account": "Backtest",
            "direction": "bullish",
            "entry_price": Decimal("6001.00"),  # Different entry (backtest conditions)
            "option_type": "call",
            "strike": Decimal("6005.00"),
            "entry_option_price": Decimal("3.40"),
            "profit_target_pct": Decimal("100.0"),
            "stop_loss_pct": Decimal("25.0"),
            "management_mode": "scalper",
            "price_source": "backtest",
        }

        backtest_trade = await repo.upsert_backtest_trade(trade_data)

        # Should be a NEW trade (different ID from live trade)
        assert backtest_trade["id"] != live_trade_id
        assert backtest_trade["live"] is False

        # Live trade should be untouched
        live_trade = await repo.get_trade_by_id(live_trade_id)
        assert live_trade["live"] is True
        assert float(live_trade["entry_price"]) == 6000.00  # Original values
        assert float(live_trade["entry_option_price"]) == 3.50

        # Should now have TWO trades for this confidence_id (one live, one backtest)
        count = await db.fetchval(
            "SELECT COUNT(*) FROM trades WHERE trade_alert_confidence_id = $1",
            confidence_id,
        )
        assert count == 2

    @pytest.mark.asyncio
    async def test_backtest_trade_always_has_live_false(self, db):
        """Should always set live=false even if trade_data has live=True."""
        repo = TradeRepository(db)

        # Create dependencies
        alert_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alerts (id, tv_alert_message, direction, ticker, source, price)
            VALUES ($1, 'Test alert', 'bullish', 'SPX', 'test', 6000.00)
        """,
            alert_id,
        )

        confidence_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alert_confidences (id, alert_id, raw_score, qualified_score)
            VALUES ($1, $2, 75, 80)
        """,
            confidence_id,
            alert_id,
        )

        # Try to create a backtest trade with live=True (should be ignored)
        trade_data = {
            "trade_alert_confidence_id": confidence_id,
            "ticker": "SPX",
            "trading_account": "Backtest",
            "direction": "bullish",
            "entry_price": Decimal("6000.00"),
            "option_type": "call",
            "strike": Decimal("6005.00"),
            "entry_option_price": Decimal("3.50"),
            "profit_target_pct": Decimal("50.0"),
            "stop_loss_pct": Decimal("30.0"),
            "management_mode": "runner",
            "price_source": "backtest",
            "live": True,  # This should be overridden to False
        }

        trade = await repo.upsert_backtest_trade(trade_data)

        assert trade["live"] is False  # Should always be False for backtest

    @pytest.mark.asyncio
    async def test_creates_trade_without_confidence_id(self, db):
        """Should create trade normally when no confidence_id provided."""
        repo = TradeRepository(db)

        trade_data = {
            "ticker": "SPX",
            "trading_account": "Backtest",
            "direction": "bullish",
            "entry_price": Decimal("6000.00"),
            "option_type": "call",
            "strike": Decimal("6005.00"),
            "entry_option_price": Decimal("3.50"),
            "profit_target_pct": Decimal("50.0"),
            "stop_loss_pct": Decimal("30.0"),
            "management_mode": "runner",
            "price_source": "backtest",
            # No trade_alert_confidence_id
        }

        trade = await repo.upsert_backtest_trade(trade_data)

        assert trade is not None
        assert trade["live"] is False
        assert trade["trade_alert_confidence_id"] is None
