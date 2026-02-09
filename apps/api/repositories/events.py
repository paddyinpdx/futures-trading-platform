"""
Event Repository - Persists events to the database for audit/debugging.
"""

import hashlib
import json
from datetime import date, datetime
from typing import Any, Optional
from uuid import UUID

import asyncpg

from domain.types import ErrorEventSummary, ErrorPayload, EventRow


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

    def _compute_error_hash(self, payload: ErrorPayload) -> str:
        """
        Compute a hash for error deduplication.

        Hash is based on message + context + severity + error_code + date bucket.
        Same error on the same day = same hash = deduplicated.
        """
        hash_input = "|".join(
            [
                payload.get("message", ""),
                payload.get("context", ""),
                payload.get("severity", ""),
                payload.get("error_code") or "",
                date.today().isoformat(),
            ]
        )
        return hashlib.sha256(hash_input.encode()).hexdigest()[:32]

    async def insert_error(self, payload: ErrorPayload) -> Optional[UUID]:
        """
        Insert or update an error event with deduplication.

        Same error (message + context + severity + error_code) on the same day
        will increment the occurrence_count instead of creating a new row.

        Args:
            payload: Error event data (message, context, severity, error_code, etc.)

        Returns:
            UUID of the inserted/updated event, or None on failure
        """
        try:
            serializable_payload = self._make_serializable(payload)
            error_hash = self._compute_error_hash(payload)

            async with self.db_pool.acquire() as conn:
                row = await conn.fetchrow(
                    """
                    INSERT INTO events (event_type, payload, error_hash, occurrence_count, first_seen_at, created_at)
                    VALUES ('ErrorRaisedEvent', $1, $2, 1, NOW(), NOW())
                    ON CONFLICT (error_hash) WHERE error_hash IS NOT NULL DO UPDATE SET
                        occurrence_count = events.occurrence_count + 1,
                        created_at = NOW(),
                        payload = EXCLUDED.payload
                    RETURNING id
                    """,
                    json.dumps(serializable_payload),
                    error_hash,
                )
                return row["id"] if row else None
        except asyncpg.PostgresError as e:
            from utils.logger import log_error

            log_error(f"Failed to persist error event: {e}")
            return None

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

    async def get_errors(
        self,
        limit: int = 50,
        severity: Optional[str] = None,
        context: Optional[str] = None,
        grouped: bool = True,
    ) -> list[ErrorEventSummary]:
        """
        Get recent error events with filtering options.

        Args:
            limit: Maximum number of errors to return
            severity: Filter by severity ("critical", "error", "warning")
            context: Filter by context (e.g., "trade_monitoring")
            grouped: Ignored (kept for API compatibility). Errors are now deduplicated at insert time.

        Returns:
            List of ErrorEventSummary records with parsed payload.
            Includes 'count' (occurrence_count) and 'first_seen_at' fields.
        """
        async with self.db_pool.acquire() as conn:
            params: list[str | int] = []
            param_count = 0

            # Errors are now deduplicated at insert time via error_hash.
            # Each row represents a unique error with occurrence_count.
            # Filter out dismissed errors (soft delete).
            query = """
                SELECT
                    id,
                    event_type,
                    payload,
                    created_at,
                    COALESCE(occurrence_count, 1) as count,
                    COALESCE(first_seen_at, created_at) as first_seen_at
                FROM events
                WHERE event_type = 'ErrorRaisedEvent'
                  AND dismissed_at IS NULL
            """

            if severity:
                param_count += 1
                query += f" AND payload->>'severity' = ${param_count}"
                params.append(severity)

            if context:
                param_count += 1
                query += f" AND payload->>'context' = ${param_count}"
                params.append(context)

            param_count += 1
            query += f" ORDER BY created_at DESC LIMIT ${param_count}"
            params.append(limit)

            rows = await conn.fetch(query, *params)

            # Parse payload and flatten for easier consumption
            results: list[ErrorEventSummary] = []
            for row in rows:
                record: ErrorEventSummary = {
                    "id": row["id"],
                    "event_type": row["event_type"],
                    "created_at": row["created_at"],
                    "count": row["count"],
                    "first_seen_at": row["first_seen_at"],
                }
                payload = row["payload"]
                if isinstance(payload, str):
                    payload = json.loads(payload)
                if isinstance(payload, dict):
                    if "message" in payload:
                        record["message"] = payload["message"]
                    if "context" in payload:
                        record["context"] = payload["context"]
                    if "severity" in payload:
                        record["severity"] = payload["severity"]
                    if "error_code" in payload:
                        record["error_code"] = payload["error_code"]
                    if "details" in payload:
                        record["details"] = payload["details"]
                    if "traceback" in payload:
                        record["traceback"] = payload["traceback"]
                results.append(record)

            return results

    async def dismiss_error(self, error_id: UUID) -> bool:
        """
        Soft delete an error by setting dismissed_at timestamp.

        Args:
            error_id: UUID of the error event to dismiss

        Returns:
            True if dismissed, False if not found
        """
        async with self.db_pool.acquire() as conn:
            result = await conn.execute(
                """
                UPDATE events
                SET dismissed_at = NOW()
                WHERE id = $1 AND event_type = 'ErrorRaisedEvent' AND dismissed_at IS NULL
                """,
                error_id,
            )
            return str(result) == "UPDATE 1"

    async def dismiss_all_errors(self) -> int:
        """
        Soft delete all error events by setting dismissed_at timestamp.

        Returns:
            Number of errors dismissed
        """
        async with self.db_pool.acquire() as conn:
            result = await conn.execute(
                """
                UPDATE events
                SET dismissed_at = NOW()
                WHERE event_type = 'ErrorRaisedEvent' AND dismissed_at IS NULL
                """
            )
            # Parse "UPDATE N" to get count
            if result.startswith("UPDATE "):
                return int(result.split()[1])
            return 0
