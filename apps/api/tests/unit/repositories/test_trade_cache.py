"""
Unit tests for the backtest trade cache in TradeRepository.

Tests the cache-only in-memory cache that serves reads from memory
during backtest mode. Writes skip DB entirely and are flushed in
a single batch at the end via flush_backtest_trades().

Tests use a real PostgreSQL database via testcontainers,
with each test isolated via transaction rollback.
"""

import json
from decimal import Decimal

import pytest

from repositories.trades import (
    TradeRepository,
    disable_backtest_trade_cache,
    enable_backtest_trade_cache,
    flush_backtest_trades,
    has_open_or_pending_trades,
)


@pytest.fixture(autouse=True)
def cleanup_cache():
    """Ensure cache is disabled before and after each test."""
    disable_backtest_trade_cache()
    yield
    disable_backtest_trade_cache()


class TestCacheReadWriteRoundTrip:
    """Cache READ returns same data as DB after flush."""

    @pytest.mark.asyncio
    async def test_create_trade_readable_from_cache(self, db):
        """create_trade → get_open_trades_by_ticker returns trade from cache.

        Backtest mode: _create_trade in trade_service.py explicitly sets
        status='open' (no broker, no fill callback to drive promotion).
        This test bypasses _create_trade so it passes status='open' here
        to match the live backtest behavior.
        """
        repo = TradeRepository(db)
        enable_backtest_trade_cache()

        trade = await repo.create_trade(
            {
                "ticker": "MES",
                "trading_account": "Test",
                "direction": "long",
                "entry_price": Decimal("6000.00"),
                "status": "open",
                "exit_settings": {
                    "stop_loss": {"initial": 10.0},
                    "targets": [
                        {
                            "points": 5,
                            "quantity": 1,
                            "level": "custom",
                            "origin": "manual",
                            "status": "pending",
                        }
                    ],
                },
            }
        )

        # Read from cache
        cached_trades = await repo.get_open_trades_by_ticker(ticker="MES")
        assert len(cached_trades) == 1
        cached = cached_trades[0]

        assert cached["id"] == trade["id"]
        assert cached["ticker"] == "MES"
        assert cached["direction"] == "long"
        assert cached["status"] == "open"
        assert float(cached["entry_price"]) == 6000.00

        # Cache should always have exit_settings as dict (normalized on write)
        exit_settings = cached["exit_settings"]
        assert isinstance(exit_settings, dict)
        assert exit_settings["stop_loss"]["initial"] == 10.0

    @pytest.mark.asyncio
    async def test_cache_matches_db(self, db):
        """Cache data matches what DB has after flush.

        Backtest mode: status='open' explicit (see note in
        test_create_trade_readable_from_cache).
        """
        repo = TradeRepository(db)
        enable_backtest_trade_cache()

        await repo.create_trade(
            {
                "ticker": "MES",
                "trading_account": "Test",
                "direction": "short",
                "entry_price": Decimal("6050.00"),
                "status": "open",
                "exit_settings": {"stop_loss": {"initial": 15.0}},
            }
        )

        # Read from cache
        cached = await repo.get_open_trades_by_ticker(ticker="MES")
        assert len(cached) == 1

        # Flush to DB, then disable cache and read from DB
        await flush_backtest_trades(db)
        disable_backtest_trade_cache()
        from_db = await repo.get_open_trades_by_ticker(ticker="MES")
        assert len(from_db) == 1

        # Compare key fields
        assert cached[0]["id"] == from_db[0]["id"]
        assert cached[0]["ticker"] == from_db[0]["ticker"]
        assert cached[0]["direction"] == from_db[0]["direction"]
        assert float(cached[0]["entry_price"]) == float(from_db[0]["entry_price"])

    @pytest.mark.asyncio
    async def test_get_trade_by_id_from_cache(self, db):
        """get_trade_by_id returns cached trade without DB hit.

        Backtest mode: status='open' explicit (see note in
        test_create_trade_readable_from_cache).
        """
        repo = TradeRepository(db)
        enable_backtest_trade_cache()

        trade = await repo.create_trade(
            {
                "ticker": "MES",
                "trading_account": "Test",
                "direction": "long",
                "entry_price": Decimal("5990.00"),
                "status": "open",
                "exit_settings": {"stop_loss": {"initial": 10.0}},
            }
        )

        cached = await repo.get_trade_by_id(trade["id"])
        assert cached is not None
        assert cached["id"] == trade["id"]
        assert cached["status"] == "open"

    @pytest.mark.asyncio
    async def test_close_trade_updates_cache(self, db):
        """close_trade updates cached trade status to closed."""
        repo = TradeRepository(db)
        enable_backtest_trade_cache()

        trade = await repo.create_trade(
            {
                "ticker": "MES",
                "trading_account": "Test",
                "direction": "long",
                "entry_price": Decimal("6000.00"),
                "exit_settings": {"stop_loss": {"initial": 10.0}},
            }
        )

        await repo.close_trade(
            trade["id"],
            {
                "exit_price": Decimal("6010.00"),
                "pnl_points": Decimal("10.0"),
            },
        )

        # Should no longer appear in open trades
        open_trades = await repo.get_open_trades_by_ticker(ticker="MES")
        assert len(open_trades) == 0

        # But should still be findable by ID
        closed = await repo.get_trade_by_id(trade["id"])
        assert closed is not None
        assert closed["status"] == "closed"
        assert closed["remaining_quantity"] == 0


