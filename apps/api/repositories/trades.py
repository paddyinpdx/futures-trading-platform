"""
Trade Repository

Handles all database operations for trades (positions).
"""

from datetime import datetime
from decimal import Decimal
from typing import List, Optional
from uuid import UUID

from .base import BaseRepository


class TradeRepository(BaseRepository):
    """Repository for trade data access."""

    # Common columns for closed trade queries
    _CLOSED_TRADE_SELECT = """
        SELECT
            t.id, t.opened_at, t.closed_at, t.ticker, t.trading_account, t.direction, t.option_type,
            t.strike, t.entry_price, t.exit_price, t.entry_option_price, t.exit_option_price,
            t.entry_delta, t.entry_iv, t.entry_gamma, t.exit_iv, t.exit_gamma,
            t.pnl_pct, t.pnl_dollars, t.exit_reason, t.management_mode,
            t.live, t.tags, t.manual, t.breakeven_triggered,
            t.peak_pnl_pct, t.max_drawdown_pct, t.price_source,
            t.profit_target_pct, t.stop_loss_pct,
            t.stop_loss_option_price, t.profit_target_option_price,
            t.target_mode, t.spx_profit_target, t.spx_stop_loss, t.breakeven_mode, t.spx_breakeven_price,
            t.entry_quote_source, t.exit_quote_source,
            t.instrument_type, t.contract_multiplier, t.quantity,
            c.raw_score, c.qualified_score, c.qualification_details
        FROM trades t
        LEFT JOIN trade_alert_qualifications c ON t.trade_alert_qualification_id = c.id
    """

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

    async def get_open_trades(self, today_start: datetime = None) -> List[dict]:
        """
        Get open trades with confidence data.

        Args:
            today_start: If provided, only returns trades opened on or after this time.
                        Used by dashboard to show only current day's trades.

        Returns:
            List of open trade dicts with confidence info
        """
        if today_start:
            query = """
                SELECT
                    t.*,
                    c.raw_score,
                    c.qualified_score,
                    c.qualification_details
                FROM trades t
                LEFT JOIN trade_alert_qualifications c ON t.trade_alert_qualification_id = c.id
                WHERE t.status = 'open' AND t.opened_at >= $1
                ORDER BY t.opened_at DESC
            """
            return await self.fetch(query, today_start)
        else:
            query = """
                SELECT
                    t.*,
                    c.raw_score,
                    c.qualified_score,
                    c.qualification_details
                FROM trades t
                LEFT JOIN trade_alert_qualifications c ON t.trade_alert_qualification_id = c.id
                WHERE t.status = 'open'
                ORDER BY t.opened_at DESC
            """
            return await self.fetch(query)

    async def get_pending_trades(self, today_start: datetime = None) -> List[dict]:
        """
        Get pending limit orders with confidence data.

        Args:
            today_start: If provided, only returns pending trades created on or after this time.
                        Used by dashboard to show only current day's pending orders.

        Returns:
            List of pending trade dicts
        """
        if today_start:
            query = """
                SELECT
                    t.*,
                    c.raw_score,
                    c.qualified_score,
                    c.qualification_details
                FROM trades t
                LEFT JOIN trade_alert_qualifications c ON t.trade_alert_qualification_id = c.id
                WHERE t.status = 'pending' AND t.opened_at >= $1
                ORDER BY t.opened_at DESC
            """
            return await self.fetch(query, today_start)
        else:
            query = """
                SELECT
                    t.*,
                    c.raw_score,
                    c.qualified_score,
                    c.qualification_details
                FROM trades t
                LEFT JOIN trade_alert_qualifications c ON t.trade_alert_qualification_id = c.id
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
        query = f"""
            {self._CLOSED_TRADE_SELECT}
            WHERE t.status = 'closed'
            AND t.closed_at >= $1
            ORDER BY t.closed_at DESC
        """
        return await self.fetch(query, today_start)

    async def get_closed_trades_by_run_id(
        self, run_id: UUID, day_start: datetime = None, day_end: datetime = None
    ) -> List[dict]:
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
                ORDER BY t.closed_at DESC
            """
            return await self.fetch(query, run_id, day_start, day_end)
        else:
            # Return all trades for the run (for backtest results display)
            query = f"""
                {self._CLOSED_TRADE_SELECT}
                WHERE t.backtest_run_id = $1
                AND t.status = 'closed'
                ORDER BY t.closed_at DESC
            """
            return await self.fetch(query, run_id)

    async def get_closed_trades_by_date_range(
        self, start_date: datetime, end_date: datetime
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
                t.id, t.opened_at, t.closed_at, t.ticker, t.trading_account, t.direction, t.option_type,
                t.strike, t.entry_price, t.exit_price, t.entry_option_price, t.exit_option_price,
                t.entry_delta, t.entry_iv, t.entry_gamma, t.exit_iv, t.exit_gamma,
                t.pnl_pct, t.pnl_dollars, t.exit_reason, t.management_mode,
                t.live, t.tags, t.manual, t.breakeven_triggered,
                t.peak_pnl_pct, t.max_drawdown_pct, t.price_source,
                t.entry_quote_source, t.exit_quote_source,
                t.instrument_type, t.contract_multiplier,
                c.raw_score, c.qualified_score, c.qualification_details
            FROM trades t
            LEFT JOIN trade_alert_qualifications c ON t.trade_alert_qualification_id = c.id
            WHERE t.status = 'closed'
            AND t.opened_at >= $1
            AND t.opened_at <= $2
            ORDER BY t.opened_at DESC
        """
        return await self.fetch(query, start_date, end_date)

    async def get_today_closed_pnl(self, today_start: datetime) -> List[dict]:
        """
        Get P&L for all closed trades today.

        Args:
            today_start: Start of today (timezone-aware datetime)

        Returns:
            List of dicts with pnl_dollars
        """
        query = """
            SELECT pnl_dollars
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
            SET status = 'closed', exit_reason = 'cancelled', closed_at = NOW()
            WHERE id = $1
        """
        return await self.execute(query, trade_id)

    async def update_trade_stop_loss(self, trade_id: UUID, stop_loss_pct: float) -> Optional[dict]:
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
        self, trade_id: UUID, profit_target_pct: float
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
        self, trade_id: UUID, spx_profit_target: Decimal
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
            SET spx_profit_target = $1, target_mode = 'spx_price'
            WHERE id = $2
            RETURNING *
        """
        return await self.fetchrow(query, spx_profit_target, trade_id)

    async def update_trade_spx_stop_loss(
        self, trade_id: UUID, spx_stop_loss: Decimal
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
        self, trade_id: UUID, option_price_stop: Decimal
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
            SET stop_loss_option_price = $1, breakeven_triggered = false
            WHERE id = $2
            RETURNING *
        """
        return await self.fetchrow(query, option_price_stop, trade_id)

    async def update_trade_option_price_target(
        self, trade_id: UUID, option_price_target: Decimal
    ) -> Optional[dict]:
        """
        Update a trade's option price target.

        Sets an absolute option price target (e.g., $5.00) instead of
        a percentage-based target. Does not change target_mode since
        profit_target_option_price is checked independently.

        Args:
            trade_id: The trade UUID
            option_price_target: New option price target

        Returns:
            Updated trade dict
        """
        query = """
            UPDATE trades
            SET profit_target_option_price = $1
            WHERE id = $2
            RETURNING *
        """
        return await self.fetchrow(query, option_price_target, trade_id)

    async def update_trade_mode(self, trade_id: UUID, mode: str) -> Optional[dict]:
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

    # =========================================================================
    # Trade Monitoring Updates (moved from TradeManager)
    # =========================================================================

    async def get_open_trades_by_ticker(
        self,
        ticker: str = None,
        include_live: bool = True,
        account_name: str = None,
        today_start: datetime = None,
    ) -> List[dict]:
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
            List of open trade dicts with confidence info
        """
        base_query = """
            SELECT
                t.*,
                c.raw_score,
                c.qualified_score,
                c.qualification_details
            FROM trades t
            LEFT JOIN trade_alert_qualifications c ON t.trade_alert_qualification_id = c.id
            WHERE t.status = 'open'
        """
        params = []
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

        base_query += " ORDER BY t.opened_at DESC"
        return await self.fetch(base_query, *params)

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
            "UPDATE trades SET peak_pnl_pct = $1 WHERE id = $2", peak_pnl_pct, trade_id
        )

    async def update_max_drawdown(self, trade_id: UUID, max_drawdown_pct: Decimal) -> None:
        """
        Update trade's maximum drawdown percentage.

        Args:
            trade_id: The trade UUID
            max_drawdown_pct: New max drawdown percentage
        """
        await self.execute(
            "UPDATE trades SET max_drawdown_pct = $1 WHERE id = $2", max_drawdown_pct, trade_id
        )

    async def update_breakeven_triggered(self, trade_id: UUID) -> None:
        """
        Mark trade's breakeven as triggered.

        Args:
            trade_id: The trade UUID
        """
        await self.execute("UPDATE trades SET breakeven_triggered = TRUE WHERE id = $1", trade_id)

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

    async def upsert_backtest_trade(self, trade_data: dict) -> dict:
        """
        Create or update a backtest trade.

        BACKTEST TRADE PROTECTION:
        - Backtest trades always have live=false
        - If a trade already exists with the same trade_alert_qualification_id AND live=false,
          UPDATE that record instead of creating a new one
        - This allows re-running backtests without creating duplicates
        - Live trades (live=true) are NEVER touched - they are sacred production data

        This upsert behavior ensures:
        1. Re-running backtests updates existing backtest results
        2. Live trades from actual trading are never overwritten
        3. You can have both a live trade AND a backtest trade for the same signal

        Args:
            trade_data: Dict with trade fields (same as create_trade)

        Returns:
            Created or updated trade as dict
        """
        confidence_id = trade_data.get("trade_alert_qualification_id")

        # Check for existing backtest trade with same confidence_id
        existing = None
        if confidence_id:
            existing = await self.fetchrow(
                """
                SELECT id FROM trades
                WHERE trade_alert_qualification_id = $1
                  AND live = false
                """,
                confidence_id,
            )

        if existing:
            # UPDATE existing backtest trade - replace all entry data
            # This effectively "re-runs" the trade for this signal
            opened_at = trade_data.get("opened_at")

            # Convert exit_settings dict to JSON string for JSONB column
            import json

            exit_settings = trade_data.get("exit_settings")
            exit_settings_json = json.dumps(exit_settings) if exit_settings else None

            trade = await self.fetchrow(
                """
                UPDATE trades SET
                    ticker = $1, trading_account = $2, direction = $3, entry_price = $4,
                    instrument_type = $5, contract_multiplier = $6, quantity = $7,
                    manual = $8, option_type = $9, strike = $10, entry_option_price = $11,
                    entry_delta = $12, entry_time_value = $13, entry_iv = $14, entry_gamma = $15,
                    profit_target_pct = $16, stop_loss_pct = $17, management_mode = $18,
                    option_symbol = $19, entry_order_id = $20, tags = $21, price_source = $22,
                    config_snapshot = $23, target_mode = $24, spx_profit_target = $25,
                    spx_stop_loss = $26, breakeven_mode = $27, spx_breakeven_price = $28,
                    entry_quote_source = $29, status = 'open', opened_at = COALESCE($30, NOW()),
                    backtest_run_id = $31, exit_settings = $32,
                    -- Reset exit fields since we're "re-opening" this trade
                    closed_at = NULL, exit_price = NULL, exit_option_price = NULL,
                    exit_iv = NULL, exit_gamma = NULL, exit_reason = NULL,
                    underlying_pnl = NULL, pnl_pct = NULL, pnl_dollars = NULL,
                    exit_order_id = NULL, exit_quote_source = NULL,
                    -- Reset tracking fields
                    peak_pnl_pct = NULL, max_drawdown_pct = NULL,
                    breakeven_triggered = false, ema_reclaim_start = NULL, ema_reclaimed = false
                WHERE id = $33
                RETURNING *
                """,
                trade_data.get("ticker"),
                trade_data.get("trading_account"),
                trade_data.get("direction"),
                trade_data.get("entry_price"),
                trade_data.get("instrument_type", "option"),
                trade_data.get("contract_multiplier", 100),
                trade_data.get("quantity", 1),
                trade_data.get("manual", False),
                trade_data.get("option_type"),
                trade_data.get("strike"),
                trade_data.get("entry_option_price"),
                trade_data.get("entry_delta"),
                trade_data.get("entry_time_value"),
                trade_data.get("entry_iv"),
                trade_data.get("entry_gamma"),
                trade_data.get("profit_target_pct"),
                trade_data.get("stop_loss_pct"),
                trade_data.get("management_mode"),
                trade_data.get("option_symbol"),
                trade_data.get("entry_order_id"),
                trade_data.get("tags", ""),
                trade_data.get("price_source", "backtest"),
                trade_data.get("config_snapshot"),
                trade_data.get("target_mode"),
                trade_data.get("spx_profit_target"),
                trade_data.get("spx_stop_loss"),
                trade_data.get("breakeven_mode"),
                trade_data.get("spx_breakeven_price"),
                trade_data.get("entry_quote_source"),
                opened_at,
                trade_data.get("backtest_run_id"),
                exit_settings_json,  # Condition-based exit settings
                existing["id"],
            )
            return dict(trade) if trade else None
        else:
            # No existing backtest trade - create new one via normal create_trade
            # But ensure live=false for backtest trades
            trade_data["live"] = False
            return await self.create_trade(trade_data)

    async def create_trade(self, trade_data: dict) -> dict:
        """
        Create a new open trade.

        Supports both options (SPX, SPY) and direct instruments (futures like MES1, MNQ1).

        Args:
            trade_data: Dict with trade fields:
                - ticker, trading_account, direction, entry_price
                - instrument_type (option, future, stock), contract_multiplier
                - option_type, strike, entry_option_price, entry_delta (nullable for non-options)
                - profit_target_pct, stop_loss_pct, management_mode
                - And optional: trade_alert_qualification_id, entry_iv, entry_gamma, option_symbol,
                  entry_order_id, live, tags, price_source, config_snapshot,
                  target_mode, spx_profit_target, spx_stop_loss, breakeven_mode,
                  spx_breakeven_price, manual, entry_time_value

        Returns:
            Created trade as dict
        """
        # For backtesting, use simulation_timestamp as opened_at; otherwise defaults to NOW()
        opened_at = trade_data.get("opened_at")

        # Convert exit_settings dict to JSON string for JSONB column
        import json

        exit_settings = trade_data.get("exit_settings")
        exit_settings_json = json.dumps(exit_settings) if exit_settings else None

        trade = await self.fetchrow(
            """
            INSERT INTO trades (
                ticker, trading_account, direction, entry_price,
                instrument_type, contract_multiplier, quantity,
                trade_alert_qualification_id, manual, option_type, strike, entry_option_price,
                entry_delta, entry_time_value, entry_iv, entry_gamma,
                profit_target_pct, stop_loss_pct, management_mode,
                option_symbol, entry_order_id, live, tags, price_source,
                config_snapshot, target_mode, spx_profit_target, spx_stop_loss,
                breakeven_mode, spx_breakeven_price, entry_quote_source, status, opened_at,
                backtest_run_id, exit_settings
            ) VALUES (
                $1, $2, $3, $4,
                $5, $6, $7,
                $8, $9, $10, $11, $12,
                $13, $14, $15, $16,
                $17, $18, $19,
                $20, $21, $22, $23, $24,
                $25, $26, $27, $28,
                $29, $30, $31, 'open', COALESCE($32, NOW()),
                $33, $34
            ) RETURNING *
        """,
            trade_data.get("ticker"),
            trade_data.get("trading_account"),
            trade_data.get("direction"),
            trade_data.get("entry_price"),
            trade_data.get("instrument_type", "option"),
            trade_data.get("contract_multiplier", 100),
            trade_data.get("quantity", 1),
            trade_data.get("trade_alert_qualification_id"),
            trade_data.get("manual", False),
            trade_data.get("option_type"),  # None for futures/stocks
            trade_data.get("strike"),  # None for futures/stocks
            trade_data.get("entry_option_price"),  # None for futures/stocks
            trade_data.get("entry_delta"),
            trade_data.get("entry_time_value"),
            trade_data.get("entry_iv"),
            trade_data.get("entry_gamma"),
            trade_data.get("profit_target_pct"),
            trade_data.get("stop_loss_pct"),
            trade_data.get("management_mode"),
            trade_data.get("option_symbol"),
            trade_data.get("entry_order_id"),
            trade_data.get("live", False),
            trade_data.get("tags", ""),
            trade_data.get("price_source", "live"),
            trade_data.get("config_snapshot"),
            trade_data.get("target_mode"),
            trade_data.get("spx_profit_target"),
            trade_data.get("spx_stop_loss"),
            trade_data.get("breakeven_mode"),
            trade_data.get("spx_breakeven_price"),
            trade_data.get("entry_quote_source"),  # JSONB with quote source metadata
            opened_at,  # For backtesting, uses simulation_timestamp
            trade_data.get("backtest_run_id"),  # Link to backtest run
            exit_settings_json,  # Condition-based exit settings
        )
        return dict(trade) if trade else None

    async def create_pending_trade(self, trade_data: dict) -> dict:
        """
        Create a pending (limit order) trade.

        Supports both options (SPX, SPY) and direct instruments (futures like MES1, MNQ1).

        Args:
            trade_data: Dict with trade fields:
                - trade_alert_qualification_id, ticker, direction
                - instrument_type, contract_multiplier
                - option_type (nullable for non-options)
                - entry_price (limit price), entry_price_mode, limit_price
                - trading_account, target_mode, breakeven_mode
                - And optional: spx_profit_target, spx_stop_loss, spx_breakeven_price
                - And optional: opened_at (for backtesting with simulation timestamp)

        Returns:
            Created pending trade as dict
        """
        trade_id = await self.fetchval(
            """
            INSERT INTO trades (
                trade_alert_qualification_id, ticker, direction,
                instrument_type, contract_multiplier, quantity, option_type,
                entry_price, strike, entry_option_price,
                status, entry_price_mode, limit_price,
                trading_account, target_mode, breakeven_mode,
                spx_profit_target, spx_stop_loss, spx_breakeven_price,
                profit_target_pct, stop_loss_pct, approval_required,
                opened_at
            ) VALUES (
                $1, $2, $3,
                $4, $5, $6, $7,
                $8, $9, $10,
                'pending', $11, $12,
                $13, $14, $15,
                $16, $17, $18,
                NULL, NULL, $19,
                COALESCE($20, NOW())
            ) RETURNING id
        """,
            trade_data.get("trade_alert_qualification_id"),
            trade_data.get("ticker"),
            trade_data.get("direction"),
            trade_data.get("instrument_type", "option"),
            trade_data.get("contract_multiplier", 100),
            trade_data.get("quantity", 1),
            trade_data.get("option_type"),  # None for futures/stocks
            trade_data.get("entry_price"),
            trade_data.get("strike"),  # None for futures/stocks
            trade_data.get("entry_option_price"),  # None for futures/stocks
            trade_data.get("entry_price_mode", "limit"),
            trade_data.get("limit_price"),
            trade_data.get("trading_account"),
            trade_data.get("target_mode"),
            trade_data.get("breakeven_mode"),
            trade_data.get("spx_profit_target"),
            trade_data.get("spx_stop_loss"),
            trade_data.get("spx_breakeven_price"),
            trade_data.get("approval_required", False),
            trade_data.get("opened_at"),  # For backtesting with simulation timestamp
        )

        # Fetch the created pending trade
        trade = await self.fetchrow("SELECT * FROM trades WHERE id = $1", trade_id)
        return dict(trade) if trade else None

    async def close_trade(self, trade_id: UUID, exit_data: dict) -> dict:
        """
        Close a trade with exit details.

        Args:
            trade_id: The trade UUID to close
            exit_data: Dict with exit fields:
                - exit_price: Underlying price at exit
                - exit_option_price: Option price at exit
                - exit_reason: Reason for exit (target, stop, eod, manual)
                - underlying_pnl: P&L in underlying points
                - pnl_pct: P&L percentage
                - pnl_dollars: P&L in dollars
                - And optional: exit_iv, exit_gamma, exit_order_id, max_drawdown_pct, closed_at

        Returns:
            Updated trade as dict
        """
        # For backtesting, use simulation_timestamp as closed_at; otherwise defaults to NOW()
        closed_at = exit_data.get("closed_at")

        updated = await self.fetchrow(
            """
            UPDATE trades
            SET closed_at = COALESCE($13, NOW()),
                exit_price = $1,
                exit_option_price = $2,
                exit_iv = $3,
                exit_gamma = $4,
                exit_reason = $5,
                underlying_pnl = $6,
                pnl_pct = $7,
                pnl_dollars = $8,
                exit_order_id = $9,
                max_drawdown_pct = $10,
                exit_quote_source = $11,
                status = 'closed'
            WHERE id = $12
            RETURNING *
        """,
            exit_data.get("exit_price"),
            exit_data.get("exit_option_price"),
            exit_data.get("exit_iv"),
            exit_data.get("exit_gamma"),
            exit_data.get("exit_reason"),
            exit_data.get("underlying_pnl"),
            exit_data.get("pnl_pct"),
            exit_data.get("pnl_dollars"),
            exit_data.get("exit_order_id"),
            exit_data.get("max_drawdown_pct"),
            exit_data.get("exit_quote_source"),  # JSONB with quote source metadata
            trade_id,
            closed_at,
        )
        return dict(updated) if updated else None

    async def get_trade_by_alert_id(self, alert_id: UUID) -> Optional[dict]:
        """
        Get a trade by alert ID (via confidence record).

        This looks up the trade by joining through the confidence record
        since trades no longer have a direct alert_id column.

        Args:
            alert_id: The alert UUID

        Returns:
            Trade dict or None if not found
        """
        query = """
            SELECT t.*
            FROM trades t
            JOIN trade_alert_qualifications c ON t.trade_alert_qualification_id = c.id
            WHERE c.trade_alert_id = $1
            LIMIT 1
        """
        return await self.fetchrow(query, alert_id)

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

    async def reset_ema_reclaim_start(self, trade_id: UUID) -> None:
        """
        Reset the EMA reclaim start timestamp.

        Called when price crosses back to unfavorable side before reclaim completes.

        Args:
            trade_id: The trade UUID
        """
        await self.execute("UPDATE trades SET ema_reclaim_start = NULL WHERE id = $1", trade_id)

    async def mark_ema_reclaimed(self, trade_id: UUID) -> None:
        """
        Mark the trade as having reclaimed the EMA.

        Called after price has held on favorable side for the configured duration.

        Args:
            trade_id: The trade UUID
        """
        await self.execute("UPDATE trades SET ema_reclaimed = TRUE WHERE id = $1", trade_id)

    async def get_pending_limit_orders(self) -> List[dict]:
        """
        Get pending limit orders that should be cancelled at market close.

        Returns only manual limit orders (approval_required = FALSE or NULL),
        NOT pending orders that require approval (those persist until approved/rejected).

        Returns:
            List of pending trade dicts with id, direction, limit_price
        """
        return await self.fetch(
            """
            SELECT id, direction, limit_price FROM trades
            WHERE status = 'pending'
            AND (approval_required IS NULL OR approval_required = FALSE)
            """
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

    async def update_pending_trade_fields(self, trade_id: UUID, updates: dict) -> Optional[dict]:
        """
        Update multiple fields on a pending trade.

        Args:
            trade_id: The trade UUID
            updates: Dict of field -> value to update. Supported fields:
                - direction, option_type, limit_price, entry_price
                - spx_stop_loss, spx_profit_target, spx_breakeven_price

        Returns:
            Updated trade as dict, or None if not found
        """
        # Build dynamic update query
        set_clauses = []
        params = []
        param_idx = 1

        field_mapping = {
            "direction": "direction",
            "option_type": "option_type",
            "limit_price": "limit_price",
            "entry_price": "entry_price",
            "spx_stop_loss": "spx_stop_loss",
            "spx_profit_target": "spx_profit_target",
            "spx_breakeven_price": "spx_breakeven_price",
        }

        for field, value in updates.items():
            if field in field_mapping:
                set_clauses.append(f"{field_mapping[field]} = ${param_idx}")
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
        return dict(updated) if updated else None
