"""ibkr_orders — BROKER MIRROR.

`ibkr_orders` is the **broker mirror** side of the order pair. Each row
records what IBKR currently has on its book for a given orderId
(captured from `openOrderEvent` / `orderStatusEvent`). The companion
table `keryx_orders` is **Keryx-side intent** — what Keryx decided to
ask IBKR for. The two tables look superficially symmetric (same suffix,
same `ibkr_order_id` key) but they are NOT parallel views of the same
object — they carry different writer invariants:

    keryx_orders               ← Keryx action paths ONLY
                                 (bracket placement, modify, manual edit)
    ibkr_orders (this table)   ← ib_async event handlers
                                 (IBKREventService._store_order_event)
                                 + reconciler's _refresh_broker_mirror

This invariant is load-bearing. The 2026-05-14 trade `884fc701`
incident was triggered by the prior reconciler (`_apply_drift_corrections`)
writing broker state back into intent — flattening Keryx's decision
into broker truth and masking a `transmit=False` bug for weeks. R2
fixed this by repointing the reconciler at the mirror; the rule "**no
Keryx action-path writes to ibkr_orders**" is what prevents recurrence.

If a future change feels like it wants to write to `ibkr_orders` from
a router, a service, or a bracket controller, that's a red flag — the
write should land in `keryx_orders` (intent) and the broker mirror
should follow via the event handler. The mirror is downstream.

Captures every IBKR order's full lifecycle (placement, status transitions,
modifications, cancellation, fill). Mirrors `ibkr_executions` but covers
ALL orders, not just the fills subset — so an operator diagnosing an
incident can see cancelled and never-filled orders without leaving Keryx.

IBKR-identifier columns carry the `ibkr_` prefix to make cross-system
linkage obvious at every call site; the Keryx-side FK column is
`keryx_trade_id`.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Optional, TypedDict, cast
from uuid import UUID

from utils.time import session_range_utc

from .base import BaseRepository


class IbkrOrderRow(TypedDict, total=False):
    """Raw database row from ibkr_orders table."""

    id: UUID
    ibkr_perm_id: int
    ibkr_order_id: int
    keryx_trade_id: Optional[UUID]
    ticker: str
    contract_ticker: Optional[str]
    action: str
    order_type: str
    quantity: Decimal
    limit_price: Optional[Decimal]
    aux_price: Optional[Decimal]
    tif: Optional[str]
    ibkr_parent_order_id: Optional[int]
    transmit: Optional[bool]
    outside_rth: Optional[bool]
    client_id: Optional[int]
    status: str
    filled_qty: Decimal
    remaining_qty: Decimal
    avg_fill_price: Optional[Decimal]
    submitted_at: datetime
    last_status_at: datetime
    created_at: Optional[datetime]
    updated_at: Optional[datetime]


class IbkrOrderInput(TypedDict, total=False):
    """Input data for upserting an IBKR order record (full lifecycle row)."""

    ibkr_perm_id: int
    ibkr_order_id: int
    keryx_trade_id: Optional[UUID]
    ticker: str
    contract_ticker: Optional[str]
    action: str
    order_type: str
    quantity: float
    limit_price: Optional[float]
    aux_price: Optional[float]
    tif: Optional[str]
    ibkr_parent_order_id: Optional[int]
    transmit: Optional[bool]
    outside_rth: Optional[bool]
    client_id: Optional[int]
    status: str
    filled_qty: float
    remaining_qty: float
    avg_fill_price: Optional[float]
    submitted_at: datetime
    last_status_at: datetime


class IbkrOrdersRepository(BaseRepository):
    """Repository for IBKR order lifecycle records."""

    async def upsert(self, data: IbkrOrderInput) -> Optional[UUID]:
        """Insert or update an order record by ibkr_perm_id (the IBKR-stable key).

        Idempotent — repeated events for the same order roll forward into the
        same row. Updates on conflict: status, filled_qty, remaining_qty,
        avg_fill_price, last_status_at, plus any param fields the modify path
        might have changed (limit_price, aux_price, quantity).
        """
        row = await self.fetchrow(
            """
            INSERT INTO ibkr_orders (
                ibkr_perm_id, ibkr_order_id, keryx_trade_id, ticker, contract_ticker,
                action, order_type, quantity, limit_price, aux_price,
                tif, ibkr_parent_order_id, transmit, outside_rth,
                client_id, status, filled_qty, remaining_qty, avg_fill_price,
                submitted_at, last_status_at, updated_at
            ) VALUES (
                $1, $2, $3, $4, $5,
                $6, $7, $8, $9, $10,
                $11, $12, $13, $14,
                $15, $16, $17, $18, $19,
                $20, $21, NOW()
            )
            ON CONFLICT (ibkr_perm_id) DO UPDATE SET
                -- Sync-pulled completed orders return ibkr_order_id=0 / client_id=0 for orders
                -- that finished in a prior session. Don't let those zero sentinels clobber
                -- a real value captured earlier from a real-time event.
                ibkr_order_id = COALESCE(NULLIF(EXCLUDED.ibkr_order_id, 0), ibkr_orders.ibkr_order_id),
                keryx_trade_id = COALESCE(EXCLUDED.keryx_trade_id, ibkr_orders.keryx_trade_id),
                client_id = COALESCE(NULLIF(EXCLUDED.client_id, 0), ibkr_orders.client_id),
                quantity = EXCLUDED.quantity,
                limit_price = EXCLUDED.limit_price,
                aux_price = EXCLUDED.aux_price,
                status = EXCLUDED.status,
                filled_qty = EXCLUDED.filled_qty,
                remaining_qty = EXCLUDED.remaining_qty,
                avg_fill_price = EXCLUDED.avg_fill_price,
                last_status_at = EXCLUDED.last_status_at,
                updated_at = NOW()
            RETURNING id
            """,
            data["ibkr_perm_id"],
            data["ibkr_order_id"],
            data.get("keryx_trade_id"),
            data["ticker"],
            data.get("contract_ticker"),
            data["action"],
            data["order_type"],
            data["quantity"],
            data.get("limit_price"),
            data.get("aux_price"),
            data.get("tif"),
            data.get("ibkr_parent_order_id"),
            data.get("transmit"),
            data.get("outside_rth"),
            data.get("client_id"),
            data["status"],
            data["filled_qty"],
            data["remaining_qty"],
            data.get("avg_fill_price"),
            data["submitted_at"],
            data["last_status_at"],
        )
        return row["id"] if row else None

    async def count_non_terminal_for_trade(self, trade_id: UUID) -> int:
        """Count broker orders for a trade in a non-terminal status.

        Used by the pending-edit cancel-and-recreate flow to wait for the
        cancel to propagate from IBKR before reset_pending_for_resubmit
        deletes the bracket. The DELETE in reset_pending_for_resubmit has
        a guard that requires no non-terminal references to the bracket's
        order IDs; without this wait, the DELETE skips because the cancel
        hasn't yet UPSERTed status='Cancelled' into ibkr_orders, and
        the subsequent submit_bracket hits UNIQUE(trade_id, tp_rank).

        Terminal statuses (cancel-confirmed OR filled): Cancelled,
        ApiCancelled, Filled, Inactive, PendingCancel.
        """
        row = await self.fetchrow(
            """
            SELECT COUNT(*) AS n
            FROM ibkr_orders
            WHERE keryx_trade_id = $1
              AND status NOT IN (
                  'Cancelled', 'ApiCancelled', 'Filled', 'Inactive', 'PendingCancel'
              )
            """,
            trade_id,
        )
        return int(row["n"]) if row else 0

    async def get_by_trade_id(self, trade_id: UUID) -> list[IbkrOrderRow]:
        """Get all orders linked to a trade, ordered by submitted_at."""
        rows = await self.fetch(
            """
            SELECT id, ibkr_perm_id, ibkr_order_id, keryx_trade_id, ticker, contract_ticker,
                   action, order_type, quantity, limit_price, aux_price,
                   tif, ibkr_parent_order_id, transmit, outside_rth,
                   client_id, status, filled_qty, remaining_qty, avg_fill_price,
                   submitted_at, last_status_at, created_at, updated_at
            FROM ibkr_orders
            WHERE keryx_trade_id = $1
            ORDER BY submitted_at ASC
            """,
            trade_id,
        )
        return cast(list[IbkrOrderRow], rows)

    async def get_by_order_ids(self, order_ids: list[int]) -> dict[int, IbkrOrderRow]:
        """Return ``{ibkr_order_id: row}`` for each id present in the mirror.

        Read path: the bracket-state derivation falls back to the persisted
        broker mirror when ``IBKRClient.get_order_status`` returns None
        (typical post-reconnect shape — Filled entries are not re-added to
        the in-memory cache by ``reqAllOpenOrders``).
        """
        if not order_ids:
            return {}
        rows = await self.fetch(
            """
            SELECT id, ibkr_perm_id, ibkr_order_id, keryx_trade_id, ticker, contract_ticker,
                   action, order_type, quantity, limit_price, aux_price,
                   tif, ibkr_parent_order_id, transmit, outside_rth,
                   client_id, status, filled_qty, remaining_qty, avg_fill_price,
                   submitted_at, last_status_at, created_at, updated_at
            FROM ibkr_orders
            WHERE ibkr_order_id = ANY($1::bigint[])
            """,
            order_ids,
        )
        return {int(r["ibkr_order_id"]): cast(IbkrOrderRow, r) for r in rows}

    async def get_mirror_refresh_candidates(self) -> list[IbkrOrderRow]:
        """Rows the reconciler should refresh against ``ib.get_open_orders()``.

        Returns mirror rows whose broker order is still live (non-terminal
        status) and has a usable ``ibkr_order_id`` to join broker truth on.
        Terminal rows (Filled, Cancelled, Inactive) are excluded — there's
        no broker price to refresh against.
        """
        rows = await self.fetch(
            """
            SELECT id, ibkr_perm_id, ibkr_order_id, keryx_trade_id, ticker, contract_ticker,
                   action, order_type, quantity, limit_price, aux_price,
                   tif, ibkr_parent_order_id, transmit, outside_rth,
                   client_id, status, filled_qty, remaining_qty, avg_fill_price,
                   submitted_at, last_status_at, created_at, updated_at
            FROM ibkr_orders
            WHERE ibkr_order_id IS NOT NULL
              AND ibkr_order_id > 0
              AND status NOT IN (
                  'Cancelled', 'ApiCancelled', 'Filled', 'Inactive', 'PendingCancel'
              )
            """,
        )
        return cast(list[IbkrOrderRow], rows)

    async def refresh_broker_prices(
        self,
        ibkr_order_id: int,
        *,
        aux_price: Optional[float],
        limit_price: Optional[float],
    ) -> bool:
        """Overwrite the mirror's price fields with broker truth.

        Called by the reconciler when ``ib.get_open_orders()`` reports a
        different ``aux_price`` / ``limit_price`` than the cached mirror.
        Targets the still-live row for ``ibkr_order_id`` (terminal rows are
        intentionally untouched — historical truth, not live state).

        No tolerance check: broker is always authoritative, so the update
        runs unconditionally when this method is called. Returns True iff
        a row was updated.
        """
        result = await self.execute(
            """
            UPDATE ibkr_orders
            SET aux_price = $2,
                limit_price = $3,
                last_status_at = NOW(),
                updated_at = NOW()
            WHERE ibkr_order_id = $1
              AND status NOT IN (
                  'Cancelled', 'ApiCancelled', 'Filled', 'Inactive', 'PendingCancel'
              )
            """,
            ibkr_order_id,
            aux_price,
            limit_price,
        )
        return self.parse_row_count(result) > 0

    async def get_by_date(self, target_date: date) -> list[IbkrOrderRow]:
        """Get all orders submitted within `target_date`'s trading session
        (prev-day 15:00 PT → target_date 15:00 PT), all tickers.

        Uses session-range semantics so the dashboard's `globalDate` — which
        is the next-RTH date during the Sunday-evening / overnight session —
        finds orders submitted during that session. Calendar-PT filtering
        would miss them."""
        start_utc, end_utc = session_range_utc(target_date)
        rows = await self.fetch(
            """
            SELECT id, ibkr_perm_id, ibkr_order_id, keryx_trade_id, ticker, contract_ticker,
                   action, order_type, quantity, limit_price, aux_price,
                   tif, ibkr_parent_order_id, transmit, outside_rth,
                   client_id, status, filled_qty, remaining_qty, avg_fill_price,
                   submitted_at, last_status_at, created_at, updated_at
            FROM ibkr_orders
            WHERE submitted_at >= $1 AND submitted_at < $2
            ORDER BY submitted_at ASC
            """,
            start_utc,
            end_utc,
        )
        return cast(list[IbkrOrderRow], rows)
