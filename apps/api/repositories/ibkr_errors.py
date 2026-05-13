"""IBKR Errors Repository.

Append-only log of every `ib.errorEvent` Keryx receives. Each row is one
error from the IBKR API — either order-scoped (rejected modify, code
110/162/200/201, etc.) or session-scoped (connection loss, market data
issues, account constraints).

Operator-approved structural design 2026-05-12. Replaces the earlier
proposal of `last_error_*` columns on `trade_orders_keryx` — see
`plans/db-schema-audit-2026-05-12.md` cross-cutting §6a. A separate
append-only log preserves the full sequence of errors per order (modify
retries that fail with different codes, escalating patterns) that a
single-row design would throw away.

Populated by the `IBKROrdersReconciliationService.errorEvent` handler.
Reads happen during operator audit ("what did IBKR say two days ago")
and during error-driven UI rendering.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional, TypedDict, cast
from uuid import UUID

from domain.types import JsonValue

from .base import BaseRepository


class IbkrErrorRow(TypedDict, total=False):
    """Raw database row from ibkr_errors table."""

    id: UUID
    occurred_at: datetime
    ibkr_error_code: int
    ibkr_error_message: Optional[str]
    ibkr_order_id: Optional[int]
    trade_orders_keryx_id: Optional[UUID]
    context: Optional[JsonValue]


class IbkrErrorInput(TypedDict, total=False):
    """Input data for appending a new error row."""

    ibkr_error_code: int
    ibkr_error_message: Optional[str]
    ibkr_order_id: Optional[int]
    trade_orders_keryx_id: Optional[UUID]
    context: Optional[JsonValue]


class IbkrErrorRepository(BaseRepository):
    """Repository for the IBKR-errors event log.

    The table is append-only — no UPDATE or DELETE methods. If an error
    needs supplemental context after the fact, log a new row referencing
    the original by id rather than mutating the original.
    """

    async def append(self, data: IbkrErrorInput) -> UUID:
        """Append a new error row. Returns the new row id."""
        row = await self.fetchrow(
            """
            INSERT INTO ibkr_errors (
                ibkr_error_code, ibkr_error_message,
                ibkr_order_id, trade_orders_keryx_id, context
            ) VALUES (
                $1, $2, $3, $4, $5
            )
            RETURNING id
            """,
            data["ibkr_error_code"],
            data.get("ibkr_error_message"),
            data.get("ibkr_order_id"),
            data.get("trade_orders_keryx_id"),
            data.get("context"),
        )
        assert row is not None  # INSERT RETURNING always returns a row
        return cast(UUID, row["id"])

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
