"""
Unit tests for Price Processor Service.

Tests the price processing pipeline including:
- Database storage
- Cache updates
- WebSocket broadcasts
- Trade monitoring triggers (ticker-aware market hours)
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# Skip if pydantic not installed (required by services via schemas)
pydantic = pytest.importorskip("pydantic", reason="pydantic required for price_processor tests")

from services.price_processor import process_price_update


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
def mock_db_pool():
    """Mock database pool with async execute."""
    pool = AsyncMock()
    pool.execute = AsyncMock()
    return pool


@pytest.fixture
def prices_cache():
    """Mock underlying prices cache."""
    return {
        "MES1": {"price": None, "schwab_symbol": "/MES", "last_update": None},
        "MNQ1": {"price": None, "schwab_symbol": "/NQ", "last_update": None},
        "SPX": {"price": None, "schwab_symbol": "$SPX", "last_update": None},
    }


@pytest.fixture
def mock_trading_engine():
    """Mock trading engine."""
    engine = MagicMock()
    engine.check_pending_trades = AsyncMock(return_value=[])
    engine.check_open_trades = AsyncMock(return_value=[])
    engine.check_live_trades = AsyncMock(return_value=[])
    engine.format_trade_open_for_tts = AsyncMock(return_value="Trade opened")
    engine.format_trade_close_for_tts = MagicMock(return_value="Trade closed")
    return engine


@pytest.fixture
def mock_tts():
    """Mock TTS instance."""
    return MagicMock()


# =============================================================================
# Basic Processing Tests
# =============================================================================


class TestPriceProcessorBasics:
    """Tests for basic price processing functionality."""

    @pytest.mark.asyncio
    async def test_stores_price_to_database(self, mock_db_pool, prices_cache):
        """Price updates should be stored in the database."""
        result = await process_price_update(
            ticker="MES1",
            price=6000.50,
            source="SCHWAB",
            db_pool=mock_db_pool,
            underlying_prices_cache=prices_cache,
        )

        assert result["stored"] is True
        mock_db_pool.execute.assert_called_once()
        call_args = mock_db_pool.execute.call_args
        assert "INSERT INTO prices" in call_args[0][0]
        assert call_args[0][1] == "MES1"
        assert call_args[0][2] == 6000.50
        assert call_args[0][4] == "SCHWAB"

    @pytest.mark.asyncio
    async def test_updates_price_cache(self, mock_db_pool, prices_cache):
        """Price updates should update the in-memory cache."""
        assert prices_cache["MES1"]["price"] is None

        result = await process_price_update(
            ticker="MES1",
            price=6000.50,
            source="SCHWAB",
            db_pool=mock_db_pool,
            underlying_prices_cache=prices_cache,
        )

        assert result["cached"] is True
        assert prices_cache["MES1"]["price"] == 6000.50
        assert prices_cache["MES1"]["last_update"] is not None

    @pytest.mark.asyncio
    async def test_untracked_ticker_not_cached(self, mock_db_pool, prices_cache):
        """Untracked tickers should not be cached but still stored."""
        result = await process_price_update(
            ticker="UNKNOWN",
            price=100.00,
            source="TEST",
            db_pool=mock_db_pool,
            underlying_prices_cache=prices_cache,
        )

        assert result["cached"] is False
        assert result["stored"] is True

    @pytest.mark.asyncio
    @patch("services.price_processor.get_event_bus")
    async def test_broadcasts_to_websocket(self, mock_get_bus, mock_db_pool, prices_cache):
        """Price updates should publish events to the event bus."""
        mock_bus = MagicMock()
        mock_bus.publish = AsyncMock()
        mock_get_bus.return_value = mock_bus

        result = await process_price_update(
            ticker="MES1",
            price=6000.50,
            source="SCHWAB",
            db_pool=mock_db_pool,
            underlying_prices_cache=prices_cache,
        )

        assert result["broadcast"] is True
        mock_bus.publish.assert_called_once()
        # Verify the event type and data
        call_args = mock_bus.publish.call_args
        assert call_args[0][0] == "PriceUpdatedEvent"
        event = call_args[0][1]
        assert event.ticker == "MES1"
        assert event.price == 6000.50
        assert event.source == "SCHWAB"

    @pytest.mark.asyncio
    async def test_stores_timeframe_when_provided(self, mock_db_pool, prices_cache):
        """Price updates with timeframe should store it in database."""
        await process_price_update(
            ticker="MES1",
            price=6000.50,
            source="SCHWAB",
            db_pool=mock_db_pool,
            underlying_prices_cache=prices_cache,
            timeframe="5m",
        )

        call_args = mock_db_pool.execute.call_args
        assert call_args[0][3] == "5m"  # timeframe parameter


# =============================================================================
# Trade Monitoring Tests
# =============================================================================


class TestPriceProcessorTradeMonitoring:
    """Tests for trade monitoring triggered by price updates."""

    @pytest.mark.asyncio
    @patch("services.price_processor.is_market_hours_for_ticker")
    async def test_triggers_trade_monitoring_during_market_hours(
        self,
        mock_market_hours,
        mock_db_pool,
        prices_cache,
        mock_trading_engine,
    ):
        """Trade monitoring should be triggered during market hours."""
        mock_market_hours.return_value = True

        result = await process_price_update(
            ticker="MES1",
            price=6000.50,
            source="SCHWAB",
            db_pool=mock_db_pool,
            underlying_prices_cache=prices_cache,
            trading_engine=mock_trading_engine,
        )

        assert result["trades_checked"] is True
        mock_trading_engine.check_pending_trades.assert_called_once_with("MES1", 6000.50)
        mock_trading_engine.check_open_trades.assert_called_once_with("MES1", 6000.50)
        mock_trading_engine.check_live_trades.assert_called_once_with("MES1")

    @pytest.mark.asyncio
    @patch("services.price_processor.is_market_hours_for_ticker")
    async def test_skips_trade_monitoring_outside_market_hours(
        self,
        mock_market_hours,
        mock_db_pool,
        prices_cache,
        mock_trading_engine,
    ):
        """Trade monitoring should be skipped outside market hours."""
        mock_market_hours.return_value = False

        result = await process_price_update(
            ticker="SPX",
            price=6000.50,
            source="SCHWAB",
            db_pool=mock_db_pool,
            underlying_prices_cache=prices_cache,
            trading_engine=mock_trading_engine,
        )

        assert result["trades_checked"] is False
        mock_trading_engine.check_pending_trades.assert_not_called()
        mock_trading_engine.check_open_trades.assert_not_called()

    @pytest.mark.asyncio
    @patch("services.price_processor.is_market_hours_for_ticker")
    async def test_skips_trade_monitoring_without_engine(
        self,
        mock_market_hours,
        mock_db_pool,
        prices_cache,
    ):
        """Trade monitoring should be skipped if no trading engine provided."""
        mock_market_hours.return_value = True

        result = await process_price_update(
            ticker="MES1",
            price=6000.50,
            source="SCHWAB",
            db_pool=mock_db_pool,
            underlying_prices_cache=prices_cache,
            trading_engine=None,
        )

        assert result["trades_checked"] is False

    @pytest.mark.asyncio
    @patch("services.price_processor.is_market_hours_for_ticker")
    async def test_counts_triggered_pending_orders(
        self,
        mock_market_hours,
        mock_db_pool,
        prices_cache,
        mock_trading_engine,
    ):
        """Should count triggered pending orders in result."""
        mock_market_hours.return_value = True
        mock_trading_engine.check_pending_trades = AsyncMock(
            return_value=[
                {"direction": "bullish", "entry_price": 6000},
                {"direction": "bearish", "entry_price": 5950},
            ]
        )

        result = await process_price_update(
            ticker="MES1",
            price=6000.50,
            source="SCHWAB",
            db_pool=mock_db_pool,
            underlying_prices_cache=prices_cache,
            trading_engine=mock_trading_engine,
        )

        assert result["pending_triggered"] == 2

    @pytest.mark.asyncio
    @patch("services.price_processor.is_market_hours_for_ticker")
    async def test_counts_closed_trades(
        self,
        mock_market_hours,
        mock_db_pool,
        prices_cache,
        mock_trading_engine,
    ):
        """Should count closed trades from all sources in result."""
        mock_market_hours.return_value = True
        mock_trading_engine.check_open_trades = AsyncMock(
            return_value=[{"id": 1, "exit_reason": "profit_target"}]
        )
        mock_trading_engine.check_live_trades = AsyncMock(
            return_value=[{"id": 2, "exit_reason": "stop_loss"}]
        )

        result = await process_price_update(
            ticker="MES1",
            price=6000.50,
            source="SCHWAB",
            db_pool=mock_db_pool,
            underlying_prices_cache=prices_cache,
            trading_engine=mock_trading_engine,
        )

        assert result["trades_closed"] == 2


# =============================================================================
# Market Hours Ticker-Aware Tests
# =============================================================================


class TestMarketHoursTickerAware:
    """Tests verifying ticker-aware market hours checking."""

    @pytest.mark.asyncio
    @patch("services.price_processor.is_market_hours_for_ticker")
    async def test_checks_market_hours_with_correct_ticker(
        self,
        mock_market_hours,
        mock_db_pool,
        prices_cache,
        mock_trading_engine,
    ):
        """Should check market hours for the specific ticker."""
        mock_market_hours.return_value = True

        await process_price_update(
            ticker="MNQ1",
            price=21000.00,
            source="SCHWAB",
            db_pool=mock_db_pool,
            underlying_prices_cache=prices_cache,
            trading_engine=mock_trading_engine,
        )

        # Verify it checks for MNQ1 specifically (futures have different hours than SPX)
        mock_market_hours.assert_called_once_with("MNQ1")


# =============================================================================
# Error Handling Tests
# =============================================================================


class TestPriceProcessorErrorHandling:
    """Tests for error handling in price processing."""

    @pytest.mark.asyncio
    async def test_handles_db_error_gracefully(self, prices_cache):
        """Database errors should not crash the processor."""
        mock_db_pool = AsyncMock()
        mock_db_pool.execute = AsyncMock(side_effect=Exception("DB connection lost"))

        result = await process_price_update(
            ticker="MES1",
            price=6000.50,
            source="SCHWAB",
            db_pool=mock_db_pool,
            underlying_prices_cache=prices_cache,
        )

        # Should still cache and broadcast even if DB fails
        assert result["stored"] is False
        assert result["cached"] is True

    @pytest.mark.asyncio
    @patch("services.price_processor.get_event_bus")
    async def test_handles_broadcast_error_gracefully(
        self, mock_get_bus, mock_db_pool, prices_cache
    ):
        """Event publishing errors should not crash the processor."""
        mock_bus = MagicMock()
        mock_bus.publish = AsyncMock(side_effect=Exception("Event bus error"))
        mock_get_bus.return_value = mock_bus

        result = await process_price_update(
            ticker="MES1",
            price=6000.50,
            source="SCHWAB",
            db_pool=mock_db_pool,
            underlying_prices_cache=prices_cache,
        )

        # Should still store even if event publishing fails
        assert result["broadcast"] is False
        assert result["stored"] is True

    @pytest.mark.asyncio
    @patch("services.price_processor.is_market_hours_for_ticker")
    async def test_handles_trade_monitoring_error_gracefully(
        self,
        mock_market_hours,
        mock_db_pool,
        prices_cache,
        mock_trading_engine,
    ):
        """Trade monitoring errors should not crash the processor."""
        mock_market_hours.return_value = True
        mock_trading_engine.check_pending_trades = AsyncMock(
            side_effect=Exception("Trade engine error")
        )

        # Should not raise
        result = await process_price_update(
            ticker="MES1",
            price=6000.50,
            source="SCHWAB",
            db_pool=mock_db_pool,
            underlying_prices_cache=prices_cache,
            trading_engine=mock_trading_engine,
        )

        # Basic processing should still work
        assert result["stored"] is True
        assert result["cached"] is True
