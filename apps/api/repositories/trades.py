"""
Trade Repository

Handles all database operations for trades (positions).
"""

import json
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Dict, List, Optional, Union, cast
from uuid import UUID

from domain.types import (
    PendingOrderSummaryDict,
    PendingTradeUpdateInput,
    ScaleOutTargetDict,
    TradeCloseInput,
    TradeCreateInput,
    TradeExitRow,
    TradePnlRow,
    TradeRow,
    TradeRowWithContext,
)
from .base import BaseRepository

# =============================================================================
# Backtest Trade Cache — Write-through in-memory cache for backtest mode.
# Reads served from memory (zero DB round-trips), writes always go to DB
# AND update cache. Enabled by backtest_service before replay, disabled
# in its finally block. Same pattern as _backtest_config_cache in
# alert_subscriber.py.
# =============================================================================
_bt_cache: dict[str, TradeRowWithContext] | None = None  # trade_id -> trade; None = disabled
_bt_exits: dict[str, list[TradeExitRow]] | None = None  # trade_id -> [partial exits]
_bt_cache_generation: int = 0  # Incremented on every cache mutation (for change detection)


def enable_backtest_trade_cache() -> None:
    """Enable the in-memory trade cache for backtest mode."""
    global _bt_cache, _bt_exits, _bt_cache_generation
    _bt_cache = {}
    _bt_exits = {}
    _bt_cache_generation = 0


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
    global _bt_cache, _bt_exits, _bt_cache_generation
    _bt_cache = None
    _bt_exits = None
    _bt_cache_generation = 0


def _normalize_for_cache(row: TradeRowWithContext) -> TradeRowWithContext:
    """Ensure exit_settings is a dict in cached rows.

    asyncpg may return JSONB as a string depending on how the value was
    passed.  Downstream cache mutations (e.g. move_stop_to_breakeven)
    assume exit_settings is a dict, so we normalize here.
    """
    es = row.get("exit_settings")
    if isinstance(es, str):
        row["exit_settings"] = json.loads(es)
    return row


def _bump_generation() -> None:
    """Increment cache generation counter (signals equity recomputation needed)."""
    global _bt_cache_generation
    _bt_cache_generation += 1


def has_open_or_pending_trades() -> bool:
    """Check if any open or pending trades exist in the cache.

    Only valid when cache is enabled (backtest mode).
    Returns True if cache is disabled (conservative fallback).
    """
    if _bt_cache is None:
        return True  # Conservative: assume trades exist if cache disabled
    return any(t.get("status") in ("open", "pending") for t in _bt_cache.values())


@dataclass
class PartialExitInput:
    """Input for creating a partial exit record."""

    trade_id: UUID
    exit_sequence: int
    quantity: int
    exit_price: float
    exit_reason: str
    pnl_points: float
    pnl_dollars: float
    closed_at: datetime


def _normalize_direction(direction: str) -> str:
    """Normalize direction from bullish/bearish to long/short for storage."""
    if direction == "bullish":
        return "long"
    elif direction == "bearish":
        return "short"
    return direction  # Already 'long' or 'short'


