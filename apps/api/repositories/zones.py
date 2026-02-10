"""
Zone Repository

Handles all database operations for FVG (Fair Value Gap) zones.
"""

from datetime import date, datetime
from typing import List, Optional, Union, cast

from domain.types import ZoneAtTimeRow, ZoneSummaryRow
from .base import BaseRepository


class ZoneRepository(BaseRepository):
    """Repository for FVG zone data access."""

    async def get_closest_zone(
        self,
        ticker: str,
        zone_type: str,
        current_price: float,
        as_of_time: Optional[datetime] = None,
    ) -> Optional[tuple[float, float]]:
        """
        Get the closest active zone of the given type to the current price.

        This is the SINGLE SOURCE OF TRUTH for zone lookups in exit conditions.
        Supports both current lookups and historical lookups for backtesting.

        Args:
            ticker: Ticker symbol (e.g., "MES1", "SPX")
            zone_type: Zone type ("demand" or "supply")
            current_price: Current price to find closest zone to
            as_of_time: For backtesting - get zones active as of this time

        Returns:
            Tuple of (top_price, bottom_price) or None if no zone found
        """
        ticker = self.normalize_ticker(ticker)

        if as_of_time:
            # Historical lookup for backtesting - get zones active at that time
            rows = await self.fetch(
                """
                SELECT top_price, bottom_price FROM zones
                WHERE ticker = $1 AND name = $2 AND filled_at IS NULL
                  AND created_at <= $3
                ORDER BY created_at DESC
                """,
                ticker,
                zone_type,
                as_of_time,
            )
        else:
            # Get all active (unfilled) zones of this type
            rows = await self.fetch(
                """
                SELECT top_price, bottom_price FROM zones
                WHERE ticker = $1 AND name = $2 AND filled_at IS NULL
                ORDER BY created_at DESC
                """,
                ticker,
                zone_type,
            )

        if not rows:
            return None

        # Find the zone closest to current price
        closest_zone = None
        min_distance = float("inf")

        for row in rows:
            top = float(row["top_price"])
            bottom = float(row["bottom_price"])
            # Distance is 0 if price is inside the zone, otherwise distance to nearest edge
            if bottom <= current_price <= top:
                distance = 0.0
            else:
                distance = min(abs(current_price - top), abs(current_price - bottom))

            if distance < min_distance:
                min_distance = distance
                closest_zone = (top, bottom)

        return closest_zone

    async def get_current_zones(
        self, ticker: str, start_date: Optional[date] = None, end_date: Optional[date] = None
    ) -> List[ZoneSummaryRow]:
        """
        Get zones for a given ticker that haven't been invalidated.
        Optionally filter by date range in PT timezone.

        Args:
            ticker: The ticker symbol
            start_date: Optional start date filter (PT timezone)
            end_date: Optional end date filter (PT timezone)

        Returns:
            List of ZoneSummaryRow with zone_type, direction, top, bottom, timestamp
        """
        ticker = self.normalize_ticker(ticker)

        # Build WHERE clause with date range
        where_conditions = ["ticker = $1", "invalidated_at IS NULL"]
        params: list[Union[str, date]] = [ticker]
        date_conditions, date_params, _ = self.build_date_range_conditions(
            "created_at", start_date, end_date, param_idx=2
        )
        where_conditions.extend(date_conditions)
        params.extend(date_params)
        where_clause = " AND ".join(where_conditions)

        query = f"""
            SELECT
                name as zone_type,
                name as direction,
                top_price as top,
                bottom_price as bottom,
                created_at AS timestamp,
                'zones' as source
            FROM zones
            WHERE {where_clause}
            ORDER BY created_at DESC
        """
        return cast(List[ZoneSummaryRow], await self.fetch(query, *params))

    async def get_zones_containing_price(self, ticker: str, price: float) -> List[ZoneSummaryRow]:
        """
        Get active zones that contain a given price (price is between top and bottom).
        Useful for trade alert qualification.

        Args:
            ticker: The ticker symbol
            price: The price to check

        Returns:
            List of ZoneSummaryRow containing the price
        """
        ticker = self.normalize_ticker(ticker)

        query = """
            SELECT
                name as zone_type,
                name as direction,
                top_price as top,
                bottom_price as bottom,
                created_at AS timestamp,
                'zones' as source
            FROM zones
            WHERE ticker = $1
              AND invalidated_at IS NULL
              AND bottom_price <= $2
              AND top_price >= $2
            ORDER BY created_at DESC
        """
        return cast(List[ZoneSummaryRow], await self.fetch(query, ticker, price))

    async def invalidate_zone(self, zone_id: int) -> bool:
        """
        Mark a zone as invalidated (price broke through it).

        Args:
            zone_id: The zone ID to invalidate

        Returns:
            True if zone was found and invalidated
        """
        result = await self.execute(
            "UPDATE zones SET invalidated_at = NOW() WHERE id = $1", zone_id
        )
        return result == "UPDATE 1"

    async def invalidate_zone_by_details(
        self,
        ticker: str,
        zone_type: str,
        top_price: float,
        bottom_price: float,
    ) -> bool:
        """
        Mark a zone as invalidated by matching its details.

        Used when a zone fill alert is received and we need to find
        the zone by its properties rather than ID.

        Args:
            ticker: Ticker symbol
            zone_type: Zone type (e.g., "FVG_UP", "FVG_DOWN")
            top_price: Top price of the zone
            bottom_price: Bottom price of the zone

        Returns:
            True if zone was found and invalidated
        """
        ticker = self.normalize_ticker(ticker)

        result = await self.execute(
            """
            UPDATE zones
            SET invalidated_at = NOW()
            WHERE ticker = $1
              AND name = $2
              AND top_price = $3
              AND bottom_price = $4
              AND invalidated_at IS NULL
            """,
            ticker,
            zone_type,
            top_price,
            bottom_price,
        )
        return result.startswith("UPDATE") and not result.endswith("0")

    async def get_zones_at_time(self, ticker: str, as_of_time: datetime) -> list[ZoneAtTimeRow]:
        """
        Get active zones at a specific timestamp.

        Returns zones that existed and were not yet invalidated at that time.
        Used for backtesting to see zone state at a point in time.

        Args:
            ticker: Ticker symbol
            as_of_time: Get zones as of this time

        Returns:
            List of ZoneAtTimeRow with name, top, bottom, created_at
        """
        ticker = self.normalize_ticker(ticker)

        rows = await self.fetch(
            """
            SELECT name, top_price as top, bottom_price as bottom, created_at
            FROM zones
            WHERE ticker = $1
              AND created_at <= $2
              AND (invalidated_at IS NULL OR invalidated_at > $2)
            ORDER BY created_at DESC
            """,
            ticker,
            as_of_time,
        )
        return [cast(ZoneAtTimeRow, row) for row in rows]

    async def count_active_zones(self, ticker: str, start_date: date, end_date: date) -> int:
        """
        Count active (unfilled) zones in date range.

        Args:
            ticker: Ticker symbol
            start_date: Start of date range
            end_date: End of date range

        Returns:
            Number of active zones
        """
        ticker = self.normalize_ticker(ticker)

        count = await self.fetchval(
            """
            SELECT COUNT(*)
            FROM zones
            WHERE ticker = $1
              AND DATE(created_at AT TIME ZONE 'America/Los_Angeles') >= $2
              AND DATE(created_at AT TIME ZONE 'America/Los_Angeles') <= $3
              AND invalidated_at IS NULL
            """,
            ticker,
            start_date,
            end_date,
        )
        return count or 0

    async def get_zones_for_date_range(
        self, ticker: str, start_date: date, end_date: date
    ) -> List[ZoneSummaryRow]:
        """
        Get zones that were active at any point during the date range.

        A zone is active during the range if it was created on or before end_date
        AND was not invalidated before start_date.

        Args:
            ticker: Ticker symbol
            start_date: Start of date range
            end_date: End of date range

        Returns:
            List of ZoneSummaryRow with zone details
        """
        ticker = self.normalize_ticker(ticker)

        rows = await self.fetch(
            """
            SELECT
                name as zone_type,
                name as direction,
                top_price as top,
                bottom_price as bottom,
                created_at as timestamp,
                'zones' as source
            FROM zones
            WHERE ticker = $1
              AND DATE(created_at AT TIME ZONE 'America/Los_Angeles') <= $2
              AND (invalidated_at IS NULL
                   OR DATE(invalidated_at AT TIME ZONE 'America/Los_Angeles') >= $3)
            ORDER BY created_at DESC
            """,
            ticker,
            end_date,
            start_date,
        )
        return cast(List[ZoneSummaryRow], rows)

    async def get_zones_for_date(self, ticker: str, check_date: date) -> List[ZoneSummaryRow]:
        """
        Get zones that were active on a specific historical date.

        Returns zones that existed (created on or before the date) and were
        not yet invalidated by end of that date. Used by check_day() for
        backtest data availability checks.

        Args:
            ticker: Ticker symbol
            check_date: The date to check

        Returns:
            List of ZoneSummaryRow with zone details
        """
        ticker = self.normalize_ticker(ticker)

        rows = await self.fetch(
            """
            SELECT
                name as zone_type,
                name as direction,
                top_price as top,
                bottom_price as bottom,
                created_at as timestamp,
                'zones' as source
            FROM zones
            WHERE ticker = $1
              AND DATE(created_at AT TIME ZONE 'America/Los_Angeles') <= $2
              AND (invalidated_at IS NULL
                   OR DATE(invalidated_at AT TIME ZONE 'America/Los_Angeles') > $2)
            ORDER BY created_at DESC
            """,
            ticker,
            check_date,
        )
        return cast(List[ZoneSummaryRow], rows)
