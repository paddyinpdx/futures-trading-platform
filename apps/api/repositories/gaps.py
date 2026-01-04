"""
Gap Repository

Handles all database operations for gaps (Opening Gap tracking).
"""

from datetime import date
from typing import List, Optional
from uuid import UUID

from .base import BaseRepository


class GapRepository(BaseRepository):
    """Repository for gap data access."""

    async def get_current_gap(self, ticker: str) -> Optional[dict]:
        """
        Get the current (unfilled) gap for a given ticker.
        Returns the most recent gap that hasn't been filled yet.

        Args:
            ticker: The ticker symbol

        Returns:
            Gap dict or None if no unfilled gap exists
        """
        ticker = self.normalize_ticker(ticker)

        query = """
            SELECT
                id,
                ticker,
                distance,
                direction,
                fill_price,
                created_at
            FROM gaps
            WHERE ticker = $1 AND filled_at IS NULL
            ORDER BY created_at DESC
            LIMIT 1
        """
        return await self.fetchrow(query, ticker)

    async def get_today_gap(self, ticker: str) -> Optional[dict]:
        """
        Get today's gap for a given ticker (filled or unfilled).

        Args:
            ticker: The ticker symbol

        Returns:
            Gap dict or None if no gap today
        """
        ticker = self.normalize_ticker(ticker)

        query = """
            SELECT
                id,
                ticker,
                distance,
                direction,
                fill_price,
                created_at,
                filled_at
            FROM gaps
            WHERE ticker = $1
              AND DATE(created_at AT TIME ZONE 'America/Los_Angeles') =
                  DATE(NOW() AT TIME ZONE 'America/Los_Angeles')
            ORDER BY created_at DESC
            LIMIT 1
        """
        return await self.fetchrow(query, ticker)

    async def get_history(
        self,
        ticker: str,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
        limit: int = 30
    ) -> List[dict]:
        """
        Get gap history for a given ticker.
        Optionally filter by date range in PT timezone.

        Args:
            ticker: The ticker symbol
            start_date: Optional start date filter (PT timezone)
            end_date: Optional end date filter (PT timezone)
            limit: Maximum number of results

        Returns:
            List of gap dicts
        """
        ticker = self.normalize_ticker(ticker)

        # Build WHERE clause dynamically
        where_conditions = ["ticker = $1"]
        params = [ticker]
        param_idx = 2

        if start_date:
            where_conditions.append(
                f"DATE(created_at AT TIME ZONE 'America/Los_Angeles') >= ${param_idx}"
            )
            params.append(start_date)
            param_idx += 1

        if end_date:
            where_conditions.append(
                f"DATE(created_at AT TIME ZONE 'America/Los_Angeles') <= ${param_idx}"
            )
            params.append(end_date)
            param_idx += 1

        where_clause = " AND ".join(where_conditions)

        query = f"""
            SELECT
                id,
                ticker,
                distance,
                direction,
                fill_price,
                created_at,
                filled_at
            FROM gaps
            WHERE {where_clause}
            ORDER BY created_at DESC
            LIMIT {limit}
        """
        return await self.fetch(query, *params)

    async def mark_filled(self, gap_id: UUID) -> bool:
        """
        Mark a gap as filled.

        Args:
            gap_id: The gap ID to mark as filled

        Returns:
            True if gap was found and updated
        """
        result = await self.execute(
            "UPDATE gaps SET filled_at = NOW() WHERE id = $1 AND filled_at IS NULL",
            gap_id
        )
        return result == "UPDATE 1"

    async def get_active_gaps(self) -> List[dict]:
        """
        Get all active (unfilled) gaps.

        Returns:
            List of gap dicts ordered by created_at DESC
        """
        query = """
            SELECT ticker, distance, direction, fill_price, created_at
            FROM gaps
            WHERE filled_at IS NULL
            ORDER BY created_at DESC
        """
        return await self.fetch(query)
