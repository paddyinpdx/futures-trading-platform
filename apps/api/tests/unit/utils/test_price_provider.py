"""
Unit tests for PriceProvider.
"""

import pytest
from utils.price_provider import CachePriceProvider


class TestCachePriceProvider:
    """Tests for CachePriceProvider."""

    def test_get_price_returns_cached_value(self):
        """Should return price from cache."""
        cache = {
            "SPX": {"price": 6000.50, "last_update": None},
            "MES1": {"price": 5998.25, "last_update": None},
        }
        provider = CachePriceProvider(cache)

        assert provider.get_price("SPX") == 6000.50
        assert provider.get_price("MES1") == 5998.25

    def test_get_price_returns_none_for_missing(self):
        """Should return None for unknown ticker."""
        cache = {"SPX": {"price": 6000.50, "last_update": None}}
        provider = CachePriceProvider(cache)

        assert provider.get_price("UNKNOWN") is None

    def test_get_price_strips_bang(self):
        """Should handle ticker with trailing !."""
        cache = {"MES1": {"price": 5998.25, "last_update": None}}
        provider = CachePriceProvider(cache)

        assert provider.get_price("MES1!") == 5998.25

    def test_get_price_returns_none_when_price_is_none(self):
        """Should return None when cache entry has no price."""
        cache = {"SPX": {"price": None, "last_update": None}}
        provider = CachePriceProvider(cache)

        assert provider.get_price("SPX") is None

    def test_get_price_with_ticker_map(self):
        """Should use ticker map for alias resolution."""
        cache = {"MES1": {"price": 5998.25, "last_update": None}}
        ticker_map = {
            "MES1": "/MESH25",
            "MES": "/MESH25",  # Alias
        }
        provider = CachePriceProvider(cache, ticker_map)

        # Direct access
        assert provider.get_price("MES1") == 5998.25
