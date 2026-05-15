"""Keryx Trade Orders Repository.

Keryx-side intent mirror of `trade_orders_ibkr`. One row per
`(bracket_id, order_role)`. Operator-approved structural redesign
2026-05-12 — see `plans/db-schema-audit-2026-05-12.md`.

Conceptual contract: each row is what Keryx WANTS IBKR to do for a
specific bracket leg. The IBKROrdersReconciliationService joins this
table against `trade_orders_ibkr` on `ibkr_order_id` to confirm intent
vs broker state, honoring `pending_since` so in-flight modifies are
never silently rolled back.

Types live in this file rather than `domain/types.py` because they are
scoped to this single repository's use cases; if other modules need
them, move them up.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Optional, TypedDict, cast
from uuid import UUID

from domain.types import JsonValue

from .base import BaseRepository


class TradeOrderKeryxRow(TypedDict, total=False):
    """Raw database row from trade_orders_keryx table."""

    id: UUID
    trade_id: UUID
    bracket_id: UUID
    order_role: str  # 'entry' | 'stop_loss' | 'take_profit' | 'exit'
    order_type: str  # 'MKT' | 'LMT' | 'STP' | 'STP_LMT'
    intended_price: Optional[float]
    intended_quantity: int
    tif: str
    ibkr_order_id: Optional[int]
    pending_since: Optional[datetime]
    pending_modification: Optional[JsonValue]
    last_confirmed_at: Optional[datetime]
    created_at: datetime
    updated_at: datetime


class TradeOrderKeryxInput(TypedDict, total=False):
    """Input data for inserting/updating a Keryx-intent row."""

    trade_id: UUID
    bracket_id: UUID
    order_role: str
    order_type: str
    intended_price: Optional[float]
    intended_quantity: int
    tif: str
    ibkr_order_id: Optional[int]


# Valid order_role values mirror the trade_orders_keryx CHECK constraint.
ORDER_ROLES: tuple[str, ...] = ("entry", "stop_loss", "take_profit", "exit")


class TradeOrderKeryxRepository(BaseRepository):
    """Repository for Keryx-intent order rows.

    The reconciliation flow lives in IBKROrdersReconciliationService;
    this repo only owns CRUD on the intent rows.
    """

    async def insert_leg(self, data: TradeOrderKeryxInput) -> Optional[UUID]:
        """Insert a new intent row for a bracket leg.

        Returns the new row id, or None if the (bracket_id, order_role)
        already exists (ON CONFLICT DO NOTHING — callers fetch the existing
        row separately when they need that path).
        """
        row = await self.fetchrow(
            """
            INSERT INTO trade_orders_keryx (
                trade_id, bracket_id, order_role, order_type,
                intended_price, intended_quantity, tif, ibkr_order_id
            ) VALUES (
                $1, $2, $3, $4,
                $5, $6, COALESCE($7, 'GTC'), $8
            )
            ON CONFLICT (bracket_id, order_role) DO NOTHING
            RETURNING id
            """,
            data["trade_id"],
            data["bracket_id"],
            data["order_role"],
            data["order_type"],
            data.get("intended_price"),
            data["intended_quantity"],
            data.get("tif"),
            data.get("ibkr_order_id"),
        )
        if row is None:
            return None
        return cast(UUID, row["id"])

    async def get_for_bracket(
        self, bracket_id: UUID, *, order_role: Optional[str] = None
    ) -> list[TradeOrderKeryxRow]:
        """Fetch all intent rows for a bracket, optionally filtered by role."""
        if order_role is not None:
            rows = await self.fetch(
                """
                SELECT * FROM trade_orders_keryx
                WHERE bracket_id = $1 AND order_role = $2
                """,
                bracket_id,
                order_role,
            )
        else:
            rows = await self.fetch(
                """
                SELECT * FROM trade_orders_keryx
                WHERE bracket_id = $1
                ORDER BY order_role
                """,
                bracket_id,
            )
        return [cast(TradeOrderKeryxRow, dict(r)) for r in rows]

    async def get_for_trade(self, trade_id: UUID) -> list[TradeOrderKeryxRow]:
        """Fetch every intent row for a trade across all its brackets."""
        rows = await self.fetch(
            """
            SELECT * FROM trade_orders_keryx
            WHERE trade_id = $1
            ORDER BY bracket_id, order_role
            """,
            trade_id,
        )
        return [cast(TradeOrderKeryxRow, dict(r)) for r in rows]

    async def get_by_ibkr_order_id(self, ibkr_order_id: int) -> Optional[TradeOrderKeryxRow]:
        """Find the Keryx-intent row currently bound to a given IBKR order id."""
        row = await self.fetchrow(
            "SELECT * FROM trade_orders_keryx WHERE ibkr_order_id = $1",
            ibkr_order_id,
        )
        if row is None:
            return None
        return cast(TradeOrderKeryxRow, dict(row))

    async def get_drift_candidates(self) -> list[TradeOrderKeryxRow]:
        """Fetch legs eligible for IBKR→Keryx drift correction.

        Returned rows have ``pending_since IS NULL`` (no in-flight modify
        the reconciler must respect) AND ``ibkr_order_id IS NOT NULL`` (a
        live binding exists at the broker to compare against). The
        reconciler then joins broker truth from ``get_open_orders()`` on
        ``ibkr_order_id`` to spot price divergences.
        """
        rows = await self.fetch(
            """
            SELECT * FROM trade_orders_keryx
            WHERE pending_since IS NULL
              AND ibkr_order_id IS NOT NULL
            """,
        )
        return [cast(TradeOrderKeryxRow, dict(r)) for r in rows]

    async def get_pending_legs(
        self, *, max_age_seconds: Optional[int] = None
    ) -> list[TradeOrderKeryxRow]:
        """Fetch all legs with a pending modify/place in flight.

        If `max_age_seconds` is set, restrict to pending_since values older
        than that threshold — used by the reconciler to detect stuck
        modifies that never received confirmation.
        """
        if max_age_seconds is not None:
            rows = await self.fetch(
                """
                SELECT * FROM trade_orders_keryx
                WHERE pending_since IS NOT NULL
                  AND pending_since < NOW() - make_interval(secs => $1)
                ORDER BY pending_since
                """,
                max_age_seconds,
            )
        else:
            rows = await self.fetch(
                """
                SELECT * FROM trade_orders_keryx
                WHERE pending_since IS NOT NULL
                ORDER BY pending_since
                """,
            )
        return [cast(TradeOrderKeryxRow, dict(r)) for r in rows]

    async def update_intent(
        self,
        leg_id: UUID,
        *,
        intended_price: Optional[float] = None,
        intended_quantity: Optional[int] = None,
    ) -> Optional[TradeOrderKeryxRow]:
        """Update the intent fields for an existing leg.

        Returns the updated row, or None if the leg doesn't exist.
        Does NOT touch pending_since/pending_modification — callers that
        need to mark the intent as in-flight should call `mark_pending`
        in the same transaction.
        """
        if intended_price is None and intended_quantity is None:
            raise ValueError("update_intent: must provide intended_price or intended_quantity")

        row = await self.fetchrow(
            """
            UPDATE trade_orders_keryx
            SET intended_price = COALESCE($2, intended_price),
                intended_quantity = COALESCE($3, intended_quantity),
                updated_at = NOW()
            WHERE id = $1
            RETURNING *
            """,
            leg_id,
            intended_price,
            intended_quantity,
        )
        if row is None:
            return None
        return cast(TradeOrderKeryxRow, dict(row))

    async def mark_pending(
        self,
        leg_id: UUID,
        *,
        pending_modification: Optional[JsonValue] = None,
    ) -> bool:
        """Mark a leg as having an in-flight modify/place.

        The reconciler will skip drift checks for this leg until pending
        clears. Use a single SQL UPDATE so concurrent edits on different
        legs don't clobber each other.
        """
        # asyncpg requires a JSON string for jsonb columns; serialize dicts.
        encoded = json.dumps(pending_modification) if pending_modification is not None else None
        result = await self.execute(
            """
            UPDATE trade_orders_keryx
            SET pending_since = NOW(),
                pending_modification = $2::jsonb,
                updated_at = NOW()
            WHERE id = $1
            """,
            leg_id,
            encoded,
        )
        return self.parse_row_count(result) > 0

    async def clear_pending(self, leg_id: UUID) -> bool:
        """Clear the pending flag — called when the broker confirms the
        modify or when a session/reject closes the window."""
        result = await self.execute(
            """
            UPDATE trade_orders_keryx
            SET pending_since = NULL,
                pending_modification = NULL,
                last_confirmed_at = NOW(),
                updated_at = NOW()
            WHERE id = $1
            """,
            leg_id,
        )
        return self.parse_row_count(result) > 0

    async def clear_pending_for_trade(self, trade_id: UUID) -> int:
        """Clear pending_since on every leg of a trade. Returns count cleared.

        Called from the trade-close flow once the trade transitions to
        closed — any leg that was "in flight" is moot since the trade is
        done. Specifically handles the exit MKT leg, which has
        ``intended_price IS NULL`` and so doesn't get cleared by the
        ``_maybe_clear_pending_on_confirmation`` path (that path requires
        a price to match against). Without this sweep, exit-leg
        pending_since persists indefinitely and the reconciler's
        ``_surface_stuck_pending`` keeps alerting >30s after the trade
        is already closed.

        Idempotent — UPDATE WHERE pending_since IS NOT NULL means
        already-cleared legs are no-ops.
        """
        result = await self.execute(
            """
            UPDATE trade_orders_keryx
            SET pending_since = NULL,
                pending_modification = NULL,
                last_confirmed_at = NOW(),
                updated_at = NOW()
            WHERE trade_id = $1
              AND pending_since IS NOT NULL
            """,
            trade_id,
        )
        return self.parse_row_count(result)

    async def confirm_pending_if_matches(
        self, leg_id: UUID, broker_price: float, tolerance: float
    ) -> bool:
        """Atomic clear of pending_since iff broker price is within
        ``tolerance`` of ``intended_price``. Returns True if cleared.

        Ensures pending is only cleared when IBKR actually observed the
        new price — never optimistically. A non-match leaves pending in
        place for the stuck-pending reconciler / next event to act on.
        """
        result = await self.execute(
            """
            UPDATE trade_orders_keryx
            SET pending_since = NULL,
                pending_modification = NULL,
                last_confirmed_at = NOW(),
                updated_at = NOW()
            WHERE id = $1
              AND pending_since IS NOT NULL
              AND intended_price IS NOT NULL
              AND abs(intended_price - $2::numeric) <= $3::numeric
            """,
            leg_id,
            broker_price,
            tolerance,
        )
        return self.parse_row_count(result) > 0

    async def bind_ibkr_order_id(self, leg_id: UUID, ibkr_order_id: int) -> bool:
        """Bind an IBKR orderId to a leg's intent row.

        Called after the broker accepts a new order — e.g., a fresh entry
        LMT placement or a cancel-and-replace. Modify-in-place keeps the
        same orderId and doesn't need to re-bind.
        """
        result = await self.execute(
            """
            UPDATE trade_orders_keryx
            SET ibkr_order_id = $2,
                updated_at = NOW()
            WHERE id = $1
            """,
            leg_id,
            ibkr_order_id,
        )
        return self.parse_row_count(result) > 0