class TestFlushExitLevelTvid:
    """flush_backtest_trades must persist level_tvid on trade_exits."""

    @pytest.mark.asyncio
    async def test_level_tvid_survives_flush(self, db):
        """level_tvid set during backtest should be written to DB on flush."""
        from datetime import datetime

        import pytz

        from repositories.trades import PartialExitInput

        repo = TradeRepository(db)
        enable_backtest_trade_cache()

        trade = await repo.create_trade(
            {
                "ticker": "MNQ",
                "trading_account": "Test",
                "direction": "short",
                "entry_price": Decimal("24500.00"),
                "quantity": 3,
                "exit_settings": {
                    "targets": [
                        {
                            "points": 50.0,
                            "quantity": 1,
                            "level": "fvg_demand_top",
                            "tvid": "532550",
                            "origin": "auto",
                            "status": "pending",
                        }
                    ]
                },
            }
        )

        exit_data = PartialExitInput(
            trade_id=trade["id"],
            quantity=1,
            exit_price=24450.0,
            exit_reason="tp:fvg_demand_top",
            pnl_points=50.0,
            closed_at=datetime.now(pytz.UTC),
            level_tvid="532550",
        )
        result = await repo.create_partial_exit(exit_data)

        # In-memory cache should have it
        assert result["level_tvid"] == "532550"

        # Flush to DB
        await flush_backtest_trades(db)
        disable_backtest_trade_cache()

        # Verify level_tvid persisted in DB
        row = await db.fetchrow(
            "SELECT level_tvid FROM trade_exits WHERE trade_id = $1 AND exit_sequence = 1",
            trade["id"],
        )
        assert row["level_tvid"] == "532550"

    @pytest.mark.asyncio
    async def test_level_tvid_null_survives_flush(self, db):
        """Exits without level_tvid should flush with NULL."""
        from datetime import datetime

        import pytz

        from repositories.trades import PartialExitInput

        repo = TradeRepository(db)
        enable_backtest_trade_cache()

        trade = await repo.create_trade(
            {
                "ticker": "MES",
                "trading_account": "Test",
                "direction": "long",
                "entry_price": Decimal("6000.00"),
                "exit_settings": {"stop_loss": {"price": 5990.0}},
            }
        )

        exit_data = PartialExitInput(
            trade_id=trade["id"],
            quantity=1,
            exit_price=5990.0,
            exit_reason="stop_loss",
            pnl_points=-10.0,
            closed_at=datetime.now(pytz.UTC),
        )
        await repo.create_partial_exit(exit_data)

        await flush_backtest_trades(db)
        disable_backtest_trade_cache()

        row = await db.fetchrow(
            "SELECT level_tvid FROM trade_exits WHERE trade_id = $1",
            trade["id"],
        )
        assert row["level_tvid"] is None


