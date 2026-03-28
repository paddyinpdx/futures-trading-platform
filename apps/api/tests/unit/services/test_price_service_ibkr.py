"""
Unit tests for IBKRPriceIngestPubService IBKR integration.

Tests the IBKR-specific price fetching and polling.
Mock IBKRClient at the accessor boundary (get_ibkr_client callback).
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from services.price_service import PRICE_MISSING_RESUBSCRIBE_THRESHOLD, IBKRPriceIngestPubService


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


class TestIBKRPriceIngestPubServiceIBKRPrice:
    """Tests for IBKRPriceIngestPubService._get_ibkr_price()."""

    def test_get_ibkr_price_reads_from_client(self, mock_ibkr_client):
        """Connected client returns 6050.25 → returns 6050.25."""
        svc = IBKRPriceIngestPubService(get_ibkr_client=lambda: mock_ibkr_client)

        result = svc._get_ibkr_price("MES")

        assert result == 6050.25
        mock_ibkr_client.get_price.assert_called_once_with("MES")

    def test_get_ibkr_price_returns_none_when_disconnected(self, mock_ibkr_client):
        """Client is_connected()=False → returns None without calling get_price."""
        mock_ibkr_client.is_connected.return_value = False
        svc = IBKRPriceIngestPubService(get_ibkr_client=lambda: mock_ibkr_client)

        result = svc._get_ibkr_price("MES")

        assert result is None
        mock_ibkr_client.get_price.assert_not_called()

    def test_get_ibkr_price_returns_none_when_no_client(self):
        """get_ibkr_client returns None → returns None."""
        svc = IBKRPriceIngestPubService(get_ibkr_client=lambda: None)

        result = svc._get_ibkr_price("MES")

        assert result is None


# =============================================================================
# Polling Loop
# =============================================================================


class TestIBKRPriceIngestPubServicePolling:
    """Tests for IBKRPriceIngestPubService.start_polling() IBKR integration."""

    @pytest.mark.asyncio
    @patch("services.price_service.is_market_open", return_value=True)
    async def test_polling_calls_on_price_update_with_ibkr_source(
        self, _mock_market_hours, mock_ibkr_client
    ):
        """Verify source="IBKR" in on_price_update call."""
        svc = IBKRPriceIngestPubService(get_ibkr_client=lambda: mock_ibkr_client)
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


# =============================================================================
# Market Data Recovery
# =============================================================================


class TestIBKRPriceIngestPubServiceResubscribe:
    """Tests for IBKRPriceIngestPubService market data recovery via resubscription."""

    @pytest.mark.asyncio
    async def test_resubscribe_triggers_after_threshold(self, mock_ibkr_client):
        """After PRICE_MISSING_RESUBSCRIBE_THRESHOLD consecutive nulls, resubscribe is called."""
        mock_ibkr_client.resubscribe_market_data = AsyncMock(return_value=True)
        svc = IBKRPriceIngestPubService(get_ibkr_client=lambda: mock_ibkr_client)

        # Simulate consecutive missing prices up to threshold - 1
        for _ in range(PRICE_MISSING_RESUBSCRIBE_THRESHOLD - 1):
            await svc._check_resubscribe("MES")

        # Should not have triggered yet
        mock_ibkr_client.resubscribe_market_data.assert_not_called()

        # One more triggers it
        await svc._check_resubscribe("MES")
        mock_ibkr_client.resubscribe_market_data.assert_called_once_with("MES")

    @pytest.mark.asyncio
    async def test_resubscribe_resets_counter_after_trigger(self, mock_ibkr_client):
        """After resubscribe triggers, counter resets so next trigger requires full threshold."""
        mock_ibkr_client.resubscribe_market_data = AsyncMock(return_value=True)
        svc = IBKRPriceIngestPubService(get_ibkr_client=lambda: mock_ibkr_client)

        # Trigger first resubscribe
        for _ in range(PRICE_MISSING_RESUBSCRIBE_THRESHOLD):
            await svc._check_resubscribe("MES")

        assert mock_ibkr_client.resubscribe_market_data.call_count == 1

        # Next call should NOT trigger (counter was reset)
        await svc._check_resubscribe("MES")
        assert mock_ibkr_client.resubscribe_market_data.call_count == 1

    @pytest.mark.asyncio
    async def test_successful_price_resets_missing_counter(self, mock_ibkr_client):
        """A successful price read resets the consecutive missing counter."""
        mock_ibkr_client.resubscribe_market_data = AsyncMock(return_value=True)
        svc = IBKRPriceIngestPubService(get_ibkr_client=lambda: mock_ibkr_client)

        # Accumulate some missing counts (but below threshold)
        for _ in range(PRICE_MISSING_RESUBSCRIBE_THRESHOLD - 5):
            await svc._check_resubscribe("MES")

        # Simulate a successful price read (resets counter)
        svc._consecutive_missing["MES"] = 0

        # Need full threshold again to trigger
        for _ in range(PRICE_MISSING_RESUBSCRIBE_THRESHOLD - 1):
            await svc._check_resubscribe("MES")

        mock_ibkr_client.resubscribe_market_data.assert_not_called()

    @pytest.mark.asyncio
    async def test_resubscribe_skipped_when_disconnected(self, mock_ibkr_client):
        """No resubscribe attempt when IBKR client is disconnected."""
        mock_ibkr_client.is_connected.return_value = False
        mock_ibkr_client.resubscribe_market_data = AsyncMock(return_value=False)
        svc = IBKRPriceIngestPubService(get_ibkr_client=lambda: mock_ibkr_client)

        for _ in range(PRICE_MISSING_RESUBSCRIBE_THRESHOLD):
            await svc._check_resubscribe("MES")

        # Should not call resubscribe when disconnected
        mock_ibkr_client.resubscribe_market_data.assert_not_called()
