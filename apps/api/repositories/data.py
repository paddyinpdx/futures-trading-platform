"""
Data Repository for Keryx

Handles data management operations like resets and bulk deletes.
"""

from datetime import date

import pytz  # type: ignore[import-untyped]

from repositories.base import BaseRepository


class DataRepository(BaseRepository):
    """Repository for data management operations."""

    async def reset_today_data(self, timezone: str) -> dict:
        """
        Delete all data for today in the specified timezone.

        Args:
            timezone: Timezone string (e.g., "America/Los_Angeles")

        Returns:
            Dict with counts of deleted records per table
        """
        tz = pytz.timezone(timezone)
        today = date.today()

        async with self.db.acquire() as conn:
            # Delete in order respecting foreign keys
            trades_deleted = await conn.execute(
                """
                DELETE FROM trades
                WHERE DATE(opened_at AT TIME ZONE $1) = $2
                """,
                str(tz),
                today,
            )

            trade_alerts_deleted = await conn.execute(
                """
                DELETE FROM trade_alerts
                WHERE DATE(created_at AT TIME ZONE $1) = $2
                """,
                str(tz),
                today,
            )

            level_alerts_deleted = await conn.execute(
                """
                DELETE FROM level_alerts
                WHERE DATE(created_at AT TIME ZONE $1) = $2
                """,
                str(tz),
                today,
            )

            prices_deleted = await conn.execute(
                """
                DELETE FROM prices
                WHERE DATE(created_at AT TIME ZONE $1) = $2
                """,
                str(tz),
                today,
            )

            levels_deleted = await conn.execute(
                """
                DELETE FROM levels
                WHERE DATE(created_at AT TIME ZONE $1) = $2
                """,
                str(tz),
                today,
            )

            reports_deleted = await conn.execute(
                """
                DELETE FROM daily_reports
                WHERE report_date = $1
                """,
                today,
            )

        return {
            "date": today.isoformat(),
            "deleted": {
                "trades": trades_deleted,
                "trade_alerts": trade_alerts_deleted,
                "level_alerts": level_alerts_deleted,
                "prices": prices_deleted,
                "levels": levels_deleted,
                "reports": reports_deleted,
            },
        }
