"""
Price Provider Interface

Provides an abstraction for accessing prices from the database.
All price lookups are async since they hit the DB (updated every 5s by polling).
"""

from abc import ABC, abstractmethod
from typing import Optional

from utils.ticker import normalize_ticker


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

    def __init__(self, db_pool):
        """
        Initialize with a database connection pool.

        Args:
            db_pool: asyncpg connection pool
        """
        self._db_pool = db_pool

    async def get_price(self, ticker: str) -> Optional[float]:
        """Get current price from database."""
        if not self._db_pool:
            return None

        # Normalize ticker (handle variations like MES1 vs MES1!)
        ticker = normalize_ticker(ticker)

        try:
            row = await self._db_pool.fetchrow(
                """
                SELECT price FROM prices
                WHERE ticker = $1
                ORDER BY created_at DESC
                LIMIT 1
                """,
                ticker,
            )
            if row and row["price"] is not None:
                return float(row["price"])
        except Exception:
            pass

        return None
