"""
Contract Rollovers Repository

Stores and queries contract rollover detection records.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Optional
from uuid import UUID

from repositories.base import BaseRepository


class ContractRolloverRepository(BaseRepository):
    """Repository for contract_rollovers table."""

    async def insert(
        self,
        ticker: str,
        old_contract: str,
        new_contract: str,
        offset_points: Optional[Decimal] = None,
    ) -> UUID:
        """Insert a new rollover detection record. Returns the new ID."""
        row = await self.fetchrow(
            """
            INSERT INTO contract_rollovers (ticker, old_contract, new_contract, offset_points)
            VALUES ($1, $2, $3, $4)
            RETURNING id
            """,
            ticker,
            old_contract,
            new_contract,
            offset_points,
        )
        assert row is not None
        result: UUID = row["id"]
        return result

    async def get_active(self, ticker: Optional[str] = None) -> list[dict[str, object]]:
        """Get active (undismissed, recent) rollovers.

        Active means: detected within last 3 days and not dismissed.
        """
        if ticker:
            return await self.fetch(
                """
                SELECT * FROM contract_rollovers
                WHERE ticker = $1
                  AND detected_at > now() - interval '3 days'
                  AND dismissed_at IS NULL
                ORDER BY detected_at DESC
                """,
                ticker,
            )
        return await self.fetch(
            """
            SELECT * FROM contract_rollovers
            WHERE detected_at > now() - interval '3 days'
              AND dismissed_at IS NULL
            ORDER BY detected_at DESC
            """,
        )

    async def mark_tv_converged(self, rollover_id: UUID, converged_at: datetime) -> None:
        """Mark a rollover as having TV convergence detected."""
        await self.execute(
            """
            UPDATE contract_rollovers
            SET tv_converged_at = $2
            WHERE id = $1
            """,
            rollover_id,
            converged_at,
        )

    async def dismiss(self, rollover_id: UUID) -> None:
        """Dismiss a rollover (manual or auto-expiry)."""
        await self.execute(
            """
            UPDATE contract_rollovers
            SET dismissed_at = now()
            WHERE id = $1
            """,
            rollover_id,
        )

    async def update_offset(self, rollover_id: UUID, offset_points: Decimal) -> None:
        """Update the offset_points for a rollover (once computed from price data)."""
        await self.execute(
            """
            UPDATE contract_rollovers
            SET offset_points = $2
            WHERE id = $1
            """,
            rollover_id,
            offset_points,
        )

    async def find_alert_price_divergence(
        self,
        ticker: str,
        start: date,
        end: date,
        threshold: float,
    ) -> list[dict[str, object]]:
        """Tier 1: Find days where trade alert prices diverge from stored prices."""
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
        """Tier 2: Find days where IBKR and Databento prices diverge."""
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
