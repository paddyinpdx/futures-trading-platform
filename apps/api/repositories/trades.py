"""
Trade Repository

Handles all database operations for trades (positions).
"""

import json
import traceback
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Dict, List, Literal, Optional, Union, cast
from uuid import UUID, uuid4

import asyncpg

from constants.ibkr import IBKR_TERMINAL_ORDER_STATUSES_SQL
from domain.types import (
    BracketRow,
    ExitSettingsDict,
    PendingOrderSummaryDict,
    PendingTradeUpdateInput,
    TargetDict,
    TradeCloseInput,
    TradeCreateInput,
    TradeExitRow,
    TradePnlRow,
    TradeRow,
    TradeRowWithContext,
)
from .base import BaseRepository
from utils.logger import log_warning

OPEN_STATUSES = ["open"]
CLOSED_STATUSES = ["closed"]
PENDING_STATUSES = ["pending", "pending_approval", "cancelled"]

# =============================================================================
# Backtest Trade Cache — Cache-only in-memory store for backtest mode.
# Reads AND writes served from memory (zero DB round-trips). All trades
# are flushed to DB in a single batch at the end via flush_backtest_trades().
# Enabled by backtest_service before replay, disabled in its finally block.
# =============================================================================
_bt_cache: dict[str, TradeRowWithContext] | None = None  # trade_id -> trade; None = disabled
_bt_exits: dict[str, list[TradeExitRow]] | None = None  # trade_id -> [partial exits]
_bt_cache_generation: int = 0  # Incremented on every cache mutation (for change detection)
_bt_active_count: int = (
    0  # Count of open + pending trades (O(1) check for has_open_or_pending_trades)
)

# Trade statuses where abandon_bracket_entry may resize the row.
# Manual LMT trades are 'pending' until first fill promotes them; the
# sibling-cancel that triggers a resize runs BEFORE that promotion.
_ADJUST_QTY_STATUSES: tuple[str, ...] = ("open", "pending")


def enable_backtest_trade_cache() -> None:
    """Enable the in-memory trade cache for backtest mode."""
    global _bt_cache, _bt_exits, _bt_cache_generation, _bt_active_count
    _bt_cache = {}
    _bt_exits = {}
    _bt_cache_generation = 0
    _bt_active_count = 0


def get_open_trades_from_cache() -> list[TradeRowWithContext]:
    """Get still-open trades from the backtest cache.

    Used to flush peak/drawdown values to DB before disabling the cache.
    Returns empty list if cache is not enabled.
    """
    if _bt_cache is None:
        return []
    return [t for t in _bt_cache.values() if t.get("status") == "open"]


def disable_backtest_trade_cache() -> None:
    """Disable and clear the in-memory trade cache."""
    global _bt_cache, _bt_exits, _bt_cache_generation, _bt_active_count
    _bt_cache = None
    _bt_exits = None
    _bt_cache_generation = 0
    _bt_active_count = 0


async def flush_backtest_trades(db_pool: object) -> int:
    """Batch-write all cached trades and exits to DB.

    Must be called BEFORE disable_backtest_trade_cache().
    Trades are inserted first, then exits (FK constraint: trade_exits.trade_id → trades.id).

    Args:
        db_pool: asyncpg connection pool

    Returns:
        Number of trades flushed
    """
    import json as _json

    if _bt_cache is None:
        return 0

    trades = list(_bt_cache.values())
    if not trades:
        return 0

    # Support both Pool (production) and Connection (tests use bare connection)
    if hasattr(db_pool, "acquire"):
        cm = db_pool.acquire()
    else:
        # Already a connection — wrap in a no-op async context manager
        import contextlib

        @contextlib.asynccontextmanager
        async def _passthrough():
            yield db_pool

        cm = _passthrough()
    async with cm as conn:
        # Batch INSERT trades via COPY protocol (10-50x faster than executemany)
        trade_records = []
        for t in trades:
            es = t.get("exit_settings")
            trade_records.append(
                (
                    t["id"],
                    t.get("ticker"),
                    t.get("trading_account"),
                    t.get("direction"),
                    t.get("entry_price"),
                    t.get("initial_quantity"),
                    t.get("remaining_quantity"),
                    t.get("trade_alert_qualification_id"),
                    t.get("manual", False),
                    _json.dumps(es) if isinstance(es, (dict, list)) else es,
                    t.get("status"),
                    t.get("opened_at"),
                    t.get("backtest_run_id"),
                    t.get("closed_at"),
                    t.get("exit_price"),
                    t.get("pnl_points"),
                    t.get("tighter_stop_triggered", False),
                    t.get("max_drawdown_pts"),
                    t.get("peak_pnl_pts"),
                )
            )

        trade_columns = [
            "id",
            "ticker",
            "trading_account",
            "direction",
            "entry_price",
            "initial_quantity",
            "remaining_quantity",
            "trade_alert_qualification_id",
            "manual",
            "exit_settings",
            "status",
            "opened_at",
            "backtest_run_id",
            "closed_at",
            "exit_price",
            "pnl_points",
            "tighter_stop_triggered",
            "max_drawdown_pts",
            "peak_pnl_pts",
        ]

        await conn.copy_records_to_table(
            "keryx_trades", records=trade_records, columns=trade_columns
        )

        # Batch INSERT exits via COPY protocol
        if _bt_exits:
            exit_records = []
            for exits in _bt_exits.values():
                for e in exits:
                    exit_records.append(
                        (
                            e["id"],
                            e["trade_id"],
                            e["exit_sequence"],
                            e["quantity"],
                            e["exit_price"],
                            e["exit_reason"],
                            e["pnl_points"],
                            e["closed_at"],
                            e.get("level_tvid"),
                        )
                    )

            if exit_records:
                exit_columns = [
                    "id",
                    "trade_id",
                    "exit_sequence",
                    "quantity",
                    "exit_price",
                    "exit_reason",
                    "pnl_points",
                    "closed_at",
                    "level_tvid",
                ]
                await conn.copy_records_to_table(
                    "trade_exits", records=exit_records, columns=exit_columns
                )

    return len(trades)


def _normalize_for_cache(row: TradeRowWithContext) -> TradeRowWithContext:
    """Ensure exit_settings is a dict in cached rows.

    asyncpg may return JSONB as a string depending on how the value was
    passed.  Downstream cache mutations (e.g. activate_tighter_stop)
    assume exit_settings is a dict, so we normalize here.
    """
    es = row.get("exit_settings")
    if isinstance(es, str):
        row["exit_settings"] = json.loads(es)
    return row


def _bump_generation() -> None:
    """Increment cache generation counter (signals cache mutation)."""
    global _bt_cache_generation
    _bt_cache_generation += 1


def has_open_or_pending_trades() -> bool:
    """Check if any open or pending trades exist in the cache.

    O(1) via counter maintained at each cache mutation point.
    Only valid when cache is enabled (backtest mode).
    Returns True if cache is disabled (conservative fallback).
    """
    if _bt_cache is None:
        return True  # Conservative: assume trades exist if cache disabled
    return _bt_active_count > 0


@dataclass
class PartialExitInput:
    """Input for creating a partial exit record.

    ``exit_sequence`` is derived by ``create_partial_exit`` — callers do
    not supply it.
    """

    trade_id: UUID
    quantity: int
    exit_price: float
    exit_reason: str
    pnl_points: float
    closed_at: datetime
    ibkr_exit_order_id: Optional[int] = None
    level_tvid: Optional[str] = None
    closed_by_ref: Optional[str] = None


def _normalize_direction(direction: str) -> str:
    """Normalize direction from bullish/bearish to long/short for storage."""
    if direction == "bullish":
        return "long"
    elif direction == "bearish":
        return "short"
    return direction  # Already 'long' or 'short'


