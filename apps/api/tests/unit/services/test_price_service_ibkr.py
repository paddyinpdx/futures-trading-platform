"""
Unit tests for PriceService IBKR integration.

Tests the IBKR-specific price fetching, polling, and reconnection.
Mock IBKRClient at the accessor boundary (get_ibkr_client callback).
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from services.price_service import PriceService


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
def mock_ibkr_client():
    """Mock IBKRClient with connected state and price data."""
    client = MagicMock()
    client.is_connected.return_value = True
    client.get_price.return_value = 6050.25
    client.connect = AsyncMock()
    return client


@pytest.fixture
def mock_db_pool():
    """Mock database pool."""
    pool = AsyncMock()
    pool.execute = AsyncMock()
    return pool


# =============================================================================
# IBKR Price Reads
# =============================================================================


class TestPriceServiceIBKRPrice:
    """Tests for PriceService._get_ibkr_price()."""

    def test_get_ibkr_price_reads_from_client(self, mock_ibkr_client):
        """Connected client returns 6050.25 → returns 6050.25."""
        svc = PriceService(get_ibkr_client=lambda: mock_ibkr_client)

        result = svc._get_ibkr_price("MES1")

        assert result == 6050.25
        mock_ibkr_client.get_price.assert_called_once_with("MES1")

    def test_get_ibkr_price_returns_none_when_disconnected(self, mock_ibkr_client):
        """Client is_connected()=False → returns None without calling get_price."""
        mock_ibkr_client.is_connected.return_value = False
        svc = PriceService(get_ibkr_client=lambda: mock_ibkr_client)

        result = svc._get_ibkr_price("MES1")

        assert result is None
        mock_ibkr_client.get_price.assert_not_called()

    def test_get_ibkr_price_returns_none_when_no_client(self):
        """get_ibkr_client returns None → returns None."""
        svc = PriceService(get_ibkr_client=lambda: None)

        result = svc._get_ibkr_price("MES1")

        assert result is None


# =============================================================================
# Polling Loop
# =============================================================================


class TestPriceServicePolling:
    """Tests for PriceService.start_polling() IBKR integration."""

    @pytest.mark.asyncio
    @patch("services.price_service.is_market_hours_for_ticker", return_value=True)
    async def test_polling_calls_on_price_update_with_ibkr_source(
        self, _mock_market_hours, mock_ibkr_client
    ):
        """Verify source="IBKR" in on_price_update call."""
        svc = PriceService(get_ibkr_client=lambda: mock_ibkr_client)
        svc.on_price_update = AsyncMock()

        # Run one iteration of the polling loop then cancel
        async def run_one_iteration():
            task = asyncio.create_task(svc.start_polling())
            # Give it time to run one iteration
            await asyncio.sleep(0.05)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        await run_one_iteration()

        # Should have called on_price_update with IBKR source for subscribed tickers
        assert svc.on_price_update.call_count >= 1
        call_args = svc.on_price_update.call_args_list[0]
        assert call_args.kwargs.get("source") or call_args[0][2] == "IBKR"

    @pytest.mark.asyncio
    async def test_polling_attempts_reconnect_when_disconnected(self, mock_ibkr_client):
        """Client disconnected → connect() called."""
        mock_ibkr_client.is_connected.return_value = False
        svc = PriceService(get_ibkr_client=lambda: mock_ibkr_client)

        async def run_one_iteration():
            task = asyncio.create_task(svc.start_polling())
            await asyncio.sleep(0.05)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        await run_one_iteration()

        mock_ibkr_client.connect.assert_called_once()

    @pytest.mark.asyncio
    async def test_polling_continues_after_reconnect_failure(self, mock_ibkr_client):
        """Reconnect raises → no crash, loop resumes."""
        mock_ibkr_client.is_connected.return_value = False
        mock_ibkr_client.connect.side_effect = ConnectionRefusedError("Gateway down")
        svc = PriceService(get_ibkr_client=lambda: mock_ibkr_client)

        # The polling loop should not crash — it catches reconnect exceptions
        async def run_one_iteration():
            task = asyncio.create_task(svc.start_polling())
            await asyncio.sleep(0.05)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        # Should not raise
        await run_one_iteration()

        mock_ibkr_client.connect.assert_called_once()
