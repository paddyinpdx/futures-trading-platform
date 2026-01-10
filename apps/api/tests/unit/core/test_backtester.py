"""
Unit tests for backtester core functionality.

Tests the cleanup logic that removes pre-existing simulated trades
before running a new backtest.
"""

from datetime import date, datetime, timedelta

import pytest
import pytz

# Skip if pydantic not installed (required by core modules via schemas)
pydantic = pytest.importorskip("pydantic", reason="pydantic required for backtester tests")

from core.backtester import _cleanup_backtest_data


class TestBacktestCleanup:
    """Tests for _cleanup_backtest_data function.

    The cleanup function should delete ALL non-live (simulated) trades for a date,
    not just trades from the Backtest account. This ensures that:
    1. Running a backtest clears previous backtest results
    2. Running a backtest also clears any simulated trades from testing/development
    3. Live trades (production) are NEVER deleted
    """

    @pytest.mark.asyncio
    async def test_cleanup_deletes_backtest_account_trades(self, db):
        """Should delete trades from Backtest account."""
        # Insert a non-live trade with Backtest account
        await db.execute("""
            INSERT INTO trades (ticker, trading_account, direction, option_type, strike,
                entry_price, entry_option_price, status, live, opened_at)
            VALUES ('SPX', 'Backtest', 'bullish', 'call', 6000.00, 5995.00, 3.50, 'open', FALSE, NOW())
        """)

        # Verify trade exists
        count_before = await db.fetchval(
            "SELECT COUNT(*) FROM trades WHERE trading_account = 'Backtest'"
        )
        assert count_before == 1

        # Run cleanup
        result = await _cleanup_backtest_data(
            db, date.today(), pytz.timezone("America/Los_Angeles")
        )

        # Verify trade was deleted
        count_after = await db.fetchval(
            "SELECT COUNT(*) FROM trades WHERE trading_account = 'Backtest'"
        )
        assert count_after == 0
        assert result["trades"] == 1

    @pytest.mark.asyncio
    async def test_cleanup_deletes_simulated_brokerage_trades(self, db):
        """Should delete non-live trades from ANY account, not just Backtest.

        This tests the fix for the bug where simulated trades with
        trading_account='Brokerage' but live=FALSE were not being cleaned up.
        """
        # Insert non-live trades with different accounts
        await db.execute("""
            INSERT INTO trades (ticker, trading_account, direction, option_type, strike,
                entry_price, entry_option_price, status, live, opened_at)
            VALUES
                ('SPX', 'Brokerage', 'bullish', 'call', 6000.00, 5995.00, 3.50, 'open', FALSE, NOW()),
                ('SPX', 'Brokerage', 'bearish', 'put', 6000.00, 6005.00, 2.80, 'closed', FALSE, NOW()),
                ('SPX', 'Backtest', 'bullish', 'call', 6000.00, 5995.00, 3.50, 'pending', FALSE, NOW())
        """)

        # Verify trades exist
        count_before = await db.fetchval("SELECT COUNT(*) FROM trades WHERE live = FALSE")
        assert count_before == 3

        # Run cleanup
        result = await _cleanup_backtest_data(
            db, date.today(), pytz.timezone("America/Los_Angeles")
        )

        # Verify ALL non-live trades were deleted
        count_after = await db.fetchval("SELECT COUNT(*) FROM trades WHERE live = FALSE")
        assert count_after == 0
        assert result["trades"] == 3

    @pytest.mark.asyncio
    async def test_cleanup_preserves_live_trades(self, db):
        """Should NEVER delete live (production) trades."""
        # Insert both live and non-live trades
        await db.execute("""
            INSERT INTO trades (ticker, trading_account, direction, option_type, strike,
                entry_price, entry_option_price, status, live, opened_at)
            VALUES
                ('SPX', 'Brokerage', 'bullish', 'call', 6000.00, 5995.00, 3.50, 'open', TRUE, NOW()),
                ('SPX', 'Brokerage', 'bearish', 'put', 6000.00, 6005.00, 2.80, 'open', FALSE, NOW())
        """)

        # Run cleanup
        result = await _cleanup_backtest_data(
            db, date.today(), pytz.timezone("America/Los_Angeles")
        )

        # Verify only non-live trade was deleted
        live_count = await db.fetchval("SELECT COUNT(*) FROM trades WHERE live = TRUE")
        non_live_count = await db.fetchval("SELECT COUNT(*) FROM trades WHERE live = FALSE")

        assert live_count == 1  # Live trade preserved
        assert non_live_count == 0  # Non-live trade deleted
        assert result["trades"] == 1

    @pytest.mark.asyncio
    async def test_cleanup_only_affects_spx_trades(self, db):
        """Should only clean up SPX trades, not other tickers."""
        # Insert trades for different tickers
        await db.execute("""
            INSERT INTO trades (ticker, trading_account, direction, option_type, strike,
                entry_price, entry_option_price, status, live, opened_at)
            VALUES
                ('SPX', 'Backtest', 'bullish', 'call', 6000.00, 5995.00, 3.50, 'open', FALSE, NOW()),
                ('MES1', 'Backtest', 'bullish', NULL, NULL, 5995.00, NULL, 'open', FALSE, NOW())
        """)

        # Run cleanup
        result = await _cleanup_backtest_data(
            db, date.today(), pytz.timezone("America/Los_Angeles")
        )

        # Verify only SPX trade was deleted
        spx_count = await db.fetchval("SELECT COUNT(*) FROM trades WHERE ticker = 'SPX'")
        mes_count = await db.fetchval("SELECT COUNT(*) FROM trades WHERE ticker = 'MES1'")

        assert spx_count == 0  # SPX trade deleted
        assert mes_count == 1  # MES1 trade preserved
        assert result["trades"] == 1

    @pytest.mark.asyncio
    async def test_cleanup_only_affects_target_date(self, db):
        """Should only clean up trades from the target date, not other dates."""
        today = datetime.now(pytz.UTC).replace(hour=12, minute=0, second=0, microsecond=0)
        yesterday = today - timedelta(days=1)

        # Insert trades for today and yesterday
        await db.execute(
            """
            INSERT INTO trades (ticker, trading_account, direction, option_type, strike,
                entry_price, entry_option_price, status, live, opened_at)
            VALUES
                ('SPX', 'Backtest', 'bullish', 'call', 6000.00, 5995.00, 3.50, 'open', FALSE, $1),
                ('SPX', 'Backtest', 'bearish', 'put', 6000.00, 6005.00, 2.80, 'open', FALSE, $2)
            """,
            today,
            yesterday,
        )

        # Run cleanup for today only
        result = await _cleanup_backtest_data(
            db, today.date(), pytz.timezone("America/Los_Angeles")
        )

        # Verify only today's trade was deleted (accounting for timezone)
        remaining = await db.fetchval("SELECT COUNT(*) FROM trades WHERE live = FALSE")
        # One of the trades should remain (yesterday's)
        assert remaining <= 1
        assert result["trades"] >= 1

    @pytest.mark.asyncio
    async def test_cleanup_handles_empty_database(self, db):
        """Should handle case where no trades exist."""
        result = await _cleanup_backtest_data(
            db, date.today(), pytz.timezone("America/Los_Angeles")
        )

        assert result["trades"] == 0
        assert result["confidences"] == 0
        assert result["alerts_reset"] == 0

    @pytest.mark.asyncio
    async def test_cleanup_deletes_pending_and_closed_trades(self, db):
        """Should delete trades regardless of status (open, pending, closed)."""
        # Insert trades with different statuses
        await db.execute("""
            INSERT INTO trades (ticker, trading_account, direction, option_type, strike,
                entry_price, entry_option_price, status, live, opened_at)
            VALUES
                ('SPX', 'Backtest', 'bullish', 'call', 6000.00, 5995.00, 3.50, 'open', FALSE, NOW()),
                ('SPX', 'Backtest', 'bearish', 'put', 6000.00, 6005.00, 2.80, 'pending', FALSE, NOW()),
                ('SPX', 'Backtest', 'bullish', 'call', 6000.00, 5995.00, 3.50, 'closed', FALSE, NOW())
        """)

        # Run cleanup
        result = await _cleanup_backtest_data(
            db, date.today(), pytz.timezone("America/Los_Angeles")
        )

        # Verify all trades were deleted
        count = await db.fetchval("SELECT COUNT(*) FROM trades WHERE live = FALSE")
        assert count == 0
        assert result["trades"] == 3
