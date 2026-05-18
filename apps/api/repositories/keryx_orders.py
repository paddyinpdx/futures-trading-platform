"""keryx_orders — per-leg INTENT.

`keryx_orders` is the **intent** side of the order pair. Each row records
what *Keryx decided to ask IBKR for* on a specific bracket leg. The
companion table `ibkr_orders` is the **broker mirror** — what IBKR
currently has on its book. The two tables look superficially symmetric
(same suffix, same `ibkr_order_id` key) but they are NOT parallel views
of the same object — they carry different writer invariants:

    keryx_orders (this table)  ← Keryx action paths ONLY
                                 (bracket placement, modify, manual edit)
    ibkr_orders                 ← ib_async event handlers + reconciler's
                                 _refresh_broker_mirror

This invariant is load-bearing. The 2026-05-14 trade `884fc701`
incident was triggered by the prior reconciler (`_apply_drift_corrections`)
writing broker state back into intent — flattening Keryx's decision
into broker truth and masking a `transmit=False` bug for weeks. R2
fixed this by repointing the reconciler at the mirror; the rule "**no
ib_async-event-driven code path writes to keryx_orders**" is what
prevents recurrence.

If a future change feels like it wants to write to `keryx_orders`
from inside an event handler, callback, or reconciler tick, that's a
red flag — the right place is almost certainly `ibkr_orders`.

One row per `(bracket_id, order_role)`. Types are co-located here
rather than in `domain/types.py` because they are scoped to this
repository's use cases.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Optional, TypedDict, cast
from uuid import UUID

from domain.types import JsonValue

from .base import BaseRepository


class KeryxOrderRow(TypedDict, total=False):
    """Raw database row from keryx_orders table.

    NOTE on `intended_price`: a single column carries **role-dependent**
    semantics — it's the *aux* price (stop trigger) for STP legs and the
    *limit* price for LMT / MKT-as-limit legs. The broker mirror splits
    these into `ibkr_orders.aux_price` vs `ibkr_orders.limit_price`,
    matching ib_async's `Order.auxPrice` / `lmtPrice`. To read
    `intended_price` correctly, you MUST know `order_role` (or
    `order_type`) — never compare it cross-role.
    """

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
    exit_reason: Optional[str]
    created_at: datetime
    updated_at: datetime


class KeryxOrderInput(TypedDict, total=False):
    """Input data for inserting/updating a Keryx-intent row."""

    trade_id: UUID
    bracket_id: UUID
    order_role: str
    order_type: str
    intended_price: Optional[float]
    intended_quantity: int
    tif: str
    ibkr_order_id: Optional[int]
    exit_reason: Optional[str]


# Valid order_role values mirror the keryx_orders CHECK constraint.
ORDER_ROLES: tuple[str, ...] = ("entry", "stop_loss", "take_profit", "exit")


class KeryxOrdersRepository(BaseRepository):
    """Repository for Keryx-intent order rows.

    The reconciliation flow lives in IBKROrdersReconciliationService;
    this repo only owns CRUD on the intent rows.
    """

    async def insert_leg(self, data: KeryxOrderInput) -> Optional[UUID]:
        """Insert a new intent row for a bracket leg.

        Returns the new row id, or None if the (bracket_id, order_role)
        already exists (ON CONFLICT DO NOTHING — callers fetch the existing
        row separately when they need that path).
        """
        row = await self.fetchrow(
            """
            INSERT INTO keryx_orders (
                trade_id, bracket_id, order_role, order_type,
                intended_price, intended_quantity, tif, ibkr_order_id,
                exit_reason
            ) VALUES (
                $1, $2, $3, $4,
                $5, $6, COALESCE($7, 'GTC'), $8,
                $9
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
            data.get("exit_reason"),
        )
        if row is None:
            return None
        return cast(UUID, row["id"])

    async def get_for_bracket(
        self, bracket_id: UUID, *, order_role: Optional[str] = None
    ) -> list[KeryxOrderRow]:
        """Fetch all intent rows for a bracket, optionally filtered by role."""
        if order_role is not None:
            rows = await self.fetch(
                """
                SELECT * FROM keryx_orders
                WHERE bracket_id = $1 AND order_role = $2
                """,
                bracket_id,
                order_role,
            )
        else:
            rows = await self.fetch(
                """
                SELECT * FROM keryx_orders
                WHERE bracket_id = $1
                ORDER BY order_role
                """,
                bracket_id,
            )
        return [cast(KeryxOrderRow, dict(r)) for r in rows]

    async def get_for_trade(self, trade_id: UUID) -> list[KeryxOrderRow]:
        """Fetch every intent row for a trade across all its brackets."""
        rows = await self.fetch(
            """
            SELECT * FROM keryx_orders
            WHERE trade_id = $1
            ORDER BY bracket_id, order_role
            """,
            trade_id,
        )
        return [cast(KeryxOrderRow, dict(r)) for r in rows]

    async def get_by_ibkr_order_id(self, ibkr_order_id: int) -> Optional[KeryxOrderRow]:
        """Find the Keryx-intent row currently bound to a given IBKR order id."""
        row = await self.fetchrow(
            "SELECT * FROM keryx_orders WHERE ibkr_order_id = $1",
            ibkr_order_id,
        )
        if row is None:
            return None
        return cast(KeryxOrderRow, dict(row))

    async def get_pending_legs(
        self, *, max_age_seconds: Optional[int] = None
    ) -> list[KeryxOrderRow]:
        """Fetch all legs with a pending modify/place in flight.

        If `max_age_seconds` is set, restrict to pending_since values older
        than that threshold — used by the reconciler to detect stuck
        modifies that never received confirmation.
        """
        if max_age_seconds is not None:
            rows = await self.fetch(
                """
                SELECT * FROM keryx_orders
                WHERE pending_since IS NOT NULL
                  AND pending_since < NOW() - make_interval(secs => $1)
                ORDER BY pending_since
                """,
                max_age_seconds,
            )
        else:
            rows = await self.fetch(
                """
                SELECT * FROM keryx_orders
                WHERE pending_since IS NOT NULL
                ORDER BY pending_since
                """,
            )
        return [cast(KeryxOrderRow, dict(r)) for r in rows]

    async def update_intent(
        self,
        leg_id: UUID,
        *,
        intended_price: Optional[float] = None,
        intended_quantity: Optional[int] = None,
        exit_reason: Optional[str] = None,
    ) -> Optional[KeryxOrderRow]:
        """Update the intent fields for an existing leg.

        Returns the updated row, or None if the leg doesn't exist.
        Does NOT touch pending_since/pending_modification — callers that
        need to mark the intent as in-flight should call `mark_pending`
        in the same transaction.

        `exit_reason` UPDATEs only when non-None — used by stop-management
        modifies (tighter_stop / stop_on_tp / stale_trade_be) to retag the
        SL leg's reason atomically with the price change. The column
        survives the pending_modification clear-on-broker-ack, so the fill
        handler reads the post-modify reason.
        """
        if intended_price is None and intended_quantity is None and exit_reason is None:
            raise ValueError(
                "update_intent: must provide intended_price, intended_quantity, or exit_reason"
            )

        row = await self.fetchrow(
            """
            UPDATE keryx_orders
            SET intended_price = COALESCE($2, intended_price),
                intended_quantity = COALESCE($3, intended_quantity),
                exit_reason = COALESCE($4, exit_reason),
                updated_at = NOW()
            WHERE id = $1
            RETURNING *
            """,
            leg_id,
            intended_price,
            intended_quantity,
            exit_reason,
        )
        if row is None:
            return None
        return cast(KeryxOrderRow, dict(row))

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
            UPDATE keryx_orders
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
            UPDATE keryx_orders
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
            UPDATE keryx_orders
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
            UPDATE keryx_orders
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
        LMT placement. In-place modify keeps the same orderId and doesn't
        need to re-bind.
        """
        result = await self.execute(
            """
            UPDATE keryx_orders
            SET ibkr_order_id = $2,
                updated_at = NOW()
            WHERE id = $1
            """,
            leg_id,
            ibkr_order_id,
        )
        return self.parse_row_count(result) > 0