class TradeRepository(BaseRepository):
    """Repository for trade data access."""

    # Common columns for closed trade queries
    # Note: stop/target prices are extracted from exit_settings JSONB by transformers
    _CLOSED_TRADE_SELECT = """
        SELECT
            t.id, t.opened_at, t.closed_at, t.ticker, t.trading_account, t.direction,
            t.entry_price, t.exit_price,
            t.pnl_pct, t.pnl_dollars,
            t.live, t.tags, t.manual, t.breakeven_triggered,
            t.peak_pnl_pct, t.max_drawdown_pct, t.price_source,
            t.quantity, t.exit_settings,
            t.initial_quantity, t.remaining_quantity,
            t.backtest_run_id,
            c.qualification_details,
            c.qualification_trace,
            ta.source as alert_source
        FROM trades t
        LEFT JOIN trade_alert_qualifications c ON t.trade_alert_qualification_id = c.id
        LEFT JOIN trade_alerts ta ON c.trade_alert_id = ta.id
    """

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

    async def get_open_trades(
        self, today_start: Optional[datetime] = None
    ) -> List[TradeRowWithContext]:
        """
        Get open trades with confidence data.

        Args:
            today_start: If provided, only returns trades opened on or after this time.
                        Used by dashboard to show only current day's trades.

        Returns:
            List of open trade rows with confidence info
        """
        if today_start:
            query = """
                SELECT
                    t.*,
                    c.qualification_details,
                    c.qualification_trace,
                    ta.source as alert_source
                FROM trades t
                LEFT JOIN trade_alert_qualifications c ON t.trade_alert_qualification_id = c.id
                LEFT JOIN trade_alerts ta ON c.trade_alert_id = ta.id
                WHERE t.status = 'open' AND t.opened_at >= $1
                ORDER BY t.opened_at ASC
            """
            return cast(List[TradeRowWithContext], await self.fetch(query, today_start))
        else:
            query = """
                SELECT
                    t.*,
                    c.qualification_details,
                    c.qualification_trace,
                    ta.source as alert_source
                FROM trades t
                LEFT JOIN trade_alert_qualifications c ON t.trade_alert_qualification_id = c.id
                LEFT JOIN trade_alerts ta ON c.trade_alert_id = ta.id
                WHERE t.status = 'open'
                ORDER BY t.opened_at ASC
            """
            return cast(List[TradeRowWithContext], await self.fetch(query))

    async def get_open_trades_by_run_id(
        self, run_id: UUID, today_start: Optional[datetime] = None
    ) -> List[TradeRowWithContext]:
        """
        Get open trades for a specific backtest run with confidence data.

        Args:
            run_id: Backtest run UUID
            today_start: Optional start of day filter

        Returns:
            List of open trade rows from the specified backtest run
        """
        if today_start:
            query = """
                SELECT
                    t.*,
                    c.qualification_details,
                    c.qualification_trace,
                    ta.source as alert_source
                FROM trades t
                LEFT JOIN trade_alert_qualifications c ON t.trade_alert_qualification_id = c.id
                LEFT JOIN trade_alerts ta ON c.trade_alert_id = ta.id
                WHERE t.status = 'open'
                AND t.backtest_run_id = $1
                AND t.opened_at >= $2
                ORDER BY t.opened_at ASC
            """
            return cast(List[TradeRowWithContext], await self.fetch(query, run_id, today_start))
        else:
            query = """
                SELECT
                    t.*,
                    c.qualification_details,
                    c.qualification_trace,
                    ta.source as alert_source
                FROM trades t
                LEFT JOIN trade_alert_qualifications c ON t.trade_alert_qualification_id = c.id
                LEFT JOIN trade_alerts ta ON c.trade_alert_id = ta.id
                WHERE t.status = 'open'
                AND t.backtest_run_id = $1
                ORDER BY t.opened_at ASC
            """
            return cast(List[TradeRowWithContext], await self.fetch(query, run_id))

    async def get_open_trades_non_backtest(
        self, today_start: Optional[datetime] = None
    ) -> List[TradeRowWithContext]:
        """
        Get open trades that are NOT from a backtest (live/sim trades).

        Args:
            today_start: Optional start of day filter

        Returns:
            List of open trade rows where backtest_run_id IS NULL
        """
        if today_start:
            query = """
                SELECT
                    t.*,
                    c.qualification_details,
                    c.qualification_trace,
                    ta.source as alert_source
                FROM trades t
                LEFT JOIN trade_alert_qualifications c ON t.trade_alert_qualification_id = c.id
                LEFT JOIN trade_alerts ta ON c.trade_alert_id = ta.id
                WHERE t.status = 'open'
                AND t.backtest_run_id IS NULL
                AND t.opened_at >= $1
                ORDER BY t.opened_at ASC
            """
            return cast(List[TradeRowWithContext], await self.fetch(query, today_start))
        else:
            query = """
                SELECT
                    t.*,
                    c.qualification_details,
                    c.qualification_trace,
                    ta.source as alert_source
                FROM trades t
                LEFT JOIN trade_alert_qualifications c ON t.trade_alert_qualification_id = c.id
                LEFT JOIN trade_alerts ta ON c.trade_alert_id = ta.id
                WHERE t.status = 'open'
                AND t.backtest_run_id IS NULL
                ORDER BY t.opened_at ASC
            """
            return cast(List[TradeRowWithContext], await self.fetch(query))

    async def get_open_trades_non_backtest_after(
        self, opened_after: datetime, today_start: datetime
    ) -> List[TradeRowWithContext]:
        """
        Get non-backtest open trades that were opened after a specific timestamp.

        Used to get live/sim trades that were opened AFTER a backtest completed,
        so they can be combined with backtest trades for the open positions view.

        Args:
            opened_after: Only include trades opened after this timestamp
            today_start: Start of today (for date filtering)

        Returns:
            List of open trade rows with confidence info
        """
        query = """
            SELECT
                t.*,
                c.qualification_details,
                ta.source as alert_source
            FROM trades t
            LEFT JOIN trade_alert_qualifications c ON t.trade_alert_qualification_id = c.id
            LEFT JOIN trade_alerts ta ON c.trade_alert_id = ta.id
            WHERE t.status = 'open'
            AND t.backtest_run_id IS NULL
            AND t.opened_at >= $1
            AND t.opened_at > $2
            ORDER BY t.opened_at ASC
        """
        return cast(List[TradeRowWithContext], await self.fetch(query, today_start, opened_after))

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
        # Include: active pending orders + cancelled pending orders
        pending_filter = """
            t.status IN ('pending', 'cancelled', 'expired', 'invalidated')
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

    async def get_closed_trades_today(self, today_start: datetime) -> List[TradeRowWithContext]:
        """
        Get REAL closed trades from today with confidence data (excludes backtest trades).

        This is called by get_closed_trades_for_dashboard() when NO backtest exists
        for the given date. It returns only real auto-traded positions, not any
        stray backtest trades that might have been created today.

        Args:
            today_start: Start of today (timezone-aware datetime)

        Returns:
            List of closed trade rows (excluding backtest trades)
        """
        query = f"""
            {self._CLOSED_TRADE_SELECT}
            WHERE t.status = 'closed'
            AND t.closed_at >= $1
            AND t.backtest_run_id IS NULL
            ORDER BY t.opened_at ASC
        """
        return cast(List[TradeRowWithContext], await self.fetch(query, today_start))

    async def get_closed_trades_for_day(self, day_start: datetime) -> List[TradeRowWithContext]:
        """
        Get REAL closed trades for a specific day with confidence data (excludes backtest trades).

        This is called by get_closed_trades_for_date() when NO backtest exists
        for the given date. It returns only real auto-traded positions, not any
        stray backtest trades that might have been created that day.

        Args:
            day_start: Start of the day (timezone-aware datetime)

        Returns:
            List of closed trade dicts (excluding backtest trades)
        """
        from datetime import timedelta

        day_end = day_start + timedelta(days=1)
        query = f"""
            {self._CLOSED_TRADE_SELECT}
            WHERE t.status = 'closed'
            AND t.closed_at >= $1
            AND t.closed_at < $2
            AND t.backtest_run_id IS NULL
            ORDER BY t.opened_at ASC
        """
        return cast(List[TradeRowWithContext], await self.fetch(query, day_start, day_end))

    async def get_closed_trades_by_run_id(
        self, run_id: UUID, day_start: Optional[datetime] = None, day_end: Optional[datetime] = None
    ) -> List[TradeRowWithContext]:
        """
        Get closed trades for a specific backtest run with confidence data.

        Args:
            run_id: Backtest run UUID
            day_start: Optional start of day filter (timezone-aware datetime)
            day_end: Optional end of day filter (timezone-aware datetime)

        Returns:
            List of closed trade dicts (same format as get_closed_trades_today)
        """
        if day_start and day_end:
            # Filter to specific day within the backtest run
            query = f"""
                {self._CLOSED_TRADE_SELECT}
                WHERE t.backtest_run_id = $1
                AND t.status = 'closed'
                AND t.closed_at >= $2
                AND t.closed_at < $3
                ORDER BY t.opened_at ASC
            """
            return cast(
                List[TradeRowWithContext], await self.fetch(query, run_id, day_start, day_end)
            )
        else:
            # Return all trades for the run (for backtest results display)
            query = f"""
                {self._CLOSED_TRADE_SELECT}
                WHERE t.backtest_run_id = $1
                AND t.status = 'closed'
                ORDER BY t.opened_at ASC
            """
            return cast(List[TradeRowWithContext], await self.fetch(query, run_id))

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
            {self._CLOSED_TRADE_SELECT}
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
            List of TradePnlRow with pnl_dollars
        """
        query = """
            SELECT pnl_dollars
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
    ) -> float:
        """
        Get total realized P&L for closed trades since today_start.

        Used by daily loss circuit breaker to determine if loss limit is exceeded.

        In backtest mode (cache enabled), iterates cache to avoid DB round-trip.

        Args:
            today_start: Start of trading day (timezone-aware datetime)
            backtest_run_id: If provided, filter to this backtest run

        Returns:
            Sum of pnl_dollars for closed trades (negative = losses), 0.0 if none
        """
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
                pnl = t.get("pnl_dollars")
                if pnl is not None:
                    total += float(pnl)
            return total

        if backtest_run_id:
            result = await self.fetchval(
                """
                SELECT COALESCE(SUM(pnl_dollars), 0)
                FROM trades
                WHERE status = 'closed'
                AND closed_at >= $1
                AND backtest_run_id = $2
                """,
                today_start,
                backtest_run_id,
            )
        else:
            result = await self.fetchval(
                """
                SELECT COALESCE(SUM(pnl_dollars), 0)
                FROM trades
                WHERE status = 'closed'
                AND closed_at >= $1
                AND backtest_run_id IS NULL
                """,
                today_start,
            )
        return float(result or 0)

    async def get_non_backtest_realized_pnl_after(
        self,
        day_start: datetime,
        day_end: datetime,
        created_after: datetime,
    ) -> float:
        """
        Get realized P&L from non-backtest closed trades opened after a timestamp.

        Used for effective state: gets live/sim trades P&L AFTER a backtest completed.

        Args:
            day_start: Start of day
            day_end: End of day
            created_after: Only include trades opened after this timestamp

        Returns:
            Sum of pnl_dollars, 0.0 if none
        """
        result = await self.fetchval(
            """
            SELECT COALESCE(SUM(pnl_dollars), 0)
            FROM trades
            WHERE status = 'closed'
            AND closed_at >= $1
            AND closed_at < $2
            AND opened_at > $3
            AND backtest_run_id IS NULL
            """,
            day_start,
            day_end,
            created_after,
        )
        return float(result or 0)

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

            # Add partial exit P&L (already realized from scale-outs on this trade)
            partial_pnl = await self.get_partial_exits_pnl(trade["id"])
            total += partial_pnl

        return total

    async def get_non_backtest_closed_trades_after(
        self, created_after: datetime, day_start: datetime, day_end: datetime
    ) -> List[TradeRowWithContext]:
        """
        Get non-backtest closed trades created after a timestamp within a day.

        Used to get live/sim trades that were opened AFTER a backtest completed,
        so they can be combined with backtest trades for Effective State.

        Args:
            created_after: Only include trades created after this timestamp
            day_start: Start of day (for date filtering)
            day_end: End of day (for date filtering)

        Returns:
            List of closed trade dicts with confidence data
        """
        query = f"""
            {self._CLOSED_TRADE_SELECT}
            WHERE t.status = 'closed'
            AND t.closed_at >= $1
            AND t.closed_at < $2
            AND t.opened_at > $3
            AND t.backtest_run_id IS NULL
            ORDER BY t.opened_at ASC
        """
        return cast(
            List[TradeRowWithContext], await self.fetch(query, day_start, day_end, created_after)
        )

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
                - 'invalidated': Trade engine criteria met (e.g., cancel_pending_price violated)
            closed_at: Override for closed_at timestamp (used in backtesting for simulation time).
                       If None, uses NOW().

        Returns:
            Command result string (e.g., 'UPDATE 1')
        """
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
        if _bt_cache is not None:
            cached = _bt_cache.get(str(trade_id))
            if cached:
                cached["status"] = status
                if closed_at is not None:
                    cached["closed_at"] = closed_at
                _bump_generation()
        return result

    async def update_trade_scale_out_targets(
        self, trade_id: UUID, targets: list[ScaleOutTargetDict]
    ) -> Optional[TradeRow]:
        """
        Update a trade's scale_out targets in exit_settings JSONB.

        Args:
            trade_id: The trade UUID
            targets: List of target dicts with {points, quantity}

        Returns:
            Updated trade row
        """
        import json

        # Build the scale_out structure
        scale_out = {"enabled": True, "targets": targets}

        query = """
            UPDATE trades
            SET exit_settings = jsonb_set(
                COALESCE(exit_settings, '{}'),
                '{scale_out}',
                $1::jsonb
            )
            WHERE id = $2
            RETURNING *
        """
        row = await self.fetchrow(query, json.dumps(scale_out), trade_id)
        return cast(TradeRow, row) if row else None

    async def update_trade_price_stop_loss(
        self, trade_id: UUID, price_stop_loss: Decimal
    ) -> Optional[TradeRow]:
        """
        Update a trade's price-based stop loss in exit_settings JSONB.

        Args:
            trade_id: The trade UUID
            price_stop_loss: New stop loss price

        Returns:
            Updated trade row
        """
        # Update the stop_loss.static_price in exit_settings JSONB
        query = """
            UPDATE trades
            SET exit_settings = jsonb_set(
                COALESCE(exit_settings, '{}'),
                '{stop_loss,static_price}',
                to_jsonb($1::numeric)
            ),
            breakeven_triggered = false
            WHERE id = $2
            RETURNING *
        """
        row = await self.fetchrow(query, price_stop_loss, trade_id)
        return cast(TradeRow, row) if row else None

    # =========================================================================
    # Trade Monitoring Updates (moved from TradeManager)
    # =========================================================================

    async def get_open_trades_by_ticker(
        self,
        ticker: Optional[str] = None,
        include_live: bool = True,
        account_name: Optional[str] = None,
        today_start: Optional[datetime] = None,
    ) -> List[TradeRowWithContext]:
        """
        Get open trades with optional ticker and account filter.

        Args:
            ticker: Optional ticker filter
            include_live: If True (default), returns all open trades.
                          If False, excludes live trades (for price-based monitoring).
            account_name: Optional account filter (e.g., "Brokerage" for specific account)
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
                if not include_live and t.get("live"):
                    continue
                if account_name and t.get("trading_account") != account_name:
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
        params: list[Union[str, datetime]] = []
        param_idx = 1

        if not include_live:
            base_query += " AND t.live = FALSE"

        if account_name:
            base_query += f" AND t.trading_account = ${param_idx}"
            params.append(account_name)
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

    async def get_live_trades_by_ticker(self, ticker: str) -> List[TradeRow]:
        """
        Get live trades for a specific ticker.

        Args:
            ticker: Ticker symbol

        Returns:
            List of live trade rows with order info
        """
        query = """
            SELECT * FROM trades
            WHERE live = TRUE AND status = 'open' AND ticker = $1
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

    async def update_peak_pnl(self, trade_id: UUID, peak_pnl_pct: Decimal) -> None:
        """
        Update trade's peak P&L percentage.

        In backtest mode, only updates cache (final state written at trade close,
        or flushed for still-open trades when the backtest completes).

        Args:
            trade_id: The trade UUID
            peak_pnl_pct: New peak P&L percentage
        """
        if _bt_cache is not None:
            cached = _bt_cache.get(str(trade_id))
            if cached:
                cached["peak_pnl_pct"] = peak_pnl_pct
            return

        await self.execute(
            "UPDATE trades SET peak_pnl_pct = $1 WHERE id = $2", peak_pnl_pct, trade_id
        )

    async def update_max_drawdown(self, trade_id: UUID, max_drawdown_pct: Decimal) -> None:
        """
        Update trade's maximum drawdown percentage.

        In backtest mode, only updates cache (final state written at trade close,
        or flushed for still-open trades when the backtest completes).

        Args:
            trade_id: The trade UUID
            max_drawdown_pct: New max drawdown percentage
        """
        if _bt_cache is not None:
            cached = _bt_cache.get(str(trade_id))
            if cached:
                cached["max_drawdown_pct"] = max_drawdown_pct
            return

        await self.execute(
            "UPDATE trades SET max_drawdown_pct = $1 WHERE id = $2", max_drawdown_pct, trade_id
        )

    async def move_stop_to_breakeven(self, trade_id: UUID) -> None:
        """
        Move stop loss to entry (breakeven). Sets stop_loss_points to 0 in exit_settings
        and marks breakeven_triggered = TRUE in a single atomic update.

        In backtest mode, only updates cache (final state written at trade close).

        Args:
            trade_id: The trade UUID
        """
        if _bt_cache is not None:
            cached = _bt_cache.get(str(trade_id))
            if cached:
                cached["breakeven_triggered"] = True
                exit_settings = cached.get("exit_settings")
                if isinstance(exit_settings, dict):
                    exit_settings["stop_loss_points"] = 0
            return

        await self.execute(
            """
            UPDATE trades
            SET breakeven_triggered = TRUE,
                exit_settings = jsonb_set(exit_settings, '{stop_loss_points}', '0')
            WHERE id = $1
            """,
            trade_id,
        )

    async def start_ema_reclaim_window(self, trade_id: UUID, start_time: datetime) -> None:
        """
        Start the EMA reclaim window when price loses EMA.

        In backtest mode, only updates cache (final state written at trade close).

        Args:
            trade_id: The trade UUID
            start_time: When the EMA loss was detected
        """
        if _bt_cache is not None:
            cached = _bt_cache.get(str(trade_id))
            if cached:
                cached["ema_reclaim_start"] = start_time
            return

        await self.execute(
            "UPDATE trades SET ema_reclaim_start = $1 WHERE id = $2",
            start_time,
            trade_id,
        )

    async def mark_ema_reclaimed(self, trade_id: UUID) -> None:
        """
        Mark that price has reclaimed the EMA after losing it.

        Clears ema_reclaim_start and sets ema_reclaimed = true.
        In backtest mode, only updates cache (final state written at trade close).

        Args:
            trade_id: The trade UUID
        """
        if _bt_cache is not None:
            cached = _bt_cache.get(str(trade_id))
            if cached:
                cached["ema_reclaimed"] = True
                cached["ema_reclaim_start"] = None
            return

        await self.execute(
            """
            UPDATE trades
            SET ema_reclaimed = TRUE, ema_reclaim_start = NULL
            WHERE id = $1
            """,
            trade_id,
        )

    async def clear_ema_reclaim_start(self, trade_id: UUID) -> None:
        """
        Clear the EMA reclaim start time (e.g., after exit or if tracking reset).

        In backtest mode, only updates cache (final state written at trade close).

        Args:
            trade_id: The trade UUID
        """
        if _bt_cache is not None:
            cached = _bt_cache.get(str(trade_id))
            if cached:
                cached["ema_reclaim_start"] = None
            return

        await self.execute(
            "UPDATE trades SET ema_reclaim_start = NULL WHERE id = $1",
            trade_id,
        )

    async def delete_pending_trade(self, trade_id: UUID) -> None:
        """
        Delete a pending trade (when limit order is cancelled or expired).

        Args:
            trade_id: The trade UUID
        """
        await self.execute("DELETE FROM trades WHERE id = $1", trade_id)
        if _bt_cache is not None:
            _bt_cache.pop(str(trade_id), None)
            _bump_generation()

    async def get_all_open_trades(self) -> List[TradeRow]:
        """
        Get all open trades (for EOD closing).

        Returns:
            List of open trade rows
        """
        return cast(List[TradeRow], await self.fetch("SELECT * FROM trades WHERE status = 'open'"))

    async def create_trade(self, trade_data: TradeCreateInput) -> TradeRow:
        """
        Create a new open trade.

        Supports futures (MES1, MNQ1) and stocks/ETFs (SPY, QQQ).

        Args:
            trade_data: Dict with trade fields:
                - ticker, trading_account, direction, entry_price, quantity
                - exit_settings: JSONB with stop_loss, take_profit, breakeven config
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

        # Serialize exit_settings dict to JSON string for asyncpg
        exit_settings = trade_data.get("exit_settings")
        if isinstance(exit_settings, dict):
            exit_settings = json.dumps(exit_settings)

        quantity = trade_data.get("quantity", 1)
        trade = await self.fetchrow(
            """
            INSERT INTO trades (
                ticker, trading_account, direction, entry_price, quantity,
                initial_quantity, remaining_quantity,
                trade_alert_qualification_id, manual,
                entry_order_id, live, tags, price_source,
                config_snapshot, exit_settings, status, opened_at,
                backtest_run_id, ema_at_open
            ) VALUES (
                $1, $2, $3, $4, $5,
                $5, $5,
                $6, $7,
                $8, $9, $10, $11,
                $12, $13, 'open', COALESCE($14, NOW()),
                $15, $16
            ) RETURNING *
        """,
            trade_data.get("ticker"),
            trade_data.get("trading_account"),
            direction,  # Normalized to long/short
            trade_data.get("entry_price"),
            quantity,
            trade_data.get("trade_alert_qualification_id"),
            trade_data.get("manual", False),
            trade_data.get("entry_order_id"),
            trade_data.get("live", False),
            trade_data.get("tags", ""),
            trade_data.get("price_source", "live"),
            trade_data.get("config_snapshot"),
            exit_settings,  # JSONB (serialized to JSON string)
            opened_at,  # For backtesting, uses simulation_timestamp
            trade_data.get("backtest_run_id"),  # Link to backtest run
            trade_data.get("ema_at_open"),  # EMA price at trade entry for exit tracking
        )
        assert trade is not None  # INSERT RETURNING always returns a row
        result = cast(TradeRow, dict(trade))
        if _bt_cache is not None:
            _bt_cache[str(result["id"])] = _normalize_for_cache(cast(TradeRowWithContext, result))
            _bump_generation()
        return result

    async def create_pending_trade(self, trade_data: TradeCreateInput) -> TradeRow:
        """
        Create a pending (limit order) trade.

        Supports futures (MES1, MNQ1) and stocks/ETFs (SPY, QQQ).

        Args:
            trade_data: Dict with trade fields:
                - trade_alert_qualification_id, ticker, direction, quantity
                - entry_price, limit_price
                - trading_account
                - exit_settings: JSONB with stop_loss, take_profit, breakeven config
                - And optional: opened_at (for backtesting with simulation timestamp)

        Returns:
            Created pending trade as dict
        """
        # Normalize direction to long/short (from bullish/bearish)
        direction = _normalize_direction(trade_data.get("direction", "long"))

        # Serialize exit_settings dict to JSON string for asyncpg
        exit_settings = trade_data.get("exit_settings")
        if isinstance(exit_settings, dict):
            exit_settings = json.dumps(exit_settings)

        quantity = trade_data.get("quantity", 1)
        trade_id = await self.fetchval(
            """
            INSERT INTO trades (
                trade_alert_qualification_id, ticker, direction, quantity,
                initial_quantity, remaining_quantity,
                entry_price, status, limit_price,
                trading_account, exit_settings, approval_required,
                opened_at, cancel_pending_price, expires_at
            ) VALUES (
                $1, $2, $3, $4,
                $4, $4,
                $5, 'pending', $6,
                $7, $8, $9,
                COALESCE($10, NOW()), $11, $12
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
            trade_data.get("approval_required", False),
            trade_data.get("opened_at"),  # For backtesting with simulation timestamp
            trade_data.get("cancel_pending_price"),  # Price that invalidates pending order
            trade_data.get("expires_at"),  # Time-based expiration (e.g., 30 min for REV retrace)
        )

        # Fetch the created pending trade
        trade = await self.fetchrow("SELECT * FROM trades WHERE id = $1", trade_id)
        assert trade is not None  # Just inserted, must exist
        result = cast(TradeRow, dict(trade))
        if _bt_cache is not None:
            _bt_cache[str(result["id"])] = _normalize_for_cache(cast(TradeRowWithContext, result))
            _bump_generation()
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
                - pnl_pct: P&L percentage
                - pnl_dollars: P&L in dollars
                - And optional: max_drawdown_pct, peak_pnl_pct, closed_at

        Returns:
            Updated trade or None if trade not found
        """
        # For backtesting, use simulation_timestamp as closed_at; otherwise defaults to NOW()
        closed_at = exit_data.get("closed_at")

        updated = await self.fetchrow(
            """
            UPDATE trades
            SET closed_at = COALESCE($6, NOW()),
                exit_price = $1,
                pnl_pct = $2,
                pnl_dollars = $3,
                max_drawdown_pct = $4,
                peak_pnl_pct = COALESCE($5, peak_pnl_pct),
                status = 'closed'
            WHERE id = $7
            RETURNING *
        """,
            exit_data.get("exit_price"),
            exit_data.get("pnl_pct"),
            exit_data.get("pnl_dollars"),
            exit_data.get("max_drawdown_pct"),
            exit_data.get("peak_pnl_pct"),
            closed_at,
            trade_id,
        )
        if updated is None:
            return None
        result = cast(TradeRow, dict(updated))
        if _bt_cache is not None:
            _bt_cache[str(result["id"])] = _normalize_for_cache(cast(TradeRowWithContext, result))
            _bump_generation()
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

    async def update_ema_reclaim_start(self, trade_id: UUID, timestamp: datetime) -> None:
        """
        Set the EMA reclaim start timestamp.

        Called when price first crosses to the favorable side of the EMA.

        Args:
            trade_id: The trade UUID
            timestamp: When price crossed to favorable side
        """
        await self.execute(
            "UPDATE trades SET ema_reclaim_start = $1 WHERE id = $2", timestamp, trade_id
        )

    async def get_pending_limit_orders(self) -> List[PendingOrderSummaryDict]:
        """
        Get pending limit orders that should be cancelled at market close.

        Returns only manual limit orders (approval_required = FALSE or NULL),
        NOT pending orders that require approval (those persist until approved/rejected).

        Returns:
            List of PendingOrderSummaryDict with id, direction, limit_price
        """
        return cast(
            List[PendingOrderSummaryDict],
            await self.fetch(
                """
            SELECT id, direction, limit_price FROM trades
            WHERE status = 'pending'
            AND (approval_required IS NULL OR approval_required = FALSE)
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
                - price_stop_loss, price_profit_target, price_breakeven (stored in exit_settings)

        Returns:
            Updated trade as dict, or None if not found
        """
        # Build dynamic update query
        set_clauses = []
        params = []
        param_idx = 1

        # Direct column mappings
        direct_fields = {
            "direction": "direction",
            "limit_price": "limit_price",
            "entry_price": "entry_price",
        }

        # exit_settings JSONB path mappings
        exit_settings_paths = {
            "price_stop_loss": "{stop_loss,static_price}",
            "price_profit_target": "{take_profit,static_price}",
            "price_breakeven": "{breakeven,static_price}",
        }

        for field, value in updates.items():
            if field in direct_fields:
                set_clauses.append(f"{direct_fields[field]} = ${param_idx}")
                params.append(value)
                param_idx += 1
            elif field in exit_settings_paths:
                # Update nested JSONB path
                path = exit_settings_paths[field]
                set_clauses.append(
                    f"exit_settings = jsonb_set(COALESCE(exit_settings, '{{}}'), '{path}', to_jsonb(${param_idx}::numeric))"
                )
                params.append(value)
                param_idx += 1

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
        Create a partial exit record in trade_exits table.

        Args:
            exit_data: PartialExitInput with exit details

        Returns:
            Created trade_exit record
        """
        query = """
            INSERT INTO trade_exits (
                trade_id, exit_sequence, quantity, exit_price,
                exit_reason, pnl_points, pnl_dollars, closed_at
            ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
            RETURNING *
        """
        row = await self.fetchrow(
            query,
            exit_data.trade_id,
            exit_data.exit_sequence,
            exit_data.quantity,
            Decimal(str(exit_data.exit_price)),
            exit_data.exit_reason,
            Decimal(str(exit_data.pnl_points)),
            Decimal(str(exit_data.pnl_dollars)),
            exit_data.closed_at,
        )
        assert row is not None, "INSERT RETURNING always returns a row"
        result = cast(TradeExitRow, dict(row))
        if _bt_exits is not None:
            trade_id_str = str(exit_data.trade_id)
            if trade_id_str not in _bt_exits:
                _bt_exits[trade_id_str] = []
            _bt_exits[trade_id_str].append(result)
            _bump_generation()
        return result

    async def get_next_exit_sequence(self, trade_id: UUID) -> int:
        """
        Get the next exit sequence number for a trade.

        Args:
            trade_id: The trade UUID

        Returns:
            Next sequence number (1 if no exits yet)
        """
        if _bt_exits is not None:
            exits = _bt_exits.get(str(trade_id), [])
            return len(exits) + 1

        result = await self.fetchval(
            "SELECT COALESCE(MAX(exit_sequence), 0) + 1 FROM trade_exits WHERE trade_id = $1",
            trade_id,
        )
        return result or 1

    async def update_remaining_quantity(self, trade_id: UUID, quantity: int) -> None:
        """
        Update the remaining quantity on a trade after partial exit.

        Args:
            trade_id: The trade UUID
            quantity: New remaining quantity
        """
        await self.execute(
            "UPDATE trades SET remaining_quantity = $1 WHERE id = $2",
            quantity,
            trade_id,
        )
        if _bt_cache is not None:
            cached = _bt_cache.get(str(trade_id))
            if cached:
                cached["remaining_quantity"] = quantity

    async def set_runner_breakeven(self, trade_id: UUID) -> None:
        """
        Mark that runner breakeven has been triggered for a trade.

        In backtest mode, only updates cache (final state written at trade close).

        Args:
            trade_id: The trade UUID
        """
        if _bt_cache is not None:
            cached = _bt_cache.get(str(trade_id))
            if cached:
                cached["runner_breakeven_triggered"] = True
            return

        await self.execute(
            "UPDATE trades SET runner_breakeven_triggered = TRUE WHERE id = $1",
            trade_id,
        )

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

    async def get_partial_exits_pnl(self, trade_id: UUID) -> float:
        """
        Get total P&L from all partial exits for a trade.

        Args:
            trade_id: The trade UUID

        Returns:
            Sum of pnl_dollars from all partial exits, or 0 if none
        """
        if _bt_exits is not None:
            exits = _bt_exits.get(str(trade_id), [])
            return sum(float(e.get("pnl_dollars", 0)) for e in exits)

        result = await self.fetchval(
            "SELECT COALESCE(SUM(pnl_dollars), 0) FROM trade_exits WHERE trade_id = $1",
            trade_id,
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

        rows = await self.fetch(
            """
            SELECT * FROM trade_exits
            WHERE trade_id = ANY($1)
            ORDER BY trade_id, exit_sequence ASC
            """,
            trade_ids,
        )

        result: Dict[UUID, List[TradeExitRow]] = {tid: [] for tid in trade_ids}
        for row in rows:
            result[row["trade_id"]].append(cast(TradeExitRow, dict(row)))

        return result

    async def get_trades_with_remaining_quantity(
        self, ticker: str, account_name: Optional[str] = None
    ) -> List[TradeRow]:
        """
        Get open trades that have remaining quantity for scale-out monitoring.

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

    async def update_exit_conditions(
        self,
        trade_id: UUID,
        exit_settings_patch: dict[str, object],
        ema_at_open: Optional[float] = None,
    ) -> Optional[TradeRow]:
        """
        Merge exit condition changes into exit_settings JSONB and optionally set ema_at_open.

        Args:
            trade_id: The trade UUID
            exit_settings_patch: Dict of top-level exit_settings keys to merge
                (e.g., {"ema_exit": {"enabled": true, ...}})
            ema_at_open: If provided, also set the ema_at_open column

        Returns:
            Updated trade row or None if not found
        """
        patch_json = json.dumps(exit_settings_patch)

        if ema_at_open is not None:
            query = """
                UPDATE trades
                SET exit_settings = COALESCE(exit_settings, '{}') || $1::jsonb,
                    ema_at_open = $2
                WHERE id = $3 AND status = 'open'
                RETURNING *
            """
            row = await self.fetchrow(query, patch_json, Decimal(str(ema_at_open)), trade_id)
        else:
            query = """
                UPDATE trades
                SET exit_settings = COALESCE(exit_settings, '{}') || $1::jsonb
                WHERE id = $2 AND status = 'open'
                RETURNING *
            """
            row = await self.fetchrow(query, patch_json, trade_id)

        return cast(TradeRow, dict(row)) if row else None
