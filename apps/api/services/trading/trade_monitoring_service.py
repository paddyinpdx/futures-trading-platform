"""
Trade Monitoring Service - Exit condition checking

Monitors open trades and determines when they should exit.
This service ONLY checks conditions and returns decisions - it does NOT close trades.

Usage:
    from services.trading import TradeMonitoringService

    monitoring = TradeMonitoringService(db_pool, config)
    result = await monitoring.check_exits(ticker, price)
    # Result contains exit decisions - caller applies them via TradeManagementService
"""

from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal
from typing import TYPE_CHECKING, List, Optional
from uuid import UUID

import pytz

from context import TimeContext
from repositories import Repositories
from schemas.trading_profiles import ExitSettings
from utils.logger import log_debug, log_info

# Import private modules
from ._exit_rules import (
    ExitCheckResult,
    check_breakeven,
    check_ema_exit,
    check_ema_exit_simple,
    check_price_exit,
    check_stop_loss,
    check_take_profit,
    check_trailing_stop,
)
from schemas.trading_profiles import BreakevenSettings, EMAExitSettings, TrailingSettings

# Type checking imports
if TYPE_CHECKING:
    import asyncpg


# =============================================================================
# Result Types
# =============================================================================


@dataclass
class TradeExitDecision:
    """Decision to exit a trade."""

    trade_id: UUID
    trade: dict
    reason: str
    exit_underlying: Decimal


@dataclass
class TradeMonitoringResult:
    """Results from monitoring open trades."""

    exits: List[TradeExitDecision] = field(default_factory=list)
    breakeven_triggers: List[UUID] = field(default_factory=list)
    peak_pnl_updates: List[tuple] = field(default_factory=list)
    max_drawdown_updates: List[tuple] = field(default_factory=list)


