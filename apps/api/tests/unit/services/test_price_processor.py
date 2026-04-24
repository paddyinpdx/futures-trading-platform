"""
Unit tests for Price Processor Service.

Tests the price processing pipeline:
- PriceUpdatedEvent publishing to event bus

Trade monitoring is handled by event subscribers (TradeMonitoringSubscriber),
not by the price processor directly.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# Skip if pydantic not installed (required by services via schemas)
pydantic = pytest.importorskip("pydantic", reason="pydantic required for price_processor tests")

from services.price_processor import process_price_update


# =============================================================================
# Event Publishing Tests
# =============================================================================


class TestPriceProcessorEventPublishing:
    """Tests for PriceUpdatedEvent publishing."""

    @pytest.mark.asyncio
    @patch("services.price_processor.get_event_bus")
    async def test_publishes_price_event(self, mock_get_bus):
        """Price updates should publish PriceUpdatedEvent to the event bus."""
        mock_bus = MagicMock()
        mock_bus.publish = AsyncMock()
        mock_get_bus.return_value = mock_bus

        result = await process_price_update(
            ticker="MES",
            price=6000.50,
            source="IBKR",
        )

        assert result["broadcast"] is True
        mock_bus.publish.assert_called_once()
        call_args = mock_bus.publish.call_args
        assert call_args[0][0] == "PriceUpdatedEvent"
        event = call_args[0][1]
        assert event.ticker == "MES"
        assert event.price == 6000.50
        assert event.source == "IBKR"

    @pytest.mark.asyncio
    @patch("services.price_processor.get_event_bus")
    async def test_result_contains_ticker_and_price(self, mock_get_bus):
        """Result dict should contain the ticker, price, and source."""
        mock_bus = MagicMock()
        mock_bus.publish = AsyncMock()
        mock_get_bus.return_value = mock_bus

        result = await process_price_update(
            ticker="MNQ",
            price=21500.25,
            source="DATABENTO",
        )

        assert result["ticker"] == "MNQ"
        assert result["price"] == 21500.25
        assert result["source"] == "DATABENTO"


# =============================================================================
# Error Handling Tests
# =============================================================================


class TestPriceProcessorErrorHandling:
    """Tests for error handling in price processing."""

    @pytest.mark.asyncio
    @patch("services.price_processor.get_event_bus")
    async def test_handles_publish_error_gracefully(self, mock_get_bus):
        """Event bus publish errors should be handled gracefully."""
        mock_bus = MagicMock()
        mock_bus.publish = AsyncMock(side_effect=Exception("Publish error"))
        mock_get_bus.return_value = mock_bus

        result = await process_price_update(
            ticker="MES",
            price=6000.50,
            source="IBKR",
        )

        # Should not raise, but broadcast should be False
        assert result["broadcast"] is False


# =============================================================================
# No Direct Trade Monitoring Tests
# =============================================================================


class TestPriceProcessorNoDirectTradeMonitoring:
    """Verify process_price_update does NOT call trade monitoring directly.

    Trade monitoring is handled exclusively by TradeMonitoringSubscriber
    via the event bus. The price processor must only publish the event,
    never call check_open_trades/check_pending_trades directly.

    This prevents the bug where a direct call used wrong defaults
    (close_trades_before_on_session=True) bypassing profile settings.
    """

    @pytest.mark.asyncio
    @patch("services.price_processor.get_event_bus")
    async def test_no_trading_engine_parameter(self, mock_get_bus):
        """process_price_update should not accept a trading_engine parameter."""
        import inspect

        sig = inspect.signature(process_price_update)
        param_names = list(sig.parameters.keys())
        assert "trading_engine" not in param_names

    @pytest.mark.asyncio
    @patch("services.price_processor.get_event_bus")
    async def test_result_has_no_trade_monitoring_fields(self, mock_get_bus):
        """Result dict should not contain trade monitoring fields."""
        mock_bus = MagicMock()
        mock_bus.publish = AsyncMock()
        mock_get_bus.return_value = mock_bus

        result = await process_price_update(
            ticker="MES",
            price=6000.50,
            source="IBKR",
        )

        assert "trades_checked" not in result
        assert "pending_triggered" not in result
        assert "trades_closed" not in result
