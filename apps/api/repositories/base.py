"""
Base Repository

Provides common functionality for all repositories.
"""

from datetime import date, datetime
from typing import TYPE_CHECKING, Any, List, Optional, Tuple, Union

if TYPE_CHECKING:
    import asyncpg

from utils.ticker import normalize_ticker as _normalize_ticker
from utils.time import session_range_utc

# Type alias for database connection (pool or single connection)
DbConnection = Union["asyncpg.Pool[asyncpg.Record]", "asyncpg.Connection[asyncpg.Record]"]


class BaseRepository:
    """Base class for all repositories."""

    def __init__(self, db: DbConnection) -> None:
        """
        Initialize with a database connection pool.

        Args:
            db: asyncpg connection pool or connection
        """
        self.db = db

    async def fetch(  # type: ignore[explicit-any]  # DB query params are polymorphic
        self, query: str, *args: Any
    ) -> List[dict[str, Any]]:
        """Execute a query and return all rows as dicts."""
        rows = await self.db.fetch(query, *args)
        return [dict(row) for row in rows]

    async def fetchrow(  # type: ignore[explicit-any]  # DB query params are polymorphic
        self, query: str, *args: Any
    ) -> Optional[dict[str, Any]]:
        """Execute a query and return the first row as a dict."""
        row = await self.db.fetchrow(query, *args)
        return dict(row) if row else None

    async def fetchval(  # type: ignore[explicit-any]  # DB returns any scalar type
        self, query: str, *args: Any
    ) -> Any:
        """Execute a query and return a single value (int, str, float, etc.)."""
        return await self.db.fetchval(query, *args)

    async def execute(  # type: ignore[explicit-any]  # DB query params are polymorphic
        self, query: str, *args: Any
    ) -> str:
        """Execute a query without returning results."""
        result = await self.db.execute(query, *args)
        return str(result)

    @staticmethod
    def parse_row_count(result: str, command: str = "UPDATE") -> int:
        """Parse affected row count from asyncpg execute result like 'UPDATE 5' or 'DELETE 3'."""
        if result and result.startswith(command):
            try:
                return int(result.split()[1])
            except (IndexError, ValueError):
                return 0
        return 0

    @staticmethod
    def normalize_ticker(ticker: str) -> str:
        """Strip '!' from ticker for consistent storage."""
        return _normalize_ticker(ticker)

    @staticmethod
    def build_date_range_conditions(
        column: str,
        start_date: Optional[date],
        end_date: Optional[date],
        param_idx: int = 1,
    ) -> Tuple[List[str], List[datetime], int]:
        """
        Build WHERE conditions for date range filtering using session boundaries.

        Uses session_range_utc (3 PM PT to 3 PM PT) instead of calendar-day midnight boundaries.

        Args:
            column: Column name to filter on (e.g., 'created_at' or 'a.created_at')
            start_date: Optional start date (inclusive, session start)
            end_date: Optional end date (inclusive, session end)
            param_idx: Starting parameter index for query placeholders

        Returns:
            Tuple of (conditions list, params list, next param index)

        Example:
            conditions, params, next_idx = self.build_date_range_conditions(
                "created_at", start_date, end_date, param_idx=2
            )
            where_conditions.extend(conditions)
            query_params.extend(params)
        """
        conditions: list[str] = []
        params: list[datetime] = []

        if start_date:
            session_start, _ = session_range_utc(start_date)
            conditions.append(f"{column} >= ${param_idx}")
            params.append(session_start)
            param_idx += 1

        if end_date:
            _, session_end = session_range_utc(end_date)
            conditions.append(f"{column} < ${param_idx}")
            params.append(session_end)
            param_idx += 1

        return conditions, params, param_idx
