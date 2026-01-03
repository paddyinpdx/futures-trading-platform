"""
Base Repository

Provides common functionality for all repositories.
"""

from typing import Any, List, Optional
from uuid import UUID


class BaseRepository:
    """Base class for all repositories."""

    def __init__(self, db):
        """
        Initialize with a database connection pool.

        Args:
            db: asyncpg connection pool or connection
        """
        self.db = db

    async def fetch(self, query: str, *args) -> List[dict]:
        """Execute a query and return all rows as dicts."""
        rows = await self.db.fetch(query, *args)
        return [dict(row) for row in rows]

    async def fetchrow(self, query: str, *args) -> Optional[dict]:
        """Execute a query and return the first row as a dict."""
        row = await self.db.fetchrow(query, *args)
        return dict(row) if row else None

    async def fetchval(self, query: str, *args) -> Any:
        """Execute a query and return a single value."""
        return await self.db.fetchval(query, *args)

    async def execute(self, query: str, *args) -> str:
        """Execute a query without returning results."""
        return await self.db.execute(query, *args)

    @staticmethod
    def normalize_ticker(ticker: str) -> str:
        """Strip '!' from ticker for consistent storage."""
        return ticker.replace("!", "")
