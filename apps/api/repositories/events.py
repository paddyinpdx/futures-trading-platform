"""
Event Repository - Persists events to the database for audit/debugging.
"""

import json
from datetime import datetime
from typing import Any, Optional
from uuid import UUID

import asyncpg

from domain.types import EventRow


class EventRepository:
    """Repository for persisting events to the events table."""

    def __init__(self, db_pool: "asyncpg.Pool[asyncpg.Record]") -> None:
        self.db_pool = db_pool

    async def insert(  # type: ignore[explicit-any]  # Flexible event payload
        self,
        event_type: str,
        payload: dict[str, Any],
        created_at: Optional[datetime] = None,
    ) -> Optional[UUID]:
        """
        Insert an event into the events table.

        Args:
            event_type: Type of event (e.g., "TradeLifecycle", "Error")
            payload: Event data as a dictionary
            created_at: Optional timestamp (for backtesting with historical time).
                        If None, uses database DEFAULT NOW().

        Returns:
            UUID of the inserted event, or None on failure
        """
        try:
            # Convert any non-JSON-serializable types
            serializable_payload = self._make_serializable(payload)

            async with self.db_pool.acquire() as conn:
                if created_at is not None:
                    # Use provided timestamp (for backtesting)
                    row = await conn.fetchrow(
                        """
                        INSERT INTO events (event_type, payload, created_at)
                        VALUES ($1, $2, $3)
                        RETURNING id
                        """,
                        event_type,
                        json.dumps(serializable_payload),
                        created_at,
                    )
                else:
                    # Use database default NOW()
                    row = await conn.fetchrow(
                        """
                        INSERT INTO events (event_type, payload)
                        VALUES ($1, $2)
                        RETURNING id
                        """,
                        event_type,
                        json.dumps(serializable_payload),
                    )
                return row["id"] if row else None
        except asyncpg.PostgresError as e:
            from utils.logger import log_error

            log_error(f"Failed to persist event {event_type}: {e}")
            return None

    def _make_serializable(self, obj: Any) -> Any:  # type: ignore[explicit-any]  # Recursive serializer
        """Convert non-JSON-serializable types to serializable equivalents."""
        if isinstance(obj, dict):
            return {k: self._make_serializable(v) for k, v in obj.items()}
        elif isinstance(obj, list):
            return [self._make_serializable(item) for item in obj]
        elif isinstance(obj, datetime):
            return obj.isoformat()
        elif isinstance(obj, UUID):
            return str(obj)
        elif hasattr(obj, "__dict__"):
            # Handle dataclasses and other objects
            return self._make_serializable(
                {k: v for k, v in obj.__dict__.items() if not k.startswith("_")}
            )
        else:
            return obj

    async def get_recent(
        self, event_type: Optional[str] = None, limit: int = 100
    ) -> list[EventRow]:
        """
        Get recent events, optionally filtered by type.

        Args:
            event_type: Optional filter by event type
            limit: Maximum number of events to return

        Returns:
            List of EventRow records
        """
        async with self.db_pool.acquire() as conn:
            if event_type:
                rows = await conn.fetch(
                    """
                    SELECT id, event_type, payload, created_at
                    FROM events
                    WHERE event_type = $1
                    ORDER BY created_at DESC
                    LIMIT $2
                    """,
                    event_type,
                    limit,
                )
            else:
                rows = await conn.fetch(
                    """
                    SELECT id, event_type, payload, created_at
                    FROM events
                    ORDER BY created_at DESC
                    LIMIT $1
                    """,
                    limit,
                )

            return [
                EventRow(
                    id=row["id"],
                    event_type=row["event_type"],
                    payload=row["payload"],
                    created_at=row["created_at"],
                )
                for row in rows
            ]
