"""
Unit tests for PriceProvider.

Tests the unified get_price() method which handles both backtest (via TimeContext)
and live/SIM (via DB with freshness check) modes.
"""

from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from services.price_provider import PRICE_MAX_AGE_SECONDS, DbPriceProvider


class TestDbPriceProviderLiveSim:
    """Tests for DbPriceProvider in live/SIM mode (no time_context)."""

    @pytest.mark.asyncio
    async def test_fresh_price_returned(self):
        """Should return price when within freshness window."""
        mock_repo = MagicMock()
        mock_repo.get_recent_price = AsyncMock(
            return_value={
                "price": 6000.50,
                "created_at": datetime(2026, 2, 23, 10, 0, 0),
            }
        )

        with patch("services.price_provider.PriceRepository", return_value=mock_repo):
            provider = DbPriceProvider(MagicMock())
            result = await provider.get_price("MES")

        assert result == 6000.50
        mock_repo.get_recent_price.assert_called_once_with(
            "MES", max_age_seconds=PRICE_MAX_AGE_SECONDS
        )

    @pytest.mark.asyncio
    async def test_stale_price_returns_none(self):
        """Should return None when no fresh price exists (stale data)."""
        mock_repo = MagicMock()
        mock_repo.get_recent_price = AsyncMock(return_value=None)

        with patch("services.price_provider.PriceRepository", return_value=mock_repo):
            provider = DbPriceProvider(MagicMock())
            result = await provider.get_price("MES")

        assert result is None

    @pytest.mark.asyncio
    async def test_no_pool_returns_none(self):
        """Should return None when db_pool is None."""
        provider = DbPriceProvider(None)
        result = await provider.get_price("MES")

        assert result is None


class TestDbPriceProviderBacktest:
    """Tests for DbPriceProvider in backtest mode (with time_context)."""

    @pytest.mark.asyncio
    async def test_backtest_uses_time_context_price(self):
        """Should use TimeContext price when time_context is provided."""
        mock_repo = MagicMock()
        mock_repo.get_recent_price = AsyncMock()

        tc = MagicMock()
        tc.current_time = datetime(2026, 2, 23, 10, 0, 0)
        tc.prices = [(datetime(2026, 2, 23, 10, 0, 0), 5950.0)]
        tc.get_price_at = MagicMock(return_value=5950.0)

        with patch("services.price_provider.PriceRepository", return_value=mock_repo):
            provider = DbPriceProvider(MagicMock())
            result = await provider.get_price("MES", time_context=tc)

        assert result == 5950.0
        tc.get_price_at.assert_called_once_with(tc.current_time)
        # DB should NOT be queried in backtest mode
        mock_repo.get_recent_price.assert_not_called()

    @pytest.mark.asyncio
    async def test_backtest_no_price_returns_none(self):
        """Should return None when TimeContext has no price at current time."""
        tc = MagicMock()
        tc.current_time = datetime(2026, 2, 23, 10, 0, 0)
        tc.prices = [(datetime(2026, 2, 23, 10, 0, 0), 5950.0)]
        tc.get_price_at = MagicMock(return_value=None)

        with patch("services.price_provider.PriceRepository", return_value=MagicMock()):
            provider = DbPriceProvider(MagicMock())
            result = await provider.get_price("MES", time_context=tc)

        assert result is None

    @pytest.mark.asyncio
    async def test_time_context_without_prices_falls_through_to_db(self):
        """When time_context has no prices list, should fall through to DB path."""
        mock_repo = MagicMock()
        mock_repo.get_recent_price = AsyncMock(
            return_value={
                "price": 6100.0,
                "created_at": datetime(2026, 2, 23, 10, 0, 0),
            }
        )

        tc = MagicMock()
        tc.current_time = datetime(2026, 2, 23, 10, 0, 0)
        tc.prices = []  # Empty prices — fall through to DB

        with patch("services.price_provider.PriceRepository", return_value=mock_repo):
            provider = DbPriceProvider(MagicMock())
            result = await provider.get_price("MES", time_context=tc)

        assert result == 6100.0
        mock_repo.get_recent_price.assert_called_once()
