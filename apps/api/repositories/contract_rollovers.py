"""
Contract Rollovers Repository

Stores and queries the contract rollover schedule and detection records.
Pre-populated with CME equity index roll dates and offsets.
"""

from datetime import date
from decimal import Decimal
from typing import Optional

from repositories.base import BaseRepository


class ContractRolloverRepository(BaseRepository):
    """Repository for contract_rollovers table."""

    async def get_active(self, ticker: Optional[str] = None) -> list[dict[str, object]]:
        """Get active (undismissed) rollovers needing attention.

        Active means: detected (IBKR saw the switch) within the last 7 days and
        not yet dismissed (backfill not yet done). Also includes upcoming rolls
        within 3 days. The 7-day detection window auto-expires the banner a week
        after the roll even if the operator never dismissed it — by then TV has
        long since converged and the nag is stale. Dismissal still clears it
        immediately; this is only the backstop for an un-dismissed roll. Price
        adjustment for the roll is independent (``get_active_adjustment``), so
        expiring the banner never affects price continuity.
        """
        if ticker:
            return await self.fetch(
                """
                SELECT *, (detected_at IS NOT NULL AND offset_points IS NULL) AS needs_backfill
                FROM contract_rollovers
                WHERE ticker = $1
                  AND (
                    (detected_at IS NOT NULL AND dismissed_at IS NULL
                     AND detected_at >= NOW() - interval '7 days')
                    OR roll_date BETWEEN CURRENT_DATE AND CURRENT_DATE + interval '3 days'
                  )
                ORDER BY roll_date DESC
                """,
                ticker,
            )
        return await self.fetch(
            """
            SELECT *, (detected_at IS NOT NULL AND offset_points IS NULL) AS needs_backfill
            FROM contract_rollovers
            WHERE (detected_at IS NOT NULL AND dismissed_at IS NULL
                   AND detected_at >= NOW() - interval '7 days')
               OR roll_date BETWEEN CURRENT_DATE AND CURRENT_DATE + interval '3 days'
            ORDER BY roll_date DESC
            """,
        )

    async def get_upcoming(self, ticker: str, days_ahead: int = 3) -> Optional[dict[str, object]]:
        """Get the next upcoming rollover within N days for a ticker."""
        return await self.fetchrow(
            """
            SELECT * FROM contract_rollovers
            WHERE ticker = $1
              AND roll_date BETWEEN CURRENT_DATE AND CURRENT_DATE + $2 * interval '1 day'
              AND detected_at IS NULL
            ORDER BY roll_date ASC
            LIMIT 1
            """,
            ticker,
            days_ahead,
        )

    async def mark_detected(
        self,
        ticker: str,
        roll_date: date,
        offset: Optional[Decimal] = None,
        notes: Optional[str] = None,
    ) -> Optional[int]:
        """Mark a scheduled rollover as detected by IBKR. Returns the row id."""
        row = await self.fetchrow(
            """
            UPDATE contract_rollovers
            SET detected_at = now(),
                offset_points = COALESCE($3, offset_points),
                notes = COALESCE($4, notes)
            WHERE ticker = $1 AND roll_date = $2
            RETURNING id
            """,
            ticker,
            roll_date,
            offset,
            notes,
        )
        return row["id"] if row else None

    async def dismiss(self, ticker: str, roll_date: date) -> None:
        """Dismiss a rollover (backfill done, all clear)."""
        await self.execute(
            """
            UPDATE contract_rollovers
            SET dismissed_at = now()
            WHERE ticker = $1 AND roll_date = $2
            """,
            ticker,
            roll_date,
        )

    async def update_offset(
        self, ticker: str, roll_date: date, offset: Decimal, notes: Optional[str] = None
    ) -> None:
        """Update the offset for a rollover (computed from price data)."""
        await self.execute(
            """
            UPDATE contract_rollovers
            SET offset_points = $3, notes = COALESCE($4, notes)
            WHERE ticker = $1 AND roll_date = $2
            """,
            ticker,
            roll_date,
            offset,
            notes,
        )

    async def get_roll_schedule(self, ticker: str) -> list[dict[str, object]]:
        """Get all rollovers for a ticker, ordered by date.

        Used by the backtester to compute cumulative offsets for price adjustment
        and to determine blackout dates (roll + expiry).
        """
        return await self.fetch(
            """
            SELECT roll_date, expiration_date, expiry_month, expiry_year, offset_points
            FROM contract_rollovers
            WHERE ticker = $1
            ORDER BY roll_date ASC
            """,
            ticker,
        )

    async def get_cumulative_offset(self, ticker: str, target_date: date) -> float:
        """Compute the cumulative offset from target_date's contract to the current contract.

        Sums all roll offsets that occurred AFTER target_date. This is the amount
        to add to a raw contract price from target_date to bring it into the
        current (latest) contract's price frame.

        Returns 0.0 if target_date is in the current contract period or no offsets available.
        """
        row = await self.fetchrow(
            """
            SELECT COALESCE(SUM(offset_points), 0) as total_offset
            FROM contract_rollovers
            WHERE ticker = $1
              AND roll_date > $2
              AND offset_points IS NOT NULL
            """,
            ticker,
            target_date,
        )
        return float(row["total_offset"]) if row else 0.0

    async def get_nearest_undetected(self, ticker: str) -> Optional[dict[str, object]]:
        """Get the nearest undetected rollover for a ticker (by date proximity to today)."""
        return await self.fetchrow(
            """
            SELECT id, roll_date FROM contract_rollovers
            WHERE ticker = $1 AND detected_at IS NULL
            ORDER BY ABS(EXTRACT(EPOCH FROM (roll_date::timestamp - CURRENT_DATE::timestamp)))
            LIMIT 1
            """,
            ticker,
        )

    async def get_current_roll(self, ticker: str) -> Optional[dict[str, object]]:
        """Get the most recent rollover that has been detected but not dismissed."""
        return await self.fetchrow(
            """
            SELECT * FROM contract_rollovers
            WHERE ticker = $1
              AND detected_at IS NOT NULL
              AND dismissed_at IS NULL
            ORDER BY roll_date DESC
            LIMIT 1
            """,
            ticker,
        )

    async def is_in_rollover_blackout(self, ticker: str) -> bool:
        """Check if we're in the trading blackout window around a rollover.

        Blackout = between EOD the day before roll_date and rollover detection.
        """
        row = await self.fetchrow(
            """
            SELECT EXISTS(
                SELECT 1 FROM contract_rollovers
                WHERE ticker = $1
                  AND roll_date BETWEEN CURRENT_DATE AND CURRENT_DATE + interval '1 day'
                  AND detected_at IS NULL
            ) as in_blackout
            """,
            ticker,
        )
        return bool(row["in_blackout"]) if row else False

    async def find_alert_price_divergence(
        self,
        ticker: str,
        start: date,
        end: date,
        threshold: float,
    ) -> list[dict[str, object]]:
        """Find days where trade alert prices diverge from stored prices."""
        return await self.fetch(
            """
            SELECT DATE(ta.created_at AT TIME ZONE 'America/Los_Angeles') AS alert_date,
                   AVG(ABS(ta.price - p.price)) AS avg_divergence
            FROM trade_alerts ta
            JOIN LATERAL (
                SELECT price FROM prices
                WHERE ticker = $1
                  AND prices.created_at BETWEEN ta.created_at - interval '10 seconds'
                                             AND ta.created_at + interval '10 seconds'
                ORDER BY ABS(EXTRACT(EPOCH FROM (prices.created_at - ta.created_at)))
                LIMIT 1
            ) p ON true
            WHERE ta.ticker = $1
              AND ta.created_at >= $2::date
              AND ta.created_at < ($3::date + interval '1 day')
            GROUP BY alert_date
            HAVING AVG(ABS(ta.price - p.price)) > $4
            ORDER BY alert_date
            """,
            ticker,
            start,
            end,
            threshold,
        )

    async def find_source_price_divergence(
        self,
        ticker: str,
        start: date,
        end: date,
        threshold: float,
    ) -> list[dict[str, object]]:
        """Find days where IBKR and Databento prices diverge."""
        return await self.fetch(
            """
            SELECT DATE(i.created_at AT TIME ZONE 'America/Los_Angeles') AS price_date,
                   AVG(i.price - d.price) AS avg_offset
            FROM prices i
            JOIN prices d ON DATE_TRUNC('minute', i.created_at) = DATE_TRUNC('minute', d.created_at)
                AND d.ticker = $1 AND d.source = 'DATABENTO'
                AND d.created_at >= $2::date
                AND d.created_at < ($3::date + interval '1 day')
            WHERE i.ticker = $1 AND i.source = 'IBKR'
              AND i.created_at >= $2::date
              AND i.created_at < ($3::date + interval '1 day')
            GROUP BY price_date
            HAVING ABS(AVG(i.price - d.price)) > $4
            ORDER BY price_date
            """,
            ticker,
            start,
            end,
            threshold,
        )
