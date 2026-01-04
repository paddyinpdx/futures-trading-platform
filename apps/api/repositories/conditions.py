"""
Conditions Repository

Handles all database operations for market conditions.
"""

from typing import List

from .base import BaseRepository


class ConditionsRepository(BaseRepository):
    """Repository for market conditions data access."""

    async def get_conditions(self, ticker: str, limit: int = 100) -> List[dict]:
        """
        Get market conditions for a ticker.

        Args:
            ticker: Ticker symbol (e.g., "SPX")
            limit: Max number of records to return

        Returns:
            List of condition dicts ordered by created_at DESC
        """
        query = """
            SELECT
                id,
                ticker,
                created_at,
                opinion_score,
                overextension,
                momentum_state,
                volatility_percentile,
                price_deviation,
                volume_surge,
                price_structure,
                time_multiplier,
                session_progress,
                source,
                version
            FROM market_conditions
            WHERE ticker = $1
            ORDER BY created_at DESC
            LIMIT $2
        """
        return await self.fetch(query, ticker, limit)
