"""
Reports Repository

Handles all database operations for daily reports.
"""

from typing import List

from .base import BaseRepository


class ReportsRepository(BaseRepository):
    """Repository for daily reports data access."""

    async def get_available_reports(self, limit: int = 30, offset: int = 0) -> List[dict]:
        """
        Get list of available report dates.

        Args:
            limit: Max number of reports to return
            offset: Number of reports to skip

        Returns:
            List of report dicts ordered by date DESC
        """
        query = """
            SELECT report_date, total_trades, win_rate, total_pnl_dollars
            FROM daily_reports
            ORDER BY report_date DESC
            LIMIT $1 OFFSET $2
        """
        return await self.fetch(query, limit, offset)
