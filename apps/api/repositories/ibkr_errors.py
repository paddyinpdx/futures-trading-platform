"""IBKR Errors Repository.

Append-only log of every `ib.errorEvent` Keryx receives. Each row is one
error from the IBKR API — either order-scoped (rejected modify, code
110/162/200/201, etc.) or session-scoped (connection loss, market data
issues, account constraints).

An append-only log preserves the full sequence of errors per order
(modify retries that fail with different codes, escalating patterns) that
a single-row design (e.g. `last_error_*` columns on `trade_orders_keryx`)
would throw away.

Populated by the `IBKROrdersReconciliationService.errorEvent` handler.
Reads happen during operator audit ("what did IBKR say two days ago")
and during error-driven UI rendering.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Optional, TypedDict, cast
from uuid import UUID

from domain.types import JsonValue

from .base import BaseRepository


class IbkrErrorRow(TypedDict, total=False):
    """Raw database row from ibkr_errors table.

    ``event_class``/``pushed_at``/``dedupe_key`` are populated by writes
    that go through ``services.ibkr_events.record_ibkr_event`` (post-
    migration 146). Pre-146 rows leave all three NULL.
    """

    id: UUID
    occurred_at: datetime
    ibkr_error_code: int
    ibkr_error_message: Optional[str]
    ibkr_order_id: Optional[int]
    trade_orders_keryx_id: Optional[UUID]
    context: Optional[str]
    event_class: Optional[str]
    pushed_at: Optional[datetime]
    dedupe_key: Optional[str]


class IbkrErrorInput(TypedDict, total=False):
    """Input data for appending a new error row.

    ``context`` accepts either a JSON-compatible Python dict (serialized
    internally to JSON) or a pre-serialized JSON string — both shapes
    round-trip through asyncpg's JSONB column without a custom codec.
    """

    ibkr_error_code: int
    ibkr_error_message: Optional[str]
    ibkr_order_id: Optional[int]
    trade_orders_keryx_id: Optional[UUID]
    context: Optional[JsonValue]
    event_class: Optional[str]
    pushed_at: Optional[datetime]
    dedupe_key: Optional[str]


class IbkrErrorRepository(BaseRepository):
    """Repository for the IBKR-errors event log.

    The table is append-only — no UPDATE or DELETE methods. If an error
    needs supplemental context after the fact, log a new row referencing
    the original by id rather than mutating the original.
    """

    async def append(self, data: IbkrErrorInput) -> UUID:
        """Append a new error row. Returns the new row id."""
        ctx = data.get("context")
        context_text = json.dumps(ctx) if isinstance(ctx, (dict, list)) else ctx
        row = await self.fetchrow(
            """
            INSERT INTO ibkr_errors (
                ibkr_error_code, ibkr_error_message,
                ibkr_order_id, trade_orders_keryx_id, context,
                event_class, pushed_at, dedupe_key
            ) VALUES (
                $1, $2, $3, $4, $5::jsonb, $6, $7, $8
            )
            RETURNING id
            """,
            data["ibkr_error_code"],
            data.get("ibkr_error_message"),
            data.get("ibkr_order_id"),
            data.get("trade_orders_keryx_id"),
            context_text,
            data.get("event_class"),
            data.get("pushed_at"),
            data.get("dedupe_key"),
        )
        assert row is not None  # INSERT RETURNING always returns a row
        return cast(UUID, row["id"])

    async def recent_push_for_dedupe_key(self, dedupe_key: str, *, since: datetime) -> bool:
        """Return True if a push was already sent for this key in the window.

        Restart-safe replacement for the in-process dedup sets that the
        stuck-pending poller and the positions reconciler use today —
        survives a process restart because the state lives in
        ``ibkr_errors.pushed_at``. The predicate ignores rows where
        ``pushed_at`` is NULL (the event persisted but no push fired).
        """
        row = await self.fetchrow(
            """
            SELECT 1 FROM ibkr_errors
            WHERE dedupe_key = $1 AND pushed_at IS NOT NULL AND pushed_at > $2
            LIMIT 1
            """,
            dedupe_key,
            since,
        )
        return row is not None

    async def latest_for_keryx_leg(self, trade_orders_keryx_id: UUID) -> Optional[IbkrErrorRow]:
        """Most recent error attributed to a specific Keryx-intent row."""
        row = await self.fetchrow(
            """
            SELECT * FROM ibkr_errors
            WHERE trade_orders_keryx_id = $1
            ORDER BY occurred_at DESC
            LIMIT 1
            """,
            trade_orders_keryx_id,
        )
        if row is None:
            return None
        return cast(IbkrErrorRow, dict(row))

    async def latest_for_ibkr_order(self, ibkr_order_id: int) -> Optional[IbkrErrorRow]:
        """Most recent error attributed to a specific IBKR orderId.

        Use when the keryx-side row hasn't been bound yet (timing race
        during placement) — `ibkr_order_id` is the lookup key from
        `errorEvent.reqId`.
        """
        row = await self.fetchrow(
            """
            SELECT * FROM ibkr_errors
            WHERE ibkr_order_id = $1
            ORDER BY occurred_at DESC
            LIMIT 1
            """,
            ibkr_order_id,
        )
        if row is None:
            return None
        return cast(IbkrErrorRow, dict(row))

    async def history_for_keryx_leg(
        self, trade_orders_keryx_id: UUID, *, limit: int = 50
    ) -> list[IbkrErrorRow]:
        """Full error history for a Keryx-intent row (most recent first).

        Used by audit / UI to show every IBKR complaint a particular leg
        has ever generated. Limit keeps stomp-cases bounded.
        """
        rows = await self.fetch(
            """
            SELECT * FROM ibkr_errors
            WHERE trade_orders_keryx_id = $1
            ORDER BY occurred_at DESC
            LIMIT $2
            """,
            trade_orders_keryx_id,
            limit,
        )
        return [cast(IbkrErrorRow, dict(r)) for r in rows]

    async def recent_session_errors(
        self, *, since: datetime, limit: int = 100
    ) -> list[IbkrErrorRow]:
        """Session-scoped errors (no order attribution) since a given time.

        Used to surface connection-loss / market-data / account-level
        issues that the operator should know about even though they don't
        attach to a specific Keryx order.
        """
        rows = await self.fetch(
            """
            SELECT * FROM ibkr_errors
            WHERE trade_orders_keryx_id IS NULL
              AND occurred_at >= $1
            ORDER BY occurred_at DESC
            LIMIT $2
            """,
            since,
            limit,
        )
        return [cast(IbkrErrorRow, dict(r)) for r in rows]
