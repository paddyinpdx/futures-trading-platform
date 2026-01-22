"""
Positions Service - Single source of truth for position data.

Fetches and calculates position data for dashboard display.
Used by subscribers to broadcast position updates via WebSocket.
"""

from datetime import datetime, timedelta
from typing import Any, Callable, Optional

import pytz

from repositories.backtest_runs import BacktestRunRepository
from repositories.trades import TradeRepository
from utils.logger import log_error
from utils.transformers import format_tags, safe_jsonb


class PositionsService:
    """
    Service for fetching and calculating position data.

    This is the SINGLE SOURCE OF TRUTH for position data displayed on the dashboard.
    It handles:
    - Open positions with live P&L calculations
    - Pending orders
    - Closed trades (respecting backtest run filtering)
    - Summary totals
    """

    def __init__(
        self,
        db_pool,
        price_provider: Optional[Callable[[str], Any]] = None,
        tz: Any = None,
    ):
        """
        Initialize PositionsService.

        Args:
            db_pool: Database connection pool
            price_provider: Async function that returns current price for a ticker
            tz: Timezone for date calculations (defaults to America/Los_Angeles)
        """
        self.db = db_pool
        self.price_provider = price_provider
        self.tz = tz or pytz.timezone("America/Los_Angeles")
        self._trade_repo = None
        self._backtest_repo = None

    @property
    def trade_repo(self) -> TradeRepository:
        if self._trade_repo is None:
            self._trade_repo = TradeRepository(self.db)
        return self._trade_repo

    @property
    def backtest_repo(self) -> BacktestRunRepository:
        if self._backtest_repo is None:
            self._backtest_repo = BacktestRunRepository(self.db)
        return self._backtest_repo

    async def get_open_trades_filtered(self) -> list[dict]:
        """
        Get open trades with backtest run filtering applied.

        This is the SINGLE SOURCE OF TRUTH for which open trades to display:
        - If a backtest run exists for today, show only open trades from that run
        - Otherwise, show only non-backtest open trades (live/sim)

        Returns:
            List of open trade dicts
        """
        today_start = datetime.now(self.tz).replace(hour=0, minute=0, second=0, microsecond=0)
        today_date = today_start.date()

        latest_run = await self.backtest_repo.get_latest_for_date(today_date)

        if latest_run:
            return await self.trade_repo.get_open_trades_by_run_id(
                latest_run["id"], today_start=today_start
            )
        else:
            return await self.trade_repo.get_open_trades_non_backtest(today_start=today_start)

    async def get_positions_snapshot(
        self,
        open_trades: list[dict] = None,
    ) -> dict:
        """
        Get complete positions snapshot for dashboard.

        Args:
            open_trades: Optional list of open trade dicts. If not provided,
                         fetches using get_open_trades_filtered() which applies
                         backtest run filtering.

        Returns:
            Dict with open_positions, closed_positions, pending_orders, summary
        """
        try:
            today_start = datetime.now(self.tz).replace(hour=0, minute=0, second=0, microsecond=0)
            today_date = today_start.date()

            # Fetch open trades if not provided (uses backtest filtering)
            if open_trades is None:
                open_trades = await self.get_open_trades_filtered()

            # Calculate open positions with live P&L
            open_positions = await self._calculate_open_positions(open_trades)

            # Fetch pending orders
            pending_orders = await self._fetch_pending_orders(today_start)

            # Fetch closed trades (respects backtest run filtering)
            closed_positions, closed_pnl_total = await self._fetch_closed_trades(
                today_date, today_start
            )

            # Calculate summary
            open_pnl_total = sum(pos["pnl_dollars"] for pos in open_positions)
            breakeven_count = sum(1 for pos in open_positions if pos.get("breakeven_triggered"))
            summary = {
                "open_count": len(open_positions),
                "closed_count": len(closed_positions),
                "pending_count": len(pending_orders),
                "breakeven_count": breakeven_count,
                "total_pnl_dollars": round(open_pnl_total + closed_pnl_total, 2),
            }

            return {
                "open_positions": open_positions,
                "closed_positions": closed_positions,
                "pending_orders": pending_orders,
                "summary": summary,
            }

        except Exception as e:
            log_error(f"Failed to get positions snapshot: {e}")
            raise

    async def _calculate_open_positions(self, trades: list[dict]) -> list[dict]:
        """Calculate open positions with live P&L from current prices."""
        open_positions = []

        for trade in trades:
            instrument_type = trade.get("instrument_type", "future")
            contract_multiplier = trade.get("contract_multiplier", 1)
            quantity = trade.get("quantity", 1)

            # Get prices
            entry_price = float(trade["entry_price"])
            ticker = trade.get("ticker", "MES1")

            # Get current price from provider, fallback to entry price
            current_price = entry_price
            if self.price_provider:
                current_price = await self.price_provider(ticker) or entry_price

            # P&L calculation
            price_diff = current_price - entry_price
            if trade.get("direction") in ("bearish", "short"):
                price_diff = -price_diff  # Reverse for shorts

            pnl_pct = (price_diff / entry_price) * 100 if entry_price else 0
            pnl_dollars = price_diff * contract_multiplier * quantity

            # Peak/drawdown tracking
            peak_pnl_pct = float(trade.get("peak_pnl_pct", 0) or 0)
            max_drawdown_pct = float(trade.get("max_drawdown_pct", 0) or 0)

            if pnl_pct > peak_pnl_pct:
                peak_pnl_pct = pnl_pct

            peak_pnl_dollars = (peak_pnl_pct / 100) * entry_price * contract_multiplier
            max_drawdown_dollars = (max_drawdown_pct / 100) * entry_price * contract_multiplier

            open_positions.append(
                {
                    "id": str(trade["id"]),
                    "opened_at": trade["opened_at"].isoformat(),
                    "ticker": ticker,
                    "trading_account": trade["trading_account"],
                    "direction": trade.get("direction", "bullish"),
                    "entry_price": entry_price,
                    "current_price": current_price,
                    "pnl_pct": round(pnl_pct, 2),
                    "pnl_dollars": round(pnl_dollars, 2),
                    "peak_pnl_pct": round(peak_pnl_pct, 2),
                    "peak_pnl_dollars": round(peak_pnl_dollars, 2),
                    "max_drawdown_pct": round(max_drawdown_pct, 2),
                    "max_drawdown_dollars": round(max_drawdown_dollars, 2),
                    "profit_target": float(trade["profit_target_pct"])
                    if trade.get("profit_target_pct") is not None
                    else None,
                    "stop_loss": float(trade["stop_loss_pct"])
                    if trade.get("stop_loss_pct") is not None
                    else None,
                    "breakeven_triggered": trade.get("breakeven_triggered", False),
                    "management_mode": trade.get("management_mode"),
                    "is_live": trade.get("live", False),
                    "tags": format_tags(trade.get("tags")),
                    "manual": trade.get("manual", False),
                    "raw_confidence": int(trade.get("raw_score"))
                    if trade.get("raw_score") is not None
                    else None,
                    "qualified_confidence": int(trade.get("qualified_score"))
                    if trade.get("qualified_score") is not None
                    else None,
                    "qualification_details": safe_jsonb(trade.get("qualification_details")),
                    "alert_source": trade.get("alert_source"),
                    "price_source": trade.get("price_source", "live"),
                    "target_mode": trade.get("target_mode", "price_pct"),
                    "price_profit_target": float(trade["price_profit_target"])
                    if trade.get("price_profit_target")
                    else None,
                    "price_stop_loss": float(trade["price_stop_loss"])
                    if trade.get("price_stop_loss")
                    else None,
                    "breakeven_mode": trade.get("breakeven_mode", "price_pct"),
                    "price_breakeven": float(trade["price_breakeven"])
                    if trade.get("price_breakeven")
                    else None,
                    "instrument_type": instrument_type,
                    "contract_multiplier": contract_multiplier,
                    "quantity": quantity,
                }
            )

        return open_positions

    async def _fetch_pending_orders(self, today_start: datetime) -> list[dict]:
        """Fetch pending orders from repository."""
        pending_orders_raw = await self.trade_repo.get_pending_trades(today_start)

        pending_orders = []
        for order in pending_orders_raw:
            pending_orders.append(
                {
                    "id": str(order["id"]),
                    "opened_at": order["opened_at"].isoformat(),
                    "ticker": order.get("ticker", "MES1"),
                    "direction": order.get("direction", "bullish"),
                    "limit_price": float(order["limit_price"]) if order.get("limit_price") else 0,
                    "entry_price_mode": order.get("entry_price_mode", "limit_price"),
                    "trading_account": order["trading_account"],
                    "target_mode": order.get("target_mode"),
                    "price_profit_target": float(order["price_profit_target"])
                    if order.get("price_profit_target")
                    else None,
                    "price_stop_loss": float(order["price_stop_loss"])
                    if order.get("price_stop_loss")
                    else None,
                    "breakeven_mode": order.get("breakeven_mode"),
                    "price_breakeven": float(order["price_breakeven"])
                    if order.get("price_breakeven")
                    else None,
                    "raw_score": int(order.get("raw_score"))
                    if order.get("raw_score") is not None
                    else None,
                    "qualified_score": int(order.get("qualified_score"))
                    if order.get("qualified_score") is not None
                    else None,
                    "is_live": order.get("live", False),
                    "approval_required": order.get("approval_required", False),
                }
            )

        return pending_orders

    async def _fetch_closed_trades(
        self, today_date, today_start: datetime
    ) -> tuple[list[dict], float]:
        """
        Fetch closed trades using single source of truth.

        Applies backtest run filtering:
        - If a completed backtest run includes this date, show only trades from
          the latest such run for that specific date
        - Otherwise, show all closed trades from today

        Returns:
            Tuple of (closed_positions list, total P&L dollars)
        """
        latest_run = await self.backtest_repo.get_latest_for_date(today_date)

        if latest_run:
            day_end = today_start + timedelta(days=1)
            closed_trades_raw = await self.trade_repo.get_closed_trades_by_run_id(
                latest_run["id"], day_start=today_start, day_end=day_end
            )
        else:
            closed_trades_raw = await self.trade_repo.get_closed_trades_today(today_start)

        closed_positions = []
        closed_pnl_total = 0.0

        for trade in closed_trades_raw:
            pnl_dollars = float(trade["pnl_dollars"] or 0)
            closed_pnl_total += pnl_dollars

            closed_positions.append(
                {
                    "id": str(trade["id"]),
                    "opened_at": trade["opened_at"].isoformat(),
                    "closed_at": trade["closed_at"].isoformat() if trade.get("closed_at") else None,
                    "ticker": trade.get("ticker", "MES1"),
                    "trading_account": trade["trading_account"],
                    "direction": trade.get("direction", "bullish"),
                    "instrument_type": trade.get("instrument_type", "future"),
                    "quantity": trade.get("quantity", 1),
                    "entry_price": float(trade["entry_price"]) if trade.get("entry_price") else 0,
                    "exit_price": float(trade["exit_price"]) if trade.get("exit_price") else 0,
                    "pnl_pct": round(float(trade["pnl_pct"] or 0), 2),
                    "pnl_dollars": round(pnl_dollars, 2),
                    "peak_pnl_pct": round(float(trade["peak_pnl_pct"] or 0), 2),
                    "max_drawdown_pct": round(float(trade["max_drawdown_pct"] or 0), 2),
                    "exit_reason": trade.get("exit_reason"),
                    "tags": format_tags(trade.get("tags")),
                    "manual": trade.get("manual", False),
                    "raw_confidence": int(trade.get("raw_score"))
                    if trade.get("raw_score") is not None
                    else None,
                    "qualified_confidence": int(trade.get("qualified_score"))
                    if trade.get("qualified_score") is not None
                    else None,
                    "qualification_details": safe_jsonb(trade.get("qualification_details")),
                    "alert_source": trade.get("alert_source"),
                }
            )

        return closed_positions, closed_pnl_total
