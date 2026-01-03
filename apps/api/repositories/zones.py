"""
Zone Repository

Handles all database operations for FVG (Fair Value Gap) zones.
"""

from datetime import date
from typing import List, Optional

from .base import BaseRepository


class ZoneRepository(BaseRepository):
    """Repository for FVG zone data access."""

    async def get_current_zones(
        self,
        ticker: str,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None
    ) -> List[dict]:
        """
        Get zones for a given ticker that haven't been invalidated.
        Optionally filter by date range in PT timezone.

        Args:
            ticker: The ticker symbol
            start_date: Optional start date filter (PT timezone)
            end_date: Optional end date filter (PT timezone)

        Returns:
            List of zone dicts with zone_type, direction, top, bottom, created_at
        """
        ticker = self.normalize_ticker(ticker)

        # Build WHERE clause dynamically
        where_conditions = ["ticker = $1", "invalidated_at IS NULL"]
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
                name as zone_type,
                name as direction,
                top_price as top,
                bottom_price as bottom,
                created_at,
                'zones' as source
            FROM zones
            WHERE {where_clause}
            ORDER BY created_at DESC
        """
        return await self.fetch(query, *params)

    async def get_zones_containing_price(
        self,
        ticker: str,
        price: float
    ) -> List[dict]:
        """
        Get active zones that contain a given price (price is between top and bottom).
        Useful for signal qualification.

        Args:
            ticker: The ticker symbol
            price: The price to check

        Returns:
            List of zones containing the price
        """
        ticker = self.normalize_ticker(ticker)

        query = """
            SELECT
                name as zone_type,
                name as direction,
                top_price as top,
                bottom_price as bottom,
                created_at
            FROM zones
            WHERE ticker = $1
              AND invalidated_at IS NULL
              AND bottom_price <= $2
              AND top_price >= $2
            ORDER BY created_at DESC
        """
        return await self.fetch(query, ticker, price)

    async def invalidate_zone(self, zone_id: int) -> bool:
        """
        Mark a zone as invalidated (price broke through it).

        Args:
            zone_id: The zone ID to invalidate

        Returns:
            True if zone was found and invalidated
        """
        result = await self.execute(
            "UPDATE zones SET invalidated_at = NOW() WHERE id = $1",
            zone_id
        )
        return result == "UPDATE 1"
