"""
Unit tests for PriceProvider.
"""

import pytest
from unittest.mock import AsyncMock

from utils.price_provider import DbPriceProvider


class TestDbPriceProvider:
    """Tests for DbPriceProvider."""

    @pytest.mark.asyncio
    async def test_get_price_returns_db_value(self):
        """Should return price from database."""
        mock_pool = AsyncMock()
        mock_pool.fetchrow.return_value = {"price": 6000.50}

        provider = DbPriceProvider(mock_pool)
        result = await provider.get_price("SPX")

        assert result == 6000.50
        mock_pool.fetchrow.assert_called_once()

    @pytest.mark.asyncio
    async def test_get_price_returns_none_for_missing(self):
        """Should return None when DB has no data."""
        mock_pool = AsyncMock()
        mock_pool.fetchrow.return_value = None

        provider = DbPriceProvider(mock_pool)
        result = await provider.get_price("UNKNOWN")

        assert result is None

    @pytest.mark.asyncio
    async def test_get_price_strips_bang(self):
        """Should normalize ticker by stripping trailing !."""
        mock_pool = AsyncMock()
        mock_pool.fetchrow.return_value = {"price": 5998.25}

        provider = DbPriceProvider(mock_pool)
        await provider.get_price("MES1!")

        # Verify the query used normalized ticker without !
        call_args = mock_pool.fetchrow.call_args
        assert "MES1" in str(call_args)
        assert "MES1!" not in str(call_args)

    @pytest.mark.asyncio
    async def test_get_price_returns_none_when_no_pool(self):
        """Should return None when db_pool is None."""
        provider = DbPriceProvider(None)
        result = await provider.get_price("SPX")

        assert result is None

    @pytest.mark.asyncio
    async def test_get_price_handles_exception(self):
        """Should return None on DB error."""
        mock_pool = AsyncMock()
        mock_pool.fetchrow.side_effect = Exception("DB error")

        provider = DbPriceProvider(mock_pool)
        result = await provider.get_price("SPX")

        assert result is None
