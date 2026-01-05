"""
Level Repository

Handles all database operations for levels (static and dynamic price levels).
"""

from typing import List

from .base import BaseRepository


class LevelRepository(BaseRepository):
    """Repository for level data access."""

    async def get_current_levels(self, ticker: str) -> List[dict]:
        """
        Get the most recent value for each level for a given ticker.
        Returns one row per level name with the latest timestamp.

        Args:
            ticker: The ticker symbol (e.g., "SPX", "MES1!")

        Returns:
            List of level dicts with name, display_name, price, source, created_at
        """
        ticker = self.normalize_ticker(ticker)

        query = """
            SELECT DISTINCT ON (name)
                name,
                display_name,
                price,
                source,
                created_at AS timestamp
            FROM levels
            WHERE ticker = $1
            ORDER BY name, created_at DESC
        """
        return await self.fetch(query, ticker)

    async def get_level_by_name(self, ticker: str, name: str) -> dict:
        """
        Get the most recent level with a specific name.

        Args:
            ticker: The ticker symbol
            name: The level name (e.g., "PrevHigh", "5m8EMA")

        Returns:
            Level dict or None if not found
        """
        ticker = self.normalize_ticker(ticker)

        query = """
            SELECT name, display_name, price, source, created_at AS timestamp
            FROM levels
            WHERE ticker = $1 AND name = $2
            ORDER BY created_at DESC
            LIMIT 1
        """
        return await self.fetchrow(query, ticker, name)

    async def get_levels_near_price(
        self, ticker: str, price: float, threshold: float = 5.0
    ) -> List[dict]:
        """
        Get levels within a threshold distance from a given price.
        Useful for signal qualification.

        Args:
            ticker: The ticker symbol
            price: The reference price
            threshold: Maximum distance in points

        Returns:
            List of nearby levels with distance included
        """
        ticker = self.normalize_ticker(ticker)

        query = """
            WITH latest_levels AS (
                SELECT DISTINCT ON (name)
                    name,
                    display_name,
                    price,
                    source,
                    created_at AS timestamp
                FROM levels
                WHERE ticker = $1
                ORDER BY name, created_at DESC
            )
            SELECT
                *,
                ABS(price - $2) as distance
            FROM latest_levels
            WHERE ABS(price - $2) <= $3
            ORDER BY distance ASC
        """
        return await self.fetch(query, ticker, price, threshold)
