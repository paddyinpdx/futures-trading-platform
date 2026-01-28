"""
Unit tests for PriceProvider.
"""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from services.price_provider import DbPriceProvider


class TestDbPriceProvider:
    """Tests for DbPriceProvider."""

    @pytest.mark.asyncio
    async def test_get_price_returns_repo_value(self):
        """Should return price from repository."""
        mock_repo = MagicMock()
        mock_repo.get_ticker_price = AsyncMock(return_value=6000.50)

        with patch("services.price_provider.PriceRepository", return_value=mock_repo):
            mock_pool = MagicMock()
            provider = DbPriceProvider(mock_pool)
            result = await provider.get_price("SPX")

        assert result == 6000.50
        mock_repo.get_ticker_price.assert_called_once_with("SPX")

    @pytest.mark.asyncio
    async def test_get_price_returns_none_for_missing(self):
        """Should return None when repo has no data."""
        mock_repo = MagicMock()
        mock_repo.get_ticker_price = AsyncMock(return_value=None)

        with patch("services.price_provider.PriceRepository", return_value=mock_repo):
            mock_pool = MagicMock()
            provider = DbPriceProvider(mock_pool)
            result = await provider.get_price("UNKNOWN")

        assert result is None

    @pytest.mark.asyncio
    async def test_get_price_returns_none_when_no_pool(self):
        """Should return None when db_pool is None."""
        provider = DbPriceProvider(None)
        result = await provider.get_price("SPX")

        assert result is None

    @pytest.mark.asyncio
    async def test_get_price_handles_exception(self):
        """Should propagate exception from repo (repo handles its own errors)."""
        mock_repo = MagicMock()
        mock_repo.get_ticker_price = AsyncMock(side_effect=Exception("DB error"))

        with patch("services.price_provider.PriceRepository", return_value=mock_repo):
            mock_pool = MagicMock()
            provider = DbPriceProvider(mock_pool)
            # Exception should propagate since repo method raised it
            with pytest.raises(Exception, match="DB error"):
                await provider.get_price("SPX")
