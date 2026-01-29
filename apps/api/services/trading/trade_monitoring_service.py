"""
Trade Monitoring Service - Exit condition checking

Monitors open trades and determines when they should exit.
This service ONLY checks conditions and returns decisions - it does NOT close trades.

Usage:
    from services.trading import TradeMonitoringService

    monitoring = TradeMonitoringService(db_pool, system_config)
    result = await monitoring.check_exits(ticker, price)
    # Result contains exit decisions - caller applies them via TradeManagementService
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, time
from decimal import Decimal
from typing import TYPE_CHECKING, Any, List, Optional, cast
from uuid import UUID

import pytz

from context import TimeContext
from domain.types import TradeRow
from repositories import Repositories
from schemas.trading_profiles import (
    BreakevenSettings,
    EMAExitSettings,
    ExitSettings,
    ScaleOutSettings,
    TrailingSettings,
)
from services.trading.trade_logger import TradeLogger
from utils.error_handling import critical_section
from utils.logger import log_debug, log_error, log_info, log_warning

# Import private modules
from ._exit_rules import (
    check_breakeven,
    check_ema_exit,
    check_stop_loss,
    check_take_profit,
    check_trailing_stop,
)

# Type checking imports
if TYPE_CHECKING:
    import asyncpg
    from schemas.system_config import SystemConfig
    from services.error_service import ErrorService


# =============================================================================
# Result Types
# =============================================================================


@dataclass
class TradeExitDecision:
    """Decision to exit a trade."""

    trade_id: UUID
    trade: dict[str, Any]  # Trade row from DB
    reason: str
    exit_underlying: Decimal


@dataclass
class ScaleOutExitDecision:
    """Decision for a single scale-out partial exit."""

    trade_id: UUID
    trade: dict[str, Any]
    quantity: int
    exit_price: float
    exit_reason: str
    trigger_runner_be: bool = False


@dataclass
class TradeMonitoringResult:
    """Results from monitoring open trades."""

    exits: List[TradeExitDecision] = field(default_factory=list)
    scale_out_exits: List[ScaleOutExitDecision] = field(default_factory=list)
    runner_be_triggers: List[UUID] = field(default_factory=list)
    breakeven_triggers: List[UUID] = field(default_factory=list)
    trailing_activations: List[UUID] = field(default_factory=list)
    peak_pnl_updates: List[tuple[UUID, Decimal]] = field(default_factory=list)
    max_drawdown_updates: List[tuple[UUID, Decimal]] = field(default_factory=list)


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
        system_config: "SystemConfig",
        error_service: Optional["ErrorService"] = None,
    ):
        """
        Initialize trade monitoring service.

        Args:
            db_pool: Database connection pool
            system_config: Typed system configuration (timezone, market hours)
            error_service: Optional ErrorService for centralized error reporting
        """
        self.db = db_pool
        self.system_config = system_config
        self.tz = pytz.timezone(system_config.timezone)
        self.error_service = error_service

        # Initialize repositories
        self.repos = Repositories(db_pool)

        # Track trades that have had initial EMA state logged (to avoid re-logging)
        self._ema_initial_logged: set[UUID] = set()

        # Parse market times from typed config
        self.market_close = self._parse_time(system_config.market_close)
        # EOD exit happens 1 minute before market close (calculate from market_close)
        close_parts = system_config.market_close.split(":")
        close_hour = int(close_parts[0])
        close_minute = int(close_parts[1])
        # Subtract 1 minute
        eod_minute = close_minute - 1
        eod_hour = close_hour
        if eod_minute < 0:
            eod_minute = 59
            eod_hour -= 1
        self.eod_exit_time = time(eod_hour, eod_minute)

    # =========================================================================
    # PUBLIC API
    # =========================================================================

    async def check_exits(
        self,
        ticker: str,
        current_price: float,
        time_context: Optional[TimeContext] = None,
        account_name: Optional[str] = None,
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
            time_context: TimeContext providing current_time. If None, creates one with current time.
            account_name: Filter by account (e.g., "Backtest")

        Returns:
            TradeMonitoringResult with exit decisions (not applied yet)
        """
        # Create TimeContext for live trading if not provided
        if time_context is None:
            time_context = TimeContext(ticker=ticker, current_time=datetime.now(self.tz))
        current_timestamp = time_context.current_time
        # Context time should always be set (either from time_context or from live trading)
        assert current_timestamp is not None, "current_timestamp must be set"

        log_debug(
            f"check_exits: ticker={ticker}, price={current_price}, "
            f"time_context_time={current_timestamp}, account={account_name}"
        )

        result = TradeMonitoringResult()

        # Get all open trades (filtered by account if specified)
        open_trades = await self.repos.trades.get_open_trades_by_ticker(
            ticker, include_live=True, account_name=account_name
        )
        log_debug(f"Found {len(open_trades)} open trades for {ticker}")

        if not open_trades:
            return result

        # Use time_context for all time-based decisions
        check_time = current_timestamp
        check_time_of_day = check_time.time()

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
            # SCALE-OUT EXITS (profile-driven partial exits)
            # =================================================================
            # Check if this trade has scale-out settings and remaining quantity
            remaining_qty = trade.get("remaining_quantity", trade.get("quantity", 1))
            exit_settings_dict = trade.get("exit_settings")
            if exit_settings_dict and remaining_qty > 0:
                if isinstance(exit_settings_dict, str):
                    exit_settings_dict = json.loads(exit_settings_dict)
                # JSONB is typed as JsonValue but we know it's a dict after deserialization
                if not isinstance(exit_settings_dict, dict):
                    continue
                scale_out = exit_settings_dict.get("scale_out")
                if scale_out and isinstance(scale_out, dict) and scale_out.get("enabled"):
                    try:
                        # Cast JSONB nested dict to dict[str, Any] for Pydantic
                        scale_out_settings = ScaleOutSettings(**cast(dict[str, Any], scale_out))
                        scale_out_exits = self._check_scale_out_exits(
                            trade=trade,
                            current_price=current_price,
                            scale_out_settings=scale_out_settings,
                        )
                        for exit_action in scale_out_exits:
                            result.scale_out_exits.append(
                                ScaleOutExitDecision(
                                    trade_id=trade["id"],
                                    trade=dict(trade),
                                    quantity=exit_action["quantity"],
                                    exit_price=exit_action["exit_price"],
                                    exit_reason=exit_action["exit_reason"],
                                    trigger_runner_be=exit_action.get("trigger_runner_be", False),
                                )
                            )
                            if exit_action.get("trigger_runner_be"):
                                result.runner_be_triggers.append(trade["id"])
                        # If scale-out handled this trade, skip other exit checks
                        if scale_out_exits:
                            continue
                    except Exception as e:  # noqa: BLE001 - scale-out parse failure
                        log_error(
                            f"Failed to parse scale_out settings for trade {trade['id']}: {e}"
                        )

            # =================================================================
            # CONDITION-BASED EXITS (new system)
            # =================================================================
            if trade.get("exit_settings"):
                exit_settings_dict = trade["exit_settings"]
                # Handle JSON string from database (asyncpg may return string for JSONB)
                if isinstance(exit_settings_dict, str):
                    exit_settings_dict = json.loads(exit_settings_dict)
                # JSONB is typed as JsonValue but we know it's a dict after deserialization
                if not isinstance(exit_settings_dict, dict):
                    continue
                try:
                    # Cast JSONB dict to dict[str, Any] for Pydantic
                    exit_settings = ExitSettings(**cast(dict[str, Any], exit_settings_dict))
                except Exception as e:  # noqa: BLE001 - exit settings parse failure
                    if self.error_service:
                        from services.error_service import ErrorSeverity

                        await self.error_service.report_error(
                            exception=e,
                            context="trade_monitoring",
                            severity=ErrorSeverity.ERROR,
                            error_code="EXIT_SETTINGS_PARSE_FAILED",
                            details={"trade_id": str(trade["id"]), "ticker": ticker},
                        )
                    else:
                        log_error(f"Failed to parse exit_settings for trade {trade['id']}: {e}")
                    exit_settings = None

                if exit_settings:
                    # Get context time for logging (only used when something noteworthy happens)
                    context_time = current_timestamp
                    trade_logger = TradeLogger(self.repos)

                    # Check stop_loss with new focused function
                    if exit_settings.stop_loss:
                        stop_result = check_stop_loss(
                            condition=exit_settings.stop_loss,
                            current_price=current_price,
                            entry_price=entry_price,
                            direction=direction,
                        )
                        if stop_result.triggered:
                            # Use stop level as exit price (simulates broker stop order fill)
                            stop_exit_price = stop_result.exit_price or current_price
                            log_info(f"Stop loss triggered at {stop_exit_price}")
                            await trade_logger.log_exit_triggered(
                                trade_id=trade["id"],
                                reason="stop_loss",
                                exit_price=stop_exit_price,
                                context_time=context_time,
                            )
                            result.exits.append(
                                TradeExitDecision(
                                    trade_id=trade["id"],
                                    trade=dict(trade),
                                    reason="stop_loss",
                                    exit_underlying=Decimal(str(stop_exit_price)),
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
                        if profit_result.triggered:
                            # Use target level as exit price (simulates broker limit order fill)
                            target_exit_price = profit_result.exit_price or current_price
                            log_info(f"Take profit triggered at {target_exit_price}")
                            await trade_logger.log_exit_triggered(
                                trade_id=trade["id"],
                                reason="take_profit",
                                exit_price=target_exit_price,
                                context_time=context_time,
                            )
                            result.exits.append(
                                TradeExitDecision(
                                    trade_id=trade["id"],
                                    trade=dict(trade),
                                    reason="take_profit",
                                    exit_underlying=Decimal(str(target_exit_price)),
                                )
                            )
                            continue

                    # Check breakeven TRIGGER (just to record that breakeven activated)
                    # Note: breakeven EXIT is checked AFTER EMA exit below
                    be_result = None
                    be_settings = None
                    if exit_settings.breakeven:
                        try:
                            async with critical_section(
                                self.error_service,
                                context="trade_monitoring",
                                error_code="BREAKEVEN_CHECK_FAILED",
                                details={"trade_id": str(trade["id"]), "ticker": ticker},
                            ):
                                be_settings = (
                                    exit_settings.breakeven
                                    if isinstance(exit_settings.breakeven, BreakevenSettings)
                                    else BreakevenSettings(**exit_settings.breakeven)
                                )
                                be_result = check_breakeven(
                                    settings=be_settings,
                                    current_price=current_price,
                                    entry_price=entry_price,
                                    direction=direction,
                                    already_triggered=breakeven_triggered,
                                )
                                if be_result.triggered:
                                    result.breakeven_triggers.append(trade["id"])
                                    # Log with appropriate message based on trigger type
                                    trigger_type = getattr(
                                        be_settings, "trigger_type", "percentage"
                                    )
                                    trigger_value = getattr(be_settings, "trigger_value", None)
                                    if trigger_type == "points" and trigger_value:
                                        log_info(
                                            f"Breakeven triggered: up {trigger_value} pts, stop moved to entry"
                                        )
                                    else:
                                        log_info(
                                            f"Breakeven triggered at {pnl_pct:.1f}%, stop moved to entry"
                                        )
                                    await trade_logger.log_breakeven_triggered(
                                        trade_id=trade["id"],
                                        pnl_pct=pnl_pct,
                                        lock_pct=0.0,  # Simplified: no lock, just breakeven
                                        context_time=context_time,
                                        trigger_type=trigger_type,
                                        trigger_value=trigger_value,
                                    )
                        except Exception:  # noqa: BLE001 - critical_section reports error
                            # Error already reported by critical_section
                            # PROTECTIVE EXIT: If breakeven was already triggered, exit protectively
                            if breakeven_triggered:
                                log_warning(
                                    f"Protective exit for trade {trade['id']} due to breakeven check failure"
                                )
                                result.exits.append(
                                    TradeExitDecision(
                                        trade_id=trade["id"],
                                        trade=dict(trade),
                                        reason="protection_degraded",
                                        exit_underlying=Decimal(str(current_price)),
                                    )
                                )
                                continue

                    # Check trailing stop (new)
                    if exit_settings.trailing:
                        try:
                            async with critical_section(
                                self.error_service,
                                context="trade_monitoring",
                                error_code="TRAILING_STOP_CHECK_FAILED",
                                details={"trade_id": str(trade["id"]), "ticker": ticker},
                            ):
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
                        except Exception:  # noqa: BLE001 - critical_section reports error
                            # Error already reported by critical_section
                            # PROTECTIVE EXIT: If trailing was already activated, exit protectively
                            # Check if peak_pnl reached trigger (meaning trailing was activated)
                            trailing_was_activated = (
                                exit_settings.trailing
                                and exit_settings.trailing.enabled
                                and peak_pnl >= exit_settings.trailing.trigger_pct
                            )
                            if trailing_was_activated:
                                log_warning(
                                    f"Protective exit for trade {trade['id']} due to trailing stop check failure"
                                )
                                result.exits.append(
                                    TradeExitDecision(
                                        trade_id=trade["id"],
                                        trade=dict(trade),
                                        reason="protection_degraded",
                                        exit_underlying=Decimal(str(current_price)),
                                    )
                                )
                                continue

                    # Check EMA exit with reclaim window support
                    if exit_settings.ema_exit:
                        try:
                            async with critical_section(
                                self.error_service,
                                context="trade_monitoring",
                                error_code="EMA_CHECK_FAILED",
                                details={"trade_id": str(trade["id"]), "ticker": ticker},
                            ):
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

                                # Get trade's EMA state (convert Decimal to float)
                                ema_at_open_raw = trade.get("ema_at_open")
                                ema_at_open: float | None = (
                                    float(ema_at_open_raw) if ema_at_open_raw is not None else None
                                )
                                ema_reclaimed = trade.get("ema_reclaimed", False)
                                ema_reclaim_start = trade.get("ema_reclaim_start")

                                # Check EMA exit state
                                ema_result = check_ema_exit(
                                    settings=ema_settings,
                                    direction=direction,
                                    current_price=current_price,
                                    ema_price=ema_level,
                                    entry_price=entry_price,
                                    ema_at_open=ema_at_open,
                                    ema_reclaimed=ema_reclaimed,
                                    ema_reclaim_start=ema_reclaim_start,
                                    current_time=context_time,
                                )

                                # Log initial EMA state (once per trade)
                                trade_uuid = trade["id"]
                                if trade_uuid not in self._ema_initial_logged:
                                    self._ema_initial_logged.add(trade_uuid)
                                    ema_name = f"{ema_settings.timeframe} {ema_settings.period} EMA"
                                    if ema_level:
                                        is_long = direction in ("long", "bullish")
                                        # Determine initial state from ema_at_open
                                        # ema_at_open is now the actual EMA price at trade entry
                                        if ema_at_open is not None:
                                            # Compare entry price with EMA at open to determine state
                                            if is_long:
                                                has_ema = entry_price >= ema_at_open
                                            else:
                                                has_ema = entry_price <= ema_at_open
                                            state = "has EMA" if has_ema else "needs reclaim"
                                            delta = entry_price - ema_at_open
                                            log_info(
                                                f"EMA tracking: trade {trade_uuid} entry ${entry_price:.2f} "
                                                f"vs {ema_name} ${ema_at_open:.2f} ({delta:+.2f} pts) - {state}"
                                            )
                                        else:
                                            side = (
                                                "above" if ema_result.price_vs_ema > 0 else "below"
                                            )
                                            log_info(
                                                f"EMA tracking: trade {trade_uuid} price {current_price:.2f} "
                                                f"{side} {ticker} {ema_name} ({ema_level:.2f}) - no ema_at_open"
                                            )
                                    else:
                                        log_info(
                                            f"EMA tracking: trade {trade_uuid} - no {ticker} {ema_name} level"
                                        )

                                # Handle EMA state transitions
                                if ema_result.should_exit:
                                    # LOST EMA - exit the trade
                                    loss_buffer = getattr(ema_settings, "loss_buffer_points", 3.0)
                                    log_info(
                                        f"EMA LOST: trade {trade['id']} price {current_price:.2f} "
                                        f"crossed {loss_buffer} pts past EMA {ema_level:.2f}"
                                    )
                                    await trade_logger.log_ema_lost(
                                        trade_id=trade["id"],
                                        ema_price=ema_level,
                                        current_price=current_price,
                                        loss_buffer=loss_buffer,
                                        direction=direction,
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

                                elif ema_result.start_reclaim_window:
                                    # Price crossed to right side - start reclaim timer
                                    log_info(
                                        f"EMA reclaim started: trade {trade['id']} price {current_price:.2f} "
                                        f"crossed to right side of EMA {ema_level:.2f}"
                                    )
                                    await self.repos.trades.start_ema_reclaim_window(
                                        trade["id"], context_time
                                    )
                                    await trade_logger.log_ema_reclaim_started(
                                        trade_id=trade["id"],
                                        ema_price=ema_level,
                                        current_price=current_price,
                                        direction=direction,
                                        context_time=context_time,
                                    )

                                elif ema_result.reclaim_confirmed:
                                    # Successfully held right side for reclaim_minutes
                                    elapsed = 0.0
                                    if ema_reclaim_start:
                                        elapsed = (
                                            context_time - ema_reclaim_start
                                        ).total_seconds() / 60.0
                                    log_info(
                                        f"EMA RECLAIMED: trade {trade['id']} held right side "
                                        f"for {elapsed:.1f}min (required: {ema_settings.reclaim_minutes}min)"
                                    )
                                    await self.repos.trades.mark_ema_reclaimed(trade["id"])
                                    await trade_logger.log_ema_reclaimed(
                                        trade_id=trade["id"],
                                        elapsed_minutes=elapsed,
                                        reclaim_minutes=ema_settings.reclaim_minutes,
                                        context_time=context_time,
                                    )

                                elif ema_result.reclaim_failed:
                                    # Crossed back to wrong side during reclaim window
                                    log_info(
                                        f"EMA reclaim failed: trade {trade['id']} price {current_price:.2f} "
                                        f"crossed back to wrong side"
                                    )
                                    await self.repos.trades.clear_ema_reclaim_start(trade["id"])
                                    await trade_logger.log_ema_reclaim_failed(
                                        trade_id=trade["id"],
                                        ema_price=ema_level,
                                        current_price=current_price,
                                        direction=direction,
                                        context_time=context_time,
                                    )

                        except Exception:  # noqa: BLE001 - critical_section reports error
                            # Error already reported by critical_section
                            # PROTECTIVE EXIT: EMA is critical protection - exit if check fails
                            log_warning(
                                f"Protective exit for trade {trade['id']} due to EMA check failure"
                            )
                            result.exits.append(
                                TradeExitDecision(
                                    trade_id=trade["id"],
                                    trade=dict(trade),
                                    reason="protection_degraded",
                                    exit_underlying=Decimal(str(current_price)),
                                )
                            )
                            continue

                    # Check breakeven EXIT (after EMA check, so EMA exit has priority)
                    # This only fires if:
                    # 1. Breakeven was already triggered (be_result.active)
                    # 2. P&L has returned to 0 or negative
                    # 3. EMA exit didn't already trigger above
                    if be_result and be_result.active and pnl_pct <= 0:
                        log_info(f"Breakeven exit: P&L {pnl_pct:.1f}% (price hit entry)")
                        await trade_logger.log_exit_triggered(
                            trade_id=trade["id"],
                            reason="breakeven_exit (price returned to entry)",
                            exit_price=entry_price,  # Exit at entry price
                            context_time=context_time,
                        )
                        result.exits.append(
                            TradeExitDecision(
                                trade_id=trade["id"],
                                trade=dict(trade),
                                reason="breakeven_exit",
                                exit_underlying=Decimal(str(entry_price)),
                            )
                        )
                        continue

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
        time_context: Optional[TimeContext] = None,
    ) -> Optional[float]:
        """
        Get current EMA level from database or time context.

        First checks the position ticker's EMA levels. If not found within a 5m window,
        falls back to SPX EMA levels (since SPX and futures EMAs closely correlate).

        Args:
            ticker: Ticker symbol (position ticker)
            timeframe: EMA timeframe (e.g., "5m")
            period: EMA period (e.g., 8)
            time_context: For backtesting (provides historical levels)

        Returns:
            EMA level value or None if not found
        """
        level_name = f"{timeframe}{period}EMA"
        fallback_ticker = "SPX"

        # Use time context for backtesting (only if it has levels pre-loaded)
        # A TimeContext with levels means backtesting; without levels means live trading
        if time_context and time_context.levels:
            ema_level = time_context.get_level(ticker, level_name)
            if ema_level is not None:
                log_debug(f"EMA check using {ticker} {level_name}: {ema_level}")
                return ema_level

            # Fallback: query database for SPX level at context time (if ticker != SPX)
            if ticker != fallback_ticker and time_context.current_time:
                spx_level = await self._get_fallback_ema_from_db(
                    fallback_ticker, level_name, time_context.current_time
                )
                if spx_level is not None:
                    log_debug(
                        f"EMA check using {fallback_ticker} {level_name} (fallback): {spx_level}"
                    )
                    return spx_level

            log_debug(f"No EMA level found for {ticker} or {fallback_ticker}")
            return None

        # Live mode - query database
        level = await self.repos.levels.get_level_by_name(ticker, level_name)
        if level:
            ema_level = float(level["price"])
            log_debug(f"EMA check using {ticker} {level_name}: {ema_level}")
            return ema_level

        # Fallback to SPX in live mode (if ticker != SPX)
        if ticker != fallback_ticker:
            level = await self.repos.levels.get_level_by_name(fallback_ticker, level_name)
            if level:
                ema_level = float(level["price"])
                log_debug(f"EMA check using {fallback_ticker} {level_name} (fallback): {ema_level}")
                return ema_level

        log_debug(f"No EMA level found for {ticker} or {fallback_ticker}")
        return None

    async def _get_fallback_ema_from_db(
        self,
        ticker: str,
        level_name: str,
        as_of_time: datetime,
    ) -> Optional[float]:
        """
        Get EMA level from database at a specific time (for backtest fallback).

        Returns the most recent level within a 5-minute window before as_of_time.
        """
        from datetime import timedelta

        # Look for level within 5 minute window
        window_start = as_of_time - timedelta(minutes=5)
        level = await self.repos.levels.get_at_time(ticker, level_name, as_of_time, window_start)
        return float(level["price"]) if level else None

    def _parse_time(self, time_str: str) -> time:
        """Parse time string (HH:MM) to time object."""
        parts = time_str.split(":")
        return time(int(parts[0]), int(parts[1]))

    def _check_scale_out_exits(
        self,
        trade: TradeRow,
        current_price: float,
        scale_out_settings: ScaleOutSettings,
    ) -> list[dict[str, Any]]:
        """
        Check if any scale-out targets or stops are hit.

        Args:
            trade: Trade dict with entry_price, direction, remaining_quantity, etc.
            current_price: Current market price
            scale_out_settings: ScaleOutSettings from exit_settings

        Returns:
            List of exit action dicts with quantity, exit_price, exit_reason, trigger_runner_be
        """
        if not scale_out_settings.enabled:
            return []

        exits: list[dict[str, Any]] = []
        entry_price = float(trade["entry_price"])
        remaining = trade.get("remaining_quantity", trade.get("quantity", 1))
        initial = trade.get("initial_quantity", trade.get("quantity", 1))
        direction = trade.get("direction", "long")
        runner_be = trade.get("runner_breakeven_triggered", False)

        if remaining <= 0:
            return []

        # Calculate P&L in points based on direction
        if direction in ("long", "bullish"):
            pnl_points = current_price - entry_price
        else:
            pnl_points = entry_price - current_price

        # Track how many contracts have been closed already
        closed_so_far = initial - remaining

        # Check each target in sequence
        for i, target in enumerate(scale_out_settings.targets):
            # Calculate cumulative quantity that should be closed by this target
            target_qty_cumulative = sum(t.quantity for t in scale_out_settings.targets[: i + 1])

            # If we haven't closed enough yet AND we've hit the target price
            if closed_so_far < target_qty_cumulative and pnl_points >= target.points:
                # Close the target quantity (or remaining if less)
                qty_to_close = min(target.quantity, remaining - sum(e["quantity"] for e in exits))
                if qty_to_close <= 0:
                    continue

                exit_action: dict[str, Any] = {
                    "quantity": qty_to_close,
                    "exit_price": current_price,
                    "exit_reason": f"target_{i + 1}",
                    "trigger_runner_be": False,
                }

                # Check if this target triggers runner BE
                if (
                    scale_out_settings.runner_breakeven_trigger is not None
                    and target.points >= scale_out_settings.runner_breakeven_trigger
                ):
                    exit_action["trigger_runner_be"] = True

                exits.append(exit_action)
                # Update closed_so_far for next iteration
                closed_so_far += qty_to_close

        # Check stop loss (or BE if triggered)
        stop_level = 0 if runner_be else -scale_out_settings.stop_loss_points
        remaining_after_exits = remaining - sum(e["quantity"] for e in exits)

        if pnl_points <= stop_level and remaining_after_exits > 0:
            exits.append(
                {
                    "quantity": remaining_after_exits,
                    "exit_price": current_price,
                    "exit_reason": "runner_be_exit" if runner_be else "stop_loss",
                    "trigger_runner_be": False,
                }
            )

        return exits
