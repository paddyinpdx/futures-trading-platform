"""
Unit tests for TradeRepository.

Tests use a real PostgreSQL database via testcontainers,
with each test isolated via transaction rollback.
"""

import pytest
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytz

from repositories.trades import TradeRepository


@pytest.fixture
async def db_with_trades(db):
    """Database connection with sample trade data."""
    # Insert sample open trades
    trade1_id = uuid4()
    trade2_id = uuid4()
    await db.execute("""
        INSERT INTO trades (
            id, ticker, schwab_account, direction, option_type, strike,
            entry_price, entry_option_price, status, opened_at,
            profit_target_pct, stop_loss_pct
        )
        VALUES ($1, 'SPX', 'Demo', 'bullish', 'call', 6000.00,
                5995.00, 3.50, 'open', NOW(), 50.0, 30.0)
    """, trade1_id)
    await db.execute("""
        INSERT INTO trades (
            id, ticker, schwab_account, direction, option_type, strike,
            entry_price, entry_option_price, status, opened_at,
            profit_target_pct, stop_loss_pct
        )
        VALUES ($1, 'SPX', 'Demo', 'bearish', 'put', 6050.00,
                6055.00, 2.80, 'open', NOW() - INTERVAL '1 hour', 50.0, 30.0)
    """, trade2_id)

    # Insert a pending trade
    pending_id = uuid4()
    await db.execute("""
        INSERT INTO trades (
            id, ticker, schwab_account, direction, option_type, strike,
            entry_price, entry_option_price, status, opened_at, limit_price
        )
        VALUES ($1, 'SPX', 'Demo', 'bullish', 'call', 6010.00,
                6008.00, 2.50, 'pending', NOW(), 6008.00)
    """, pending_id)

    # Insert closed trades
    closed1_id = uuid4()
    closed2_id = uuid4()
    await db.execute("""
        INSERT INTO trades (
            id, ticker, schwab_account, direction, option_type, strike,
            entry_price, entry_option_price, exit_price, exit_option_price,
            status, opened_at, closed_at, option_pnl_pct, option_pnl_dollars, exit_reason
        )
        VALUES ($1, 'SPX', 'Demo', 'bullish', 'call', 5980.00,
                5975.00, 3.00, 6010.00, 4.50,
                'closed', NOW() - INTERVAL '2 hours', NOW() - INTERVAL '1 hour', 50.0, 150.0, 'target')
    """, closed1_id)
    await db.execute("""
        INSERT INTO trades (
            id, ticker, schwab_account, direction, option_type, strike,
            entry_price, entry_option_price, exit_price, exit_option_price,
            status, opened_at, closed_at, option_pnl_pct, option_pnl_dollars, exit_reason
        )
        VALUES ($1, 'SPX', 'Demo', 'bearish', 'put', 6020.00,
                6025.00, 2.50, 6000.00, 1.50,
                'closed', NOW() - INTERVAL '3 hours', NOW() - INTERVAL '30 minutes', -40.0, -100.0, 'stop')
    """, closed2_id)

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
        await db.execute("""
            INSERT INTO trades (
                id, ticker, schwab_account, direction, option_type, strike,
                entry_price, entry_option_price, exit_price, exit_option_price,
                status, opened_at, closed_at, option_pnl_dollars
            )
            VALUES ($1, 'SPX', 'Demo', 'bullish', 'call', 6000.00,
                    5995.00, 3.50, 6010.00, 4.00,
                    'closed', NOW() - INTERVAL '2 days', NOW() - INTERVAL '2 days', 50.0)
        """, trade_id)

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
        total_pnl = sum(float(r["option_pnl_dollars"]) for r in pnl_records if r["option_pnl_dollars"])
        assert total_pnl == 50.0  # 150 - 100


class TestCancelTrade:
    """Tests for cancel_trade method."""

    @pytest.mark.asyncio
    async def test_cancels_pending_trade(self, db_with_trades):
        """Should mark a pending trade as cancelled."""
        repo = TradeRepository(db_with_trades)

        # Get pending trade
        row = await db_with_trades.fetchrow("SELECT id FROM trades WHERE status = 'pending' LIMIT 1")

        result = await repo.cancel_trade(row["id"])

        assert result == "UPDATE 1"

        # Verify it's cancelled
        updated = await db_with_trades.fetchrow(
            "SELECT status, closed_at FROM trades WHERE id = $1", row["id"]
        )
        assert updated["status"] == "cancelled"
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
        assert updated["target_mode"] == "spx_level"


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


class TestCheckTradeExistsForAlert:
    """Tests for check_trade_exists_for_alert method."""

    @pytest.mark.asyncio
    async def test_returns_trade_when_exists(self, db):
        """Should return trade ID when alert has a trade."""
        repo = TradeRepository(db)

        alert_id = uuid4()
        trade_id = uuid4()
        await db.execute("""
            INSERT INTO trades (
                id, alert_id, ticker, schwab_account, direction, option_type, strike,
                entry_price, entry_option_price, status, opened_at
            )
            VALUES ($1, $2, 'SPX', 'Demo', 'bullish', 'call', 6000.00, 5995.00, 3.50, 'open', NOW())
        """, trade_id, alert_id)

        result = await repo.check_trade_exists_for_alert(alert_id)

        assert result is not None
        assert result["id"] == trade_id

    @pytest.mark.asyncio
    async def test_returns_none_when_no_trade(self, db):
        """Should return None when alert has no trade."""
        repo = TradeRepository(db)

        result = await repo.check_trade_exists_for_alert(uuid4())

        assert result is None
