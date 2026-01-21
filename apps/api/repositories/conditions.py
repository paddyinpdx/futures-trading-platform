"""
Conditions Repository

Handles all database operations for market conditions.
"""

from datetime import datetime
from typing import List, Optional

from .base import BaseRepository


# Whitelist of valid market_conditions columns that can be queried
VALID_CONDITION_COLUMNS = {
    "momentum_state",
    "opinion_score",
    "overextension",
    "volatility_percentile",
    "price_deviation",
    "volume_surge",
    "price_structure",
    "time_multiplier",
    "session_progress",
}


class ConditionsRepository(BaseRepository):
    """Repository for market conditions data access."""

    async def get_condition(
        self,
        ticker: str,
        condition_name: str,
        as_of_time: Optional[datetime] = None,
    ) -> Optional[str]:
        """
        Get the current or historical value of a market condition.

        This is the SINGLE SOURCE OF TRUTH for condition lookups.
        Uses a column whitelist to prevent SQL injection.

        Args:
            ticker: Ticker symbol (e.g., "SPX")
            condition_name: Condition field name (e.g., "momentum_state")
            as_of_time: For backtesting - get condition as of this time

        Returns:
            Condition value or None if not found or invalid column
        """
        # Validate condition_name against whitelist to prevent SQL injection
        if condition_name not in VALID_CONDITION_COLUMNS:
            return None

        ticker = self.normalize_ticker(ticker)

        if as_of_time:
            # Historical lookup for backtesting
            # Note: Using f-string for column name is safe because we validated against whitelist
            row = await self.fetchrow(
                f"""
                SELECT {condition_name} FROM market_conditions
                WHERE ticker = $1 AND created_at <= $2
                ORDER BY created_at DESC
                LIMIT 1
                """,
                ticker,
                as_of_time,
            )
        else:
            # Current condition
            row = await self.fetchrow(
                f"""
                SELECT {condition_name} FROM market_conditions
                WHERE ticker = $1
                ORDER BY created_at DESC
                LIMIT 1
                """,
                ticker,
            )

        if row:
            return row[condition_name]
        return None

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
                created_at AS timestamp,
                opinion_score,
                overextension,
                momentum_state,
                volatility_percentile,
                price_deviation,
                volume_surge,
                price_structure,
                time_multiplier,
                session_progress,
                source
            FROM market_conditions
            WHERE ticker = $1
            ORDER BY created_at DESC
            LIMIT $2
        """
        return await self.fetch(query, ticker, limit)
