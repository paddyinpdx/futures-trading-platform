"""
Backfill History Repository

Tracks CSV backfill operations for backtest data alignment validation.
"""

from datetime import date
from typing import Optional

from repositories.base import BaseRepository


class BackfillHistoryRepository(BaseRepository):
    """Repository for backfill_history table."""

    async def record(
        self,
        ticker: str,
        source: str,
        data_range_start: date,
        data_range_end: date,
        row_count: Optional[int] = None,
        filename: Optional[str] = None,
    ) -> int:
        """Record a backfill operation. Returns the new row id."""
        row = await self.fetchrow(
            """
            INSERT INTO backfill_history (ticker, source, data_range_start, data_range_end, row_count, filename)
            VALUES ($1, $2, $3, $4, $5, $6)
            RETURNING id
            """,
            ticker,
            source,
            data_range_start,
            data_range_end,
            row_count,
            filename,
        )
        assert row is not None
        result: int = row["id"]
        return result

    async def get_latest(self, ticker: str, source: str) -> Optional[dict[str, object]]:
        """Get the most recent backfill for a ticker+source."""
        return await self.fetchrow(
            """
            SELECT * FROM backfill_history
            WHERE ticker = $1 AND source = $2
            ORDER BY backfilled_at DESC
            LIMIT 1
            """,
            ticker,
            source,
        )

    async def get_all_latest(self, ticker: str) -> list[dict[str, object]]:
        """Get the most recent backfill per source for a ticker."""
        return await self.fetch(
            """
            SELECT DISTINCT ON (source) *
            FROM backfill_history
            WHERE ticker = $1
            ORDER BY source, backfilled_at DESC
            """,
            ticker,
        )
