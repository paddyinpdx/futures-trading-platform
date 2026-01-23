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

import json
from dataclasses import dataclass, field
from datetime import datetime, time
from decimal import Decimal
from typing import TYPE_CHECKING, List, Optional
from uuid import UUID

import pytz

from context import TimeContext
from repositories import Repositories
from schemas.trading_profiles import ExitSettings
from services.trade_logger import TradeLogger
from utils.logger import log_debug, log_info

# Import private modules
from ._exit_rules import (
    check_breakeven,
    check_ema_exit,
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
    trailing_activations: List[UUID] = field(default_factory=list)
    peak_pnl_updates: List[tuple] = field(default_factory=list)
    max_drawdown_updates: List[tuple] = field(default_factory=list)


class TradeMonitoringService:
    """
    Monitors open trades for exit conditions.

    Responsibilities:
    - Check price-based exits (stop loss, profit target, breakeven, trailing)
    - Check condition-based exits (zones, levels, EMA)
    - Check EOD close (1 min before market close)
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
        # EOD exit happens 1 minute before market close
        self.eod_exit_time = self._parse_time(config.get("eod_exit_time", "12:59"))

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
        1. Condition-based exits (stop/target, breakeven, trailing)
        2. EMA loss exits
        3. EOD close (1 minute before market close) - only if no other exit triggered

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

        # Track if we're at EOD close time (1 min before market close)
        is_eod_close_time = check_time_of_day >= self.eod_exit_time
        if is_eod_close_time:
            log_info(
                f"EOD close time reached ({check_time_of_day}), will check exits then close remaining"
            )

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
                # Handle JSON string from database (asyncpg may return string for JSONB)
                if isinstance(exit_settings_dict, str):
                    exit_settings_dict = json.loads(exit_settings_dict)
                log_info(f"DEBUG Trade {trade['id']}: parsing exit_settings")
                try:
                    exit_settings = ExitSettings(**exit_settings_dict)
                    log_info(
                        f"DEBUG Trade {trade['id']}: parsed OK, stop_loss.static_price={exit_settings.stop_loss.static_price if exit_settings.stop_loss else None}"
                    )
                except Exception as e:
                    log_info(f"PARSE FAILED for trade {trade['id']}: {e}")
                    exit_settings = None

                if exit_settings:
                    log_info(
                        f"DEBUG Trade {trade['id']}: checking exits at price={current_price}, "
                        f"stop={exit_settings.stop_loss.static_price if exit_settings.stop_loss else None}, "
                        f"direction={direction}"
                    )
                    # Get context time for logging (only used when something noteworthy happens)
                    context_time = simulation_timestamp or now
                    trade_logger = TradeLogger(self.repos)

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
                            await trade_logger.log_exit_triggered(
                                trade_id=trade["id"],
                                reason="stop_loss",
                                exit_price=current_price,
                                context_time=context_time,
                            )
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
                            await trade_logger.log_exit_triggered(
                                trade_id=trade["id"],
                                reason="take_profit",
                                exit_price=current_price,
                                context_time=context_time,
                            )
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
                                await trade_logger.log_breakeven_triggered(
                                    trade_id=trade["id"],
                                    pnl_pct=pnl_pct,
                                    lock_pct=be_result.lock_pct,
                                    context_time=context_time,
                                )
                            # If breakeven is active and P&L drops below lock, exit
                            if be_result.active and pnl_pct <= be_result.lock_pct:
                                log_info(
                                    f"Breakeven exit: P&L {pnl_pct:.1f}% <= lock {be_result.lock_pct}%"
                                )
                                await trade_logger.log_exit_triggered(
                                    trade_id=trade["id"],
                                    reason=f"breakeven_exit (P&L {pnl_pct:.1f}% <= lock {be_result.lock_pct}%)",
                                    exit_price=current_price,
                                    context_time=context_time,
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
                            # Log when trailing mode activates (peak reaches trigger)
                            # Track in result to avoid repeat logging in same monitoring cycle
                            if (
                                trailing_settings.enabled
                                and peak_pnl >= trailing_settings.trigger_pct
                                and trade["id"] not in result.trailing_activations
                            ):
                                await trade_logger.log_trailing_activated(
                                    trade_id=trade["id"],
                                    pnl_pct=pnl_pct,
                                    activation_pct=trailing_settings.trigger_pct,
                                    trail_pct=trailing_settings.trail_pct,
                                    context_time=context_time,
                                )
                                result.trailing_activations.append(trade["id"])

                            trailing_result = check_trailing_stop(
                                settings=trailing_settings,
                                pnl_pct=pnl_pct,
                                peak_pnl_pct=peak_pnl,
                            )
                            if trailing_result:
                                log_info(
                                    f"Trailing stop triggered: P&L {pnl_pct:.1f}%, peak {peak_pnl:.1f}%"
                                )
                                await trade_logger.log_exit_triggered(
                                    trade_id=trade["id"],
                                    reason=f"trailing_stop (P&L {pnl_pct:.1f}%, peak was {peak_pnl:.1f}%)",
                                    exit_price=current_price,
                                    context_time=context_time,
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

                    # Check EMA exit with reclaim window support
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

                            # Log EMA level being tracked (once per monitoring cycle)
                            if ema_level:
                                await trade_logger.log_ema_tracking(
                                    trade_id=trade["id"],
                                    timeframe=ema_settings.timeframe,
                                    period=ema_settings.period,
                                    ema_price=ema_level,
                                    current_price=current_price,
                                    direction=direction,
                                    context_time=context_time,
                                )

                            # Use reclaim-aware EMA exit check
                            ema_reclaim_start = trade.get("ema_reclaim_start")
                            ema_result = check_ema_exit(
                                settings=ema_settings,
                                direction=direction,
                                current_price=current_price,
                                ema_price=ema_level,
                                ema_reclaim_start=ema_reclaim_start,
                                current_time=context_time,
                            )

                            # Handle EMA reclaim state transitions
                            if ema_result.reclaimed:
                                # Price reclaimed EMA - mark it and continue monitoring
                                log_info(
                                    f"EMA reclaimed: trade {trade['id']} price {current_price} "
                                    f"back above EMA {ema_level}"
                                )
                                await self.repos.trades.mark_ema_reclaimed(trade["id"])
                                await trade_logger.log_ema_tracking(
                                    trade_id=trade["id"],
                                    timeframe=ema_settings.timeframe,
                                    period=ema_settings.period,
                                    ema_price=ema_level,
                                    current_price=current_price,
                                    direction=direction,
                                    context_time=context_time,
                                    note="EMA reclaimed - trade continues",
                                )

                            elif ema_result.price_below_ema and not ema_result.should_exit:
                                # Price lost EMA but in reclaim window - start timer if needed
                                if ema_reclaim_start is None:
                                    log_info(
                                        f"EMA loss detected: trade {trade['id']} starting "
                                        f"{ema_settings.reclaim_minutes}min reclaim window"
                                    )
                                    await self.repos.trades.start_ema_reclaim_window(
                                        trade["id"], context_time
                                    )
                                    await trade_logger.log_ema_tracking(
                                        trade_id=trade["id"],
                                        timeframe=ema_settings.timeframe,
                                        period=ema_settings.period,
                                        ema_price=ema_level,
                                        current_price=current_price,
                                        direction=direction,
                                        context_time=context_time,
                                        note=f"EMA lost - {ema_settings.reclaim_minutes}min to reclaim",
                                    )

                            elif ema_result.should_exit:
                                # Reclaim window expired - exit the trade
                                log_info(
                                    f"EMA exit triggered: trade {trade['id']} price {current_price} "
                                    f"failed to reclaim EMA {ema_level}"
                                )
                                await trade_logger.log_exit_triggered(
                                    trade_id=trade["id"],
                                    reason=f"lost_ema (price {current_price:.2f} vs EMA {ema_level:.2f}, reclaim expired)",
                                    exit_price=current_price,
                                    context_time=context_time,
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
                    # Fall through to EOD close check below

            # =================================================================
            # EOD CLOSE: If no exit triggered and it's 1 min before market close
            # =================================================================
            if is_eod_close_time:
                log_info(f"Trade {trade['id']} closing before EOD")
                result.exits.append(
                    TradeExitDecision(
                        trade_id=trade["id"],
                        trade=dict(trade),
                        reason="eod_close",
                        exit_underlying=Decimal(str(current_price)),
                    )
                )
                continue

            # Trade has no exit_settings and not EOD time - will exit at EOD
            if not trade.get("exit_settings"):
                log_debug(f"Trade {trade['id']} has no exit_settings - will exit at EOD")

        return result

    # =========================================================================
    # PRIVATE - Exit Checking Helpers
    # =========================================================================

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
