"""
Price Provider Interface

Provides an abstraction for accessing cached prices, breaking the circular
dependency between TradeManager and main.py.
"""

from abc import ABC, abstractmethod
from typing import Optional


class PriceProvider(ABC):
    """Abstract interface for accessing cached prices."""

    @abstractmethod
    def get_price(self, ticker: str) -> Optional[float]:
        """
        Get the cached price for a ticker.

        Args:
            ticker: Ticker symbol (e.g., "MES1", "SPX")

        Returns:
            Current price or None if not available
        """
        pass


class CachePriceProvider(PriceProvider):
    """
    Price provider backed by an in-memory cache dict.

    Wraps the underlying_prices_cache from main.py to provide
    a clean interface without circular imports.
    """

    def __init__(self, cache: dict, ticker_map: dict = None):
        """
        Initialize with a price cache dict.

        Args:
            cache: Dict with ticker -> {price, schwab_symbol, last_update}
            ticker_map: Optional mapping of ticker aliases
        """
        self._cache = cache
        self._ticker_map = ticker_map or {}

    def get_price(self, ticker: str) -> Optional[float]:
        """Get cached price for a ticker, handling ticker variations."""
        # Normalize ticker (handle variations like MES1 vs MES1!)
        normalized = ticker.rstrip("!")

        # Check for mapping to canonical form
        if normalized in self._ticker_map:
            for cache_ticker in self._cache.keys():
                if self._ticker_map.get(normalized) == self._ticker_map.get(cache_ticker):
                    normalized = cache_ticker
                    break

        # Get from cache
        if normalized in self._cache:
            return self._cache[normalized].get("price")

        return None