class TradeMonitoringService:
    """
    Monitors open trades for exit conditions.

    Responsibilities:
    - Check price-based exits (stop loss, profit target, breakeven, trailing)
    - Check condition-based exits (zones, levels, EMA)
    - Check settlement (market close)
    - Track peak P&L and drawdown

    Does NOT:
    - Close trades (TradeManagementService does this)
    - Update trade state (caller applies decisions)
    - Publish events (caller publishes after applying)

    Design: Returns decisions, doesn't apply them. Clean separation from lifecycle.
    """

    def __init__(
        self,
        db_pool: "asyncpg.Pool",
        config: dict,
    ):
        """
        Initialize trade monitoring service.

        Args:
            db_pool: Database connection pool
            config: Trading configuration dict
        """
        self.db = db_pool
        self.config = config
        self.tz = pytz.timezone(config.get("timezone", "America/Los_Angeles"))

        # Initialize repositories
        self.repos = Repositories(db_pool)

        # Parse market times
        self.market_close = self._parse_time(config.get("market_close", "13:00"))

    # =========================================================================
    # PUBLIC API
    # =========================================================================

    async def check_exits(
        self,
        ticker: str,
        current_price: float,
        time_context: TimeContext = None,
        account_name: str = None,
    ) -> TradeMonitoringResult:
        """
        Check all open trades for exit conditions.

        Evaluates exits in priority order:
        1. Settlement (at/after market close)
        2. Condition-based exits (zones, levels, market conditions)
        3. Price-based exits (stop/target with breakeven & trailing)
        4. EMA loss exits

        Args:
            ticker: Ticker symbol to check
            current_price: Current price
            time_context: For backtesting/simulation (provides current_time)
            account_name: Filter by account (e.g., "Backtest")

        Returns:
            TradeMonitoringResult with exit decisions (not applied yet)
        """
        simulation_timestamp = time_context.current_time if time_context else None

        log_debug(
            f"check_exits: ticker={ticker}, price={current_price}, "
            f"time_context_time={simulation_timestamp}, account={account_name}"
        )

        result = TradeMonitoringResult()

        # Get all open trades (filtered by account if specified)
        open_trades = await self.repos.trades.get_open_trades_by_ticker(
            ticker, include_live=True, account_name=account_name
        )
        log_debug(f"Found {len(open_trades)} open trades for {ticker}")

        if not open_trades:
            return result

        now = datetime.now(self.tz)
        current_time = now.time()

        # Use simulation timestamp for time-based decisions in backtesting
        check_time = simulation_timestamp if simulation_timestamp else now
        check_time_of_day = check_time.time() if hasattr(check_time, "time") else current_time

        # Determine the date for market close calculation
        check_date = check_time.date() if hasattr(check_time, "date") else date.today()

        # Calculate minutes to close for time decay
        market_close_dt = datetime.combine(check_date, self.market_close)
        market_close_dt = self.tz.localize(market_close_dt)
        minutes_to_close = (market_close_dt - check_time).total_seconds() / 60

        # =====================================================================
        # SETTLEMENT: Close all trades at/after market close
        # =====================================================================
        if check_time_of_day >= self.market_close:
            log_info(
                f"Settlement time reached ({check_time_of_day}), marking {len(open_trades)} trades for exit"
            )
            for trade in open_trades:
                result.exits.append(
                    TradeExitDecision(
                        trade_id=trade["id"],
                        trade=dict(trade),
                        reason="settlement",
                        exit_underlying=Decimal(str(current_price)),
                    )
                )
            return result  # All trades settled, no need for further checks

        for trade in open_trades:
            breakeven_triggered = trade.get("breakeven_triggered", False)
            peak_pnl = float(trade.get("peak_pnl_pct", 0) or 0)

            # Get trade direction
            direction = trade.get("direction", "long")
            entry_price = float(trade["entry_price"])

            log_debug(
                f"Processing trade {trade.get('id')}: ticker={trade.get('ticker')}, "
                f"direction={direction}, entry={entry_price}"
            )

            # Calculate P&L based on direction
            if direction == "long":
                pnl_pct = (current_price - entry_price) / entry_price * 100
            else:  # short
                pnl_pct = (entry_price - current_price) / entry_price * 100

            # Track peak P&L
            if pnl_pct > peak_pnl:
                peak_pnl = pnl_pct
                result.peak_pnl_updates.append((trade["id"], Decimal(str(peak_pnl))))

            # Track max drawdown
            current_drawdown = float(trade.get("max_drawdown_pct", 0) or 0)
            if pnl_pct < current_drawdown:
                result.max_drawdown_updates.append((trade["id"], Decimal(str(pnl_pct))))

            # =================================================================
            # CONDITION-BASED EXITS (new system)
            # =================================================================
            if trade.get("exit_settings"):
                exit_settings_dict = trade["exit_settings"]
                try:
                    exit_settings = ExitSettings(**exit_settings_dict)
                except Exception as e:
                    log_debug(f"Failed to parse exit_settings: {e}, falling back to legacy")
                    exit_settings = None

                if exit_settings:
                    # Check stop_loss with new focused function
                    if exit_settings.stop_loss:
                        stop_result = check_stop_loss(
                            condition=exit_settings.stop_loss,
                            current_price=current_price,
                            entry_price=entry_price,
                            direction=direction,
                        )
                        if stop_result:
                            log_info(f"Stop loss triggered at {current_price}")
                            result.exits.append(
                                TradeExitDecision(
                                    trade_id=trade["id"],
                                    trade=dict(trade),
                                    reason="stop_loss",
                                    exit_underlying=Decimal(str(current_price)),
                                )
                            )
                            continue

                    # Check take_profit with new focused function
                    if exit_settings.take_profit:
                        profit_result = check_take_profit(
                            condition=exit_settings.take_profit,
                            current_price=current_price,
                            entry_price=entry_price,
                            direction=direction,
                        )
                        if profit_result:
                            log_info(f"Take profit triggered at {current_price}")
                            result.exits.append(
                                TradeExitDecision(
                                    trade_id=trade["id"],
                                    trade=dict(trade),
                                    reason="take_profit",
                                    exit_underlying=Decimal(str(current_price)),
                                )
                            )
                            continue

                    # Check percentage-based breakeven (new)
                    if exit_settings.breakeven:
                        try:
                            be_settings = (
                                exit_settings.breakeven
                                if isinstance(exit_settings.breakeven, BreakevenSettings)
                                else BreakevenSettings(**exit_settings.breakeven)
                            )
                            be_result = check_breakeven(
                                settings=be_settings,
                                pnl_pct=pnl_pct,
                                already_triggered=breakeven_triggered,
                            )
                            if be_result.triggered:
                                result.breakeven_triggers.append(trade["id"])
                                log_info(f"Breakeven triggered at {pnl_pct:.1f}%")
                            # If breakeven is active and P&L drops below lock, exit
                            if be_result.active and pnl_pct <= be_result.lock_pct:
                                log_info(
                                    f"Breakeven exit: P&L {pnl_pct:.1f}% <= lock {be_result.lock_pct}%"
                                )
                                result.exits.append(
                                    TradeExitDecision(
                                        trade_id=trade["id"],
                                        trade=dict(trade),
                                        reason="breakeven_exit",
                                        exit_underlying=Decimal(str(current_price)),
                                    )
                                )
                                continue
                        except Exception as e:
                            log_debug(f"Failed to check breakeven: {e}")

                    # Check trailing stop (new)
                    if exit_settings.trailing:
                        try:
                            trailing_settings = (
                                exit_settings.trailing
                                if isinstance(exit_settings.trailing, TrailingSettings)
                                else TrailingSettings(**exit_settings.trailing)
                            )
                            trailing_result = check_trailing_stop(
                                settings=trailing_settings,
                                pnl_pct=pnl_pct,
                                peak_pnl_pct=peak_pnl,
                            )
                            if trailing_result:
                                log_info(
                                    f"Trailing stop triggered: P&L {pnl_pct:.1f}%, peak {peak_pnl:.1f}%"
                                )
                                result.exits.append(
                                    TradeExitDecision(
                                        trade_id=trade["id"],
                                        trade=dict(trade),
                                        reason="trailing_stop",
                                        exit_underlying=Decimal(str(current_price)),
                                    )
                                )
                                continue
                        except Exception as e:
                            log_debug(f"Failed to check trailing: {e}")

                    # Check EMA exit (new)
                    if exit_settings.ema_exit:
                        try:
                            ema_settings = (
                                exit_settings.ema_exit
                                if isinstance(exit_settings.ema_exit, EMAExitSettings)
                                else EMAExitSettings(**exit_settings.ema_exit)
                            )
                            # Get EMA level from database
                            ema_level = await self._get_ema_level(
                                ticker,
                                ema_settings.timeframe,
                                ema_settings.period,
                                time_context,
                            )
                            ema_result = check_ema_exit_simple(
                                settings=ema_settings,
                                direction=direction,
                                current_price=current_price,
                                ema_price=ema_level,
                            )
                            if ema_result:
                                log_info(
                                    f"EMA exit triggered: price {current_price} lost EMA {ema_level}"
                                )
                                result.exits.append(
                                    TradeExitDecision(
                                        trade_id=trade["id"],
                                        trade=dict(trade),
                                        reason="lost_ema",
                                        exit_underlying=Decimal(str(current_price)),
                                    )
                                )
                                continue
                        except Exception as e:
                            log_debug(f"Failed to check EMA exit: {e}")

                            # No exit triggered from exit_settings
                            # The new focused functions above (check_stop_loss, check_take_profit, etc.)
                            # handle all exit conditions
                            continue

                    # No exit triggered from exit_settings, skip legacy checks
                    continue

            # =================================================================
            # PRICE-BASED EXIT CHECKS
            # =================================================================
            log_debug(
                f"Trade {trade['id']}: "
                f"stop={trade.get('price_stop_loss')}, target={trade.get('price_profit_target')}"
            )

            exit_result = self._check_price_exit(
                trade=dict(trade),
                current_price=current_price,
                direction=direction,
                pnl_pct=pnl_pct,
                peak_pnl_pct=peak_pnl,
                minutes_to_close=minutes_to_close,
            )

            # Track breakeven triggers
            if exit_result.breakeven_just_triggered:
                result.breakeven_triggers.append(trade["id"])
                log_info(
                    f"Breakeven triggered for {trade['ticker']} {trade['direction']} at {pnl_pct:.1f}%"
                )

            # Check EMA exit (if configured and no other exit triggered)
            ema_exit_reason = None
            if not exit_result.should_exit:
                ema_exit_reason = await self._check_ema_exit(
                    trade=trade,
                    ticker=ticker,
                    direction=direction,
                    current_price=current_price,
                    time_context=time_context,
                    now=now,
                )

            if exit_result.should_exit or ema_exit_reason:
                final_exit_reason = ema_exit_reason if ema_exit_reason else exit_result.exit_reason
                result.exits.append(
                    TradeExitDecision(
                        trade_id=trade["id"],
                        trade=dict(trade),
                        reason=final_exit_reason,
                        exit_underlying=Decimal(str(current_price)),
                    )
                )

        return result

    # =========================================================================
    # PRIVATE - Exit Checking Helpers
    # =========================================================================

    def _check_price_exit(
        self,
        trade: dict,
        current_price: float,
        direction: str,
        pnl_pct: float,
        peak_pnl_pct: float,
        minutes_to_close: float,
    ) -> ExitCheckResult:
        """
        Check if a trade should exit based on price targets.

        Uses the _exit_rules module for actual calculations.
        Extracts all required parameters from the trade dict.
        """
        # Extract price targets
        price_profit_target = trade.get("price_profit_target")
        if price_profit_target is not None:
            price_profit_target = float(price_profit_target)

        price_stop_loss = trade.get("price_stop_loss")
        if price_stop_loss is not None:
            price_stop_loss = float(price_stop_loss)

        # Breakeven state and config
        breakeven_triggered = trade.get("breakeven_triggered", False)
        breakeven_mode = trade.get("breakeven_mode", "price_pct")
        price_breakeven = trade.get("price_breakeven")
        if price_breakeven is not None:
            price_breakeven = float(price_breakeven)

        # Build config dicts from trade fields
        breakeven_config = {
            "enabled": trade.get("breakeven_enabled", False),
            "trigger_pct": float(trade.get("breakeven_trigger_pct") or 25),
            "lock_pct": float(trade.get("breakeven_lock_pct") or 2),
        }

        trailing_config = {
            "enabled": trade.get("trailing_stop_enabled", False),
            "trigger_pct": float(trade.get("trailing_trigger_pct") or 15),
            "trail_pct": float(trade.get("trailing_stop_pct") or 5),
        }

        return check_price_exit(
            direction=direction,
            current_price=current_price,
            price_profit_target=price_profit_target,
            price_stop_loss=price_stop_loss,
            pnl_pct=pnl_pct,
            peak_pnl_pct=peak_pnl_pct,
            breakeven_triggered=breakeven_triggered,
            breakeven_mode=breakeven_mode,
            price_breakeven=price_breakeven,
            breakeven_config=breakeven_config,
            trailing_config=trailing_config,
        )

    async def _check_ema_exit(
        self,
        trade: dict,
        ticker: str,
        direction: str,
        current_price: float,
        time_context: TimeContext = None,
        now: datetime = None,
    ) -> Optional[str]:
        """
        Check if a trade should exit based on EMA conditions.

        Returns exit reason string if should exit, None otherwise.
        """
        # Get EMA configuration from trade
        ema_exit_enabled = trade.get("ema_exit_enabled", False)
        if not ema_exit_enabled:
            return None

        ema_timeframe = trade.get("ema_exit_timeframe", "5m")
        ema_period = trade.get("ema_exit_period", 8)

        # Get the EMA level
        ema_level = await self._get_ema_level(ticker, ema_timeframe, ema_period, time_context)

        if ema_level is None:
            log_debug(f"No EMA level found for {ticker} {ema_timeframe} {ema_period}")
            return None

        # Check using the shared exit rules
        return check_ema_exit(
            direction=direction,
            current_price=current_price,
            ema_price=ema_level,
        )

    async def _get_ema_level(
        self,
        ticker: str,
        timeframe: str,
        period: int,
        time_context: TimeContext = None,
    ) -> Optional[float]:
        """
        Get current EMA level from database or time context.

        Args:
            ticker: Ticker symbol
            timeframe: EMA timeframe (e.g., "5m")
            period: EMA period (e.g., 8)
            time_context: For backtesting (provides historical levels)

        Returns:
            EMA level value or None if not found
        """
        level_name = f"{timeframe}{period}EMA"

        # Use time context for backtesting
        if time_context:
            return time_context.get_level(ticker, level_name)

        # Live mode - query database
        level = await self.repos.levels.get_latest(ticker, level_name)
        return float(level["price"]) if level else None

    def _parse_time(self, time_str: str) -> time:
        """Parse time string (HH:MM) to time object."""
        parts = time_str.split(":")
        return time(int(parts[0]), int(parts[1]))
