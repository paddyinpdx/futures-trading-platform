"""
Trade Repository

Handles all database operations for trades (positions).
"""

from datetime import date, datetime
from decimal import Decimal
from typing import List, Optional, Any
from uuid import UUID

from .base import BaseRepository


class TradeRepository(BaseRepository):
    """Repository for trade data access."""

    async def get_trade_by_id(self, trade_id: UUID) -> Optional[dict]:
        """
        Get a trade by ID.

        Args:
            trade_id: The trade UUID

        Returns:
            Trade dict or None if not found
        """
        query = "SELECT * FROM trades WHERE id = $1"
        return await self.fetchrow(query, trade_id)

    async def get_open_trades(self) -> List[dict]:
        """
        Get all open trades with confidence data.

        Returns:
            List of open trade dicts with confidence info
        """
        query = """
            SELECT
                t.*,
                c.raw_score,
                c.qualified_score,
                c.qualification_details
            FROM trades t
            LEFT JOIN trade_alert_confidences c ON t.confidence_id = c.id
            WHERE t.status = 'open'
            ORDER BY t.opened_at DESC
        """
        return await self.fetch(query)

    async def get_pending_trades(self) -> List[dict]:
        """
        Get all pending limit orders with confidence data.

        Returns:
            List of pending trade dicts
        """
        query = """
            SELECT
                t.*,
                c.raw_score,
                c.qualified_score,
                c.qualification_details
            FROM trades t
            LEFT JOIN trade_alert_confidences c ON t.confidence_id = c.id
            WHERE t.status = 'pending'
            ORDER BY t.opened_at DESC
        """
        return await self.fetch(query)

    async def get_closed_trades_today(self, today_start: datetime) -> List[dict]:
        """
        Get closed trades from today with confidence data.

        Args:
            today_start: Start of today (timezone-aware datetime)

        Returns:
            List of closed trade dicts
        """
        query = """
            SELECT
                t.id, t.opened_at, t.closed_at, t.ticker, t.schwab_account, t.direction, t.option_type,
                t.strike, t.entry_price, t.exit_price, t.entry_option_price, t.exit_option_price,
                t.entry_delta, t.entry_iv, t.entry_gamma, t.exit_iv, t.exit_gamma,
                t.option_pnl_pct, t.option_pnl_dollars, t.exit_reason, t.management_mode,
                t.live, t.tags, t.manual, t.breakeven_triggered,
                t.peak_pnl_pct, t.max_drawdown_pct, t.price_source,
                t.profit_target_pct, t.stop_loss_pct,
                t.stop_loss_option_price, t.profit_target_option_price,
                t.target_mode, t.spx_profit_target, t.spx_stop_loss, t.breakeven_mode, t.spx_breakeven_price,
                c.raw_score, c.qualified_score, c.qualification_details
            FROM trades t
            LEFT JOIN trade_alert_confidences c ON t.confidence_id = c.id
            WHERE t.status = 'closed'
            AND t.closed_at >= $1
            ORDER BY t.closed_at DESC
        """
        return await self.fetch(query, today_start)

    async def get_closed_trades_by_date_range(
        self,
        start_date: datetime,
        end_date: datetime
    ) -> List[dict]:
        """
        Get closed trades within a date range with confidence data.

        Args:
            start_date: Start of range (timezone-aware)
            end_date: End of range (timezone-aware)

        Returns:
            List of closed trade dicts
        """
        query = """
            SELECT
                t.id, t.opened_at, t.closed_at, t.ticker, t.schwab_account, t.direction, t.option_type,
                t.strike, t.entry_price, t.exit_price, t.entry_option_price, t.exit_option_price,
                t.entry_delta, t.entry_iv, t.entry_gamma, t.exit_iv, t.exit_gamma,
                t.option_pnl_pct, t.option_pnl_dollars, t.exit_reason, t.management_mode,
                t.live, t.tags, t.manual, t.breakeven_triggered,
                t.peak_pnl_pct, t.max_drawdown_pct, t.price_source,
                c.raw_score, c.qualified_score, c.qualification_details
            FROM trades t
            LEFT JOIN trade_alert_confidences c ON t.confidence_id = c.id
            WHERE t.status = 'closed'
            AND t.closed_at >= $1
            AND t.closed_at <= $2
            ORDER BY t.closed_at DESC
        """
        return await self.fetch(query, start_date, end_date)

    async def get_today_closed_pnl(self, today_start: datetime) -> List[dict]:
        """
        Get P&L for all closed trades today.

        Args:
            today_start: Start of today (timezone-aware datetime)

        Returns:
            List of dicts with option_pnl_dollars
        """
        query = """
            SELECT option_pnl_dollars
            FROM trades
            WHERE status = 'closed'
            AND closed_at >= $1
        """
        return await self.fetch(query, today_start)

    async def cancel_trade(self, trade_id: UUID) -> str:
        """
        Cancel a pending trade.

        Args:
            trade_id: The trade UUID

        Returns:
            Command result string (e.g., 'UPDATE 1')
        """
        query = """
            UPDATE trades
            SET status = 'cancelled', closed_at = NOW()
            WHERE id = $1
        """
        return await self.execute(query, trade_id)

    async def update_trade_stop_loss(
        self,
        trade_id: UUID,
        stop_loss_pct: float
    ) -> Optional[dict]:
        """
        Update a trade's stop loss percentage.

        Args:
            trade_id: The trade UUID
            stop_loss_pct: New stop loss percentage

        Returns:
            Updated trade dict
        """
        query = """
            UPDATE trades
            SET stop_loss_pct = $1, breakeven_triggered = false
            WHERE id = $2
            RETURNING *
        """
        return await self.fetchrow(query, stop_loss_pct, trade_id)

    async def update_trade_profit_target(
        self,
        trade_id: UUID,
        profit_target_pct: float
    ) -> Optional[dict]:
        """
        Update a trade's profit target percentage.

        Args:
            trade_id: The trade UUID
            profit_target_pct: New profit target percentage

        Returns:
            Updated trade dict
        """
        query = """
            UPDATE trades
            SET profit_target_pct = $1
            WHERE id = $2
            RETURNING *
        """
        return await self.fetchrow(query, profit_target_pct, trade_id)

    async def update_trade_spx_profit_target(
        self,
        trade_id: UUID,
        spx_profit_target: Decimal
    ) -> Optional[dict]:
        """
        Update a trade's SPX price profit target.

        Args:
            trade_id: The trade UUID
            spx_profit_target: New SPX profit target price

        Returns:
            Updated trade dict
        """
        query = """
            UPDATE trades
            SET spx_profit_target = $1, target_mode = 'spx_level'
            WHERE id = $2
            RETURNING *
        """
        return await self.fetchrow(query, spx_profit_target, trade_id)

    async def update_trade_spx_stop_loss(
        self,
        trade_id: UUID,
        spx_stop_loss: Decimal
    ) -> Optional[dict]:
        """
        Update a trade's SPX price stop loss.

        Args:
            trade_id: The trade UUID
            spx_stop_loss: New SPX stop loss price

        Returns:
            Updated trade dict
        """
        query = """
            UPDATE trades
            SET spx_stop_loss = $1, breakeven_triggered = false
            WHERE id = $2
            RETURNING *
        """
        return await self.fetchrow(query, spx_stop_loss, trade_id)

    async def update_trade_option_price_stop(
        self,
        trade_id: UUID,
        option_price_stop: Decimal
    ) -> Optional[dict]:
        """
        Update a trade's option price stop.

        Args:
            trade_id: The trade UUID
            option_price_stop: New option price stop

        Returns:
            Updated trade dict
        """
        query = """
            UPDATE trades
            SET option_price_stop = $1, breakeven_triggered = false
            WHERE id = $2
            RETURNING *
        """
        return await self.fetchrow(query, option_price_stop, trade_id)

    async def update_trade_option_price_target(
        self,
        trade_id: UUID,
        option_price_target: Decimal
    ) -> Optional[dict]:
        """
        Update a trade's option price target.

        Args:
            trade_id: The trade UUID
            option_price_target: New option price target

        Returns:
            Updated trade dict
        """
        query = """
            UPDATE trades
            SET option_price_target = $1, target_mode = 'option_price'
            WHERE id = $2
            RETURNING *
        """
        return await self.fetchrow(query, option_price_target, trade_id)

    async def update_trade_mode(
        self,
        trade_id: UUID,
        mode: str
    ) -> Optional[dict]:
        """
        Update a trade's management mode.

        Args:
            trade_id: The trade UUID
            mode: New management mode

        Returns:
            Updated trade dict
        """
        query = """
            UPDATE trades
            SET management_mode = $1
            WHERE id = $2
            RETURNING *
        """
        return await self.fetchrow(query, mode, trade_id)

    async def check_trade_exists_for_alert(self, alert_id: UUID) -> Optional[dict]:
        """
        Check if a trade already exists for an alert.

        Args:
            alert_id: The alert UUID

        Returns:
            Trade dict with id if exists, None otherwise
        """
        query = "SELECT id FROM trades WHERE alert_id = $1"
        return await self.fetchrow(query, alert_id)

    # =========================================================================
    # Trade Monitoring Updates (moved from TradeManager)
    # =========================================================================

    async def get_open_trades_by_ticker(
        self,
        ticker: str = None,
        include_live: bool = True
    ) -> List[dict]:
        """
        Get open trades with optional ticker filter.

        Args:
            ticker: Optional ticker filter
            include_live: If True (default), returns all open trades.
                          If False, excludes live trades (for price-based monitoring).

        Returns:
            List of open trade dicts with confidence info
        """
        base_query = """
            SELECT
                t.*,
                c.raw_score,
                c.qualified_score,
                c.qualification_details
            FROM trades t
            LEFT JOIN trade_alert_confidences c ON t.confidence_id = c.id
            WHERE t.status = 'open'
        """

        if not include_live:
            base_query += " AND t.live = FALSE"

        if ticker:
            base_query += " AND t.ticker = $1"
            base_query += " ORDER BY t.opened_at DESC"
            return await self.fetch(base_query, ticker)

        base_query += " ORDER BY t.opened_at DESC"
        return await self.fetch(base_query)

    async def get_pending_trades_by_ticker(self, ticker: str) -> List[dict]:
        """
        Get pending limit orders for a specific ticker.

        Args:
            ticker: Ticker symbol

        Returns:
            List of pending trade dicts
        """
        query = """
            SELECT * FROM trades
            WHERE status = 'pending' AND ticker = $1
            ORDER BY opened_at DESC
        """
        return await self.fetch(query, ticker)

    async def get_live_trades_by_ticker(self, ticker: str) -> List[dict]:
        """
        Get live trades for a specific ticker.

        Args:
            ticker: Ticker symbol

        Returns:
            List of live trade dicts with order info
        """
        query = """
            SELECT * FROM trades
            WHERE live = TRUE AND status = 'open' AND ticker = $1
            ORDER BY opened_at DESC
        """
        return await self.fetch(query, ticker)

    async def update_peak_pnl(self, trade_id: UUID, peak_pnl_pct: Decimal) -> None:
        """
        Update trade's peak P&L percentage.

        Args:
            trade_id: The trade UUID
            peak_pnl_pct: New peak P&L percentage
        """
        await self.execute(
            "UPDATE trades SET peak_pnl_pct = $1 WHERE id = $2",
            peak_pnl_pct, trade_id
        )

    async def update_max_drawdown(self, trade_id: UUID, max_drawdown_pct: Decimal) -> None:
        """
        Update trade's maximum drawdown percentage.

        Args:
            trade_id: The trade UUID
            max_drawdown_pct: New max drawdown percentage
        """
        await self.execute(
            "UPDATE trades SET max_drawdown_pct = $1 WHERE id = $2",
            max_drawdown_pct, trade_id
        )

    async def update_breakeven_triggered(self, trade_id: UUID) -> None:
        """
        Mark trade's breakeven as triggered.

        Args:
            trade_id: The trade UUID
        """
        await self.execute(
            "UPDATE trades SET breakeven_triggered = TRUE WHERE id = $1",
            trade_id
        )

    async def delete_pending_trade(self, trade_id: UUID) -> None:
        """
        Delete a pending trade (when limit order is cancelled or expired).

        Args:
            trade_id: The trade UUID
        """
        await self.execute("DELETE FROM trades WHERE id = $1", trade_id)

    async def get_all_open_trades(self) -> List[dict]:
        """
        Get all open trades (for EOD closing).

        Returns:
            List of open trade dicts
        """
        return await self.fetch("SELECT * FROM trades WHERE status = 'open'")
