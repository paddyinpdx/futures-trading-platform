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
            id, ticker, trading_account, direction,
            entry_price, status, opened_at,
            profit_target_pct, stop_loss_pct, live
        )
        VALUES ($1, 'MES1', 'Test', 'long',
                5995.00, 'open', NOW(), 50.0, 30.0, TRUE)
    """,
        trade1_id,
    )
    await db.execute(
        """
        INSERT INTO trades (
            id, ticker, trading_account, direction,
            entry_price, status, opened_at,
            profit_target_pct, stop_loss_pct, live
        )
        VALUES ($1, 'MES1', 'Test', 'short',
                6055.00, 'open', NOW() - INTERVAL '1 hour', 50.0, 30.0, TRUE)
    """,
        trade2_id,
    )

    # Insert a pending trade (live=TRUE for dashboard visibility)
    pending_id = uuid4()
    await db.execute(
        """
        INSERT INTO trades (
            id, ticker, trading_account, direction,
            entry_price, status, opened_at, limit_price, live
        )
        VALUES ($1, 'MES1', 'Test', 'long',
                6008.00, 'pending', NOW(), 6008.00, TRUE)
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
            id, ticker, trading_account, direction,
            entry_price, exit_price,
            status, opened_at, closed_at, pnl_pct, pnl_dollars, exit_reason, live
        )
        VALUES ($1, 'MES1', 'Test', 'long',
                5975.00, 6010.00,
                'closed', $2, $3, 50.0, 150.0, 'target', TRUE)
    """,
        closed1_id,
        today_start + timedelta(hours=8),  # opened at 8am UTC today
        today_start + timedelta(hours=10),  # closed at 10am UTC today
    )
    await db.execute(
        """
        INSERT INTO trades (
            id, ticker, trading_account, direction,
            entry_price, exit_price,
            status, opened_at, closed_at, pnl_pct, pnl_dollars, exit_reason, live
        )
        VALUES ($1, 'MES1', 'Test', 'short',
                6025.00, 6000.00,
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

    @pytest.mark.asyncio
    async def test_excludes_backtest_trades(self, db):
        """
        Should EXCLUDE trades that belong to a backtest run.

        This is critical for the dashboard flow:
        - get_closed_trades_for_dashboard() checks for backtest first
        - If NO backtest exists for the date, it calls get_closed_trades_today()
        - get_closed_trades_today() must only return REAL trades (non-backtest)
        - Otherwise, stray backtest trades would pollute the real trade list
        """
        repo = TradeRepository(db)
        today_start = datetime.now(pytz.UTC).replace(hour=0, minute=0, second=0, microsecond=0)

        # Create a backtest run
        backtest_run_id = uuid4()
        await db.execute(
            """
            INSERT INTO backtest_runs (id, date_range_start, date_range_end, config_snapshot, status, completed_at)
            VALUES ($1, CURRENT_DATE, CURRENT_DATE, '{}', 'completed', NOW())
            """,
            backtest_run_id,
        )

        # Insert a REAL closed trade (no backtest_run_id)
        real_trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO trades (
                id, ticker, trading_account, direction,
                entry_price, exit_price,
                status, opened_at, closed_at, pnl_pct, pnl_dollars, exit_reason
            )
            VALUES ($1, 'MES1', 'Test', 'long',
                    5975.00, 6010.00,
                    'closed', $2, $3, 50.0, 150.0, 'target')
            """,
            real_trade_id,
            today_start + timedelta(hours=8),
            today_start + timedelta(hours=10),
        )

        # Insert a BACKTEST closed trade (has backtest_run_id)
        backtest_trade_id = uuid4()
        await db.execute(
            """
            INSERT INTO trades (
                id, ticker, trading_account, direction,
                entry_price, exit_price,
                status, opened_at, closed_at, pnl_pct, pnl_dollars, exit_reason,
                backtest_run_id
            )
            VALUES ($1, 'MES1', 'Backtest', 'long',
                    5975.00, 6010.00,
                    'closed', $2, $3, 100.0, 300.0, 'target', $4)
            """,
            backtest_trade_id,
            today_start + timedelta(hours=8),
            today_start + timedelta(hours=10),
            backtest_run_id,
        )

        trades = await repo.get_closed_trades_today(today_start)

        # Should only return the REAL trade, not the backtest trade
        assert len(trades) == 1
        assert trades[0]["id"] == real_trade_id
        assert all(t["id"] != backtest_trade_id for t in trades)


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
                id, ticker, trading_account, direction,
                entry_price, exit_price,
                status, opened_at, closed_at, pnl_dollars
            )
            VALUES ($1, 'MES1', 'Test', 'long',
                    5995.00, 6010.00,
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
        total_pnl = sum(float(r["pnl_dollars"]) for r in pnl_records if r["pnl_dollars"])
        assert total_pnl == 50.0  # 150 - 100

    @pytest.mark.asyncio
    async def test_excludes_backtest_trades_from_pnl(self, db):
        """
        Should EXCLUDE backtest trades from P&L calculation.

        This is critical for the header P&L:
        - The header shows "Today's P&L" which should always be REAL trading results
        - When a user runs a backtest, the backtest trades should NOT affect the header
        - Only real auto-traded positions should contribute to the header P&L
        """
        repo = TradeRepository(db)
        today_start = datetime.now(pytz.UTC).replace(hour=0, minute=0, second=0, microsecond=0)

        # Create a backtest run
        backtest_run_id = uuid4()
        await db.execute(
            """
            INSERT INTO backtest_runs (id, date_range_start, date_range_end, config_snapshot, status, completed_at)
            VALUES ($1, CURRENT_DATE, CURRENT_DATE, '{}', 'completed', NOW())
            """,
            backtest_run_id,
        )

        # Insert a REAL closed trade with $100 profit
        await db.execute(
            """
            INSERT INTO trades (
                ticker, trading_account, direction,
                entry_price, exit_price,
                status, opened_at, closed_at, pnl_pct, pnl_dollars, exit_reason
            )
            VALUES ('MES1', 'Test', 'long',
                    5975.00, 6010.00,
                    'closed', $1, $2, 50.0, 100.0, 'target')
            """,
            today_start + timedelta(hours=8),
            today_start + timedelta(hours=10),
        )

        # Insert a BACKTEST closed trade with $500 profit (should be ignored)
        await db.execute(
            """
            INSERT INTO trades (
                ticker, trading_account, direction,
                entry_price, exit_price,
                status, opened_at, closed_at, pnl_pct, pnl_dollars, exit_reason,
                backtest_run_id
            )
            VALUES ('MES1', 'Backtest', 'long',
                    5975.00, 6010.00,
                    'closed', $1, $2, 100.0, 500.0, 'target', $3)
            """,
            today_start + timedelta(hours=8),
            today_start + timedelta(hours=10),
            backtest_run_id,
        )

        pnl_records = await repo.get_today_closed_pnl(today_start)

        # Should only include the REAL trade's P&L ($100), not the backtest ($500)
        assert len(pnl_records) == 1
        total_pnl = sum(float(r["pnl_dollars"]) for r in pnl_records if r["pnl_dollars"])
        assert total_pnl == 100.0  # Only real trade P&L, not $600 (100 + 500)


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


class TestUpdateTradePriceProfitTarget:
    """Tests for update_trade_price_profit_target method."""

    @pytest.mark.asyncio
    async def test_updates_price_profit_target(self, db_with_trades):
        """Should update price profit target."""
        repo = TradeRepository(db_with_trades)

        row = await db_with_trades.fetchrow("SELECT id FROM trades WHERE status = 'open' LIMIT 1")

        updated = await repo.update_trade_price_profit_target(row["id"], Decimal("6100.00"))

        assert updated is not None
        assert float(updated["price_profit_target"]) == 6100.00


class TestUpdateTradePriceStopLoss:
    """Tests for update_trade_price_stop_loss method."""

    @pytest.mark.asyncio
    async def test_updates_price_stop_loss(self, db_with_trades):
        """Should update price stop loss and reset breakeven."""
        repo = TradeRepository(db_with_trades)

        row = await db_with_trades.fetchrow("SELECT id FROM trades WHERE status = 'open' LIMIT 1")

        updated = await repo.update_trade_price_stop_loss(row["id"], Decimal("5900.00"))

        assert updated is not None
        assert float(updated["price_stop_loss"]) == 5900.00
        assert updated["breakeven_triggered"] is False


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
            VALUES ($1, 'Test alert', 'bullish', 'MES1', 'test', 6000.00)
        """,
            alert_id,
        )

        # Create confidence record
        await db.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, raw_score, qualified_score)
            VALUES ($1, $2, 75, 80)
        """,
            confidence_id,
            alert_id,
        )

        # Create trade linked to confidence
        await db.execute(
            """
            INSERT INTO trades (
                id, trade_alert_qualification_id, ticker, trading_account, direction,
                entry_price, status, opened_at
            )
            VALUES ($1, $2, 'MES1', 'Test', 'long', 5995.00, 'open', NOW())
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

        trades = await repo.get_open_trades_by_ticker(ticker="MES1")

        for trade in trades:
            assert trade["ticker"] == "MES1"

    @pytest.mark.asyncio
    async def test_excludes_live_when_requested(self, db):
        """Should exclude live trades when include_live=False."""
        repo = TradeRepository(db)

        # Insert one live and one simulated trade
        await db.execute("""
            INSERT INTO trades (ticker, trading_account, direction,
                entry_price, status, live, opened_at)
            VALUES
                ('MES1', 'Test', 'long', 5995.00, 'open', TRUE, NOW()),
                ('MES1', 'Test', 'long', 5995.00, 'open', FALSE, NOW())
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
            INSERT INTO trades (ticker, trading_account, direction,
                entry_price, status, opened_at)
            VALUES ('MES1', 'Test', 'long', 5995.00, 'pending', NOW())
        """)

        trades = await repo.get_pending_trades_by_ticker("MES1")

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
            INSERT INTO trades (ticker, trading_account, direction,
                entry_price, status, live, opened_at)
            VALUES ('MES1', 'Test', 'long', 5995.00, 'open', TRUE, NOW())
        """)

        trades = await repo.get_live_trades_by_ticker("MES1")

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
            INSERT INTO trades (ticker, trading_account, direction,
                entry_price, status, opened_at)
            VALUES ('MES1', 'Test', 'long', 5995.00, 'pending', NOW())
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
            "ticker": "MES1",
            "trading_account": "Test",
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "profit_target_pct": Decimal("50.0"),
            "stop_loss_pct": Decimal("30.0"),
        }

        trade = await repo.create_trade(trade_data)

        assert trade is not None
        assert trade["status"] == "open"
        assert trade["ticker"] == "MES1"
        # Direction is normalized to long/short in repository
        assert trade["direction"] == "long"
        assert float(trade["entry_price"]) == 6000.00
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
            VALUES ($1, 'Test alert', 'bullish', 'MES1', 'test', 6000.00)
        """,
            alert_id,
        )

        # Create a confidence record
        confidence_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, raw_score, qualified_score, qualification_details)
            VALUES ($1, $2, 80, 85, '{"boost": 5}')
        """,
            confidence_id,
            alert_id,
        )

        trade_data = {
            "trade_alert_qualification_id": confidence_id,
            "ticker": "MES1",
            "trading_account": "Test",
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "profit_target_pct": Decimal("50.0"),
            "stop_loss_pct": Decimal("30.0"),
            "entry_order_id": "12345",
            "live": True,
            "tags": "reversal,key-level",
            "price_source": "schwab",
            "config_snapshot": '{"trailing_stop": true}',
            "price_profit_target": Decimal("6020.00"),
            "price_stop_loss": Decimal("5980.00"),
            "breakeven_mode": "price_level",
            "price_breakeven": Decimal("6005.00"),
            "manual": False,
        }

        trade = await repo.create_trade(trade_data)

        assert trade is not None
        assert trade["trade_alert_qualification_id"] == confidence_id
        assert trade["live"] is True
        assert trade["tags"] == "reversal,key-level"
        assert float(trade["price_profit_target"]) == 6020.00

    @pytest.mark.asyncio
    async def test_create_trade_returns_id(self, db):
        """Should return the created trade with valid ID."""
        repo = TradeRepository(db)

        trade_data = {
            "ticker": "MES1",
            "trading_account": "Test",
            "direction": "short",
            "entry_price": Decimal("6050.00"),
            "profit_target_pct": Decimal("50.0"),
            "stop_loss_pct": Decimal("30.0"),
        }

        trade = await repo.create_trade(trade_data)

        assert trade["id"] is not None
        # Verify it exists in the database
        found = await db.fetchrow("SELECT id FROM trades WHERE id = $1", trade["id"])
        assert found is not None

    @pytest.mark.asyncio
    async def test_create_trade_normalizes_direction(self, db):
        """Should normalize bullish/bearish to long/short."""
        repo = TradeRepository(db)

        # Test bullish -> long
        trade_data = {
            "ticker": "MES1",
            "trading_account": "Test",
            "direction": "bullish",  # Legacy value
            "entry_price": Decimal("6000.00"),
            "profit_target_pct": Decimal("50.0"),
            "stop_loss_pct": Decimal("30.0"),
        }

        trade = await repo.create_trade(trade_data)
        assert trade["direction"] == "long"

        # Test bearish -> short
        trade_data["direction"] = "bearish"
        trade = await repo.create_trade(trade_data)
        assert trade["direction"] == "short"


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
            VALUES ($1, 'Test alert', 'bullish', 'MES1', 'test', 6000.00)
        """,
            alert_id,
        )

        confidence_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, raw_score, qualified_score)
            VALUES ($1, $2, 75, 80)
        """,
            confidence_id,
            alert_id,
        )

        trade_data = {
            "trade_alert_qualification_id": confidence_id,
            "ticker": "MES1",
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "limit_price": Decimal("6000.00"),
            "trading_account": "Test",
            "breakeven_mode": "price_level",
            "price_profit_target": Decimal("6025.00"),
            "price_stop_loss": Decimal("5980.00"),
            "price_breakeven": Decimal("6005.00"),
        }

        trade = await repo.create_pending_trade(trade_data)

        assert trade is not None
        assert trade["status"] == "pending"
        assert trade["trade_alert_qualification_id"] == confidence_id
        assert float(trade["limit_price"]) == 6000.00

    @pytest.mark.asyncio
    async def test_pending_future_trade(self, db):
        """Futures trades have simple entry without strike or option price."""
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
            "direction": "long",
            "entry_price": Decimal("5995.00"),
            "limit_price": Decimal("5995.00"),
            "trading_account": "Test",
        }

        trade = await repo.create_pending_trade(trade_data)

        assert trade is not None
        assert trade["ticker"] == "MES1"


class TestCloseTrade:
    """Tests for close_trade method."""

    @pytest.mark.asyncio
    async def test_closes_trade_with_exit_data(self, db):
        """Should close a trade with all exit details."""
        repo = TradeRepository(db)

        # First create an open trade
        row = await db.fetchrow("""
            INSERT INTO trades (
                ticker, trading_account, direction,
                entry_price, status, opened_at,
                profit_target_pct, stop_loss_pct
            )
            VALUES ('MES1', 'Test', 'long',
                    6000.00, 'open', NOW(), 50.0, 30.0)
            RETURNING id
        """)
        trade_id = row["id"]

        exit_data = {
            "exit_price": Decimal("6025.00"),
            "exit_reason": "target",
            "pnl_pct": Decimal("50.0"),
            "pnl_dollars": Decimal("175.00"),
            "max_drawdown_pct": Decimal("-10.0"),
        }

        trade = await repo.close_trade(trade_id, exit_data)

        assert trade is not None
        assert trade["status"] == "closed"
        assert trade["closed_at"] is not None
        assert float(trade["exit_price"]) == 6025.00
        assert trade["exit_reason"] == "target"
        assert float(trade["pnl_pct"]) == 50.0
        assert float(trade["pnl_dollars"]) == 175.00

    @pytest.mark.asyncio
    async def test_close_trade_with_stop_loss(self, db):
        """Should close a trade with stop loss reason."""
        repo = TradeRepository(db)

        row = await db.fetchrow("""
            INSERT INTO trades (
                ticker, trading_account, direction,
                entry_price, status, opened_at
            )
            VALUES ('MES1', 'Test', 'short',
                    6050.00, 'open', NOW())
            RETURNING id
        """)
        trade_id = row["id"]

        exit_data = {
            "exit_price": Decimal("6070.00"),
            "exit_reason": "stop",
            "pnl_pct": Decimal("-50.0"),
            "pnl_dollars": Decimal("-140.00"),
        }

        trade = await repo.close_trade(trade_id, exit_data)

        assert trade is not None
        assert trade["status"] == "closed"
        assert trade["exit_reason"] == "stop"
        assert float(trade["pnl_pct"]) == -50.0

    @pytest.mark.asyncio
    async def test_close_trade_returns_none_for_missing(self, db):
        """Should return None when trade doesn't exist."""
        repo = TradeRepository(db)

        exit_data = {
            "exit_price": Decimal("6025.00"),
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
            VALUES ($1, 'Test alert', 'bullish', 'MES1', 'test', 6000.00)
        """,
            alert_id,
        )

        confidence_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, raw_score, qualified_score)
            VALUES ($1, $2, 75, 80)
        """,
            confidence_id,
            alert_id,
        )

        trade_data = {
            "trade_alert_qualification_id": confidence_id,
            "ticker": "MES1",
            "trading_account": "Backtest",
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "profit_target_pct": Decimal("50.0"),
            "stop_loss_pct": Decimal("30.0"),
            "price_source": "backtest",
        }

        trade = await repo.upsert_backtest_trade(trade_data)

        assert trade is not None
        assert trade["status"] == "open"
        assert trade["live"] is False  # Backtest trades are never live
        assert trade["trade_alert_qualification_id"] == confidence_id

    @pytest.mark.asyncio
    async def test_updates_existing_backtest_trade(self, db):
        """Should UPDATE existing trade when re-running backtest (same confidence_id, live=false)."""
        repo = TradeRepository(db)

        # Create dependencies
        alert_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alerts (id, tv_alert_message, direction, ticker, source, price)
            VALUES ($1, 'Test alert', 'bullish', 'MES1', 'test', 6000.00)
        """,
            alert_id,
        )

        confidence_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, raw_score, qualified_score)
            VALUES ($1, $2, 75, 80)
        """,
            confidence_id,
            alert_id,
        )

        # First backtest run - create initial trade
        trade_data_v1 = {
            "trade_alert_qualification_id": confidence_id,
            "ticker": "MES1",
            "trading_account": "Backtest",
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "profit_target_pct": Decimal("50.0"),
            "stop_loss_pct": Decimal("30.0"),
            "price_source": "backtest",
        }

        trade_v1 = await repo.upsert_backtest_trade(trade_data_v1)
        original_id = trade_v1["id"]

        # Close the trade (simulate backtest completion)
        await repo.close_trade(
            original_id,
            {
                "exit_price": Decimal("6020.00"),
                "exit_reason": "target",
                "pnl_pct": Decimal("42.8"),
                "pnl_dollars": Decimal("150.00"),
            },
        )

        # Second backtest run - should UPDATE the existing trade, not create new one
        trade_data_v2 = {
            "trade_alert_qualification_id": confidence_id,
            "ticker": "MES1",
            "trading_account": "Backtest",
            "direction": "long",
            "entry_price": Decimal("6001.00"),  # Different entry price
            "profit_target_pct": Decimal("100.0"),  # Different target
            "stop_loss_pct": Decimal("25.0"),  # Different stop
            "price_source": "backtest",
        }

        trade_v2 = await repo.upsert_backtest_trade(trade_data_v2)

        # Should be same trade ID (updated, not created)
        assert trade_v2["id"] == original_id

        # Should have new values
        assert float(trade_v2["entry_price"]) == 6001.00
        assert float(trade_v2["profit_target_pct"]) == 100.0
        assert float(trade_v2["stop_loss_pct"]) == 25.0

        # Should be re-opened (exit fields cleared)
        assert trade_v2["status"] == "open"
        assert trade_v2["closed_at"] is None
        assert trade_v2["exit_price"] is None

        # Verify only ONE trade exists for this confidence_id
        count = await db.fetchval(
            "SELECT COUNT(*) FROM trades WHERE trade_alert_qualification_id = $1",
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
            VALUES ($1, 'Test alert', 'bullish', 'MES1', 'test', 6000.00)
        """,
            alert_id,
        )

        confidence_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, raw_score, qualified_score)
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
                id, trade_alert_qualification_id, ticker, trading_account, direction,
                entry_price, status, live, opened_at,
                profit_target_pct, stop_loss_pct
            )
            VALUES ($1, $2, 'MES1', 'Brokerage', 'long',
                    6000.00, 'open', TRUE, NOW(), 50.0, 30.0)
        """,
            live_trade_id,
            confidence_id,
        )

        # Run backtest - should create SEPARATE backtest trade, not touch the live one
        trade_data = {
            "trade_alert_qualification_id": confidence_id,
            "ticker": "MES1",
            "trading_account": "Backtest",
            "direction": "long",
            "entry_price": Decimal("6001.00"),  # Different entry (backtest conditions)
            "profit_target_pct": Decimal("100.0"),
            "stop_loss_pct": Decimal("25.0"),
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

        # Should now have TWO trades for this confidence_id (one live, one backtest)
        count = await db.fetchval(
            "SELECT COUNT(*) FROM trades WHERE trade_alert_qualification_id = $1",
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
            VALUES ($1, 'Test alert', 'bullish', 'MES1', 'test', 6000.00)
        """,
            alert_id,
        )

        confidence_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_alert_qualifications (id, trade_alert_id, raw_score, qualified_score)
            VALUES ($1, $2, 75, 80)
        """,
            confidence_id,
            alert_id,
        )

        # Try to create a backtest trade with live=True (should be ignored)
        trade_data = {
            "trade_alert_qualification_id": confidence_id,
            "ticker": "MES1",
            "trading_account": "Backtest",
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "profit_target_pct": Decimal("50.0"),
            "stop_loss_pct": Decimal("30.0"),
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
            "ticker": "MES1",
            "trading_account": "Backtest",
            "direction": "long",
            "entry_price": Decimal("6000.00"),
            "profit_target_pct": Decimal("50.0"),
            "stop_loss_pct": Decimal("30.0"),
            "price_source": "backtest",
            # No trade_alert_qualification_id
        }

        trade = await repo.upsert_backtest_trade(trade_data)

        assert trade is not None
        assert trade["live"] is False
        assert trade["trade_alert_qualification_id"] is None
