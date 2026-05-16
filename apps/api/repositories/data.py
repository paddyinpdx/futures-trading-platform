"""
Data Repository for Keryx

Handles data management operations like resets and bulk deletes.
"""

from repositories.base import BaseRepository
from utils.time import now_pt, session_range_utc, trading_date_for


class DataRepository(BaseRepository):
    """Repository for data management operations."""

    async def reset_today_data(self) -> dict[str, object]:
        """Delete all data for the active trading session.

        Session bounds come from ``session_range_utc`` (prev-day 15:00 PT →
        trading-date 15:00 PT). Returns counts per table.
        """
        trading_date = trading_date_for(now_pt())
        start_utc, end_utc = session_range_utc(trading_date)

        async with self.db.acquire() as conn:
            # Delete in order respecting foreign keys
            trades_deleted = await conn.execute(
                """
                DELETE FROM keryx_trades
                WHERE opened_at >= $1 AND opened_at < $2
                """,
                start_utc,
                end_utc,
            )

            trade_alerts_deleted = await conn.execute(
                """
                DELETE FROM trade_alerts
                WHERE created_at >= $1 AND created_at < $2
                """,
                start_utc,
                end_utc,
            )

            level_alerts_deleted = await conn.execute(
                """
                DELETE FROM level_alerts
                WHERE created_at >= $1 AND created_at < $2
                """,
                start_utc,
                end_utc,
            )

            prices_deleted = await conn.execute(
                """
                DELETE FROM prices
                WHERE created_at >= $1 AND created_at < $2
                """,
                start_utc,
                end_utc,
            )

            levels_deleted = await conn.execute(
                """
                DELETE FROM levels
                WHERE created_at >= $1 AND created_at < $2
                """,
                start_utc,
                end_utc,
            )

            reports_deleted = await conn.execute(
                """
                DELETE FROM daily_reports
                WHERE report_date = $1
                """,
                trading_date,
            )

        return {
            "trading_date": trading_date.isoformat(),
            "session_start_utc": start_utc.isoformat(),
            "session_end_utc": end_utc.isoformat(),
            "deleted": {
                "trades": trades_deleted,
                "trade_alerts": trade_alerts_deleted,
                "level_alerts": level_alerts_deleted,
                "prices": prices_deleted,
                "levels": levels_deleted,
                "reports": reports_deleted,
            },
        }
