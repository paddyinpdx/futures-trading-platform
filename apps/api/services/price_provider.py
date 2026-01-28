"""
Price Provider Interface

Provides an abstraction for accessing prices from the database.
All price lookups are async since they hit the DB (updated every 5s by polling).
"""

from abc import ABC, abstractmethod
from typing import Optional

import asyncpg

from repositories.prices import PriceRepository


class PriceProvider(ABC):
    """Abstract interface for accessing prices."""

    @abstractmethod
    async def get_price(self, ticker: str) -> Optional[float]:
        """
        Get the current price for a ticker from the database.

        Args:
            ticker: Ticker symbol (e.g., "MES1", "SPX")

        Returns:
            Current price or None if not available
        """
        pass


class DbPriceProvider(PriceProvider):
    """
    Price provider backed by database lookups.

    Queries the prices table which is updated every 5 seconds by the
    Schwab polling loop. No in-memory cache needed.
    """

    def __init__(self, db_pool: Optional[asyncpg.Pool]) -> None:
        """
        Initialize with a database connection pool.

        Args:
            db_pool: asyncpg connection pool
        """
        self._db_pool = db_pool
        self._price_repo = PriceRepository(db_pool) if db_pool else None

    async def get_price(self, ticker: str) -> Optional[float]:
        """Get current price from database via repository."""
        if not self._price_repo:
            return None

        return await self._price_repo.get_ticker_price(ticker)
