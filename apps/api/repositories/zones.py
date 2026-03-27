"""
Zone Repository

Handles all database operations for FVG (Fair Value Gap) zones.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Any, List, Optional, Union, cast

from domain.types import ZoneAtTimeRow, ZoneSummaryRow
from .base import BaseRepository


class ZoneRepository(BaseRepository):
    """Repository for FVG zone data access."""

    async def get_current_zones(
        self,
        ticker: str,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
        include_invalidated: bool = False,
    ) -> List[ZoneSummaryRow]:
        """
        Get zones for a given ticker, optionally including invalidated ones.

        Args:
            ticker: The ticker symbol
            start_date: Optional start date filter (PT timezone)
            end_date: Optional end date filter (PT timezone)
            include_invalidated: If True, include invalidated zones

        Returns:
            List of ZoneSummaryRow with zone_type, direction, top, bottom, timestamp
        """
        ticker = self.normalize_ticker(ticker)

        # Build WHERE clause with date range
        where_conditions = ["ticker = $1", "replaced_by_backfill_id IS NULL"]
        if not include_invalidated:
            where_conditions.append("invalidated_at IS NULL")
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
                'zones' as source,
                health,
                tv_alert_message,
                invalidated_at
            FROM zones
            WHERE {where_clause}
            ORDER BY created_at DESC
        """
        return cast(List[ZoneSummaryRow], await self.fetch(query, *params))

    async def get_zones_by_tvids(self, tvids: list[str]) -> list[ZoneSummaryRow]:
        """Get zones matching a list of TVIDs extracted from tv_alert_message."""
        if not tvids:
            return []
        # tv_alert_message format: FVGNEW|TVID|ticker|...
        # Match any zone whose TVID field matches
        placeholders = ", ".join(f"${i + 1}" for i in range(len(tvids)))
        query = f"""
            SELECT
                name as zone_type,
                name as direction,
                top_price as top,
                bottom_price as bottom,
                created_at AS timestamp,
                'zones' as source,
                health,
                tv_alert_message,
                invalidated_at
            FROM zones
            WHERE split_part(tv_alert_message, '|', 2) IN ({placeholders})
              AND replaced_by_backfill_id IS NULL
            ORDER BY created_at DESC
        """
        return cast(List[ZoneSummaryRow], await self.fetch(query, *tvids))

    async def get_zones_containing_price(self, ticker: str, price: float) -> list[ZoneSummaryRow]:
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
              AND replaced_by_backfill_id IS NULL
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
              AND replaced_by_backfill_id IS NULL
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
              AND replaced_by_backfill_id IS NULL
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
              AND replaced_by_backfill_id IS NULL
            ORDER BY created_at DESC
            """,
            ticker,
            end_date,
            start_date,
        )
        return cast(List[ZoneSummaryRow], rows)

    # ── Backfill methods ─────────────────────────────────────────────

    async def get_pristine_zones(self, ticker: str) -> list[dict[str, Any]]:  # type: ignore[explicit-any]  # DB row with mixed types
        """Get active zones with health=1.0 for health backfill replay."""
        return [
            dict(r)
            for r in await self.fetch(
                """
                SELECT id, name, top_price, bottom_price, created_at, health
                FROM zones
                WHERE ticker = $1 AND invalidated_at IS NULL AND health = 1.0
                  AND replaced_by_backfill_id IS NULL
                ORDER BY created_at
                """,
                ticker,
            )
        ]

    async def insert_zone(
        self,
        created_at: datetime,
        ticker: str,
        name: str,
        top_price: Decimal,
        bottom_price: Decimal,
        tv_alert_message: str,
    ) -> bool:
        """Insert a zone, skipping duplicates. Returns True if inserted."""
        result = await self.execute(
            """
            INSERT INTO zones (created_at, ticker, name, top_price, bottom_price, tv_alert_message)
            VALUES ($1, $2, $3, $4, $5, $6)
            ON CONFLICT DO NOTHING
            """,
            created_at,
            ticker,
            name,
            top_price,
            bottom_price,
            tv_alert_message,
        )
        return "INSERT 0 1" in result

    async def invalidate_zone_by_prices(
        self,
        invalidated_at: datetime,
        ticker: str,
        name: str,
        top_price: Decimal,
        bottom_price: Decimal,
    ) -> bool:
        """Invalidate a zone matching by prices. Returns True if a zone was invalidated."""
        result = await self.execute(
            """
            UPDATE zones SET invalidated_at = $1
            WHERE ticker = $2 AND name = $3
              AND top_price = $4 AND bottom_price = $5
              AND invalidated_at IS NULL
              AND replaced_by_backfill_id IS NULL
            """,
            invalidated_at,
            ticker,
            name,
            top_price,
            bottom_price,
        )
        return result is not None and result.startswith("UPDATE") and int(result.split()[1]) > 0

    async def soft_replace_by_name_ticker_daterange(
        self,
        tickers: list[str],
        zone_names: list[str],
        start: datetime,
        end: datetime,
        backfill_history_id: int,
    ) -> int:
        """Soft-replace zones matching tickers, names, and date range. Returns count replaced."""
        if zone_names:
            result = await self.execute(
                """
                UPDATE zones SET replaced_by_backfill_id = $5
                WHERE ticker = ANY($1)
                AND name = ANY($2)
                AND created_at >= $3
                AND created_at <= $4
                AND replaced_by_backfill_id IS NULL
                """,
                tickers,
                zone_names,
                start,
                end,
                backfill_history_id,
            )
        else:
            result = await self.execute(
                """
                UPDATE zones SET replaced_by_backfill_id = $4
                WHERE ticker = ANY($1)
                AND created_at >= $2
                AND created_at <= $3
                AND replaced_by_backfill_id IS NULL
                """,
                tickers,
                start,
                end,
                backfill_history_id,
            )
        return self.parse_row_count(result)

    async def update_zone_health_batch(self, health_updates: list[tuple[float, int]]) -> None:
        """Batch-update zone health values.

        Args:
            health_updates: List of (health, zone_id) tuples
        """
        await self.db.executemany(
            "UPDATE zones SET health = $1 WHERE id = $2",
            health_updates,
        )

    async def kill_zones(self, zone_ids: list[int]) -> None:
        """Kill zones by setting health to 0 and invalidating them.

        Args:
            zone_ids: List of zone IDs to kill
        """
        await self.execute(
            """
            UPDATE zones
            SET health = 0, invalidated_at = NOW()
            WHERE id = ANY($1) AND invalidated_at IS NULL
            """,
            zone_ids,
        )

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
              AND replaced_by_backfill_id IS NULL
            ORDER BY created_at DESC
            """,
            ticker,
            check_date,
        )
        return cast(List[ZoneSummaryRow], rows)
