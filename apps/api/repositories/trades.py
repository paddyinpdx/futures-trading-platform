"""
Trade Repository

Handles all database operations for trades (positions).
"""

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Dict, List, Literal, Optional, Union, cast
from uuid import UUID, uuid4

import asyncpg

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

OPEN_STATUSES = ["open"]
CLOSED_STATUSES = ["closed"]
PENDING_STATUSES = ["pending", "cancelled", "expired", "invalidated"]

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

# Trade statuses where adjust_quantity_after_cancel may resize the row.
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
            cs = t.get("config_snapshot")
            trade_records.append(
                (
                    t["id"],
                    t.get("ticker"),
                    t.get("trading_account"),
                    t.get("direction"),
                    t.get("entry_price"),
                    t.get("quantity"),
                    t.get("initial_quantity"),
                    t.get("remaining_quantity"),
                    t.get("trade_alert_qualification_id"),
                    t.get("manual", False),
                    t.get("tags", ""),
                    t.get("price_source", "live"),
                    _json.dumps(cs) if isinstance(cs, (dict, list)) else cs,
                    _json.dumps(es) if isinstance(es, (dict, list)) else es,
                    t.get("status"),
                    t.get("opened_at"),
                    t.get("backtest_run_id"),
                    t.get("ema_at_open"),
                    t.get("closed_at"),
                    t.get("exit_price"),
                    t.get("pnl_points"),
                    t.get("tighter_stop_triggered", False),
                    t.get("max_drawdown_pts"),
                    t.get("peak_pnl_pts"),
                    t.get("ema_reclaimed", False),
                    t.get("ema_reclaim_start"),
                    t.get("fvgrev_invalid_price"),
                    t.get("expires_at"),
                    t.get("limit_price"),
                )
            )

        trade_columns = [
            "id",
            "ticker",
            "trading_account",
            "direction",
            "entry_price",
            "quantity",
            "initial_quantity",
            "remaining_quantity",
            "trade_alert_qualification_id",
            "manual",
            "tags",
            "price_source",
            "config_snapshot",
            "exit_settings",
            "status",
            "opened_at",
            "backtest_run_id",
            "ema_at_open",
            "closed_at",
            "exit_price",
            "pnl_points",
            "tighter_stop_triggered",
            "max_drawdown_pts",
            "peak_pnl_pts",
            "ema_reclaimed",
            "ema_reclaim_start",
            "fvgrev_invalid_price",
            "expires_at",
            "limit_price",
        ]

        await conn.copy_records_to_table("trades", records=trade_records, columns=trade_columns)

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
    exit_order_id: Optional[str] = None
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

    # Unified SELECT for all trade queries (open, closed, pending)
    _TRADE_SELECT = """
        SELECT
            t.*,
            c.qualification_details,
            c.qualification_trace,
            c.trade_skip_reason,
            ta.source as alert_source,
            ta.tv_alert_message,
            ta.alert_tvid,
            ta.zone_tvid
        FROM trades t
        LEFT JOIN trade_alert_qualifications c ON t.trade_alert_qualification_id = c.id
        LEFT JOIN trade_alerts ta ON c.trade_alert_id = ta.id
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
        """Get non-backtest trades stuck in 'closing' status for longer than threshold."""
        query = f"""
            {self._TRADE_SELECT}
            WHERE t.status = 'closing'
              AND t.backtest_run_id IS NULL
              AND t.ibkr_closing_initiated_at < NOW() - make_interval(secs => $1)
            ORDER BY t.ibkr_closing_initiated_at ASC
        """
        return cast(
            List[TradeRowWithContext],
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

        query = "SELECT * FROM trades WHERE id = $1"
        row = await self.fetchrow(query, trade_id)
        return cast(TradeRow, row) if row else None

    async def find_by_order_id(self, order_id: str) -> Optional[TradeRow]:
        """Find a trade by IBKR order ID via per-bracket order IDs in
        `trade_brackets` or Keryx-issued exit orders in `exit_order_ids`.

        Args:
            order_id: IBKR order ID string

        Returns:
            Trade row or None if not found
        """
        # opened_at DESC is the primary ordering so a fill for a freshly-assigned
        # IBKR orderId can't be mis-matched to an old trade that happened to hold
        # the same orderId in a prior TWS session. Status is the tiebreaker in
        # the rare same-session case. 'cancelled' is included because
        # cancel_pending_trade appends to exit_order_ids before flipping status,
        # so the close fill arrives after the transition.
        row = await self.fetchrow(
            """
            SELECT t.* FROM trades t
            WHERE (
                t.id IN (
                    SELECT trade_id FROM trade_brackets
                    WHERE entry_order_id = $1
                       OR stop_order_id = $1
                       OR tp_order_id = $1
                )
                OR $1 = ANY(t.exit_order_ids)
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
            order_id,
        )
        return cast(TradeRow, row) if row else None

    async def trade_has_brackets(self, trade_id: UUID) -> bool:
        """True if any bracket exists for this trade with a placed parent orderId.

        Replaces the legacy `trade.entry_order_id IS NOT NULL` predicate that
        gated broker-side actions before per-bracket bookkeeping.
        """
        row = await self.fetchrow(
            """
            SELECT 1
            FROM trade_brackets
            WHERE trade_id = $1
              AND entry_order_id IS NOT NULL
            LIMIT 1
            """,
            trade_id,
        )
        return row is not None

    # ------------------------------------------------------------------
    # trade_brackets CRUD (parallel-native-brackets redesign)
    # ------------------------------------------------------------------

    async def create_brackets_for_trade(
        self,
        trade_id: UUID,
        slots: list[tuple[int, int]],
    ) -> list[BracketRow]:
        """Insert N bracket rows for a trade. Returns the inserted rows.

        Args:
            trade_id: parent trade UUID.
            slots: list of (target_index, quantity) pairs. One row per pair.
        """
        if not slots:
            raise ValueError("create_brackets_for_trade: slots must be non-empty")

        rows: list[BracketRow] = []
        for target_index, quantity in slots:
            if quantity <= 0:
                raise ValueError(
                    f"create_brackets_for_trade: target_index={target_index} "
                    f"has non-positive quantity={quantity}"
                )
            row = await self.fetchrow(
                """
                INSERT INTO trade_brackets (trade_id, target_index, quantity)
                VALUES ($1, $2, $3)
                RETURNING *
                """,
                trade_id,
                target_index,
                quantity,
            )
            if row is None:
                raise RuntimeError(
                    f"create_brackets_for_trade: insert returned no row for "
                    f"trade_id={trade_id}, target_index={target_index}"
                )
            rows.append(cast(BracketRow, row))
        return rows

    async def get_brackets_for_trade(self, trade_id: UUID) -> list[BracketRow]:
        """All brackets for a trade, ordered by target_index."""
        results = await self.fetch(
            """
            SELECT * FROM trade_brackets
            WHERE trade_id = $1
            ORDER BY target_index
            """,
            trade_id,
        )
        return [cast(BracketRow, r) for r in results]

    async def get_bracket_by_id(self, bracket_id: UUID) -> Optional[BracketRow]:
        row = await self.fetchrow(
            "SELECT * FROM trade_brackets WHERE id = $1",
            bracket_id,
        )
        return cast(BracketRow, row) if row else None

    async def update_bracket_order_ids(
        self,
        bracket_id: UUID,
        *,
        entry_order_id: Optional[str] = None,
        stop_order_id: Optional[str] = None,
        tp_order_id: Optional[str] = None,
    ) -> None:
        """Set whichever order-id columns were provided. None means "don't change."

        Pass empty string to explicitly clear (rare).
        """
        sets: list[str] = []
        args: list[object] = [bracket_id]
        idx = 2
        if entry_order_id is not None:
            sets.append(f"entry_order_id = ${idx}")
            args.append(entry_order_id or None)
            idx += 1
        if stop_order_id is not None:
            sets.append(f"stop_order_id = ${idx}")
            args.append(stop_order_id or None)
            idx += 1
        if tp_order_id is not None:
            sets.append(f"tp_order_id = ${idx}")
            args.append(tp_order_id or None)
            idx += 1
        if not sets:
            return
        sets.append("updated_at = now()")
        await self.execute(
            f"UPDATE trade_brackets SET {', '.join(sets)} WHERE id = $1",
            *args,
        )

    async def update_bracket_state_row(
        self,
        bracket_id: UUID,
        new_state: str,
        *,
        expected_state: Optional[str] = None,
    ) -> Optional[BracketRow]:
        """Update a bracket's state. CAS variant when expected_state is given.

        Returns the updated row, or None if the CAS check failed.
        Named `_row` to avoid colliding with the trade-level `update_bracket_state`.
        """
        if expected_state is None:
            row = await self.fetchrow(
                """
                UPDATE trade_brackets
                SET bracket_state = $2, updated_at = now()
                WHERE id = $1
                RETURNING *
                """,
                bracket_id,
                new_state,
            )
        else:
            row = await self.fetchrow(
                """
                UPDATE trade_brackets
                SET bracket_state = $2, updated_at = now()
                WHERE id = $1 AND bracket_state = $3
                RETURNING *
                """,
                bracket_id,
                new_state,
                expected_state,
            )
        return cast(BracketRow, row) if row else None

    async def find_bracket_by_order_id(self, order_id: str) -> Optional[BracketRow]:
        """Locate the bracket whose parent / stop / TP matches `order_id`.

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
            """
            SELECT b.* FROM trade_brackets b
            JOIN trades t ON t.id = b.trade_id
            WHERE b.entry_order_id = $1
               OR b.stop_order_id = $1
               OR b.tp_order_id = $1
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
            order_id,
        )
        return cast(BracketRow, row) if row else None

    async def append_exit_order_id(self, trade_id: UUID, order_id: str) -> None:
        """Append an exit order ID to the trade's exit_order_ids array."""
        await self.execute(
            """
            UPDATE trades
            SET exit_order_ids = array_append(exit_order_ids, $2)
            WHERE id = $1
            """,
            trade_id,
            order_id,
        )

    async def set_closing(self, trade_id: UUID, initiated_at: datetime, exit_reason: str) -> None:
        """Transition a trade to 'closing' state (awaiting IBKR fill confirmation)."""
        await self.execute(
            """
            UPDATE trades
            SET status = 'closing',
                ibkr_closing_initiated_at = $2,
                ibkr_pending_exit_reason = $3
            WHERE id = $1
            """,
            trade_id,
            initiated_at,
            exit_reason,
        )

    async def revert_closing(self, trade_id: UUID) -> None:
        """Revert a trade from 'closing' back to 'open' (exit order failed)."""
        await self.execute(
            """
            UPDATE trades
            SET status = 'open',
                ibkr_closing_initiated_at = NULL,
                ibkr_pending_exit_reason = NULL
            WHERE id = $1 AND status = 'closing'
            """,
            trade_id,
        )

    async def get_closing_trades(self, ticker: str) -> List[TradeRow]:
        """Get trades in 'closing' state for a given ticker (non-backtest only)."""
        rows = await self.fetch(
            """
            SELECT * FROM trades
            WHERE status = 'closing'
              AND ticker = $1
              AND backtest_run_id IS NULL
            ORDER BY ibkr_closing_initiated_at ASC
            """,
            ticker,
        )
        return [cast(TradeRow, dict(r)) for r in rows]

    async def get_aggregate_position_by_ticker(self) -> Dict[str, int]:
        """Sum remaining_quantity by ticker for open+closing non-backtest trades (signed by direction)."""
        rows = await self.fetch(
            """
            SELECT ticker, direction, SUM(remaining_quantity)::int AS total_qty
            FROM trades
            WHERE status IN ('open', 'closing')
              AND backtest_run_id IS NULL
            GROUP BY ticker, direction
            """,
        )
        result: Dict[str, int] = {}
        for row in rows:
            ticker = row["ticker"]
            qty = row["total_qty"] or 0
            # Sign: long is positive, short is negative
            if row["direction"] in ("bearish", "short"):
                qty = -qty
            result[ticker] = result.get(ticker, 0) + qty
        return result

    async def get_pending_trades(
        self, today_start: Optional[datetime] = None
    ) -> List[TradeRowWithContext]:
        """
        Get pending limit orders with confidence data, including cancelled ones.

        Returns both active pending orders AND cancelled pending orders (those that
        were cancelled manually, at EOD, or invalidated by price movement).

        Args:
            today_start: If provided, only returns pending trades created on or after this time.
                        Used by dashboard to show only current day's pending orders.

        Returns:
            List of pending trade rows (active and cancelled)
        """
        # Include: active pending orders + cancelled pending orders (live only)
        pending_filter = """
            t.status IN ('pending', 'cancelled', 'expired', 'invalidated')
            AND t.backtest_run_id IS NULL
        """
        if today_start:
            query = f"""
                SELECT
                    t.*,
                    c.qualification_details,
                    c.qualification_trace,
                    ta.source as alert_source
                FROM trades t
                LEFT JOIN trade_alert_qualifications c ON t.trade_alert_qualification_id = c.id
                LEFT JOIN trade_alerts ta ON c.trade_alert_id = ta.id
                WHERE {pending_filter} AND t.opened_at >= $1
                ORDER BY t.opened_at ASC
            """
            return cast(List[TradeRowWithContext], await self.fetch(query, today_start))
        else:
            query = f"""
                SELECT
                    t.*,
                    c.qualification_details,
                    c.qualification_trace,
                    ta.source as alert_source
                FROM trades t
                LEFT JOIN trade_alert_qualifications c ON t.trade_alert_qualification_id = c.id
                LEFT JOIN trade_alerts ta ON c.trade_alert_id = ta.id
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
            FROM trades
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

        # Live mode: Fetch rows and sum in Python (avoids hardcoding multiplier in SQL)
        opened_filter = "AND opened_at >= $3" if opened_after else ""
        if backtest_run_id:
            query = f"""
                SELECT pnl_points, ticker, initial_quantity
                FROM trades
                WHERE status = 'closed'
                AND closed_at >= $1
                AND backtest_run_id = $2
                {opened_filter}
            """
            params: list[object] = [today_start, backtest_run_id]
            if opened_after:
                params.append(opened_after)
            rows = await self.fetch(query, *params)
        else:
            opened_filter_live = "AND opened_at >= $2" if opened_after else ""
            query = f"""
                SELECT pnl_points, ticker, initial_quantity
                FROM trades
                WHERE status = 'closed'
                AND closed_at >= $1
                AND backtest_run_id IS NULL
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
            remaining_qty = trade.get("remaining_quantity", trade.get("quantity", 1))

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
        """
        Cancel a pending trade.

        Args:
            trade_id: The trade UUID
            status: Cancellation status. Values:
                - 'cancelled': Manual cancellation by user (default)
                - 'expired': Time-based expiration or market closed
                - 'invalidated': Trade engine criteria met (e.g., fvgrev_invalid_price violated)
            closed_at: Override for closed_at timestamp (used in backtesting for simulation time).
                       If None, uses NOW().

        Returns:
            Command result string (e.g., 'UPDATE 1')
        """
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

        # Live path
        if closed_at is not None:
            query = """
                UPDATE trades
                SET status = $2, closed_at = $3
                WHERE id = $1
            """
            result = await self.execute(query, trade_id, status, closed_at)
        else:
            query = """
                UPDATE trades
                SET status = $2, closed_at = NOW()
                WHERE id = $1
            """
            result = await self.execute(query, trade_id, status)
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
            UPDATE trades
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
                    UPDATE trades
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
                    UPDATE trades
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
                UPDATE trades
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

    async def update_bracket_state(
        self,
        trade_id: UUID,
        new_state: str,
        expected_state: Optional[str] = None,
    ) -> Optional[TradeRow]:
        """Atomic transition of trades.bracket_state.

        If expected_state is provided, the update only happens when the row's
        current bracket_state matches; this prevents racing transitions from
        clobbering each other (e.g., concurrent recovery and live placement).

        Returns the updated row, or None if the row didn't exist or the
        expected_state didn't match.
        """
        if expected_state is not None:
            query = """
                UPDATE trades
                SET bracket_state = $1
                WHERE id = $2 AND bracket_state = $3
                RETURNING *
            """
            row = await self.fetchrow(query, new_state, trade_id, expected_state)
        else:
            query = """
                UPDATE trades
                SET bracket_state = $1
                WHERE id = $2
                RETURNING *
            """
            row = await self.fetchrow(query, new_state, trade_id)
        return cast(TradeRow, row) if row else None

    async def activate_pending_to_open(self, trade_id: UUID) -> Optional[TradeRow]:
        """Atomic entry-fill transition: bracket_state awaiting_entry → open,
        and (for manual-pending rows) status pending → open in the same UPDATE.

        Single UPDATE so position_monitor / dashboard / reconciler can never
        observe a window where bracket_state has advanced but status is still
        'pending'. The CASE on status is a no-op for direct-alert rows that
        started at status='open'.

        Returns the updated row, or None if the CAS guard didn't match.
        """
        if _bt_cache is not None:
            cached = _bt_cache.get(str(trade_id))
            if cached is None or cached.get("bracket_state") != "awaiting_entry":
                return None
            cached["bracket_state"] = "open"
            if cached.get("status") == "pending":
                cached["status"] = "open"
            _bump_generation()
            return cast(TradeRow, cached)

        query = """
            UPDATE trades
            SET bracket_state = 'open',
                status = CASE WHEN status = 'pending' THEN 'open' ELSE status END
            WHERE id = $1 AND bracket_state = 'awaiting_entry'
            RETURNING *
        """
        row = await self.fetchrow(query, trade_id)
        return cast(TradeRow, row) if row else None

    async def reset_pending_for_resubmit(self, trade_id: UUID) -> Optional[TradeRow]:
        """Atomic reset for the edit cancel-and-recreate flow.

        Flips bracket_state back to 'pending' and deletes the trade's
        cancelled/pending trade_brackets rows in one statement so the
        next submit_bracket doesn't collide on UNIQUE (trade_id,
        target_index). Non-terminal bracket rows (open/closing/etc.) are
        preserved by the bracket-state filter. CAS-guarded on bracket_state
        IN ('cancelled','pending').

        Returns the updated row, or None if the CAS didn't match.
        """
        if _bt_cache is not None:
            cached = _bt_cache.get(str(trade_id))
            if cached is None or cached.get("bracket_state") not in ("cancelled", "pending"):
                return None
            cached["bracket_state"] = "pending"
            _bump_generation()
            return cast(TradeRow, cached)

        query = """
            WITH reset AS (
                UPDATE trades
                SET bracket_state = 'pending'
                WHERE id = $1 AND bracket_state IN ('cancelled', 'pending')
                RETURNING *
            ),
            cleanup AS (
                DELETE FROM trade_brackets
                WHERE trade_id IN (SELECT id FROM reset)
                  AND bracket_state IN ('cancelled', 'pending')
            )
            SELECT * FROM reset
        """
        row = await self.fetchrow(query, trade_id)
        return cast(TradeRow, row) if row else None

    async def get_trades_by_bracket_state(
        self, states: list[str], trading_account: Optional[str] = None
    ) -> List[TradeRow]:
        """Fetch trades whose bracket_state is in the provided list.

        Used by BracketController.recover_on_startup to find trades in
        transient lifecycle states that need reconciliation.
        """
        if not states:
            return []
        if trading_account:
            query = """
                SELECT * FROM trades
                WHERE bracket_state = ANY($1) AND trading_account = $2
                ORDER BY opened_at ASC
            """
            rows = await self.fetch(query, states, trading_account)
        else:
            query = """
                SELECT * FROM trades
                WHERE bracket_state = ANY($1)
                ORDER BY opened_at ASC
            """
            rows = await self.fetch(query, states)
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
            "UPDATE trades SET entry_price = $1 WHERE id = $2 RETURNING *",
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
            UPDATE trades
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
            "FROM trades WHERE id = $1 AND status = 'closed'",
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
            "UPDATE trades SET exit_price = $1, pnl_points = $2 "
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
            "SELECT direction, entry_price FROM trades WHERE id = $1",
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
        order_id: str,
        new_exit_price: float,
    ) -> Optional[Decimal]:
        """
        Reconcile a trade_exits row matching a specific exit_order_id.

        Falls back to latest row if no row matches the order_id (pre-migration exits).

        Args:
            trade_id: The trade UUID
            order_id: IBKR order ID string
            new_exit_price: Actual VWAP fill price from IBKR

        Returns:
            The old exit price (for slippage logging), or None if no exit found
        """
        trade = await self.fetchrow(
            "SELECT direction, entry_price FROM trades WHERE id = $1",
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

        # Try matching by exit_order_id first
        old_row = await self.fetchrow(
            "SELECT id, exit_price FROM trade_exits WHERE trade_id = $1 AND exit_order_id = $2",
            trade_id,
            order_id,
        )
        if not old_row:
            # Fallback: latest exit row (for pre-migration exits without order_id)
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
            "SELECT id, ticker, initial_quantity, status FROM trades WHERE id = $1",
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
            "UPDATE trades SET exit_price = $1, pnl_points = $2 WHERE id = $3 RETURNING *",
            Decimal(str(round(float(avg_exit), 2))) if avg_exit else None,
            Decimal(str(round(pnl_points_value, 2))),
            trade_id,
        )
        return cast(TradeRow, row) if row else None

    async def set_exit_order_id(self, exit_id: UUID, order_id: str) -> None:
        """Set the IBKR exit_order_id on a trade_exits row."""
        await self.execute(
            "UPDATE trade_exits SET exit_order_id = $2 WHERE id = $1",
            exit_id,
            order_id,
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

        base_query = """
            SELECT
                t.*,
                c.qualification_details,
                ta.source as alert_source
            FROM trades t
            LEFT JOIN trade_alert_qualifications c ON t.trade_alert_qualification_id = c.id
            LEFT JOIN trade_alerts ta ON c.trade_alert_id = ta.id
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

        Args:
            ticker: Ticker symbol

        Returns:
            List of pending trade rows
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
            SELECT * FROM trades
            WHERE status = 'pending' AND ticker = $1
            ORDER BY opened_at ASC
        """
        return cast(List[TradeRow], await self.fetch(query, ticker))

    async def count_closed_trades(self, since: datetime) -> int:
        """Get count of closed trades since a given time."""
        query = """
            SELECT COUNT(*) FROM trades
            WHERE status = 'closed' AND closed_at >= $1
        """
        result = await self.fetchval(query, since)
        return result or 0

    async def count_pending_trades(self, since: datetime) -> int:
        """Get count of pending trades since a given time."""
        query = """
            SELECT COUNT(*) FROM trades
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
            "UPDATE trades SET peak_pnl_pts = $1 WHERE id = $2", peak_pnl_pts, trade_id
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
            "UPDATE trades SET max_drawdown_pts = $1 WHERE id = $2", max_drawdown_pts, trade_id
        )

    async def activate_tighter_stop(
        self, trade_id: UUID, stop_price: float, level: str = "auto_tightened"
    ) -> None:
        """
        Activate tighter stop — sets tighter_stop_triggered = TRUE and updates
        stop_loss.price to the specified absolute price in exit_settings JSONB.

        In backtest mode, only updates cache (final state written at trade close).

        Args:
            trade_id: The trade UUID
            stop_price: Absolute stop price
            level: Stop level label (e.g., "auto_tightened", "stop_on_tp")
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
            UPDATE trades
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
            "UPDATE trades SET tighter_stop_triggered = TRUE WHERE id = $1",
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

        await self.execute("DELETE FROM trades WHERE id = $1", trade_id)

    async def get_all_open_trades(self) -> List[TradeRow]:
        """
        Get all open trades (for EOD closing).

        Returns:
            List of open trade rows
        """
        return cast(List[TradeRow], await self.fetch("SELECT * FROM trades WHERE status = 'open'"))

    async def get_active_trades(self) -> List[TradeRow]:
        """Open + pending trades — every row whose IBKR order IDs may be live.

        Reconciliation's orphan-order check needs the broader set: a pending
        trade has a working entry LMT (and, post-attached-stop, a server-held
        guard stop) at IBKR before its parent fills, so its entry_order_id
        and stop_order_id must be in the known-orders set. ``get_all_open_trades``
        only returns status='open', which lets the orphan check false-flag
        Keryx's own working LMTs.

        Excludes 'closing' (mid-exit divergence is expected) and pre-submit
        states ('cancelled', 'expired', 'invalidated', 'closed').
        """
        return cast(
            List[TradeRow],
            await self.fetch("SELECT * FROM trades WHERE status IN ('open', 'pending')"),
        )

    async def create_trade(self, trade_data: TradeCreateInput) -> TradeRow:
        """
        Create a new open trade.

        Supports futures (MES, MNQ) and stocks/ETFs (SPY, QQQ).

        Args:
            trade_data: Dict with trade fields:
                - ticker, trading_account, direction, entry_price, quantity
                - exit_settings: JSONB with stop_loss, take_profit config
                - And optional: trade_alert_qualification_id, entry_order_id,
                  live, tags, price_source, config_snapshot, manual

        Returns:
            Created trade as dict
        """
        import json

        # For backtesting, use simulation_timestamp as opened_at; otherwise defaults to NOW()
        opened_at = trade_data.get("opened_at")

        # Normalize direction to long/short (from bullish/bearish)
        direction = _normalize_direction(trade_data.get("direction", "long"))

        quantity = trade_data.get("quantity", 1)

        # Backtest fast path: build trade dict locally, skip DB INSERT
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
                    "quantity": quantity,
                    "initial_quantity": quantity,
                    "remaining_quantity": quantity,
                    "trade_alert_qualification_id": trade_data.get("trade_alert_qualification_id"),
                    "manual": trade_data.get("manual", False),
                    "tags": trade_data.get("tags", ""),
                    "price_source": trade_data.get("price_source", "live"),
                    "config_snapshot": trade_data.get("config_snapshot"),
                    "exit_settings": trade_data.get(
                        "exit_settings"
                    ),  # Keep as dict (no JSON serialization)
                    "status": "open",
                    "opened_at": opened_at or datetime.now(timezone.utc),
                    "closed_at": None,
                    "exit_price": None,
                    "pnl_points": None,
                    "tighter_stop_triggered": False,
                    "max_drawdown_pts": Decimal("0"),
                    "peak_pnl_pts": Decimal("0"),
                    "ema_reclaimed": False,
                    "ema_reclaim_start": None,
                    "backtest_run_id": trade_data.get("backtest_run_id"),
                    "ema_at_open": trade_data.get("ema_at_open"),
                    "fvgrev_invalid_price": trade_data.get("fvgrev_invalid_price"),
                    "expires_at": trade_data.get("expires_at"),
                    "limit_price": None,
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

        # Live path: serialize exit_settings dict to JSON string for asyncpg
        exit_settings = trade_data.get("exit_settings")
        if isinstance(exit_settings, dict):
            exit_settings = json.dumps(exit_settings)

        trade = await self.fetchrow(
            """
            INSERT INTO trades (
                ticker, trading_account, direction, entry_price, quantity,
                initial_quantity, remaining_quantity,
                trade_alert_qualification_id, manual,
                tags, price_source,
                config_snapshot, exit_settings, status, opened_at,
                backtest_run_id, ema_at_open, contract_ticker
            ) VALUES (
                $1, $2, $3, $4, $5,
                $5, $5,
                $6, $7,
                $8, $9,
                $10, $11, 'open', COALESCE($12, NOW()),
                $13, $14, $15
            ) RETURNING *
        """,
            trade_data.get("ticker"),
            trade_data.get("trading_account"),
            direction,  # Normalized to long/short
            trade_data.get("entry_price"),
            quantity,
            trade_data.get("trade_alert_qualification_id"),
            trade_data.get("manual", False),
            trade_data.get("tags", ""),
            trade_data.get("price_source", "live"),
            trade_data.get("config_snapshot"),
            exit_settings,  # JSONB (serialized to JSON string)
            opened_at,  # For backtesting, uses simulation_timestamp
            trade_data.get("backtest_run_id"),  # Link to backtest run
            trade_data.get("ema_at_open"),  # EMA price at trade entry for exit tracking
            trade_data.get("contract_ticker"),  # IBKR resolved contract (e.g., "MNQM6")
        )
        assert trade is not None  # INSERT RETURNING always returns a row
        result = cast(TradeRow, dict(trade))
        return result

    async def create_pending_trade(self, trade_data: TradeCreateInput) -> TradeRow:
        """
        Create a pending (limit order) trade.

        Supports futures (MES, MNQ) and stocks/ETFs (SPY, QQQ).

        Args:
            trade_data: Dict with trade fields:
                - trade_alert_qualification_id, ticker, direction, quantity
                - entry_price, limit_price
                - trading_account
                - exit_settings: JSONB with stop_loss, take_profit config
                - And optional: opened_at (for backtesting with simulation timestamp)

        Returns:
            Created pending trade as dict
        """
        # Normalize direction to long/short (from bullish/bearish)
        direction = _normalize_direction(trade_data.get("direction", "long"))

        quantity = trade_data.get("quantity", 1)

        # Backtest fast path: build pending trade dict locally, skip DB INSERT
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
                    "quantity": quantity,
                    "initial_quantity": quantity,
                    "remaining_quantity": quantity,
                    "entry_price": Decimal(str(trade_data.get("entry_price", 0))),
                    "status": "pending",
                    "limit_price": trade_data.get("limit_price"),
                    "trading_account": trade_data.get("trading_account"),
                    "exit_settings": trade_data.get("exit_settings"),  # Keep as dict
                    "opened_at": trade_data.get("opened_at") or datetime.now(timezone.utc),
                    "fvgrev_invalid_price": trade_data.get("fvgrev_invalid_price"),
                    "expires_at": trade_data.get("expires_at"),
                    "backtest_run_id": trade_data.get("backtest_run_id"),
                    # Defaults for fields not set at pending creation
                    "closed_at": None,
                    "exit_price": None,
                    "pnl_points": None,
                    "tighter_stop_triggered": False,
                    "max_drawdown_pts": Decimal("0"),
                    "peak_pnl_pts": Decimal("0"),
                    "tags": "",
                    "price_source": "live",
                    "config_snapshot": None,
                    "manual": False,
                    "ema_reclaimed": False,
                    "ema_reclaim_start": None,
                    "ema_at_open": None,
                },
            )
            cached = _normalize_for_cache(cast(TradeRowWithContext, result))
            if "alert_source" in trade_data:
                cached["alert_source"] = trade_data["alert_source"]
            _bt_cache[str(trade_id)] = cached
            _bt_active_count += 1
            _bump_generation()
            return result

        # Live path: serialize exit_settings dict to JSON string for asyncpg
        exit_settings = trade_data.get("exit_settings")
        if isinstance(exit_settings, dict):
            exit_settings = json.dumps(exit_settings)

        trade_id = await self.fetchval(
            """
            INSERT INTO trades (
                trade_alert_qualification_id, ticker, direction, quantity,
                initial_quantity, remaining_quantity,
                entry_price, status, limit_price,
                trading_account, exit_settings,
                opened_at, fvgrev_invalid_price, expires_at, backtest_run_id
            ) VALUES (
                $1, $2, $3, $4,
                $4, $4,
                $5, 'pending', $6,
                $7, $8,
                COALESCE($9, NOW()), $10, $11, $12
            ) RETURNING id
        """,
            trade_data.get("trade_alert_qualification_id"),
            trade_data.get("ticker"),
            direction,  # Normalized to long/short
            quantity,
            trade_data.get("entry_price"),
            trade_data.get("limit_price"),
            trade_data.get("trading_account"),
            exit_settings,  # JSONB serialized to JSON string
            trade_data.get("opened_at"),  # For backtesting with simulation timestamp
            trade_data.get("fvgrev_invalid_price"),  # Price that invalidates pending order
            trade_data.get("expires_at"),  # Time-based expiration (e.g., 30 min for REV retrace)
            trade_data.get("backtest_run_id"),  # Link to backtest run
        )

        # Fetch the created pending trade
        trade = await self.fetchrow("SELECT * FROM trades WHERE id = $1", trade_id)
        assert trade is not None  # Just inserted, must exist
        result = cast(TradeRow, dict(trade))
        return result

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
        # Backtest fast path: update cache directly, skip DB UPDATE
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
            # Atomic terminal transition: status and bracket_state move together so
            # the reconciler doesn't catch a window where status=closed while
            # bracket_state is still 'open' with stale order IDs.
            if cached.get("bracket_state") != "closed_emergency":
                cached["bracket_state"] = "closed"
            peak = exit_data.get("peak_pnl_pts")
            if peak is not None:
                cached["peak_pnl_pts"] = peak

            _bt_active_count -= 1
            _bump_generation()
            return cast(TradeRow, cached)

        # Live path
        closed_at = exit_data.get("closed_at")

        # Move bracket_state to a terminal value in the same UPDATE as status.
        # Preserve 'closed_emergency' if that's where the trade landed; otherwise
        # 'closed'. Without this, reconciliation can race the close path and
        # see status=closed AND bracket_state=open AND stale stop_order_id —
        # firing transient stale_ref / unprotected_position alerts (the 8:38
        # PT 6e97dd46 pattern on 2026-04-30).
        updated = await self.fetchrow(
            """
            UPDATE trades
            SET closed_at = COALESCE($5, NOW()),
                exit_price = $1,
                pnl_points = $2,
                max_drawdown_pts = $3,
                peak_pnl_pts = COALESCE($4, peak_pnl_pts),
                status = 'closed',
                remaining_quantity = 0,
                bracket_state = CASE
                    WHEN bracket_state = 'closed_emergency' THEN 'closed_emergency'
                    ELSE 'closed'
                END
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
        result = cast(TradeRow, dict(updated))
        return result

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
            FROM trades t
            JOIN trade_alert_qualifications c ON t.trade_alert_qualification_id = c.id
            WHERE c.trade_alert_id = $1
            LIMIT 1
        """
        row = await self.fetchrow(query, alert_id)
        return cast(TradeRow, row) if row else None

    async def get_pending_limit_orders(self) -> List[PendingOrderSummaryDict]:
        """
        Get pending limit orders that should be cancelled at market close.

        Returns:
            List of PendingOrderSummaryDict with id, direction, limit_price
        """
        return cast(
            List[PendingOrderSummaryDict],
            await self.fetch(
                """
            SELECT id, direction, limit_price FROM trades
            WHERE status = 'pending'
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
        result = await self.fetchval("SELECT EXISTS(SELECT 1 FROM trades WHERE status = 'open')")
        return result or False

    async def update_pending_trade_fields(
        self, trade_id: UUID, updates: PendingTradeUpdateInput
    ) -> Optional[TradeRow]:
        """
        Update multiple fields on a pending trade.

        Args:
            trade_id: The trade UUID
            updates: Dict of field -> value to update. Supported fields:
                - direction, limit_price, entry_price (direct columns)
                - quantity (writes quantity, initial_quantity, remaining_quantity)
                - price_stop_loss, price_profit_target (stored in exit_settings)
                - targets (replaces exit_settings.targets array)

        Returns:
            Updated trade as dict, or None if not found
        """
        set_clauses = []
        params = []
        param_idx = 1

        direct_fields = {
            "direction": "direction",
            "limit_price": "limit_price",
            "entry_price": "entry_price",
        }

        exit_settings_paths = {
            "price_stop_loss": "{stop_loss,price}",
            "price_profit_target": "{take_profit,static_price}",
        }

        exit_settings_updates: list[tuple[str, object]] = []
        targets_value: Optional[list[TargetDict]] = None

        for field, value in updates.items():
            if field in direct_fields:
                set_clauses.append(f"{direct_fields[field]} = ${param_idx}")
                params.append(value)
                param_idx += 1
            elif field == "quantity":
                set_clauses.append(
                    f"quantity = ${param_idx}, "
                    f"initial_quantity = ${param_idx}, "
                    f"remaining_quantity = ${param_idx}"
                )
                params.append(value)
                param_idx += 1
            elif field in exit_settings_paths:
                exit_settings_updates.append((exit_settings_paths[field], value))
            elif field == "targets":
                targets_value = cast(Optional[list[TargetDict]], value)

        if exit_settings_updates or targets_value is not None:
            expr = "COALESCE(exit_settings, '{}')"
            for path, value in exit_settings_updates:
                expr = f"jsonb_set({expr}, '{path}', to_jsonb(${param_idx}::numeric))"
                params.append(value)
                param_idx += 1
            if targets_value is not None:
                expr = f"jsonb_set({expr}, '{{targets}}', ${param_idx}::jsonb)"
                params.append(json.dumps(targets_value))
                param_idx += 1
            set_clauses.append(f"exit_settings = {expr}")

        if not set_clauses:
            return None

        params.append(trade_id)

        query = f"""
            UPDATE trades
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
                    "exit_order_id": exit_data.exit_order_id,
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
                exit_reason, pnl_points, closed_at, exit_order_id, level_tvid,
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
                    exit_data.exit_order_id,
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
        Atomically decrement remaining_quantity on an open trade.

        Returns the post-decrement value on success, or None when the
        row does not match — i.e. the trade is no longer open or a
        concurrent caller has drained ``remaining_quantity`` below
        ``slice_qty``.
        """
        if slice_qty <= 0:
            raise ValueError(f"slice_qty must be positive, got {slice_qty}")

        if _bt_cache is not None:
            cached = _bt_cache.get(str(trade_id))
            if cached is None or cached.get("status") != "open":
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
                UPDATE trades
                   SET remaining_quantity = remaining_quantity - $1
                 WHERE id = $2
                   AND status = 'open'
                   AND remaining_quantity >= $1
             RETURNING remaining_quantity
                """,
                slice_qty,
                trade_id,
            ),
        )

    async def adjust_quantity_after_cancel(self, trade_id: UUID, removed_qty: int) -> Optional[int]:
        """Reduce ``initial_quantity`` and ``remaining_quantity`` by
        ``removed_qty``. Used by the LMT first-fill-wins path when a
        sibling parent is cancelled before fill.

        Returns the new ``remaining_quantity`` on success, or None if the
        trade isn't in a resizeable status.
        """
        if removed_qty <= 0:
            raise ValueError(f"removed_qty must be positive, got {removed_qty}")

        if _bt_cache is not None:
            cached = _bt_cache.get(str(trade_id))
            if cached is None or cached.get("status") not in _ADJUST_QTY_STATUSES:
                return None
            cached["initial_quantity"] = max(
                int(cached.get("initial_quantity") or 0) - removed_qty, 0
            )
            new_remaining = max(int(cached.get("remaining_quantity") or 0) - removed_qty, 0)
            cached["remaining_quantity"] = new_remaining
            return new_remaining

        return cast(
            Optional[int],
            await self.fetchval(
                """
                UPDATE trades
                   SET initial_quantity = GREATEST(initial_quantity - $1, 0),
                       remaining_quantity = GREATEST(remaining_quantity - $1, 0)
                 WHERE id = $2
                   AND status = ANY($3::text[])
             RETURNING remaining_quantity
                """,
                removed_qty,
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
            "UPDATE trades SET exit_settings = $1::jsonb WHERE id = $2",
            json.dumps(exit_settings),
            trade_id,
        )

    async def set_exit_settings_field(self, trade_id: UUID, field: str, value: object) -> None:
        """Set a top-level field in exit_settings JSONB."""
        await self.execute(
            "UPDATE trades SET exit_settings = jsonb_set("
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
        """Batch fetch trade_brackets for multiple trades, ordered by target_index."""
        if not trade_ids:
            return {}

        rows = await self.fetch(
            """
            SELECT * FROM trade_brackets
            WHERE trade_id = ANY($1)
            ORDER BY trade_id, target_index ASC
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
                SELECT * FROM trades
                WHERE status = 'open'
                AND ticker = $1
                AND trading_account = $2
                AND remaining_quantity > 0
                ORDER BY opened_at ASC
            """
            rows = await self.fetch(query, ticker, account_name)
        else:
            query = """
                SELECT * FROM trades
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
            UPDATE trades
            SET exit_settings = COALESCE(exit_settings, '{}') || $1::jsonb
            WHERE id = $2 AND status = 'open'
            RETURNING *
        """
        row = await self.fetchrow(query, patch_json, trade_id)

        return cast(TradeRow, dict(row)) if row else None
