"""
Trade Logs Repository - Persists trade lifecycle logs for debugging.
"""

from datetime import datetime
from typing import Optional, cast
from uuid import UUID

import asyncpg

from domain.types import TradeLogRow


class TradeLogRepository:
    """Repository for persisting trade lifecycle logs."""

    def __init__(self, db_pool: "asyncpg.Pool[asyncpg.Record]") -> None:
        self.db_pool = db_pool

    async def insert(
        self,
        trade_id: UUID,
        log: str,
        context_time_at: datetime,
    ) -> Optional[UUID]:
        """
        Insert a trade log entry.

        Args:
            trade_id: ID of the trade
            log: Log message text
            context_time_at: The logical time of the event (may be historical for backtests)

        Returns:
            UUID of the inserted log, or None on failure
        """
        try:
            async with self.db_pool.acquire() as conn:
                row = await conn.fetchrow(
                    """
                    INSERT INTO trade_logs (trade_id, log, context_time_at)
                    VALUES ($1, $2, $3)
                    RETURNING id
                    """,
                    trade_id,
                    log,
                    context_time_at,
                )
                return row["id"] if row else None
        except asyncpg.PostgresError as e:
            from utils.logger import log_error

            log_error(f"Failed to persist trade log for {trade_id}: {e}")
            return None

    async def get_by_trade_id(self, trade_id: UUID) -> list[TradeLogRow]:
        """
        Get all logs for a trade, ordered by context time.

        Args:
            trade_id: ID of the trade

        Returns:
            List of log records ordered by context_time_at
        """
        async with self.db_pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT id, trade_id, log, context_time_at, created_at
                FROM trade_logs
                WHERE trade_id = $1
                ORDER BY context_time_at ASC, created_at ASC
                """,
                trade_id,
            )
            return cast(list[TradeLogRow], [dict(row) for row in rows])

    async def insert_batch(
        self,
        logs: list[tuple[UUID, str, datetime]],
    ) -> int:
        """
        Batch insert multiple trade log entries.

        Args:
            logs: List of (trade_id, log_message, context_time_at) tuples

        Returns:
            Number of inserted rows
        """
        if not logs:
            return 0

        try:
            async with self.db_pool.acquire() as conn:
                await conn.executemany(
                    """
                    INSERT INTO trade_logs (trade_id, log, context_time_at)
                    VALUES ($1, $2, $3)
                    """,
                    logs,
                )
                return len(logs)
        except asyncpg.PostgresError as e:
            from utils.logger import log_error

            log_error(f"Failed to batch insert {len(logs)} trade logs: {e}")
            return 0

    async def delete_by_trade_id(self, trade_id: UUID) -> int:
        """
        Delete all logs for a trade. Used when cleaning up test data.

        Args:
            trade_id: ID of the trade

        Returns:
            Number of deleted rows
        """
        async with self.db_pool.acquire() as conn:
            result = await conn.execute(
                """
                DELETE FROM trade_logs
                WHERE trade_id = $1
                """,
                trade_id,
            )
            # Parse "DELETE N" result
            return int(result.split()[-1]) if result else 0
