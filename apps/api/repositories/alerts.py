"""
Alert Repository

Handles all database operations for trade alerts and level alerts.
"""

from datetime import date
from typing import List, Optional
from uuid import UUID

from .base import BaseRepository


class AlertRepository(BaseRepository):
    """Repository for alert data access."""

    async def get_trade_alerts(
        self,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
        limit: int = 100,
        offset: int = 0
    ) -> List[dict]:
        """
        Get trade alerts with optional date filtering.
        Includes confidence/qualification data if available.

        Args:
            start_date: Optional start date filter (PT timezone)
            end_date: Optional end date filter (PT timezone)
            limit: Maximum number of results
            offset: Number of results to skip

        Returns:
            List of trade alert dicts with confidence info
        """
        # Build WHERE clause dynamically
        where_conditions = []
        params = []
        param_idx = 1

        if start_date:
            where_conditions.append(
                f"DATE(a.created_at AT TIME ZONE 'America/Los_Angeles') >= ${param_idx}"
            )
            params.append(start_date)
            param_idx += 1

        if end_date:
            where_conditions.append(
                f"DATE(a.created_at AT TIME ZONE 'America/Los_Angeles') <= ${param_idx}"
            )
            params.append(end_date)
            param_idx += 1

        where_clause = f"WHERE {' AND '.join(where_conditions)}" if where_conditions else ""

        query = f"""
            SELECT
                a.id,
                a.created_at as timestamp,
                a.ticker,
                a.source,
                a.direction,
                a.confidence as raw_confidence,
                a.price,
                a.message,
                a.icons,
                a.traded,
                c.raw_score,
                c.qualified_score,
                c.qualification_details,
                a.confidence_id
            FROM trade_alerts a
            LEFT JOIN trade_alert_confidences c ON a.confidence_id = c.id
            {where_clause}
            ORDER BY a.created_at DESC
            LIMIT ${param_idx} OFFSET ${param_idx + 1}
        """

        params.extend([limit, offset])
        return await self.fetch(query, *params)

    async def get_level_alerts(
        self,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
        limit: int = 100,
        offset: int = 0
    ) -> List[dict]:
        """
        Get level alerts (informational proximity alerts).

        Args:
            start_date: Optional start date filter (PT timezone)
            end_date: Optional end date filter (PT timezone)
            limit: Maximum number of results
            offset: Number of results to skip

        Returns:
            List of level alert dicts
        """
        # Build WHERE clause dynamically
        where_conditions = []
        params = []
        param_idx = 1

        if start_date:
            where_conditions.append(
                f"DATE(a.created_at AT TIME ZONE 'America/Los_Angeles') >= ${param_idx}"
            )
            params.append(start_date)
            param_idx += 1

        if end_date:
            where_conditions.append(
                f"DATE(a.created_at AT TIME ZONE 'America/Los_Angeles') <= ${param_idx}"
            )
            params.append(end_date)
            param_idx += 1

        where_clause = f"WHERE {' AND '.join(where_conditions)}" if where_conditions else ""

        query = f"""
            SELECT
                a.id,
                a.created_at as timestamp,
                a.ticker,
                a.source,
                a.level_name,
                a.level_price,
                a.current_price,
                a.distance,
                a.proximity_type,
                a.message,
                a.icons
            FROM level_alerts a
            {where_clause}
            ORDER BY a.created_at DESC
            LIMIT ${param_idx} OFFSET ${param_idx + 1}
        """

        params.extend([limit, offset])
        return await self.fetch(query, *params)

    async def get_indicator_versions(self, source: str = "REV") -> List[dict]:
        """
        Get alert counts by source.

        Args:
            source: Alert source to filter by

        Returns:
            List with source and count
        """
        query = """
            SELECT
                source,
                COUNT(*) as count
            FROM trade_alerts
            WHERE source = $1
            GROUP BY source
        """
        return await self.fetch(query, source)

    async def get_skipped_signals(
        self,
        limit: int = 100,
        offset: int = 0
    ) -> List[dict]:
        """
        Get signals that were skipped by signal qualification.

        Returns alerts with confidence records where action = 'skip',
        including the full qualification details showing why they were skipped.

        Args:
            limit: Maximum number of results
            offset: Number of results to skip

        Returns:
            List of skipped signals with qualification details
        """
        query = """
            SELECT
                a.id,
                a.created_at as timestamp,
                a.ticker,
                a.source,
                a.message,
                a.direction,
                a.price,
                c.raw_score,
                c.qualified_score,
                c.qualification_details,
                c.created_at as qualification_timestamp
            FROM trade_alerts a
            INNER JOIN trade_alert_confidences c ON a.confidence_id = c.id
            WHERE c.qualification_details->>'action' = 'skip'
            ORDER BY a.created_at DESC
            LIMIT $1 OFFSET $2
        """
        return await self.fetch(query, limit, offset)

    async def get_alert_by_id(self, alert_id: UUID) -> Optional[dict]:
        """
        Get a single trade alert by ID.

        Args:
            alert_id: The alert ID

        Returns:
            Alert dict or None if not found
        """
        query = """
            SELECT
                a.id,
                a.created_at as timestamp,
                a.ticker,
                a.source,
                a.direction,
                a.confidence as raw_confidence,
                a.price,
                a.message,
                a.icons,
                a.traded,
                a.confidence_id
            FROM trade_alerts a
            WHERE a.id = $1
        """
        return await self.fetchrow(query, alert_id)

    async def mark_alert_traded(self, alert_id: UUID) -> bool:
        """
        Mark an alert as having triggered a trade.

        Args:
            alert_id: The alert ID to mark

        Returns:
            True if alert was found and updated
        """
        result = await self.execute(
            "UPDATE trade_alerts SET traded = TRUE WHERE id = $1",
            alert_id
        )
        return result == "UPDATE 1"