class TestTighterStopCacheMutation:
    """activate_tighter_stop correctly updates cached exit_settings."""

    @pytest.mark.asyncio
    async def test_tighter_stop_updates_cached_exit_settings(self, db):
        """activate_tighter_stop sets stop_loss.price and tighter_stop_triggered=True in cache."""
        repo = TradeRepository(db)
        enable_backtest_trade_cache()

        trade = await repo.create_trade(
            {
                "ticker": "MES",
                "trading_account": "Test",
                "direction": "long",
                "entry_price": Decimal("6000.00"),
                "exit_settings": {"stop_loss": {"initial": 10.0}},
            }
        )

        await repo.activate_tighter_stop(trade["id"], 5997.0)

        # Read from cache
        cached = await repo.get_trade_by_id(trade["id"])
        assert cached is not None
        assert cached["tighter_stop_triggered"] is True

        exit_settings = cached["exit_settings"]
        assert isinstance(exit_settings, dict)
        assert exit_settings["stop_loss"]["price"] == 5997.0

    @pytest.mark.asyncio
    async def test_tighter_stop_cache_only_in_backtest(self, db):
        """In backtest mode, tighter stop updates cache but skips DB write."""
        repo = TradeRepository(db)
        enable_backtest_trade_cache()

        trade = await repo.create_trade(
            {
                "ticker": "MES",
                "trading_account": "Test",
                "direction": "long",
                "entry_price": Decimal("6000.00"),
                "exit_settings": {"stop_loss": {"initial": 10.0}},
            }
        )

        # Flush the trade to DB so we can compare cache vs DB after tighter stop
        await flush_backtest_trades(db)

        await repo.activate_tighter_stop(trade["id"], 5997.0)

        # Cache should be updated
        cached = await repo.get_trade_by_id(trade["id"])
        assert cached["tighter_stop_triggered"] is True
        exit_settings = cached["exit_settings"]
        assert isinstance(exit_settings, dict)
        assert exit_settings["stop_loss"]["price"] == 5997.0

        # DB should NOT be updated (tighter stop is cache-only)
        disable_backtest_trade_cache()
        from_db = await repo.get_trade_by_id(trade["id"])
        assert from_db is not None
        assert from_db["tighter_stop_triggered"] is False  # DB not written

    @pytest.mark.asyncio
    async def test_tighter_stop_writes_db_in_live_mode(self, db):
        """In live mode (cache disabled), tighter stop writes to DB normally."""
        repo = TradeRepository(db)
        disable_backtest_trade_cache()

        trade = await repo.create_trade(
            {
                "ticker": "MES",
                "trading_account": "Test",
                "direction": "long",
                "entry_price": Decimal("6000.00"),
                "exit_settings": {"stop_loss": {"initial": 10.0}},
            }
        )

        await repo.activate_tighter_stop(trade["id"], 5997.0)

        from_db = await repo.get_trade_by_id(trade["id"])
        assert from_db is not None
        assert from_db["tighter_stop_triggered"] is True

        db_exit_settings = from_db["exit_settings"]
        if isinstance(db_exit_settings, str):
            db_exit_settings = json.loads(db_exit_settings)
        assert db_exit_settings["stop_loss"]["price"] == 5997.0


class TestHasOpenOrPendingTrades:
    """has_open_or_pending_trades lifecycle: correct bool at each step."""

    @pytest.mark.asyncio
    async def test_returns_true_when_cache_disabled(self):
        """Conservative fallback: returns True when cache not active."""
        disable_backtest_trade_cache()
        assert has_open_or_pending_trades() is True

    @pytest.mark.asyncio
    async def test_false_when_empty(self):
        """Returns False when cache is enabled but empty."""
        enable_backtest_trade_cache()
        assert has_open_or_pending_trades() is False

    @pytest.mark.asyncio
    async def test_lifecycle_create_close_create(self, db):
        """Tracks correct state through create → close → create sequence."""
        repo = TradeRepository(db)
        enable_backtest_trade_cache()

        # Initially empty
        assert has_open_or_pending_trades() is False

        # Create open trade
        trade1 = await repo.create_trade(
            {
                "ticker": "MES",
                "trading_account": "Test",
                "direction": "long",
                "entry_price": Decimal("6000.00"),
                "exit_settings": {"stop_loss": {"initial": 10.0}},
            }
        )
        assert has_open_or_pending_trades() is True

        # Close the trade
        await repo.close_trade(
            trade1["id"],
            {
                "exit_price": Decimal("5990.00"),
                "pnl_points": Decimal("-10.0"),
            },
        )
        assert has_open_or_pending_trades() is False

        # Create another open trade
        await repo.create_trade(
            {
                "ticker": "MES",
                "trading_account": "Test",
                "direction": "short",
                "entry_price": Decimal("6050.00"),
                "exit_settings": {"stop_loss": {"initial": 10.0}},
            }
        )
        assert has_open_or_pending_trades() is True

    @pytest.mark.asyncio
    async def test_pending_trade_counts(self, db):
        """Pending trades also make has_open_or_pending_trades() return True."""
        repo = TradeRepository(db)
        enable_backtest_trade_cache()

        assert has_open_or_pending_trades() is False

        # Create pending trade
        pending = await repo.create_pending_trade(
            {
                "ticker": "MES",
                "direction": "long",
                "entry_price": Decimal("5995.00"),
                "limit_price": Decimal("5995.00"),
                "trading_account": "Test",
            }
        )
        assert has_open_or_pending_trades() is True

        # Cancel pending
        await repo.cancel_trade(pending["id"])
        assert has_open_or_pending_trades() is False

    @pytest.mark.asyncio
    async def test_delete_pending_removes_from_cache(self, db):
        """delete_pending_trade removes trade from cache entirely."""
        repo = TradeRepository(db)
        enable_backtest_trade_cache()

        pending = await repo.create_pending_trade(
            {
                "ticker": "MES",
                "direction": "long",
                "entry_price": Decimal("5995.00"),
                "limit_price": Decimal("5995.00"),
                "trading_account": "Test",
            }
        )
        assert has_open_or_pending_trades() is True

        await repo.delete_pending_trade(pending["id"])
        assert has_open_or_pending_trades() is False

        # Verify pending trades list is also empty
        pending_trades = await repo.get_pending_trades_by_ticker("MES")
        assert len(pending_trades) == 0