class TradeRepository(BaseRepository):
    """Repository for trade data access."""

    # Unified SELECT for all trade queries (open, closed, pending).
    #
    # The `ibkr_truth` LATERAL aggregates broker fills for IBKR-bound trades.
    # When a trade has linked `ibkr_executions` rows with non-NULL
    # `realized_pnl`, the transformer prefers these over `keryx_trades.pnl_*`
    # — broker P&L is the authoritative number once the operator has seen
    # the trade settle. `realized_pnl` is populated async via
    # CommissionReport (seconds after the fill), so a freshly-closed trade
    # may briefly fall back to intent values until commission lands.
    # The sl_display/tp1/tp2 LATERALs COALESCE the broker mirror (ibkr_orders)
    # over Keryx intent (keryx_orders) so operator IBKR-mobile edits — which
    # land in ibkr_orders only — reach the trade card. The transformer overlays
    # these onto exit_settings.targets[] by tp_rank (i+1). sl_display prefers
    # broker-alive SL legs (a partial close cancels the filled bracket's SL,
    # leaving only the surviving bracket's stop armed — and operator edits hit
    # that live leg) and falls back to oldest only when none are alive. The
    # identical overlay + alive-preference also lives in get_open_trades_by_ticker
    # (the monitoring hot path); keep the two in sync. Repro for the SL drift:
    # prod trade 89194921 (2026-06-03) — the dashboard showed the closed
    # bracket's stale stop while the operator's edit armed the surviving one.
    _TRADE_SELECT = """
        SELECT
            t.*,
            c.qualification_details,
            c.qualification_trace,
            c.trade_skip_reason,
            ta.source as alert_source,
            ta.tv_alert_message,
            ta.alert_tvid,
            ta.zone_tvid,
            ta.metadata as alert_metadata,
            ibkr_truth.ibkr_realized_pnl_dollars,
            ibkr_truth.ibkr_commission_dollars,
            ibkr_truth.ibkr_fill_count,
            ibkr_truth.ibkr_pnl_incomplete,
            sl_display.sl_broker_aux_price,
            sl_display.sl_from_ibkr,
            sl_display.sl_exit_reason,
            tp1.tp_broker_price  AS tp1_broker_price,
            tp1.tp_from_ibkr     AS tp1_from_ibkr,
            tp1.tp_broker_status AS tp1_broker_status,
            tp2.tp_broker_price  AS tp2_broker_price,
            tp2.tp_from_ibkr     AS tp2_from_ibkr,
            tp2.tp_broker_status AS tp2_broker_status
        FROM keryx_trades t
        LEFT JOIN trade_alert_qualifications c ON t.trade_alert_qualification_id = c.id
        LEFT JOIN trade_alerts ta ON c.trade_alert_id = ta.id
        LEFT JOIN LATERAL (
            SELECT
                SUM(ie.realized_pnl) AS ibkr_realized_pnl_dollars,
                SUM(ie.commission) AS ibkr_commission_dollars,
                COUNT(*) AS ibkr_fill_count,
                -- A closing fill with no commission means its CommissionReport
                -- never arrived — and the realized_pnl riding on it is lost, so
                -- the broker-truth SUM understates P&L. Flag it so
                -- get_trade_pnl_dollars falls back to points math. Entry-side
                -- drops don't bias realized (entries realize nothing), so only
                -- the closing side counts. See prod trade cc593d7c (2026-06-04).
                bool_or(
                    ie.side = CASE
                        WHEN t.direction IN ('short', 'bearish') THEN 'BOT'
                        ELSE 'SLD'
                    END
                    AND (ie.commission IS NULL OR ie.commission = 0)
                ) AS ibkr_pnl_incomplete
            FROM ibkr_executions ie
            WHERE ie.keryx_trade_id = t.id
        ) ibkr_truth ON true
        LEFT JOIN LATERAL (
            SELECT
                COALESCE(io.aux_price, ko.intended_price) AS sl_broker_aux_price,
                (io.aux_price IS NOT NULL
                 AND io.aux_price IS DISTINCT FROM ko.intended_price) AS sl_from_ibkr,
                ko.exit_reason AS sl_exit_reason
            FROM keryx_orders ko
            LEFT JOIN ibkr_orders io ON io.ibkr_order_id = ko.ibkr_order_id
            WHERE ko.trade_id = t.id AND ko.order_role = 'stop_loss'
            ORDER BY
                CASE
                    WHEN io.status IN (
                        'Submitted', 'PreSubmitted',
                        'PendingSubmit', 'ApiPending'
                    ) THEN 0
                    ELSE 1
                END,
                ko.created_at ASC
            LIMIT 1
        ) sl_display ON true
        LEFT JOIN LATERAL (
            SELECT
                COALESCE(io.limit_price, ko.intended_price) AS tp_broker_price,
                (io.limit_price IS NOT NULL
                 AND io.limit_price IS DISTINCT FROM ko.intended_price) AS tp_from_ibkr,
                io.status AS tp_broker_status
            FROM keryx_brackets b
            JOIN keryx_orders ko ON ko.bracket_id = b.id AND ko.order_role = 'take_profit'
            LEFT JOIN ibkr_orders io ON io.ibkr_order_id = ko.ibkr_order_id
            WHERE b.trade_id = t.id AND b.tp_rank = 1
            LIMIT 1
        ) tp1 ON true
        LEFT JOIN LATERAL (
            SELECT
                COALESCE(io.limit_price, ko.intended_price) AS tp_broker_price,
                (io.limit_price IS NOT NULL
                 AND io.limit_price IS DISTINCT FROM ko.intended_price) AS tp_from_ibkr,
                io.status AS tp_broker_status
            FROM keryx_brackets b
            JOIN keryx_orders ko ON ko.bracket_id = b.id AND ko.order_role = 'take_profit'
            LEFT JOIN ibkr_orders io ON io.ibkr_order_id = ko.ibkr_order_id
            WHERE b.trade_id = t.id AND b.tp_rank = 2
            LIMIT 1
        ) tp2 ON true
    """

    # --- Parameterized fetch methods (replace combinatorial explosion) ---

    # Sentinel to distinguish "backtest_run_id not passed" from "backtest_run_id=None (IS NULL)"
    _UNSET: object = object()

    async def get_trades(
        self,
        statuses: list[str],
        backtest_run_id: Union[UUID, None, object] = _UNSET,
        day_start: Optional[datetime] = None,
        day_end: Optional[datetime] = None,
        date_field: Literal["opened_at", "closed_at"] = "opened_at",
    ) -> List[TradeRowWithContext]:
        """Unified trade query with optional backtest and date filtering.

        Args:
            statuses: Filter by trade status (e.g. ["closed"], ["open"]).
            backtest_run_id: UUID filters to that run, None filters to IS NULL,
                             _UNSET (default) applies no backtest filter.
            day_start: Optional start of date window.
            day_end: Optional end of date window.
            date_field: Column for date filtering ("opened_at" or "closed_at").
        """
        # --- Backtest cache fast path ---
        if _bt_cache is not None and isinstance(backtest_run_id, UUID):
            run_id_str = str(backtest_run_id)
            results = []
            for t in _bt_cache.values():
                if t.get("status") not in statuses:
                    continue
                if str(t.get("backtest_run_id")) != run_id_str:
                    continue
                if day_start and day_end:
                    date_val = t.get(date_field)
                    if date_val is None or date_val < day_start or date_val >= day_end:
                        continue
                results.append(t)
            results.sort(key=lambda x: x.get("opened_at", datetime.min))
            return results

        # --- Build dynamic SQL ---
        conditions = ["t.status = ANY($1)"]
        params: list[object] = [statuses]
        idx = 2

        if isinstance(backtest_run_id, UUID):
            conditions.append(f"t.backtest_run_id = ${idx}")
            params.append(backtest_run_id)
            idx += 1
        elif backtest_run_id is None:
            conditions.append("t.backtest_run_id IS NULL")
        # else: _UNSET → no backtest filter

        date_col = f"t.{date_field}"
        if day_start and day_end:
            conditions.append(f"{date_col} >= ${idx}")
            params.append(day_start)
            idx += 1
            conditions.append(f"{date_col} < ${idx}")
            params.append(day_end)
            idx += 1
        elif day_start:
            conditions.append(f"{date_col} >= ${idx}")
            params.append(day_start)
            idx += 1

        where = " AND ".join(conditions)
        query = f"""
            {self._TRADE_SELECT}
            WHERE {where}
            ORDER BY t.opened_at ASC
        """
        return cast(
            List[TradeRowWithContext],
            await self.fetch(query, *params),
        )

    async def get_trades_by_run(
        self,
        statuses: list[str],
        run_id: UUID,
        day_start: Optional[datetime] = None,
        day_end: Optional[datetime] = None,
        date_field: Literal["opened_at", "closed_at"] = "opened_at",
    ) -> List[TradeRowWithContext]:
        """Get trades from a specific backtest run. Thin wrapper around get_trades()."""
        return await self.get_trades(
            statuses,
            backtest_run_id=run_id,
            day_start=day_start,
            day_end=day_end,
            date_field=date_field,
        )

    async def get_non_backtest_trades(
        self,
        statuses: list[str],
        day_start: Optional[datetime] = None,
        day_end: Optional[datetime] = None,
        date_field: Literal["opened_at", "closed_at"] = "opened_at",
    ) -> List[TradeRowWithContext]:
        """Get live/sim trades (no backtest_run_id). Thin wrapper around get_trades()."""
        return await self.get_trades(
            statuses,
            backtest_run_id=None,
            day_start=day_start,
            day_end=day_end,
            date_field=date_field,
        )

    async def get_stuck_closing_trades(
        self,
        older_than_seconds: int = 60,
    ) -> List[TradeRowWithContext]:
        """Get non-backtest trades stuck in 'closing' status for longer than threshold.

        The "when did closing start?" timestamp lives on the keryx_orders
        exit-leg row (`pending_since`); we join through that table for the
        earliest active exit leg.
        """
        query = f"""
            {self._TRADE_SELECT}
            JOIN LATERAL (
                SELECT MIN(pending_since) AS started_at
                FROM keryx_orders
                WHERE trade_id = t.id
                  AND order_role = 'exit'
                  AND pending_since IS NOT NULL
            ) ex ON true
            WHERE t.status = 'closing'
              AND t.backtest_run_id IS NULL
              AND ex.started_at IS NOT NULL
              AND ex.started_at < NOW() - make_interval(secs => $1)
            ORDER BY ex.started_at ASC
        """
        return cast(
            List[TradeRowWithContext],
            await self.fetch(query, float(older_than_seconds)),
        )

    async def get_flat_closing_trades(
        self,
        older_than_seconds: int = 60,
    ) -> List[TradeRow]:
        """Non-backtest trades wedged in 'closing' that are already flat and
        fully booked: ``remaining_quantity = 0`` and ``trade_exits`` covering
        ``initial_quantity``.

        Unlike ``get_stuck_closing_trades`` — which keys off the
        ``order_role='exit'`` leg's ``pending_since`` and therefore only sees
        Path-3 Keryx-initiated MKT closes — this finds bracket-native stop-out /
        TP-fill closes that have NO exit leg. Those reach 'closing' with every
        slice booked in ``trade_exits`` but can never satisfy
        ``get_stuck_closing_trades``, so the recovery loop was blind to them
        (the 4606d3cc / 44e232b2 / 51ede57c / 59ab6f11 class, 2026-05-30).

        Age is anchored on the latest exit fill's ``closed_at`` (these trades
        have no exit-leg ``pending_since`` to key off).
        """
        query = """
            SELECT t.* FROM keryx_trades t
            JOIN LATERAL (
                SELECT MAX(closed_at) AS last_exit_at,
                       COALESCE(SUM(quantity), 0) AS qty_closed
                FROM trade_exits
                WHERE trade_id = t.id
            ) ex ON true
            WHERE t.status = 'closing'
              AND t.remaining_quantity = 0
              AND t.backtest_run_id IS NULL
              AND ex.last_exit_at IS NOT NULL
              AND ex.qty_closed >= t.initial_quantity
              AND ex.last_exit_at < NOW() - make_interval(secs => $1)
            ORDER BY ex.last_exit_at ASC
        """
        return cast(
            List[TradeRow],
            await self.fetch(query, float(older_than_seconds)),
        )

    async def get_trade_by_id(self, trade_id: UUID) -> Optional[TradeRow]:
        """
        Get a trade by ID.

        Args:
            trade_id: The trade UUID

        Returns:
            Trade row or None if not found
        """
        if _bt_cache is not None:
            cached = _bt_cache.get(str(trade_id))
            if cached is not None:
                return cached
            # Fall through to DB on cache miss

        query = "SELECT * FROM keryx_trades WHERE id = $1"
        row = await self.fetchrow(query, trade_id)
        return cast(TradeRow, row) if row else None

    async def get_trade_by_id_with_context(self, trade_id: UUID) -> Optional[TradeRowWithContext]:
        """Like get_trade_by_id, but returns the full _TRADE_SELECT shape —
        qualification/alert joins plus the SL/TP broker-overlay LATERALs.
        Used by _broadcast_trade_settings_changed so the live push to the
        dashboard carries broker mirror prices (operator IBKR-mobile edits)
        rather than at-creation intent.
        """
        query = f"{self._TRADE_SELECT} WHERE t.id = $1"
        row = await self.fetchrow(query, trade_id)
        return cast(TradeRowWithContext, row) if row else None

    async def find_by_order_id(self, ibkr_order_id: int) -> Optional[TradeRow]:
        """Find a trade by IBKR order ID via per-bracket order IDs in
        `keryx_brackets` (entry/stop/tp legs) or Keryx-issued exit orders
        in `keryx_orders` (order_role='exit').

        Args:
            ibkr_order_id: IBKR order ID

        Returns:
            Trade row or None if not found
        """
        # opened_at DESC is the primary ordering so a fill for a freshly-assigned
        # IBKR orderId can't be mis-matched to an old trade that happened to hold
        # the same orderId in a prior TWS session. Status is the tiebreaker in
        # the rare same-session case. 'cancelled' is included because the close
        # fill can arrive after the trade transitions to cancelled.
        row = await self.fetchrow(
            """
            SELECT t.* FROM keryx_trades t
            WHERE t.id IN (
                SELECT trade_id FROM keryx_orders
                WHERE ibkr_order_id = $1
            )
            AND t.status IN ('open', 'closing', 'pending', 'closed', 'cancelled')
            ORDER BY t.opened_at DESC,
                     CASE t.status
                         WHEN 'open' THEN 0
                         WHEN 'closing' THEN 1
                         WHEN 'pending' THEN 2
                         WHEN 'closed' THEN 3
                         WHEN 'cancelled' THEN 4
                     END
            LIMIT 1
            """,
            ibkr_order_id,
        )
        return cast(TradeRow, row) if row else None

    async def trade_has_brackets(self, trade_id: UUID) -> bool:
        """True if any bracket exists for this trade with a placed parent orderId."""
        row = await self.fetchrow(
            """
            SELECT 1
            FROM keryx_brackets b
            JOIN keryx_orders ko ON ko.bracket_id = b.id AND ko.order_role = 'entry'
            WHERE b.trade_id = $1
              AND ko.ibkr_order_id IS NOT NULL
            LIMIT 1
            """,
            trade_id,
        )
        return row is not None

    # ------------------------------------------------------------------
    # keryx_brackets CRUD (parallel-native-brackets redesign)
    # ------------------------------------------------------------------

    async def create_brackets_for_trade(
        self,
        trade_id: UUID,
        slots: list[tuple[int, int]],
    ) -> list[BracketRow]:
        """Insert N bracket rows for a trade. Returns the inserted rows.

        Args:
            trade_id: parent trade UUID.
            slots: list of (tp_rank, quantity) pairs. tp_rank is 1-based
                (1 or 2 under the current 2-TP invariant). One row per pair.
        """
        if not slots:
            raise ValueError("create_brackets_for_trade: slots must be non-empty")

        rows: list[BracketRow] = []
        for tp_rank, quantity in slots:
            if quantity <= 0:
                raise ValueError(
                    f"create_brackets_for_trade: tp_rank={tp_rank} "
                    f"has non-positive quantity={quantity}"
                )
            row = await self.fetchrow(
                """
                INSERT INTO keryx_brackets (trade_id, tp_rank, quantity)
                VALUES ($1, $2, $3)
                RETURNING id, trade_id, tp_rank, quantity, created_at, updated_at,
                          NULL::bigint AS ibkr_entry_order_id,
                          NULL::bigint AS ibkr_stop_order_id,
                          NULL::bigint AS ibkr_tp_order_id
                """,
                trade_id,
                tp_rank,
                quantity,
            )
            if row is None:
                raise RuntimeError(
                    f"create_brackets_for_trade: insert returned no row for "
                    f"trade_id={trade_id}, tp_rank={tp_rank}"
                )
            rows.append(cast(BracketRow, row))
        return rows

    # BracketRow's three ibkr_(entry|stop|tp)_order_id fields are derived
    # from keryx_orders(bracket_id, order_role) — never SELECT b.* directly,
    # those denorm columns no longer exist.
    _BRACKET_SELECT = """
        SELECT b.id, b.trade_id, b.tp_rank, b.quantity, b.created_at, b.updated_at,
               b.entry_abandoned_at,
               oe.ibkr_order_id AS ibkr_entry_order_id,
               os.ibkr_order_id AS ibkr_stop_order_id,
               ot.ibkr_order_id AS ibkr_tp_order_id
        FROM keryx_brackets b
        LEFT JOIN keryx_orders oe ON oe.bracket_id = b.id AND oe.order_role = 'entry'
        LEFT JOIN keryx_orders os ON os.bracket_id = b.id AND os.order_role = 'stop_loss'
        LEFT JOIN keryx_orders ot ON ot.bracket_id = b.id AND ot.order_role = 'take_profit'
    """

    async def get_brackets_for_trade(self, trade_id: UUID) -> list[BracketRow]:
        """All brackets for a trade, ordered by tp_rank."""
        results = await self.fetch(
            f"""
            {self._BRACKET_SELECT}
            WHERE b.trade_id = $1
            ORDER BY b.tp_rank
            """,
            trade_id,
        )
        return [cast(BracketRow, r) for r in results]

    async def get_bracket_by_id(self, bracket_id: UUID) -> Optional[BracketRow]:
        row = await self.fetchrow(
            f"{self._BRACKET_SELECT} WHERE b.id = $1",
            bracket_id,
        )
        return cast(BracketRow, row) if row else None

    async def find_bracket_by_order_id(self, ibkr_order_id: int) -> Optional[BracketRow]:
        """Locate the bracket whose parent / stop / TP matches `ibkr_order_id`.

        Used by the execution service to figure out which leg of which
        bracket a fill belongs to. Returns None if no bracket holds it.

        ORDER BY ``opened_at DESC`` mirrors ``find_by_order_id``: TWS
        recycles orderIds across sessions, and closed brackets retain
        their old order-id columns. Without the ordering, a fresh fill
        on a reused orderId can match a stale bracket from a prior trade
        — observed on 2026-05-08 when trade aac28ad7's `on_entry_fill`
        failed because the stale match's `trade_id` didn't agree with
        the resolved trade.
        """
        row = await self.fetchrow(
            f"""
            {self._BRACKET_SELECT}
            JOIN keryx_trades t ON t.id = b.trade_id
            WHERE $1 IN (oe.ibkr_order_id, os.ibkr_order_id, ot.ibkr_order_id)
            ORDER BY t.opened_at DESC,
                     CASE t.status
                         WHEN 'open' THEN 0
                         WHEN 'closing' THEN 1
                         WHEN 'pending' THEN 2
                         WHEN 'closed' THEN 3
                         ELSE 4
                     END
            LIMIT 1
            """,
            ibkr_order_id,
        )
        return cast(BracketRow, row) if row else None

    async def set_closing(self, trade_id: UUID) -> None:
        """Transition a trade to 'closing' status.

        The "when did closing start?" timestamp lives on the keryx_orders
        exit-leg row (`pending_since`); the close-trigger reason lives on
        the persistent `exit_reason` column. Callers insert the exit leg
        via `KeryxOrdersRepository.insert_leg` + `mark_pending` in the
        same transaction as this status flip.
        """
        await self.execute(
            """
            UPDATE keryx_trades
            SET status = 'closing'
            WHERE id = $1
            """,
            trade_id,
        )

    async def closure_ready(self, trade_id: UUID) -> bool:
        """Return True iff every bracket leg of the trade is terminal at IBKR.

        A leg counts as terminal when EITHER its `ibkr_orders` mirror shows a
        terminal status, OR a full execution covering its intended quantity has
        landed in `ibkr_executions`. The execution fallback matters because
        IBKR can drop a fill's terminal `Filled` orderStatus event (the mirror
        sticks at PreSubmitted) while still delivering the execDetails — the
        2026-06-25 trade 33120060 / 2026-06-18 beee1aa5 wedge, where the
        position was flat at the broker but the stuck mirror made this check
        veto finalize forever. cumQty is the broker's running fill total, so
        `MAX(cum_qty) >= intended_quantity` means the order is genuinely done;
        a partial fill (cumQty < intended) is not rescued, preserving
        multi-contract safety.

        A `keryx_orders` row with `ibkr_order_id IS NULL` (intent recorded
        pre-broker-ack) joins to no mirror row and no executions — `COALESCE`
        substitutes a sentinel that's not in the terminal set, so the check
        correctly fails during the placement window.

        Returns False when the trade has no bracket-role `keryx_orders` rows
        (`bool_and` over an empty set is NULL). Callers should not invoke
        this on cancelled-before-placement trades; those flow through a
        different path.
        """
        result = await self.fetchval(
            f"""
            SELECT bool_and(
                COALESCE(io.status, 'NoBrokerOrder') = ANY({IBKR_TERMINAL_ORDER_STATUSES_SQL})
                OR (
                    ko.ibkr_order_id IS NOT NULL
                    AND ex.filled_qty >= ko.intended_quantity
                )
            )
            FROM keryx_orders ko
            LEFT JOIN ibkr_orders io
                ON io.ibkr_order_id = ko.ibkr_order_id
            LEFT JOIN LATERAL (
                SELECT COALESCE(MAX(cum_qty), 0) AS filled_qty
                FROM ibkr_executions
                WHERE ibkr_order_id = ko.ibkr_order_id
            ) ex ON true
            WHERE ko.trade_id = $1
              AND ko.order_role IN ('entry', 'stop_loss', 'take_profit', 'exit')
            """,
            trade_id,
        )
        return bool(result) if result is not None else False

    async def revert_closing(self, trade_id: UUID) -> None:
        """Revert a trade from 'closing' back to 'open' (exit order failed).

        Caller is responsible for clearing the matching keryx_orders
        exit-leg row (or marking it terminal) in the same transaction.
        """
        await self.execute(
            """
            UPDATE keryx_trades
            SET status = 'open'
            WHERE id = $1 AND status = 'closing'
            """,
            trade_id,
        )

    async def get_closing_trades(self, ticker: str) -> List[TradeRow]:
        """Get trades in 'closing' state for a given ticker (non-backtest only).

        Ordered by the earliest active exit leg's pending_since (the new
        equivalent of the dropped trades.ibkr_closing_initiated_at).
        """
        rows = await self.fetch(
            """
            SELECT t.* FROM keryx_trades t
            LEFT JOIN LATERAL (
                SELECT MIN(pending_since) AS started_at
                FROM keryx_orders
                WHERE trade_id = t.id
                  AND order_role = 'exit'
                  AND pending_since IS NOT NULL
            ) ex ON true
            WHERE t.status = 'closing'
              AND t.ticker = $1
              AND t.backtest_run_id IS NULL
            ORDER BY ex.started_at ASC NULLS LAST
            """,
            ticker,
        )
        return [cast(TradeRow, dict(r)) for r in rows]

    async def get_aggregate_position_by_ticker(self) -> Dict[str, int]:
        """Sum remaining_quantity by ticker for open+closing non-backtest trades (signed by direction)."""
        rows = await self.fetch(
            """
            SELECT ticker, direction, SUM(remaining_quantity)::int AS total_qty
            FROM keryx_trades
            WHERE status IN ('open', 'closing')
              AND backtest_run_id IS NULL
            GROUP BY ticker, direction
            """,
        )
        result: Dict[str, int] = {}
        for row in rows:
            ticker = row["ticker"]
            qty = row["total_qty"] or 0
            if row["direction"] == "short":
                qty = -qty
            result[ticker] = result.get(ticker, 0) + qty
        return result

    async def has_recent_trade_from_sources(
        self,
        *,
        ticker: str,
        direction: str,
        sources: List[str],
        opened_after: datetime,
        backtest_run_id: Optional[UUID],
    ) -> bool:
        """True if a same-direction trade whose origin alert is in `sources`
        opened at/after `opened_after`. Drives the HTFMR source-dedup gate.

        `keryx_trades` has no `source` column — the alert source is reached
        via JOIN through trade_alert_qualifications → trade_alerts. Scoped to
        `backtest_run_id` (NULL for live) so live/BT and BT/BT pools don't
        dedup against each other.
        """
        if backtest_run_id is None:
            row = await self.fetchrow(
                """
                SELECT 1
                FROM keryx_trades t
                JOIN trade_alert_qualifications q ON q.id = t.trade_alert_qualification_id
                JOIN trade_alerts a ON a.id = q.trade_alert_id
                WHERE a.source = ANY($1)
                  AND t.ticker = $2
                  AND t.direction = $3
                  AND t.opened_at IS NOT NULL
                  AND t.opened_at >= $4
                  AND t.backtest_run_id IS NULL
                LIMIT 1
                """,
                sources,
                ticker,
                direction,
                opened_after,
            )
        else:
            row = await self.fetchrow(
                """
                SELECT 1
                FROM keryx_trades t
                JOIN trade_alert_qualifications q ON q.id = t.trade_alert_qualification_id
                JOIN trade_alerts a ON a.id = q.trade_alert_id
                WHERE a.source = ANY($1)
                  AND t.ticker = $2
                  AND t.direction = $3
                  AND t.opened_at IS NOT NULL
                  AND t.opened_at >= $4
                  AND t.backtest_run_id = $5
                LIMIT 1
                """,
                sources,
                ticker,
                direction,
                opened_after,
                backtest_run_id,
            )
        return row is not None

    async def get_pending_trades(
        self, today_start: Optional[datetime] = None
    ) -> List[TradeRowWithContext]:
        """Get pending limit orders with qualification context, including cancelled ones.

        limit_price comes from the entry leg of keryx_orders.

        Args:
            today_start: If provided, only returns pending trades created on or after this time.
                        Used by dashboard to show only current day's pending orders.
        """
        pending_filter = """
            t.status IN ('pending', 'pending_approval', 'cancelled')
            AND t.backtest_run_id IS NULL
        """
        # LEFT JOIN keryx_orders on the entry leg to surface limit_price
        # for pending LMT trades that have a placed-or-intended entry order.
        entry_join = """
            LEFT JOIN LATERAL (
                SELECT intended_price AS limit_price
                FROM keryx_orders
                WHERE trade_id = t.id AND order_role = 'entry'
                LIMIT 1
            ) tok ON true
        """
        if today_start:
            query = f"""
                SELECT
                    t.*,
                    tok.limit_price,
                    c.qualification_details,
                    c.qualification_trace,
                    ta.source as alert_source,
                    ta.tv_alert_message,
                    ta.alert_tvid,
                    ta.zone_tvid
                FROM keryx_trades t
                LEFT JOIN trade_alert_qualifications c ON t.trade_alert_qualification_id = c.id
                LEFT JOIN trade_alerts ta ON c.trade_alert_id = ta.id
                {entry_join}
                WHERE {pending_filter} AND t.opened_at >= $1
                ORDER BY t.opened_at ASC
            """
            return cast(List[TradeRowWithContext], await self.fetch(query, today_start))
        else:
            query = f"""
                SELECT
                    t.*,
                    tok.limit_price,
                    c.qualification_details,
                    c.qualification_trace,
                    ta.source as alert_source,
                    ta.tv_alert_message,
                    ta.alert_tvid,
                    ta.zone_tvid
                FROM keryx_trades t
                LEFT JOIN trade_alert_qualifications c ON t.trade_alert_qualification_id = c.id
                LEFT JOIN trade_alerts ta ON c.trade_alert_id = ta.id
                {entry_join}
                WHERE {pending_filter}
                ORDER BY t.opened_at ASC
            """
            return cast(List[TradeRowWithContext], await self.fetch(query))

    async def get_closed_trades_by_date_range(
        self, start_date: datetime, end_date: datetime
    ) -> List[TradeRowWithContext]:
        """
        Get closed trades within a date range with confidence data.

        Args:
            start_date: Start of range (timezone-aware)
            end_date: End of range (timezone-aware)

        Returns:
            List of closed trade dicts
        """
        query = f"""
            {self._TRADE_SELECT}
            WHERE t.status = 'closed'
            AND t.opened_at >= $1
            AND t.opened_at <= $2
            ORDER BY t.opened_at ASC
        """
        return cast(List[TradeRowWithContext], await self.fetch(query, start_date, end_date))

    async def get_today_closed_pnl(self, today_start: datetime) -> list[TradePnlRow]:
        """
        Get P&L for all REAL closed trades today (excludes backtest trades).

        This is used for the header P&L which should always show real trading
        results, not backtest results.

        Args:
            today_start: Start of today (timezone-aware datetime)

        Returns:
            List of TradePnlRow with pnl_points, ticker, initial_quantity
        """
        query = """
            SELECT pnl_points, ticker, initial_quantity
            FROM keryx_trades
            WHERE status = 'closed'
            AND closed_at >= $1
            AND backtest_run_id IS NULL
        """
        return cast(list[TradePnlRow], await self.fetch(query, today_start))

    async def get_daily_realized_pnl(
        self,
        today_start: datetime,
        backtest_run_id: Optional[UUID] = None,
        opened_after: Optional[datetime] = None,
    ) -> float:
        """
        Get total realized P&L for closed trades since today_start.

        Used by daily loss circuit breaker to determine if loss limit is exceeded.

        In backtest mode (cache enabled), iterates cache to avoid DB round-trip.

        Args:
            today_start: Start of trading day (timezone-aware datetime)
            backtest_run_id: If provided, filter to this backtest run
            opened_after: If provided, only count trades opened on or after this time.
                Excludes carryover trades from previous days whose P&L would
                artificially buffer the daily loss calculation.

        Returns:
            Sum of pnl_dollars for closed trades (negative = losses), 0.0 if none
        """
        from utils.instruments import get_trade_pnl_dollars

        if _bt_cache is not None:
            total = 0.0
            for t in _bt_cache.values():
                if t.get("status") != "closed":
                    continue
                closed_at = t.get("closed_at")
                if closed_at is None or closed_at < today_start:
                    continue
                if backtest_run_id and t.get("backtest_run_id") != backtest_run_id:
                    continue
                if opened_after:
                    opened_at = t.get("opened_at")
                    if opened_at is None or opened_at < opened_after:
                        continue
                total += get_trade_pnl_dollars(t)
            return total

        # Live mode: fetch with the ibkr_truth LATERAL so get_trade_pnl_dollars
        # prefers broker truth over intent when available. The circuit breaker
        # reads this number, so a phantom keryx_trades.pnl_points (B1) doesn't
        # flow into the trip decision.
        truth_join = """
            LEFT JOIN LATERAL (
                SELECT SUM(ie.realized_pnl) AS ibkr_realized_pnl_dollars,
                       COUNT(*) AS ibkr_fill_count,
                       bool_or(
                           ie.side = CASE
                               WHEN t.direction IN ('short', 'bearish') THEN 'BOT'
                               ELSE 'SLD'
                           END
                           AND (ie.commission IS NULL OR ie.commission = 0)
                       ) AS ibkr_pnl_incomplete
                FROM ibkr_executions ie
                WHERE ie.keryx_trade_id = t.id
            ) ibkr_truth ON true
        """
        select_cols = """
            t.pnl_points, t.ticker, t.initial_quantity,
            ibkr_truth.ibkr_realized_pnl_dollars,
            ibkr_truth.ibkr_fill_count,
            ibkr_truth.ibkr_pnl_incomplete
        """
        opened_filter = "AND t.opened_at >= $3" if opened_after else ""
        if backtest_run_id:
            query = f"""
                SELECT {select_cols}
                FROM keryx_trades t
                {truth_join}
                WHERE t.status = 'closed'
                AND t.closed_at >= $1
                AND t.backtest_run_id = $2
                {opened_filter}
            """
            params: list[object] = [today_start, backtest_run_id]
            if opened_after:
                params.append(opened_after)
            rows = await self.fetch(query, *params)
        else:
            opened_filter_live = "AND t.opened_at >= $2" if opened_after else ""
            query = f"""
                SELECT {select_cols}
                FROM keryx_trades t
                {truth_join}
                WHERE t.status = 'closed'
                AND t.closed_at >= $1
                AND t.backtest_run_id IS NULL
                {opened_filter_live}
            """
            params = [today_start]
            if opened_after:
                params.append(opened_after)
            rows = await self.fetch(query, *params)
        return sum(get_trade_pnl_dollars(r) for r in rows)

    async def get_daily_combined_pnl(
        self,
        today_start: datetime,
        open_trades: list[TradeRowWithContext],
        current_price: float,
        ticker: str,
        realized_pnl: float,
    ) -> float:
        """
        Calculate total daily P&L = realized + unrealized (open trades) + partial exit P&L.

        Takes open trades as a parameter (caller already has them) to avoid redundant queries.
        The realized component is provided by the caller (who handles effective state logic).

        Args:
            today_start: Start of trading day
            open_trades: List of open trade dicts (already fetched by caller)
            current_price: Current market price
            ticker: Ticker for contract multiplier lookup
            realized_pnl: Pre-computed realized P&L (caller handles effective state)

        Returns:
            Combined P&L in dollars (negative = losses)
        """
        from utils.instruments import get_contract_multiplier

        multiplier = get_contract_multiplier(ticker)
        total = realized_pnl

        for trade in open_trades:
            entry_price = float(trade["entry_price"])
            direction = trade.get("direction", "long")
            remaining_qty = trade.get("remaining_quantity", trade.get("initial_quantity", 1))

            # Unrealized P&L for remaining quantity
            if direction == "long":
                unrealized_points = current_price - entry_price
            else:
                unrealized_points = entry_price - current_price

            unrealized_dollars = unrealized_points * multiplier * remaining_qty
            total += unrealized_dollars

            # Add partial exit P&L (already realized from partial closes on this trade)
            partial_pnl = await self.get_partial_exits_pnl(trade["id"], multiplier)
            total += partial_pnl

        return total

    async def cancel_trade(
        self,
        trade_id: UUID,
        status: str = "cancelled",
        closed_at: Optional[datetime] = None,
    ) -> str:
        """Cancel a pending trade.

        The only valid status value here is 'cancelled' — 'expired' and
        'invalidated' have been folded into it. The kwarg remains for callers
        that haven't been updated yet and is normalized below.

        Args:
            trade_id: The trade UUID
            status: Cancellation status (must be 'cancelled')
            closed_at: Override for closed_at timestamp (used in backtesting for simulation time).
                       If None, uses NOW().

        Returns:
            Command result string (e.g., 'UPDATE 1')
        """
        if status not in ("cancelled",):
            status = "cancelled"
        # Backtest fast path: update cache only, skip DB UPDATE
        if _bt_cache is not None:
            cached = _bt_cache.get(str(trade_id))
            if cached:
                old_status = cached.get("status")
                cached["status"] = status
                if closed_at is not None:
                    cached["closed_at"] = closed_at
                # Decrement counter if transitioning from active status
                if old_status in ("open", "pending"):
                    global _bt_active_count
                    _bt_active_count -= 1
                _bump_generation()
            return "UPDATE 1"

        # Live path. Cancelling a trade currently 'open' or 'closing' is
        # anomalous — normal cancels target unfilled 'pending'/
        # 'pending_approval' entries. Such a silent transition orphaned trade
        # beee1aa5 on 2026-06-18 (a filled, 'closing' trade whose exit fill had
        # not yet finalized was flipped to 'cancelled' with no trace, leaving
        # the stuck-closing reconciler blind to it). Log loudly with the caller
        # stack so any recurrence is self-diagnosing. We log, not block:
        # recover_on_startup legitimately cancels 'closing' trades whose
        # brackets are all terminal-cancelled.
        prev_status = await self.fetchval("SELECT status FROM keryx_trades WHERE id = $1", trade_id)
        if closed_at is not None:
            query = """
                UPDATE keryx_trades
                SET status = $2, closed_at = $3
                WHERE id = $1
            """
            result = await self.execute(query, trade_id, status, closed_at)
        else:
            query = """
                UPDATE keryx_trades
                SET status = $2, closed_at = NOW()
                WHERE id = $1
            """
            result = await self.execute(query, trade_id, status)
        if prev_status in ("open", "closing"):
            stack = "".join(traceback.format_stack(limit=8)[:-1])
            log_warning(
                f"cancel_trade: trade {trade_id} cancelled from status="
                f"{prev_status} — unexpected for a filled/closing trade "
                f"(the 2026-06-18 beee1aa5 orphan shape). Caller stack:\n{stack}"
            )
        return result

    async def update_trade_targets(
        self, trade_id: UUID, targets: list[TargetDict]
    ) -> Optional[TradeRow]:
        """
        Replace the targets[] list in exit_settings JSONB.

        Preserves auto-resolved targets and replaces manual ones.
        Targets should already be sorted by points ascending.

        Args:
            trade_id: The trade UUID
            targets: Complete targets list (auto + manual, sorted)

        Returns:
            Updated trade row
        """
        query = """
            UPDATE keryx_trades
            SET exit_settings = jsonb_set(
                COALESCE(exit_settings, '{}'),
                '{targets}',
                $1::jsonb
            )
            WHERE id = $2
            RETURNING *
        """
        row = await self.fetchrow(query, json.dumps(targets), trade_id)
        return cast(TradeRow, row) if row else None

    async def update_trade_stop_price(
        self,
        trade_id: UUID,
        stop_price: float,
        stop_level: Optional[str] = None,
        stop_tvid: Optional[str] = None,
    ) -> Optional[TradeRow]:
        """
        Update a trade's stop_loss.price and optional level/tvid in exit_settings JSONB.

        Does NOT reset tighter_stop_triggered — if tighter stop already fired
        and the trade is still in profit past the trigger threshold, resetting
        would cause tighter stop to immediately re-trigger and overwrite the
        manual stop on the next price tick.

        Args:
            trade_id: The trade UUID
            stop_price: Absolute stop loss price
            stop_level: Optional level/zone name (e.g., 'D21EMA')
            stop_tvid: Optional zone TVID for FVG boundary stops

        Returns:
            Updated trade row
        """
        if stop_level:
            if stop_tvid:
                query = """
                    UPDATE keryx_trades
                    SET exit_settings = jsonb_set(
                        jsonb_set(
                            jsonb_set(
                                jsonb_set(
                                    COALESCE(exit_settings, '{}'),
                                    '{stop_loss}',
                                    COALESCE(exit_settings->'stop_loss', '{}')
                                ),
                                '{stop_loss,price}',
                                to_jsonb($1::numeric)
                            ),
                            '{stop_loss,level}',
                            to_jsonb($3::text)
                        ),
                        '{stop_loss,tvid}',
                        to_jsonb($4::text)
                    )
                    WHERE id = $2
                    RETURNING *
                """
                row = await self.fetchrow(query, stop_price, trade_id, stop_level, stop_tvid)
            else:
                query = """
                    UPDATE keryx_trades
                    SET exit_settings = jsonb_set(
                        jsonb_set(
                            jsonb_set(
                                COALESCE(exit_settings, '{}'),
                                '{stop_loss}',
                                COALESCE(exit_settings->'stop_loss', '{}') - 'tvid'
                            ),
                            '{stop_loss,price}',
                            to_jsonb($1::numeric)
                        ),
                        '{stop_loss,level}',
                        to_jsonb($3::text)
                    )
                    WHERE id = $2
                    RETURNING *
                """
                row = await self.fetchrow(query, stop_price, trade_id, stop_level)
        else:
            query = """
                UPDATE keryx_trades
                SET exit_settings = jsonb_set(
                    jsonb_set(
                        COALESCE(exit_settings, '{}'),
                        '{stop_loss}',
                        COALESCE(exit_settings->'stop_loss', '{}') - 'level' - 'tvid'
                    ),
                    '{stop_loss,price}',
                    to_jsonb($1::numeric)
                )
                WHERE id = $2
                RETURNING *
            """
            row = await self.fetchrow(query, stop_price, trade_id)
        return cast(TradeRow, row) if row else None

    async def activate_pending_approval_to_pending(self, trade_id: UUID) -> Optional[TradeRow]:
        """Atomic operator-approval transition: pending_approval → pending.

        CAS-guarded on status='pending_approval'. Returns None if the trade is
        not in pending_approval (already approved, cancelled, etc.).
        """
        if _bt_cache is not None:
            cached = _bt_cache.get(str(trade_id))
            if cached is None or cached.get("status") != "pending_approval":
                return None
            cached["status"] = "pending"
            _bump_generation()
            return cast(TradeRow, cached)

        query = """
            UPDATE keryx_trades
            SET status = 'pending'
            WHERE id = $1 AND status = 'pending_approval'
            RETURNING *
        """
        row = await self.fetchrow(query, trade_id)
        return cast(TradeRow, row) if row else None

    async def revert_pending_to_pending_approval(self, trade_id: UUID) -> Optional[TradeRow]:
        """Roll back a failed approval: pending → pending_approval.

        Used when broker submission fails after the operator has approved —
        we want to leave the trade visible in pending_approval so the
        operator can retry, not silently cancel their intent.

        CAS-guarded on status='pending'. Returns None if the trade has
        already moved past pending (e.g. fill happened before we noticed).
        """
        if _bt_cache is not None:
            cached = _bt_cache.get(str(trade_id))
            if cached is None or cached.get("status") != "pending":
                return None
            cached["status"] = "pending_approval"
            _bump_generation()
            return cast(TradeRow, cached)

        query = """
            UPDATE keryx_trades
            SET status = 'pending_approval'
            WHERE id = $1 AND status = 'pending'
            RETURNING *
        """
        row = await self.fetchrow(query, trade_id)
        return cast(TradeRow, row) if row else None

    async def update_pending_approval_entry_price(
        self, trade_id: UUID, entry_price: Decimal
    ) -> Optional[TradeRow]:
        """Update entry_price on a pending_approval trade.

        Used by the approval-edit flow where the operator adjusts the
        proposed limit price before approving. CAS-guarded on
        status='pending_approval' so we cannot mutate the entry price of a
        trade that has already been submitted to the broker.
        """
        if _bt_cache is not None:
            cached = _bt_cache.get(str(trade_id))
            if cached is None or cached.get("status") != "pending_approval":
                return None
            cached["entry_price"] = entry_price
            _bump_generation()
            return cast(TradeRow, cached)

        query = """
            UPDATE keryx_trades
            SET entry_price = $2
            WHERE id = $1 AND status = 'pending_approval'
            RETURNING *
        """
        row = await self.fetchrow(query, trade_id, entry_price)
        return cast(TradeRow, row) if row else None

    async def activate_pending_to_open(self, trade_id: UUID) -> Optional[TradeRow]:
        """Atomic entry-fill transition: status pending → open.

        The awaiting_entry → open substep is derived from ibkr_orders
        fill events (see `bracket_state_derivation`), so the trade row only
        carries the status flip.

        CAS-guarded on status='pending'. Returns None if the trade is
        not pending (already promoted, cancelled, etc.).
        """
        if _bt_cache is not None:
            cached = _bt_cache.get(str(trade_id))
            if cached is None or cached.get("status") != "pending":
                return None
            cached["status"] = "open"
            _bump_generation()
            return cast(TradeRow, cached)

        query = """
            UPDATE keryx_trades
            SET status = 'open'
            WHERE id = $1 AND status = 'pending'
            RETURNING *
        """
        row = await self.fetchrow(query, trade_id)
        return cast(TradeRow, row) if row else None

    async def reset_pending_for_resubmit(self, trade_id: UUID) -> Optional[TradeRow]:
        """Atomic reset for the edit cancel-and-recreate flow.

        Re-flips the trade to status='pending' and deletes its keryx_brackets
        rows so the next submit_bracket doesn't collide on
        UNIQUE (trade_id, tp_rank). Per-bracket order intent on
        keryx_orders cascades on the brackets delete (FK ON DELETE
        CASCADE). A bracket is wipe-able iff every one of its broker-side
        legs is either never-placed (order_id IS NULL) or terminal at the
        broker (Cancelled / Filled / Inactive in ibkr_orders). Callers
        (the router's edit-trade flow) must cancel non-terminal legs at IBKR
        first via request_close.

        CAS-guarded on status IN ('pending','cancelled'). Returns None
        if the CAS didn't match.
        """
        if _bt_cache is not None:
            cached = _bt_cache.get(str(trade_id))
            if cached is None or cached.get("status") not in ("cancelled", "pending"):
                return None
            cached["status"] = "pending"
            _bump_generation()
            return cast(TradeRow, cached)

        query = """
            WITH reset AS (
                UPDATE keryx_trades
                SET status = 'pending'
                WHERE id = $1 AND status IN ('cancelled', 'pending')
                RETURNING *
            ),
            cleanup AS (
                DELETE FROM keryx_brackets b
                WHERE trade_id IN (SELECT id FROM reset)
                  AND NOT EXISTS (
                      SELECT 1
                      FROM keryx_orders ko
                      JOIN ibkr_orders o ON o.ibkr_order_id = ko.ibkr_order_id
                      WHERE ko.bracket_id = b.id
                        AND o.status NOT IN (
                            'Cancelled', 'ApiCancelled', 'Filled', 'Inactive', 'PendingCancel'
                        )
                  )
            )
            SELECT * FROM reset
        """
        row = await self.fetchrow(query, trade_id)
        return cast(TradeRow, row) if row else None

    async def get_trades_by_status(
        self, statuses: list[str], trading_account: Optional[str] = None
    ) -> List[TradeRow]:
        """Fetch trades whose status is in the provided list.

        Used by BracketController.recover_on_startup to find trades in
        transient lifecycle states (pending / closing) that need
        reconciliation. Per-bracket transient states (modifying, degraded)
        are derived from keryx_orders + ibkr_errors and queried
        separately.
        """
        if not statuses:
            return []
        if trading_account:
            query = """
                SELECT * FROM keryx_trades
                WHERE status = ANY($1) AND trading_account = $2
                ORDER BY opened_at ASC
            """
            rows = await self.fetch(query, statuses, trading_account)
        else:
            query = """
                SELECT * FROM keryx_trades
                WHERE status = ANY($1)
                ORDER BY opened_at ASC
            """
            rows = await self.fetch(query, statuses)
        return [cast(TradeRow, r) for r in rows]

    async def update_entry_price(
        self,
        trade_id: UUID,
        new_entry_price: float,
    ) -> Optional[TradeRow]:
        """
        Update trade entry price after broker fill price reconciliation.

        Called when the actual IBKR fill price differs from the alert-derived
        entry price originally stored at trade creation time.

        Args:
            trade_id: The trade UUID
            new_entry_price: Actual fill price from IBKR

        Returns:
            Updated trade row, or None if not found
        """
        row = await self.fetchrow(
            "UPDATE keryx_trades SET entry_price = $1 WHERE id = $2 RETURNING *",
            Decimal(str(new_entry_price)),
            trade_id,
        )
        return cast(TradeRow, row) if row else None

    async def adjust_for_rollover(
        self,
        trade_id: UUID,
        new_entry_price: Decimal,
        exit_settings_json: str | None,
    ) -> None:
        """Adjust a trade's entry price and exit settings for a contract rollover."""
        await self.execute(
            """
            UPDATE keryx_trades
            SET entry_price = $2, exit_settings = $3::jsonb
            WHERE id = $1
            """,
            trade_id,
            new_entry_price,
            exit_settings_json,
        )

    async def reconcile_exit_price(
        self,
        trade_id: UUID,
        new_exit_price: float,
    ) -> Optional[TradeRow]:
        """
        Reconcile trade exit price and pnl_points after broker fill.

        Called when the actual IBKR fill price differs from the theoretical
        exit price. Updates the last trade_exits row, recalculates aggregate
        pnl_points across all exits, and updates the trades row.

        Args:
            trade_id: The trade UUID
            new_exit_price: Actual fill price from IBKR

        Returns:
            Updated trade row, or None if not found/not closed
        """
        from utils.instruments import get_contract_multiplier

        # Fetch the trade to get direction, entry_price, ticker, initial_quantity
        trade = await self.fetchrow(
            "SELECT id, direction, entry_price, ticker, initial_quantity "
            "FROM keryx_trades WHERE id = $1 AND status = 'closed'",
            trade_id,
        )
        if not trade:
            return None

        direction = trade["direction"]
        entry_price = float(trade["entry_price"])
        ticker = trade["ticker"]
        initial_quantity = int(trade["initial_quantity"])
        multiplier = get_contract_multiplier(ticker)

        # Recalculate pnl_points for the final exit
        if direction in ("long", "bullish"):
            new_exit_pnl_points = new_exit_price - entry_price
        else:
            new_exit_pnl_points = entry_price - new_exit_price

        # Update the last trade_exits row (highest exit_sequence) with new price/pnl
        await self.execute(
            """
            UPDATE trade_exits SET exit_price = $1, pnl_points = $2
            WHERE id = (
                SELECT id FROM trade_exits
                WHERE trade_id = $3
                ORDER BY exit_sequence DESC
                LIMIT 1
            )
            """,
            Decimal(str(new_exit_price)),
            Decimal(str(round(new_exit_pnl_points, 2))),
            trade_id,
        )

        # Recalculate aggregate pnl_dollars from all exits
        total_pnl_dollars = await self.fetchval(
            "SELECT COALESCE(SUM(pnl_points * $2 * quantity), 0) "
            "FROM trade_exits WHERE trade_id = $1",
            trade_id,
            multiplier,
        )

        # Derive weighted pnl_points for the trade
        divisor = multiplier * initial_quantity
        pnl_points_value = float(total_pnl_dollars) / divisor if divisor else 0.0

        # Update both exit_price and pnl_points on the trade
        row = await self.fetchrow(
            "UPDATE keryx_trades SET exit_price = $1, pnl_points = $2 "
            "WHERE id = $3 AND status = 'closed' RETURNING *",
            Decimal(str(new_exit_price)),
            Decimal(str(round(pnl_points_value, 2))),
            trade_id,
        )
        return cast(TradeRow, row) if row else None

    async def reconcile_latest_partial_exit(
        self,
        trade_id: UUID,
        new_exit_price: float,
    ) -> Optional[Decimal]:
        """
        Reconcile the latest partial exit row with the actual IBKR fill price.

        Called when a partial close fill arrives for a still-open trade. Updates
        the highest-sequence trade_exits row with the new price and recalculated
        P&L points.

        Args:
            trade_id: The trade UUID
            new_exit_price: Actual fill price from IBKR

        Returns:
            The old exit price (for slippage logging), or None if no exit found
        """
        # Fetch trade direction + entry_price
        trade = await self.fetchrow(
            "SELECT direction, entry_price FROM keryx_trades WHERE id = $1",
            trade_id,
        )
        if not trade:
            return None

        direction = trade["direction"]
        entry_price = float(trade["entry_price"])

        # Recalculate pnl_points for the new fill price
        if direction in ("long", "bullish"):
            new_pnl_points = new_exit_price - entry_price
        else:
            new_pnl_points = entry_price - new_exit_price

        # Fetch old price from the latest partial exit
        old_row = await self.fetchrow(
            "SELECT id, exit_price FROM trade_exits "
            "WHERE trade_id = $1 ORDER BY exit_sequence DESC LIMIT 1",
            trade_id,
        )
        if not old_row:
            return None

        old_price = old_row["exit_price"]

        # Update with actual fill price and recalculated P&L
        await self.execute(
            "UPDATE trade_exits SET exit_price = $1, pnl_points = $2 WHERE id = $3",
            Decimal(str(new_exit_price)),
            Decimal(str(round(new_pnl_points, 2))),
            old_row["id"],
        )

        return cast(Decimal, old_price)

    async def reconcile_exit_by_order_id(
        self,
        trade_id: UUID,
        ibkr_order_id: int,
        new_exit_price: float,
    ) -> Optional[Decimal]:
        """
        Reconcile a trade_exits row matching a specific ibkr_exit_order_id.

        Falls back to latest row if no row matches the order_id.

        Args:
            trade_id: The trade UUID
            ibkr_order_id: IBKR order ID
            new_exit_price: Actual VWAP fill price from IBKR

        Returns:
            The old exit price (for slippage logging), or None if no exit found
        """
        trade = await self.fetchrow(
            "SELECT direction, entry_price FROM keryx_trades WHERE id = $1",
            trade_id,
        )
        if not trade:
            return None

        direction = trade["direction"]
        entry_price = float(trade["entry_price"])

        if direction in ("long", "bullish"):
            new_pnl_points = new_exit_price - entry_price
        else:
            new_pnl_points = entry_price - new_exit_price

        old_row = await self.fetchrow(
            "SELECT id, exit_price FROM trade_exits WHERE trade_id = $1 AND ibkr_exit_order_id = $2",
            trade_id,
            ibkr_order_id,
        )
        if not old_row:
            old_row = await self.fetchrow(
                "SELECT id, exit_price FROM trade_exits "
                "WHERE trade_id = $1 ORDER BY exit_sequence DESC LIMIT 1",
                trade_id,
            )
        if not old_row:
            return None

        old_price = old_row["exit_price"]
        await self.execute(
            "UPDATE trade_exits SET exit_price = $1, pnl_points = $2 WHERE id = $3",
            Decimal(str(new_exit_price)),
            Decimal(str(round(new_pnl_points, 2))),
            old_row["id"],
        )
        return cast(Decimal, old_price)

    async def recalculate_trade_pnl(self, trade_id: UUID) -> Optional[TradeRow]:
        """
        Recalculate trades.pnl_points and exit_price from all trade_exits rows.

        Called after exit fill reconciliation to ensure the aggregate trade P&L
        matches the sum of all individual exit legs.

        Returns:
            Updated trade row, or None if not found
        """
        from utils.instruments import get_contract_multiplier

        trade = await self.fetchrow(
            "SELECT id, ticker, initial_quantity, status FROM keryx_trades WHERE id = $1",
            trade_id,
        )
        if not trade:
            return None

        multiplier = get_contract_multiplier(trade["ticker"])
        initial_qty = int(trade["initial_quantity"])

        # Weighted average exit price across all exits
        avg_exit = await self.fetchval(
            "SELECT SUM(exit_price * quantity) / NULLIF(SUM(quantity), 0) "
            "FROM trade_exits WHERE trade_id = $1",
            trade_id,
        )

        # Total pnl_dollars from all exits
        total_pnl_dollars = await self.fetchval(
            "SELECT COALESCE(SUM(pnl_points * $2 * quantity), 0) "
            "FROM trade_exits WHERE trade_id = $1",
            trade_id,
            multiplier,
        )

        divisor = multiplier * initial_qty
        pnl_points_value = float(total_pnl_dollars) / divisor if divisor else 0.0

        row = await self.fetchrow(
            "UPDATE keryx_trades SET exit_price = $1, pnl_points = $2 WHERE id = $3 RETURNING *",
            Decimal(str(round(float(avg_exit), 2))) if avg_exit else None,
            Decimal(str(round(pnl_points_value, 2))),
            trade_id,
        )
        return cast(TradeRow, row) if row else None

    async def set_exit_order_id(self, exit_id: UUID, ibkr_order_id: int) -> None:
        """Set the IBKR ibkr_exit_order_id on a trade_exits row."""
        await self.execute(
            "UPDATE trade_exits SET ibkr_exit_order_id = $2 WHERE id = $1",
            exit_id,
            ibkr_order_id,
        )

    # =========================================================================
    # Trade Monitoring Updates (moved from TradeManager)
    # =========================================================================

    async def get_open_trades_by_ticker(
        self,
        ticker: Optional[str] = None,
        backtest_run_id: Optional[UUID] = None,
        today_start: Optional[datetime] = None,
    ) -> List[TradeRowWithContext]:
        """
        Get open trades with optional ticker and backtest run filter.

        Args:
            ticker: Optional ticker filter
            backtest_run_id: If None, returns only non-backtest trades (backtest_run_id IS NULL).
                             If set, returns only trades matching that backtest run.
            today_start: If provided, only returns trades opened on or after this time.
                        Used by dashboard to show only current day's trades.

        Returns:
            List of open trade rows with confidence info
        """
        if _bt_cache is not None:
            results = []
            for t in _bt_cache.values():
                if t.get("status") != "open":
                    continue
                if backtest_run_id is None and t.get("backtest_run_id") is not None:
                    # Live monitoring: exclude backtest trades
                    continue
                if backtest_run_id is not None and t.get("backtest_run_id") != backtest_run_id:
                    # Backtest mode: only include trades from this run
                    continue
                if ticker and t.get("ticker") != ticker:
                    continue
                opened_at = t.get("opened_at")
                if today_start and opened_at and opened_at < today_start:
                    continue
                results.append(t)
            results.sort(key=lambda x: x.get("opened_at", datetime.min))
            return results

        # LATERAL the broker mirror for live SL + TP prices. Broker
        # `aux_price` / `limit_price` reflect operator edits made via IBKR
        # mobile; we fall back to keryx intent for pending trades (no
        # broker order placed yet) and to NULL when neither exists.
        # The `*_from_ibkr` flag fires only when the broker has a real
        # price AND it diverges from Keryx intent — the signature of an
        # external (mobile / TWS) edit, since Keryx-side edits push
        # intent and broker in lockstep.
        #
        # SL: at trade creation both brackets carry the same stop, but
        # after a partial close (one bracket's TP fires → its SL auto-
        # cancels) only the surviving bracket's SL is still armed. And
        # operator IBKR-mobile edits typically only target the alive
        # SL. So prefer broker-alive legs first; fall back to oldest by
        # created_at only when none are alive (terminal trade window).
        # Repro: 2026-05-27 trade bf2452b0 — bracket 1's SL went terminal
        # at 07:25:55 when its TP filled; operator widened bracket 2's SL
        # to $30067.50 via mobile at 07:47:41. Without the broker-alive
        # preference, the SL panel showed the stale $30006.00 from
        # bracket 1's cancelled leg — a 62.5-point understatement of the
        # operator's actual risk exposure.
        base_query = """
            SELECT
                t.*,
                c.qualification_details,
                ta.source as alert_source,
                sl_display.sl_broker_aux_price,
                sl_display.sl_from_ibkr,
                sl_display.sl_exit_reason,
                tp1.tp_broker_price  AS tp1_broker_price,
                tp1.tp_from_ibkr     AS tp1_from_ibkr,
                tp1.tp_broker_status AS tp1_broker_status,
                tp2.tp_broker_price  AS tp2_broker_price,
                tp2.tp_from_ibkr     AS tp2_from_ibkr,
                tp2.tp_broker_status AS tp2_broker_status,
                bs.derived_bracket_state
            FROM keryx_trades t
            LEFT JOIN trade_alert_qualifications c ON t.trade_alert_qualification_id = c.id
            LEFT JOIN trade_alerts ta ON c.trade_alert_id = ta.id
            LEFT JOIN LATERAL (
                SELECT
                    COALESCE(io.aux_price, ko.intended_price) AS sl_broker_aux_price,
                    (io.aux_price IS NOT NULL
                     AND io.aux_price IS DISTINCT FROM ko.intended_price) AS sl_from_ibkr,
                    ko.exit_reason AS sl_exit_reason
                FROM keryx_orders ko
                LEFT JOIN ibkr_orders io ON io.ibkr_order_id = ko.ibkr_order_id
                WHERE ko.trade_id = t.id AND ko.order_role = 'stop_loss'
                ORDER BY
                    CASE
                        WHEN io.status IN (
                            'Submitted', 'PreSubmitted',
                            'PendingSubmit', 'ApiPending'
                        ) THEN 0
                        ELSE 1
                    END,
                    ko.created_at ASC
                LIMIT 1
            ) sl_display ON true
            LEFT JOIN LATERAL (
                SELECT
                    COALESCE(io.limit_price, ko.intended_price) AS tp_broker_price,
                    (io.limit_price IS NOT NULL
                     AND io.limit_price IS DISTINCT FROM ko.intended_price) AS tp_from_ibkr,
                    io.status AS tp_broker_status
                FROM keryx_brackets b
                JOIN keryx_orders ko ON ko.bracket_id = b.id AND ko.order_role = 'take_profit'
                LEFT JOIN ibkr_orders io ON io.ibkr_order_id = ko.ibkr_order_id
                WHERE b.trade_id = t.id AND b.tp_rank = 1
                LIMIT 1
            ) tp1 ON true
            LEFT JOIN LATERAL (
                SELECT
                    COALESCE(io.limit_price, ko.intended_price) AS tp_broker_price,
                    (io.limit_price IS NOT NULL
                     AND io.limit_price IS DISTINCT FROM ko.intended_price) AS tp_from_ibkr,
                    io.status AS tp_broker_status
                FROM keryx_brackets b
                JOIN keryx_orders ko ON ko.bracket_id = b.id AND ko.order_role = 'take_profit'
                LEFT JOIN ibkr_orders io ON io.ibkr_order_id = ko.ibkr_order_id
                WHERE b.trade_id = t.id AND b.tp_rank = 2
                LIMIT 1
            ) tp2 ON true
            LEFT JOIN LATERAL (
                -- Per-trade aggregate of bracket lifecycle state. Mirrors
                -- bracket_state_derivation.derive_bracket_state for the
                -- subset of states that gate evaluate_trade's SL check
                -- (KERYX_PRICE_EXIT_BLOCKED_STATES = open / awaiting_entry
                -- / modifying / closing). When ANY bracket is broker-owned,
                -- the trade is reported as 'open'; otherwise 'pending'.
                -- The gate at _exit_orchestration.py only checks set
                -- membership, so the 2-value collapse is sufficient and
                -- avoids reproducing the full 7-state machine in SQL.
                -- Fixed 2026-05-26: prior version of this query omitted
                -- the column entirely, leaving the gate evaluating
                -- trade.get("derived_bracket_state") to None for every
                -- live trade (trade 5cfce2cc naked-position incident).
                SELECT
                    CASE
                        WHEN EXISTS (
                            SELECT 1
                            FROM keryx_orders ko
                            LEFT JOIN ibkr_orders io
                                ON io.ibkr_order_id = ko.ibkr_order_id
                            WHERE ko.trade_id = t.id
                              AND (
                                  ko.pending_since IS NOT NULL
                                  OR (
                                      ko.order_role = 'exit'
                                      AND (
                                          io.status IS NULL
                                          OR io.status NOT IN (
                                              'Filled', 'Cancelled',
                                              'ApiCancelled', 'Inactive'
                                          )
                                      )
                                  )
                                  OR (
                                      ko.order_role IN (
                                          'entry', 'stop_loss', 'take_profit'
                                      )
                                      AND io.status IN (
                                          'Submitted', 'PreSubmitted',
                                          'PendingSubmit', 'ApiPending'
                                      )
                                  )
                              )
                        ) THEN 'open'
                        ELSE 'pending'
                    END AS derived_bracket_state
            ) bs ON true
            WHERE t.status = 'open'
        """
        params: list[Union[str, datetime, UUID]] = []
        param_idx = 1

        if backtest_run_id is None:
            # Live monitoring: exclude backtest trades
            base_query += " AND t.backtest_run_id IS NULL"
        else:
            base_query += f" AND t.backtest_run_id = ${param_idx}"
            params.append(backtest_run_id)
            param_idx += 1

        if ticker:
            base_query += f" AND t.ticker = ${param_idx}"
            params.append(ticker)
            param_idx += 1

        if today_start:
            base_query += f" AND t.opened_at >= ${param_idx}"
            params.append(today_start)

        base_query += " ORDER BY t.opened_at ASC"
        return cast(List[TradeRowWithContext], await self.fetch(base_query, *params))

    async def get_pending_trades_by_ticker(self, ticker: str) -> List[TradeRow]:
        """
        Get pending limit orders for a specific ticker.

        limit_price is surfaced from the keryx_orders entry leg via a
        LATERAL join so callers (trigger_pending_orders) can read it directly
        off the returned dict.

        Args:
            ticker: Ticker symbol

        Returns:
            List of pending trade rows (with limit_price from entry intent leg)
        """
        if _bt_cache is not None:
            results: list[TradeRow] = [
                t
                for t in _bt_cache.values()
                if t.get("status") == "pending" and t.get("ticker") == ticker
            ]
            results.sort(key=lambda x: x.get("opened_at", datetime.min))
            return results

        query = """
            SELECT
                t.*,
                tok.limit_price,
                tok.limit_price_from_ibkr
            FROM keryx_trades t
            LEFT JOIN LATERAL (
                SELECT
                    COALESCE(io.limit_price, ko.intended_price) AS limit_price,
                    (io.limit_price IS NOT NULL
                     AND io.limit_price IS DISTINCT FROM ko.intended_price) AS limit_price_from_ibkr
                FROM keryx_orders ko
                LEFT JOIN ibkr_orders io ON io.ibkr_order_id = ko.ibkr_order_id
                WHERE ko.trade_id = t.id AND ko.order_role = 'entry'
                LIMIT 1
            ) tok ON true
            WHERE t.status = 'pending' AND t.ticker = $1
            ORDER BY t.opened_at ASC
        """
        return cast(List[TradeRow], await self.fetch(query, ticker))

    async def count_closed_trades(self, since: datetime) -> int:
        """Get count of closed trades since a given time."""
        query = """
            SELECT COUNT(*) FROM keryx_trades
            WHERE status = 'closed' AND closed_at >= $1
        """
        result = await self.fetchval(query, since)
        return result or 0

    async def count_pending_trades(self, since: datetime) -> int:
        """Get count of pending trades since a given time."""
        query = """
            SELECT COUNT(*) FROM keryx_trades
            WHERE status = 'pending' AND opened_at >= $1
        """
        result = await self.fetchval(query, since)
        return result or 0

    async def update_peak_pnl(self, trade_id: UUID, peak_pnl_pts: Decimal) -> None:
        """
        Update trade's peak P&L in points.

        In backtest mode, only updates cache (final state written at trade close,
        or flushed for still-open trades when the backtest completes).

        Args:
            trade_id: The trade UUID
            peak_pnl_pts: New peak P&L in points
        """
        if _bt_cache is not None:
            cached = _bt_cache.get(str(trade_id))
            if cached:
                cached["peak_pnl_pts"] = peak_pnl_pts
            return

        await self.execute(
            "UPDATE keryx_trades SET peak_pnl_pts = $1 WHERE id = $2", peak_pnl_pts, trade_id
        )

    async def update_max_drawdown(self, trade_id: UUID, max_drawdown_pts: Decimal) -> None:
        """
        Update trade's maximum drawdown in points.

        In backtest mode, only updates cache (final state written at trade close,
        or flushed for still-open trades when the backtest completes).

        Args:
            trade_id: The trade UUID
            max_drawdown_pts: New max drawdown in points
        """
        if _bt_cache is not None:
            cached = _bt_cache.get(str(trade_id))
            if cached:
                cached["max_drawdown_pts"] = max_drawdown_pts
            return

        await self.execute(
            "UPDATE keryx_trades SET max_drawdown_pts = $1 WHERE id = $2",
            max_drawdown_pts,
            trade_id,
        )

    async def activate_tighter_stop(
        self, trade_id: UUID, stop_price: float, level: str = "tighten_on_in_profit"
    ) -> None:
        """
        Activate tighter stop — sets tighter_stop_triggered = TRUE and updates
        stop_loss.price to the specified absolute price in exit_settings JSONB.

        In backtest mode, only updates cache (final state written at trade close).

        Args:
            trade_id: The trade UUID
            stop_price: Absolute stop price
            level: Stop level label (e.g., "tighten_on_in_profit",
                "tighten_on_tp", "stale_trade_be", "pre_on_be")
        """
        if _bt_cache is not None:
            cached = _bt_cache.get(str(trade_id))
            if cached:
                cached["tighter_stop_triggered"] = True
                exit_settings = cached.get("exit_settings")
                if isinstance(exit_settings, dict):
                    sl = exit_settings.get("stop_loss")
                    if isinstance(sl, dict):
                        sl["price"] = stop_price
                        sl["level"] = level
                    else:
                        exit_settings["stop_loss"] = {
                            "price": stop_price,
                            "level": level,
                        }
            return

        await self.execute(
            """
            UPDATE keryx_trades
            SET tighter_stop_triggered = TRUE,
                exit_settings = jsonb_set(
                    jsonb_set(
                        jsonb_set(
                            COALESCE(exit_settings, '{}'),
                            '{stop_loss}',
                            COALESCE(exit_settings->'stop_loss', '{}')
                        ),
                        '{stop_loss,price}',
                        to_jsonb($2::numeric)
                    ),
                    '{stop_loss,level}',
                    to_jsonb($3::text)
                )
            WHERE id = $1
            """,
            trade_id,
            stop_price,
            level,
        )

    async def mark_tighter_stop_triggered(self, trade_id: UUID) -> None:
        """
        Mark tighter_stop_triggered = TRUE without changing the stop price.

        Used when the profit threshold is reached but the existing stop is already
        tighter than what the auto-tighter would set (e.g., manual breakeven edit).
        """
        if _bt_cache is not None:
            cached = _bt_cache.get(str(trade_id))
            if cached:
                cached["tighter_stop_triggered"] = True
            return

        await self.execute(
            "UPDATE keryx_trades SET tighter_stop_triggered = TRUE WHERE id = $1",
            trade_id,
        )

    async def delete_pending_trade(self, trade_id: UUID) -> None:
        """
        Delete a pending trade (when limit order is cancelled or expired).

        Args:
            trade_id: The trade UUID
        """
        if _bt_cache is not None:
            removed = _bt_cache.pop(str(trade_id), None)
            if removed and removed.get("status") in ("open", "pending"):
                global _bt_active_count
                _bt_active_count -= 1
            _bump_generation()
            return

        await self.execute("DELETE FROM keryx_trades WHERE id = $1", trade_id)

    async def get_all_open_trades(self) -> List[TradeRow]:
        """
        Get all live open trades (excludes backtest rows).

        ``backtest_run_id IS NULL`` is load-bearing: the sole caller is the
        live RTH/overnight margin-cap check in routers/trading.py. Without it,
        leftover backtest sim trades stuck in status='open' count as live open
        contracts and falsely block manual orders while the account is flat at
        IBKR. Repro: 2026-06-22 — 3 backtest 'open' MNQ trades blocked a manual
        order with "6 already open" while flat.

        Returns:
            List of open trade rows
        """
        return cast(
            List[TradeRow],
            await self.fetch(
                "SELECT * FROM keryx_trades WHERE status = 'open' AND backtest_run_id IS NULL"
            ),
        )

    async def get_active_trades(self) -> List[TradeRow]:
        """Open + pending trades — every row whose IBKR order IDs may be live.

        Reconciliation's orphan-order check needs the broader set: a pending
        trade has a working entry LMT (and, post-attached-stop, a server-held
        guard stop) at IBKR before its parent fills, so its ibkr_entry_order_id
        and ibkr_stop_order_id must be in the known-orders set. ``get_all_open_trades``
        only returns status='open', which lets the orphan check false-flag
        Keryx's own working LMTs.

        Excludes 'closing' (mid-exit divergence is expected) and terminal
        states ('cancelled', 'closed').
        """
        return cast(
            List[TradeRow],
            await self.fetch("SELECT * FROM keryx_trades WHERE status IN ('open', 'pending')"),
        )

    async def get_pending_trades_older_than(self, seconds: float) -> List[TradeRow]:
        """Live pending trades whose ``opened_at`` is older than ``seconds``,
        with the entry leg's ``ibkr_order_id`` (LATERAL) attached.

        Feeds the phantom-pending reconciler: a trade stuck in status='pending'
        long past when its entry should have acked/filled. The entry oid lets
        the reconciler verify against IBKR truth (working order vs phantom).
        Excludes backtest rows and never returns 'pending_approval' (those have
        no broker order yet, by design).
        """
        if _bt_cache is not None:
            return []
        query = """
            SELECT t.*, eo.ibkr_order_id AS entry_ibkr_order_id
            FROM keryx_trades t
            LEFT JOIN LATERAL (
                SELECT ibkr_order_id FROM keryx_orders
                WHERE trade_id = t.id AND order_role = 'entry'
                ORDER BY created_at
                LIMIT 1
            ) eo ON true
            WHERE t.status = 'pending'
              AND t.backtest_run_id IS NULL
              AND t.opened_at < NOW() - make_interval(secs => $1)
        """
        return cast(List[TradeRow], await self.fetch(query, float(seconds)))

    async def create_trade(self, trade_data: TradeCreateInput) -> TradeRow:
        """Create a new trade.

        Supports futures (MES, MNQ) and stocks/ETFs (SPY, QQQ).
        initial_quantity and remaining_quantity carry size; limit_price is
        plumbed through to the keryx_orders entry leg by the caller.

        Default status is 'pending'; BracketController.on_entry_fill drives
        the 'pending' → 'open' promotion. Callers without a broker path
        (backtest, paper-no-IBKR) pass status='open' explicitly.
        """
        import json

        opened_at = trade_data.get("opened_at")
        direction = _normalize_direction(trade_data.get("direction", "long"))
        quantity = trade_data.get("quantity", 1)
        status = trade_data.get("status", "pending")

        if _bt_cache is not None:
            global _bt_active_count
            trade_id = uuid4()
            result = cast(
                TradeRow,
                {
                    "id": trade_id,
                    "ticker": trade_data.get("ticker"),
                    "trading_account": trade_data.get("trading_account"),
                    "direction": direction,
                    "entry_price": Decimal(str(trade_data.get("entry_price", 0))),
                    "initial_quantity": quantity,
                    "remaining_quantity": quantity,
                    "trade_alert_qualification_id": trade_data.get("trade_alert_qualification_id"),
                    "manual": trade_data.get("manual", False),
                    "exit_settings": trade_data.get("exit_settings"),
                    "status": status,
                    "opened_at": opened_at or datetime.now(timezone.utc),
                    "closed_at": None,
                    "exit_price": None,
                    "pnl_points": None,
                    "tighter_stop_triggered": False,
                    "max_drawdown_pts": Decimal("0"),
                    "peak_pnl_pts": Decimal("0"),
                    "backtest_run_id": trade_data.get("backtest_run_id"),
                    "contract_ticker": trade_data.get("contract_ticker"),
                },
            )
            cached = _normalize_for_cache(cast(TradeRowWithContext, result))
            # alert_source isn't a DB column — inject it for cache reads
            # (direction-change logic needs it to filter by source family)
            if "alert_source" in trade_data:
                cached["alert_source"] = trade_data["alert_source"]
            _bt_cache[str(trade_id)] = cached
            _bt_active_count += 1
            _bump_generation()
            return result

        exit_settings = trade_data.get("exit_settings")
        if isinstance(exit_settings, dict):
            exit_settings = json.dumps(exit_settings)

        trade = await self.fetchrow(
            """
            INSERT INTO keryx_trades (
                ticker, trading_account, direction, entry_price,
                initial_quantity, remaining_quantity,
                trade_alert_qualification_id, manual,
                exit_settings, status, opened_at,
                backtest_run_id, contract_ticker
            ) VALUES (
                $1, $2, $3, $4,
                $5, $5,
                $6, $7,
                $8, $9, COALESCE($10, NOW()),
                $11, $12
            ) RETURNING *
            """,
            trade_data.get("ticker"),
            trade_data.get("trading_account"),
            direction,
            trade_data.get("entry_price"),
            quantity,
            trade_data.get("trade_alert_qualification_id"),
            trade_data.get("manual", False),
            exit_settings,
            status,
            opened_at,
            trade_data.get("backtest_run_id"),
            trade_data.get("contract_ticker"),
        )
        assert trade is not None
        return cast(TradeRow, dict(trade))

    async def create_pending_trade(
        self,
        trade_data: TradeCreateInput,
        status: Literal["pending", "pending_approval"] = "pending",
    ) -> TradeRow:
        """Create a pending (limit order) trade.

        Default status is 'pending'. Callers using the default (TradeService,
        BracketController) must insert a matching keryx_orders row with
        order_role='entry' and intended_price=limit_price in the same
        transaction.

        With status='pending_approval', no keryx_orders row is written —
        intent is not declared to IBKR until the operator approves and the
        trade is promoted to 'pending'. The proposed limit price lives on
        entry_price until promotion.
        """
        if status not in ("pending", "pending_approval"):
            raise ValueError(f"create_pending_trade: invalid status {status!r}")
        direction = _normalize_direction(trade_data.get("direction", "long"))
        quantity = trade_data.get("quantity", 1)

        if _bt_cache is not None:
            global _bt_active_count
            trade_id = uuid4()
            result = cast(
                TradeRow,
                {
                    "id": trade_id,
                    "trade_alert_qualification_id": trade_data.get("trade_alert_qualification_id"),
                    "ticker": trade_data.get("ticker"),
                    "direction": direction,
                    "initial_quantity": quantity,
                    "remaining_quantity": quantity,
                    "entry_price": Decimal(str(trade_data.get("entry_price", 0))),
                    "status": status,
                    "trading_account": trade_data.get("trading_account"),
                    "exit_settings": trade_data.get("exit_settings"),
                    "opened_at": trade_data.get("opened_at") or datetime.now(timezone.utc),
                    "backtest_run_id": trade_data.get("backtest_run_id"),
                    "closed_at": None,
                    "exit_price": None,
                    "pnl_points": None,
                    "tighter_stop_triggered": False,
                    "max_drawdown_pts": Decimal("0"),
                    "peak_pnl_pts": Decimal("0"),
                    "manual": False,
                    "contract_ticker": trade_data.get("contract_ticker"),
                },
            )
            cached = _normalize_for_cache(cast(TradeRowWithContext, result))
            if "alert_source" in trade_data:
                cached["alert_source"] = trade_data["alert_source"]
            _bt_cache[str(trade_id)] = cached
            _bt_active_count += 1
            _bump_generation()
            return result

        exit_settings = trade_data.get("exit_settings")
        if isinstance(exit_settings, dict):
            exit_settings = json.dumps(exit_settings)

        trade_id_val = await self.fetchval(
            """
            INSERT INTO keryx_trades (
                trade_alert_qualification_id, ticker, direction,
                initial_quantity, remaining_quantity,
                entry_price, status,
                trading_account, exit_settings,
                opened_at, backtest_run_id, contract_ticker
            ) VALUES (
                $1, $2, $3,
                $4, $4,
                $5, $11,
                $6, $7,
                COALESCE($8, NOW()), $9, $10
            ) RETURNING id
            """,
            trade_data.get("trade_alert_qualification_id"),
            trade_data.get("ticker"),
            direction,
            quantity,
            trade_data.get("entry_price"),
            trade_data.get("trading_account"),
            exit_settings,
            trade_data.get("opened_at"),
            trade_data.get("backtest_run_id"),
            trade_data.get("contract_ticker"),
            status,
        )

        trade = await self.fetchrow("SELECT * FROM keryx_trades WHERE id = $1", trade_id_val)
        assert trade is not None
        return cast(TradeRow, dict(trade))

    async def close_trade(self, trade_id: UUID, exit_data: TradeCloseInput) -> Optional[TradeRow]:
        """
        Close a trade with exit details.

        Note: exit_reason is NOT written to the trades table. It lives in
        trade_exits records (one per partial/final exit). The trade_service
        injects exit_reason into the returned dict for downstream consumers.

        Args:
            trade_id: The trade UUID to close
            exit_data: Dict with exit fields:
                - exit_price: Price at exit
                - pnl_points: P&L in points (weighted avg per contract)
                - And optional: max_drawdown_pts, peak_pnl_pts, closed_at

        Returns:
            Updated trade or None if trade not found
        """
        if _bt_cache is not None:
            global _bt_active_count

            cached = _bt_cache.get(str(trade_id))
            if cached is None:
                return None

            cached["status"] = "closed"
            cached["remaining_quantity"] = 0
            cached["closed_at"] = exit_data.get("closed_at") or datetime.now(timezone.utc)
            cached["exit_price"] = exit_data.get("exit_price")
            cached["pnl_points"] = exit_data.get("pnl_points")
            cached["max_drawdown_pts"] = exit_data.get("max_drawdown_pts") or Decimal(0)
            peak = exit_data.get("peak_pnl_pts")
            if peak is not None:
                cached["peak_pnl_pts"] = peak

            _bt_active_count -= 1
            _bump_generation()
            return cast(TradeRow, cached)

        # Emergency closes are surfaced via trade_exits.exit_reason
        # (callers pass exit_reason='emergency_close' or similar when
        # inserting the partial-exit row).
        closed_at = exit_data.get("closed_at")
        updated = await self.fetchrow(
            """
            UPDATE keryx_trades
            SET closed_at = COALESCE($5, NOW()),
                exit_price = $1,
                pnl_points = $2,
                max_drawdown_pts = $3,
                peak_pnl_pts = COALESCE($4, peak_pnl_pts),
                status = 'closed',
                remaining_quantity = 0
            WHERE id = $6
            RETURNING *
            """,
            exit_data.get("exit_price"),
            exit_data.get("pnl_points"),
            exit_data.get("max_drawdown_pts"),
            exit_data.get("peak_pnl_pts"),
            closed_at,
            trade_id,
        )
        if updated is None:
            return None
        return cast(TradeRow, dict(updated))

    async def get_trade_by_alert_id(self, alert_id: UUID) -> Optional[TradeRow]:
        """
        Get a trade by alert ID (via confidence record).

        This looks up the trade by joining through the confidence record
        since trades no longer have a direct alert_id column.

        Args:
            alert_id: The alert UUID

        Returns:
            Trade row or None if not found
        """
        query = """
            SELECT t.*
            FROM keryx_trades t
            JOIN trade_alert_qualifications c ON t.trade_alert_qualification_id = c.id
            WHERE c.trade_alert_id = $1
            LIMIT 1
        """
        row = await self.fetchrow(query, alert_id)
        return cast(TradeRow, row) if row else None

    async def get_pending_limit_orders(self) -> List[PendingOrderSummaryDict]:
        """Get pending limit orders that should be cancelled at market close.

        limit_price lives on the keryx_orders entry leg.
        """
        return cast(
            List[PendingOrderSummaryDict],
            await self.fetch(
                """
                SELECT t.id, t.direction,
                       (SELECT intended_price FROM keryx_orders
                        WHERE trade_id = t.id AND order_role = 'entry'
                        LIMIT 1) AS limit_price
                FROM keryx_trades t
                WHERE t.status = 'pending'
                """
            ),
        )

    async def has_open_trades(self) -> bool:
        """
        Check if there are any open trades.

        Used by announcement scheduler to determine if time decay warning is needed.

        Returns:
            True if at least one open trade exists
        """
        result = await self.fetchval(
            "SELECT EXISTS(SELECT 1 FROM keryx_trades WHERE status = 'open')"
        )
        return result or False

    async def update_exit_settings_prices(
        self,
        trade_id: UUID,
        *,
        stop_loss_price: Optional[float] = None,
        take_profit_price: Optional[float] = None,
    ) -> None:
        """Patch SL / TP prices into a pending trade's exit_settings JSONB.

        For pending trades the SL/TP intent is config-only on exit_settings;
        when the entry fills the bracket controller reads these to size the
        native SL/TP children. Open trades' live SL/TP prices live on
        keryx_orders — but the pending edit flow still needs to update
        exit_settings so submit_bracket sees the right inputs.
        """
        if stop_loss_price is None and take_profit_price is None:
            return
        if stop_loss_price is not None:
            await self.execute(
                """
                UPDATE keryx_trades
                SET exit_settings = jsonb_set(
                    COALESCE(exit_settings, '{}'::jsonb),
                    '{stop_loss,price}',
                    to_jsonb($2::numeric),
                    true
                )
                WHERE id = $1
                """,
                trade_id,
                stop_loss_price,
            )
        if take_profit_price is not None:
            await self.execute(
                """
                UPDATE keryx_trades
                SET exit_settings = jsonb_set(
                    COALESCE(exit_settings, '{}'::jsonb),
                    '{take_profit,static_price}',
                    to_jsonb($2::numeric),
                    true
                )
                WHERE id = $1
                """,
                trade_id,
                take_profit_price,
            )

    async def update_pending_trade_fields(
        self, trade_id: UUID, updates: PendingTradeUpdateInput
    ) -> Optional[TradeRow]:
        """Update direct fields on a pending trade.

        Callers that need to change the entry intent must call
        KeryxOrdersRepository.update_intent on the trade's entry leg
        (limit_price is not a trades column). SL/TP live price changes
        likewise go through keryx_orders, not exit_settings JSONB.
        exit_settings.targets[] retains config-only fields (level, tvid,
        points) and is updated here when callers pass targets[].

        Supported fields:
            - direction, entry_price (direct columns)
            - quantity (writes initial_quantity + remaining_quantity)
            - targets (replaces exit_settings.targets array — config only)
        """
        set_clauses = []
        params = []
        param_idx = 1

        direct_fields = {
            "direction": "direction",
            "entry_price": "entry_price",
        }

        targets_value: Optional[list[TargetDict]] = None

        for field, value in updates.items():
            if field in direct_fields:
                set_clauses.append(f"{direct_fields[field]} = ${param_idx}")
                params.append(value)
                param_idx += 1
            elif field == "quantity":
                set_clauses.append(
                    f"initial_quantity = ${param_idx}, remaining_quantity = ${param_idx}"
                )
                params.append(value)
                param_idx += 1
            elif field == "targets":
                targets_value = cast(Optional[list[TargetDict]], value)

        if targets_value is not None:
            expr = f"jsonb_set(COALESCE(exit_settings, '{{}}'), '{{targets}}', ${param_idx}::jsonb)"
            params.append(json.dumps(targets_value))
            param_idx += 1
            set_clauses.append(f"exit_settings = {expr}")

        if not set_clauses:
            return None

        params.append(trade_id)

        query = f"""
            UPDATE keryx_trades
            SET {", ".join(set_clauses)}
            WHERE id = ${param_idx}
            RETURNING *
        """

        updated = await self.fetchrow(query, *params)
        if updated is None:
            return None
        result = cast(TradeRow, dict(updated))
        if _bt_cache is not None:
            _bt_cache[str(result["id"])] = _normalize_for_cache(cast(TradeRowWithContext, result))
            _bump_generation()
        return result

    # =========================================================================
    # Scale-Out / Partial Exit Methods
    # =========================================================================

    async def find_trade_exit_by_order_id(
        self, trade_id: UUID, ibkr_order_id: int
    ) -> Optional[TradeExitRow]:
        """Find a trade_exits row already written for a given IBKR order id.

        Used by handle_sl_fill / handle_tp_fill for idempotent re-entry —
        the row is the canonical Keryx-side signal that this fill has been
        booked (the broker-side derived state can flip to terminal before
        the handler runs and is therefore not a safe idempotency key).
        """
        row = await self.fetchrow(
            "SELECT * FROM trade_exits WHERE trade_id = $1 AND ibkr_exit_order_id = $2 LIMIT 1",
            trade_id,
            ibkr_order_id,
        )
        return cast(TradeExitRow, row) if row else None

    async def create_partial_exit(self, exit_data: PartialExitInput) -> TradeExitRow:
        """
        Atomically insert a partial exit, deriving ``exit_sequence`` in-SQL.

        Concurrent inserts on the same trade get distinct sequences via
        retry-on-UniqueViolation backed by the
        ``trade_exits_trade_id_exit_sequence_key`` constraint.
        """
        if _bt_exits is not None:
            trade_id_str = str(exit_data.trade_id)
            existing = _bt_exits.setdefault(trade_id_str, [])
            next_seq = len(existing) + 1
            result = cast(
                TradeExitRow,
                {
                    "id": uuid4(),
                    "trade_id": exit_data.trade_id,
                    "exit_sequence": next_seq,
                    "quantity": exit_data.quantity,
                    "exit_price": Decimal(str(exit_data.exit_price)),
                    "exit_reason": exit_data.exit_reason,
                    "pnl_points": Decimal(str(exit_data.pnl_points)),
                    "closed_at": exit_data.closed_at,
                    "created_at": exit_data.closed_at,
                    "ibkr_exit_order_id": exit_data.ibkr_exit_order_id,
                    "level_tvid": exit_data.level_tvid,
                    "closed_by_ref": exit_data.closed_by_ref,
                },
            )
            existing.append(result)
            _bump_generation()
            return result

        query = """
            INSERT INTO trade_exits (
                trade_id, exit_sequence, quantity, exit_price,
                exit_reason, pnl_points, closed_at, ibkr_exit_order_id, level_tvid,
                closed_by_ref
            ) VALUES (
                $1,
                (SELECT COALESCE(MAX(exit_sequence), 0) + 1
                   FROM trade_exits WHERE trade_id = $1),
                $2, $3, $4, $5, $6, $7, $8, $9
            )
            RETURNING *
        """
        # Worst-case retry count is the number of concurrent inserters
        # (each loser re-races for the next MAX). Real-world concurrency
        # is at most 2; budget here covers N=20 with headroom.
        last_err: Optional[asyncpg.UniqueViolationError] = None
        for _ in range(20):
            try:
                row = await self.fetchrow(
                    query,
                    exit_data.trade_id,
                    exit_data.quantity,
                    Decimal(str(exit_data.exit_price)),
                    exit_data.exit_reason,
                    Decimal(str(exit_data.pnl_points)),
                    exit_data.closed_at,
                    exit_data.ibkr_exit_order_id,
                    exit_data.level_tvid,
                    exit_data.closed_by_ref,
                )
                assert row is not None, "INSERT RETURNING always returns a row"
                return cast(TradeExitRow, dict(row))
            except asyncpg.UniqueViolationError as e:
                last_err = e
                continue
        raise RuntimeError(
            f"create_partial_exit: exceeded retry budget for trade {exit_data.trade_id}"
        ) from last_err

    async def set_closed_by_ref(self, trade_ids: list[UUID], closed_by_ref: str) -> None:
        """Set closed_by_ref on the most recent direction_change exit for each trade."""
        if _bt_exits is not None:
            for tid in trade_ids:
                exits = _bt_exits.get(str(tid), [])
                for ex in reversed(exits):
                    if "direction_change" in str(ex.get("exit_reason", "")):
                        ex["closed_by_ref"] = closed_by_ref
                        break
            return

        await self.execute(
            """
            UPDATE trade_exits SET closed_by_ref = $1
            WHERE trade_id = ANY($2::uuid[])
            AND exit_reason LIKE '%direction_change%'
            AND closed_by_ref IS NULL
            """,
            closed_by_ref,
            trade_ids,
        )

    async def decrement_remaining_quantity(self, trade_id: UUID, slice_qty: int) -> Optional[int]:
        """
        Atomically decrement remaining_quantity on an open or closing trade.

        Returns the post-decrement value on success, or None when the
        row does not match — i.e. the trade is terminal (closed/cancelled) or a
        concurrent caller has drained ``remaining_quantity`` below
        ``slice_qty``.

        'closing' is accepted alongside 'open' so a native bracket SL/TP fill
        (broker truth) still books when a Keryx-initiated Path-3 close has
        flipped the trade to 'closing' on the same tick — the second-leg loss
        in the 2026-06-16 trade 3fe0c2c8 incident.
        """
        if slice_qty <= 0:
            raise ValueError(f"slice_qty must be positive, got {slice_qty}")

        if _bt_cache is not None:
            cached = _bt_cache.get(str(trade_id))
            if cached is None or cached.get("status") not in ("open", "closing"):
                return None
            current = int(cached.get("remaining_quantity") or 0)
            if current < slice_qty:
                return None
            cached["remaining_quantity"] = current - slice_qty
            return current - slice_qty

        return cast(
            Optional[int],
            await self.fetchval(
                """
                UPDATE keryx_trades
                   SET remaining_quantity = remaining_quantity - $1
                 WHERE id = $2
                   AND status IN ('open', 'closing')
                   AND remaining_quantity >= $1
             RETURNING remaining_quantity
                """,
                slice_qty,
                trade_id,
            ),
        )

    async def abandon_bracket_entry(self, trade_id: UUID, bracket_id: UUID) -> Optional[int]:
        """Idempotently drop a dead-unfilled bracket's quantity from its trade.

        Used when a bracket's entry goes terminal-unfilled (IBKR rejection,
        e.g. code 201, or a cancel before any fill). The drop is gated on a
        compare-and-set of ``keryx_brackets.entry_abandoned_at`` (NULL → now()):
        only the call that wins the CAS decrements
        ``initial_quantity``/``remaining_quantity``. This makes the operation
        exactly-once regardless of how the rejection event and the sibling's
        fill race — either can land first.

        Returns the trade's new ``initial_quantity`` when this call won the CAS
        and decremented (0 means every bracket entry died → caller should
        cancel the trade). Returns None if the bracket was already abandoned,
        the trade isn't in a resizeable status, or the bracket doesn't exist.
        """
        if _bt_cache is not None:
            # Backtest never sees IBKR rejections (no broker); decrement the
            # cached row directly without the per-bracket CAS.
            cached = _bt_cache.get(str(trade_id))
            if cached is None or cached.get("status") not in _ADJUST_QTY_STATUSES:
                return None
            qty = await self.fetchval(
                "SELECT quantity FROM keryx_brackets WHERE id = $1", bracket_id
            )
            qty = int(qty or 0)
            if qty <= 0:
                return None
            new_initial = max(int(cached.get("initial_quantity") or 0) - qty, 0)
            cached["initial_quantity"] = new_initial
            cached["remaining_quantity"] = max(int(cached.get("remaining_quantity") or 0) - qty, 0)
            return new_initial

        return cast(
            Optional[int],
            await self.fetchval(
                """
                WITH won AS (
                    UPDATE keryx_brackets
                       SET entry_abandoned_at = now()
                     WHERE id = $1
                       AND trade_id = $2
                       AND entry_abandoned_at IS NULL
                 RETURNING quantity
                )
                UPDATE keryx_trades t
                   SET initial_quantity = GREATEST(t.initial_quantity - won.quantity, 0),
                       remaining_quantity = GREATEST(t.remaining_quantity - won.quantity, 0)
                  FROM won
                 WHERE t.id = $2
                   AND t.status = ANY($3::text[])
             RETURNING t.initial_quantity
                """,
                bracket_id,
                trade_id,
                list(_ADJUST_QTY_STATUSES),
            ),
        )

    async def mark_target_filled(self, trade_id: UUID, points: float, level: str) -> None:
        """
        Mark a specific target as filled in exit_settings.targets[].

        Matches by points + level (unique pair). Handles both live DB
        and backtest cache paths.

        Args:
            trade_id: The trade UUID
            points: Target points value
            level: Target level identifier
        """
        if _bt_cache is not None:
            cached = _bt_cache.get(str(trade_id))
            if cached:
                exit_settings = cached.get("exit_settings")
                if isinstance(exit_settings, dict):
                    self._mark_target_filled_in_dict(
                        cast(ExitSettingsDict, exit_settings), points, level
                    )
            return

        # Live mode: read, modify, write back
        trade = await self.get_trade_by_id(trade_id)
        if not trade:
            return

        exit_settings = trade.get("exit_settings")
        if isinstance(exit_settings, str):
            exit_settings = json.loads(exit_settings)
        if not isinstance(exit_settings, dict):
            return

        if not self._mark_target_filled_in_dict(
            cast(ExitSettingsDict, exit_settings), points, level
        ):
            return  # No matching target found

        await self.execute(
            "UPDATE keryx_trades SET exit_settings = $1::jsonb WHERE id = $2",
            json.dumps(exit_settings),
            trade_id,
        )

    async def set_exit_settings_field(self, trade_id: UUID, field: str, value: object) -> None:
        """Set a top-level field in exit_settings JSONB."""
        await self.execute(
            "UPDATE keryx_trades SET exit_settings = jsonb_set("
            f"COALESCE(exit_settings, '{{}}'), '{{{field}}}', $1::jsonb"
            ") WHERE id = $2",
            json.dumps(value),
            trade_id,
        )

    @staticmethod
    def _mark_target_filled_in_dict(
        exit_settings: ExitSettingsDict,
        points: float,
        level: str,
    ) -> bool:
        """
        Mutate exit_settings dict to mark a target as filled by points + level match.

        Returns True if a target was marked, False if no match found.
        """
        targets = exit_settings.get("targets")
        if not isinstance(targets, list):
            return False

        for t in targets:
            if not isinstance(t, dict):
                continue
            t_points = t.get("points")
            if not isinstance(t_points, (int, float)):
                continue
            if abs(float(t_points) - points) < 0.01 and t.get("level") == level:
                if t.get("status") == "filled":
                    return False  # Already filled
                t["status"] = "filled"
                return True

        return False

    async def get_exits_for_trade(self, trade_id: UUID) -> List[TradeExitRow]:
        """
        Get all partial exits for a trade.

        Args:
            trade_id: The trade UUID

        Returns:
            List of trade_exit records ordered by sequence
        """
        rows = await self.fetch(
            "SELECT * FROM trade_exits WHERE trade_id = $1 ORDER BY exit_sequence ASC",
            trade_id,
        )
        return [cast(TradeExitRow, dict(row)) for row in rows]

    async def sum_exit_quantities(self, trade_id: UUID) -> int:
        """
        Sum ``quantity`` across all ``trade_exits`` rows for this trade.

        Used by the race-stuck-recovery path to decide whether Keryx-tracked
        partial exits already cover the full initial quantity. Mismatch
        between this sum and ``trade.remaining_quantity`` indicates the
        decrement / exit-insert pair completed but the trade-level finalize
        was lost (e.g., a future regression of the partial-close race).
        """
        if _bt_exits is not None:
            exits = _bt_exits.get(str(trade_id), [])
            return int(sum(int(e.get("quantity", 0)) for e in exits))

        result = await self.fetchval(
            "SELECT COALESCE(SUM(quantity), 0)::int FROM trade_exits WHERE trade_id = $1",
            trade_id,
        )
        return int(result or 0)

    async def get_partial_exits_pnl(self, trade_id: UUID, contract_multiplier: int) -> float:
        """
        Get total P&L (in dollars) from all partial exits for a trade.

        Computed from pnl_points * contract_multiplier * quantity per exit.

        Args:
            trade_id: The trade UUID
            contract_multiplier: Contract multiplier for the ticker

        Returns:
            Sum of computed pnl_dollars from all partial exits, or 0 if none
        """
        if _bt_exits is not None:
            exits = _bt_exits.get(str(trade_id), [])
            return sum(
                float(e.get("pnl_points", 0)) * contract_multiplier * e.get("quantity", 0)
                for e in exits
            )

        result = await self.fetchval(
            "SELECT COALESCE(SUM(pnl_points * $2 * quantity), 0) FROM trade_exits WHERE trade_id = $1",
            trade_id,
            contract_multiplier,
        )
        return float(result or 0)

    async def get_distinct_exit_reasons(self, trade_id: UUID) -> List[str]:
        """Distinct non-NULL exit_reason values across a trade's booked slices.

        Used by the close-reason resolver to derive a trade-level reason for
        native bracket (Path 1/2) closes, which have no order_role='exit' leg —
        the reason lives only on the per-slice trade_exits rows.
        """
        if _bt_exits is not None:
            exits = _bt_exits.get(str(trade_id), [])
            return sorted({str(e["exit_reason"]) for e in exits if e.get("exit_reason")})

        rows = await self.fetch(
            "SELECT DISTINCT exit_reason FROM trade_exits "
            "WHERE trade_id = $1 AND exit_reason IS NOT NULL",
            trade_id,
        )
        return [r["exit_reason"] for r in rows]

    async def get_exits_for_trades(self, trade_ids: List[UUID]) -> Dict[UUID, List[TradeExitRow]]:
        """
        Get all partial exits for multiple trades in one query.

        Args:
            trade_ids: List of trade UUIDs to fetch exits for

        Returns:
            Dict mapping trade_id -> list of TradeExitRow (typed)
        """
        if not trade_ids:
            return {}

        if _bt_exits is not None:
            result: Dict[UUID, List[TradeExitRow]] = {tid: [] for tid in trade_ids}
            for tid in trade_ids:
                exits = _bt_exits.get(str(tid), [])
                result[tid] = list(exits)
            return result

        rows = await self.fetch(
            """
            SELECT * FROM trade_exits
            WHERE trade_id = ANY($1)
            ORDER BY trade_id, exit_sequence ASC
            """,
            trade_ids,
        )

        db_result: Dict[UUID, List[TradeExitRow]] = {tid: [] for tid in trade_ids}
        for row in rows:
            db_result[row["trade_id"]].append(cast(TradeExitRow, dict(row)))

        return db_result

    async def get_brackets_for_trades(self, trade_ids: List[UUID]) -> Dict[UUID, List[BracketRow]]:
        """Batch fetch keryx_brackets for multiple trades, ordered by tp_rank."""
        if not trade_ids:
            return {}

        rows = await self.fetch(
            f"""
            {self._BRACKET_SELECT}
            WHERE b.trade_id = ANY($1)
            ORDER BY b.trade_id, b.tp_rank ASC
            """,
            trade_ids,
        )

        result: Dict[UUID, List[BracketRow]] = {tid: [] for tid in trade_ids}
        for row in rows:
            result[row["trade_id"]].append(cast(BracketRow, dict(row)))
        return result

    async def get_trades_with_remaining_quantity(
        self, ticker: str, account_name: Optional[str] = None
    ) -> List[TradeRow]:
        """
        Get open trades that have remaining quantity for partial close monitoring.

        Args:
            ticker: Ticker symbol
            account_name: Optional account filter

        Returns:
            List of open trades with remaining_quantity > 0
        """
        if account_name:
            query = """
                SELECT * FROM keryx_trades
                WHERE status = 'open'
                AND ticker = $1
                AND trading_account = $2
                AND remaining_quantity > 0
                ORDER BY opened_at ASC
            """
            rows = await self.fetch(query, ticker, account_name)
        else:
            query = """
                SELECT * FROM keryx_trades
                WHERE status = 'open'
                AND ticker = $1
                AND remaining_quantity > 0
                ORDER BY opened_at ASC
            """
            rows = await self.fetch(query, ticker)
        return [cast(TradeRow, dict(row)) for row in rows]

    async def get_carried_over_trades(
        self,
        day_start: datetime,
        day_end: datetime,
        backtest_run_id: Optional[UUID] = None,
    ) -> List[TradeRowWithContext]:
        """
        Get trades opened on this day that weren't closed until a later day.

        These are trades that were "carried over" - opened during the day window
        but either still open or closed after day_end.

        Args:
            day_start: Start of the day
            day_end: End of the day
            backtest_run_id: If provided, filter to this backtest run.
                             If None, filter to non-backtest trades.

        Returns:
            List of carried-over trade rows with context
        """
        conditions = [
            "t.opened_at >= $1",
            "t.opened_at < $2",
            "(t.closed_at IS NULL OR t.closed_at >= $2)",
            "t.status IN ('open', 'closed')",
        ]
        params: list[object] = [day_start, day_end]
        param_idx = 3

        if backtest_run_id is not None:
            conditions.append(f"t.backtest_run_id = ${param_idx}")
            params.append(backtest_run_id)
            param_idx += 1
        else:
            conditions.append("t.backtest_run_id IS NULL")

        where_clause = " AND ".join(conditions)
        query = f"""
            {self._TRADE_SELECT}
            WHERE {where_clause}
            ORDER BY t.opened_at ASC
        """
        return cast(
            List[TradeRowWithContext],
            await self.fetch(query, *params),
        )

    async def get_open_trades_carried_in(
        self,
        day_start: datetime,
        backtest_run_id: Optional[UUID] = None,
    ) -> List[TradeRowWithContext]:
        """
        Get trades that were open at the start of this day, opened on a prior day.

        These are trades that "carried in" from a previous day — opened before
        day_start and either still open or closed on/after day_start.

        Args:
            day_start: Start of the day being viewed
            backtest_run_id: If provided, filter to this backtest run.
                             If None, filter to non-backtest trades.

        Returns:
            List of carried-in trade rows with context
        """
        conditions = [
            "t.opened_at < $1",
            "(t.closed_at IS NULL OR t.closed_at >= $1)",
            "t.status IN ('open', 'closed')",
        ]
        params: list[object] = [day_start]
        param_idx = 2

        if backtest_run_id is not None:
            conditions.append(f"t.backtest_run_id = ${param_idx}")
            params.append(backtest_run_id)
            param_idx += 1
        else:
            conditions.append("t.backtest_run_id IS NULL")

        where_clause = " AND ".join(conditions)
        query = f"""
            {self._TRADE_SELECT}
            WHERE {where_clause}
            ORDER BY t.opened_at ASC
        """
        return cast(
            List[TradeRowWithContext],
            await self.fetch(query, *params),
        )

    async def update_exit_conditions(
        self,
        trade_id: UUID,
        exit_settings_patch: dict[str, object],
    ) -> Optional[TradeRow]:
        """
        Merge exit condition changes into exit_settings JSONB.

        Args:
            trade_id: The trade UUID
            exit_settings_patch: Dict of top-level exit_settings keys to merge

        Returns:
            Updated trade row or None if not found
        """
        patch_json = json.dumps(exit_settings_patch)

        query = """
            UPDATE keryx_trades
            SET exit_settings = COALESCE(exit_settings, '{}') || $1::jsonb
            WHERE id = $2 AND status = 'open'
            RETURNING *
        """
        row = await self.fetchrow(query, patch_json, trade_id)

        return cast(TradeRow, dict(row)) if row else None
