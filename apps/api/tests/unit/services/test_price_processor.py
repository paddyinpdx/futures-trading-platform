"""
Unit tests for Price Processor Service.

Tests the price processing pipeline including:
- Database storage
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
    async def test_stores_price_to_database(self, mock_db_pool):
        """Price updates should be stored in the database."""
        result = await process_price_update(
            ticker="MES1",
            price=6000.50,
            source="SCHWAB",
            db_pool=mock_db_pool,
        )

        assert result["stored"] is True
        mock_db_pool.execute.assert_called_once()
        call_args = mock_db_pool.execute.call_args
        assert "INSERT INTO prices" in call_args[0][0]
        assert call_args[0][1] == "MES1"
        assert call_args[0][2] == 6000.50
        assert call_args[0][3] == "SCHWAB"

    @pytest.mark.asyncio
    @patch("services.price_processor.get_event_bus")
    async def test_broadcasts_to_websocket(self, mock_get_bus, mock_db_pool):
        """Price updates should publish events to the event bus."""
        mock_bus = MagicMock()
        mock_bus.publish = AsyncMock()
        mock_get_bus.return_value = mock_bus

        result = await process_price_update(
            ticker="MES1",
            price=6000.50,
            source="SCHWAB",
            db_pool=mock_db_pool,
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
    async def test_only_stores_broker_source_prices(self, mock_db_pool):
        """Only broker sources (SCHWAB, IBKR) should be stored to DB."""
        # Test SCHWAB source - should store
        result = await process_price_update(
            ticker="MES1",
            price=6000.50,
            source="SCHWAB",
            db_pool=mock_db_pool,
        )
        assert result["stored"] is True

        # Reset mock
        mock_db_pool.execute.reset_mock()

        # Test IBKR source - should store
        result = await process_price_update(
            ticker="MES1",
            price=6050.25,
            source="IBKR",
            db_pool=mock_db_pool,
        )
        assert result["stored"] is True

        # Reset mock
        mock_db_pool.execute.reset_mock()

        # Test non-broker source - should NOT store
        result = await process_price_update(
            ticker="MES1",
            price=6000.50,
            source="CACHE",
            db_pool=mock_db_pool,
        )
        assert result["stored"] is False
        mock_db_pool.execute.assert_not_called()

    @pytest.mark.asyncio
    async def test_stores_ibkr_source_prices(self, mock_db_pool):
        """source="IBKR" → stored=True, DB insert called with source="IBKR"."""
        result = await process_price_update(
            ticker="MES1",
            price=6050.25,
            source="IBKR",
            db_pool=mock_db_pool,
        )

        assert result["stored"] is True
        mock_db_pool.execute.assert_called_once()
        call_args = mock_db_pool.execute.call_args
        assert "INSERT INTO prices" in call_args[0][0]
        assert call_args[0][1] == "MES1"
        assert call_args[0][2] == 6050.25
        assert call_args[0][3] == "IBKR"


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
        mock_trading_engine,
    ):
        """Trade monitoring should be triggered during market hours."""
        mock_market_hours.return_value = True

        result = await process_price_update(
            ticker="MES1",
            price=6000.50,
            source="SCHWAB",
            db_pool=mock_db_pool,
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
        mock_trading_engine,
    ):
        """Trade monitoring should be skipped outside market hours."""
        mock_market_hours.return_value = False

        result = await process_price_update(
            ticker="SPX",
            price=6000.50,
            source="SCHWAB",
            db_pool=mock_db_pool,
            trading_engine=mock_trading_engine,
        )

        assert result["trades_checked"] is False
        mock_trading_engine.check_pending_trades.assert_not_called()
        mock_trading_engine.check_open_trades.assert_not_called()
        mock_trading_engine.check_live_trades.assert_not_called()

    @pytest.mark.asyncio
    @patch("services.price_processor.is_market_hours_for_ticker")
    async def test_skips_trade_monitoring_without_engine(
        self,
        mock_market_hours,
        mock_db_pool,
    ):
        """Trade monitoring should be skipped when no trading engine provided."""
        mock_market_hours.return_value = True

        result = await process_price_update(
            ticker="MES1",
            price=6000.50,
            source="SCHWAB",
            db_pool=mock_db_pool,
            trading_engine=None,
        )

        assert result["trades_checked"] is False

    @pytest.mark.asyncio
    @patch("services.price_processor.is_market_hours_for_ticker")
    async def test_counts_triggered_pending_orders(
        self,
        mock_market_hours,
        mock_db_pool,
        mock_trading_engine,
    ):
        """Should count triggered pending orders."""
        mock_market_hours.return_value = True
        mock_trading_engine.check_pending_trades.return_value = [
            {"id": 1, "ticker": "MES1", "entry_price": 6000.0, "direction": "bullish"},
            {"id": 2, "ticker": "MES1", "entry_price": 6001.0, "direction": "bullish"},
        ]

        result = await process_price_update(
            ticker="MES1",
            price=6000.50,
            source="SCHWAB",
            db_pool=mock_db_pool,
            trading_engine=mock_trading_engine,
        )

        assert result["pending_triggered"] == 2

    @pytest.mark.asyncio
    @patch("services.price_processor.is_market_hours_for_ticker")
    async def test_counts_closed_trades(
        self,
        mock_market_hours,
        mock_db_pool,
        mock_trading_engine,
    ):
        """Should count closed trades from both sim and live."""
        mock_market_hours.return_value = True
        mock_trading_engine.check_open_trades.return_value = [{"id": 1}]
        mock_trading_engine.check_live_trades.return_value = [{"id": 2}]

        result = await process_price_update(
            ticker="MES1",
            price=6000.50,
            source="SCHWAB",
            db_pool=mock_db_pool,
            trading_engine=mock_trading_engine,
        )

        assert result["trades_closed"] == 2


# =============================================================================
# Market Hours Ticker-Aware Tests
# =============================================================================


class TestMarketHoursTickerAware:
    """Tests for ticker-aware market hours checking."""

    @pytest.mark.asyncio
    @patch("services.price_processor.is_market_hours_for_ticker")
    async def test_checks_market_hours_with_correct_ticker(
        self,
        mock_market_hours,
        mock_db_pool,
        mock_trading_engine,
    ):
        """Market hours check should use the specific ticker."""
        mock_market_hours.return_value = True

        await process_price_update(
            ticker="MES1",
            price=6000.50,
            source="SCHWAB",
            db_pool=mock_db_pool,
            trading_engine=mock_trading_engine,
        )

        mock_market_hours.assert_called_once_with("MES1")


# =============================================================================
# Error Handling Tests
# =============================================================================


class TestPriceProcessorErrorHandling:
    """Tests for error handling in price processing."""

    @pytest.mark.asyncio
    async def test_handles_db_error_gracefully(self, mock_db_pool):
        """Database errors should be handled gracefully."""
        mock_db_pool.execute.side_effect = Exception("DB connection error")

        result = await process_price_update(
            ticker="MES1",
            price=6000.50,
            source="SCHWAB",
            db_pool=mock_db_pool,
        )

        # Should not raise, but stored should be False
        assert result["stored"] is False

    @pytest.mark.asyncio
    @patch("services.price_processor.get_event_bus")
    async def test_handles_broadcast_error_gracefully(self, mock_get_bus, mock_db_pool):
        """Broadcast errors should be handled gracefully."""
        mock_bus = MagicMock()
        mock_bus.publish = AsyncMock(side_effect=Exception("Broadcast error"))
        mock_get_bus.return_value = mock_bus

        result = await process_price_update(
            ticker="MES1",
            price=6000.50,
            source="SCHWAB",
            db_pool=mock_db_pool,
        )

        # Should not raise, but broadcast should be False
        assert result["broadcast"] is False

    @pytest.mark.asyncio
    @patch("services.price_processor.is_market_hours_for_ticker")
    async def test_handles_trade_monitoring_error_gracefully(
        self,
        mock_market_hours,
        mock_db_pool,
        mock_trading_engine,
    ):
        """Trade monitoring errors should be handled gracefully."""
        mock_market_hours.return_value = True
        mock_trading_engine.check_pending_trades.side_effect = Exception("Trading error")

        result = await process_price_update(
            ticker="MES1",
            price=6000.50,
            source="SCHWAB",
            db_pool=mock_db_pool,
            trading_engine=mock_trading_engine,
        )

        # Should not raise, trades_checked should still be True (we attempted)
        assert result["trades_checked"] is True
