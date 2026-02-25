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
from typing import TYPE_CHECKING, List, Optional, cast
from uuid import UUID

import pytz

from context import TimeContext
from domain.types import ResolvedKeyLevelTargetDict, ScaleOutExitActionDict, TradeRow
from repositories import Repositories
from schemas.trading_profiles import (
    EMAExitSettings,
    ExitSettings,
    ScaleOutSettings,
)
from services.trading.trade_logger import TradeLogger
from utils.logger import log_debug, log_error, log_info, log_warning

# Import private modules
from ._exit_rules import (
    check_ema_exit,
    check_stop_loss,
    check_take_profit,
    check_tighter_stop,
)

# Type checking imports
if TYPE_CHECKING:
    import asyncpg
    from schemas.system_config import SystemConfig


# =============================================================================
# Result Types
# =============================================================================


@dataclass
class TradeExitDecision:
    """Decision to exit a trade."""

    trade_id: UUID
    trade: TradeRow
    reason: str
    exit_underlying: Decimal


@dataclass
class ScaleOutExitDecision:
    """Decision for a single scale-out partial exit."""

    trade_id: UUID
    trade: TradeRow
    quantity: int
    exit_price: float
    exit_reason: str


@dataclass
class TradeMonitoringResult:
    """Results from monitoring open trades."""

    exits: List[TradeExitDecision] = field(default_factory=list)
    scale_out_exits: List[ScaleOutExitDecision] = field(default_factory=list)
    tighter_stop_triggers: List[tuple[UUID, float]] = field(default_factory=list)
    peak_pnl_updates: List[tuple[UUID, Decimal]] = field(default_factory=list)
    max_drawdown_updates: List[tuple[UUID, Decimal]] = field(default_factory=list)
    circuit_breaker_triggered: bool = False
    is_eod: bool = False


class TradeMonitoringService:
    """
    Monitors open trades for exit conditions.

    Responsibilities:
    - Check price-based exits (stop loss, take profit, tighter stop)
    - Check condition-based exits (EMA)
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
    ):
        self.db = db_pool
        self.system_config = system_config
        self.tz = pytz.timezone(system_config.timezone)

        # Initialize repositories
        self.repos = Repositories(db_pool)

        # Track trades that have had initial EMA state logged (to avoid re-logging)
        self._ema_initial_logged: set[UUID] = set()

        # Cache for computed EMA values: (ticker, timeframe, period) -> (value, expiry_time)
        self._ema_cache: dict[tuple[str, str, int], tuple[float, datetime]] = {}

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
        close_trades_at_end_of_rth: bool = False,
        daily_loss_limit: Optional[float] = None,
        backtest_run_id: Optional[UUID] = None,
    ) -> TradeMonitoringResult:
        """
        Check all open trades for exit conditions.

        Evaluates exits in priority order:
        0. Daily loss circuit breaker (closes ALL trades when combined P&L exceeds limit)
        1. EOD close (1 minute before market close)
        2. Key Level TP (partial close at structural level)
        3. Remainder TP (close remaining at fixed points)
        4. Scale-out exits (HLS strategy only)
        5. Stop loss
        6. Tighter stop trigger (move stop, no exit)
        7. EMA loss exit

        Args:
            ticker: Ticker symbol to check
            current_price: Current price
            time_context: TimeContext providing current_time. If None, creates one with current time.
            close_trades_at_end_of_rth: If True, auto-close trades 1 min before market close
            daily_loss_limit: If set, close all trades when combined P&L exceeds this limit
            backtest_run_id: Backtest run UUID (filters trades and circuit breaker P&L)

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
            f"time_context_time={current_timestamp}, backtest_run_id={backtest_run_id}"
        )

        result = TradeMonitoringResult()

        # Get all open trades for this ticker/backtest scope
        open_trades = await self.repos.trades.get_open_trades_by_ticker(
            ticker=ticker, backtest_run_id=backtest_run_id
        )
        log_debug(f"Found {len(open_trades)} open trades for {ticker}")

        if not open_trades:
            return result

        # =================================================================
        # DAILY LOSS CIRCUIT BREAKER: Highest priority — close ALL trades
        # when combined daily P&L (realized + unrealized) exceeds limit.
        # P&L baseline: only trades opened today. Carryover trades from
        # previous days are excluded — their lifetime P&L would artificially
        # buffer the daily loss calculation.
        # =================================================================
        if daily_loss_limit is not None:
            today_start = current_timestamp.replace(hour=0, minute=0, second=0, microsecond=0)

            # Get realized P&L excluding carryover trades
            realized_pnl = await self.repos.trades.get_daily_realized_pnl(
                today_start, backtest_run_id, opened_after=today_start
            )

            # Get only today's open trades for P&L calculation
            todays_open_trades = await self.repos.trades.get_open_trades_by_ticker(
                ticker=ticker, backtest_run_id=backtest_run_id, today_start=today_start
            )

            # Combined P&L: realized + unrealized + partial exits (today's trades only)
            combined_pnl = await self.repos.trades.get_daily_combined_pnl(
                today_start=today_start,
                open_trades=todays_open_trades,
                current_price=current_price,
                ticker=ticker,
                realized_pnl=realized_pnl,
            )

            if combined_pnl <= -daily_loss_limit:
                log_info(
                    f"🚨 Daily loss circuit breaker triggered: ${abs(combined_pnl):.0f} "
                    f"combined loss (limit: ${daily_loss_limit:.0f}), closing {len(open_trades)} trades"
                )
                result.circuit_breaker_triggered = True
                # Log circuit breaker on each affected trade
                cb_logger = TradeLogger(self.repos)
                for trade in open_trades:
                    await cb_logger.log(
                        trade["id"],
                        f"CIRCUIT BREAKER: daily loss ${abs(combined_pnl):.0f} "
                        f"exceeded limit ${daily_loss_limit:.0f}",
                        current_timestamp,
                    )
                # Close ALL open trades (including carryover) to stop all bleeding
                for trade in open_trades:
                    result.exits.append(
                        TradeExitDecision(
                            trade_id=trade["id"],
                            trade=trade,
                            reason="daily_loss_circuit_breaker",
                            exit_underlying=Decimal(str(current_price)),
                        )
                    )
                return result

        # Use time_context for all time-based decisions
        check_time = current_timestamp
        check_time_of_day = check_time.time()

        # Track if we're past EOD exit time (1 min before market close)
        is_eod = check_time_of_day >= self.eod_exit_time
        result.is_eod = is_eod
        # Only close trades at EOD when close_trades_at_end_of_rth is enabled
        is_eod_close_time = close_trades_at_end_of_rth and is_eod
        if is_eod_close_time:
            log_debug(f"EOD close time reached ({check_time_of_day}), will close all open trades")

        for trade in open_trades:
            tighter_stop_triggered = trade.get("tighter_stop_triggered", False)
            peak_pnl = float(trade.get("peak_pnl_pts", 0) or 0)

            # Get trade direction
            direction = trade.get("direction", "long")
            entry_price = float(trade["entry_price"])

            log_debug(
                f"Processing trade {trade.get('id')}: ticker={trade.get('ticker')}, "
                f"direction={direction}, entry={entry_price}"
            )

            # Calculate P&L based on direction
            if direction == "long":
                pnl_points = current_price - entry_price
            else:  # short
                pnl_points = entry_price - current_price

            # Track peak P&L (stored as points)
            if pnl_points > peak_pnl:
                peak_pnl = pnl_points
                result.peak_pnl_updates.append((trade["id"], Decimal(str(peak_pnl))))

            # Track max drawdown (stored as points, negative when losing)
            current_drawdown = float(trade.get("max_drawdown_pts", 0) or 0)
            if pnl_points < current_drawdown:
                result.max_drawdown_updates.append((trade["id"], Decimal(str(pnl_points))))

            # =================================================================
            # EOD CLOSE: Highest priority — force close before market close
            # =================================================================
            if is_eod_close_time:
                result.exits.append(
                    TradeExitDecision(
                        trade_id=trade["id"],
                        trade=trade,
                        reason="eod_close",
                        exit_underlying=Decimal(str(current_price)),
                    )
                )
                continue

            # Parse exit settings
            exit_settings_dict = trade.get("exit_settings")
            if isinstance(exit_settings_dict, str):
                exit_settings_dict = json.loads(exit_settings_dict)
            if not isinstance(exit_settings_dict, dict):
                exit_settings_dict = None

            remaining_qty = trade.get("remaining_quantity", trade.get("quantity", 1))
            initial_qty = trade.get("initial_quantity", trade.get("quantity", 1))

            # =================================================================
            # KEY LEVEL TAKE PROFIT (partial exit at nearest structural level)
            # =================================================================
            if exit_settings_dict and remaining_qty > 0:
                tp_settings = exit_settings_dict.get("take_profit")
                if tp_settings and isinstance(tp_settings, dict):
                    kl_raw = tp_settings.get("key_level")
                    if kl_raw and isinstance(kl_raw, dict) and "target_points" in kl_raw:
                        # Resolved target (has target_points)
                        kl_tp = cast(ResolvedKeyLevelTargetDict, kl_raw)
                        kl_target_points = float(kl_tp["target_points"])
                        kl_qty = int(kl_tp.get("quantity", 1))
                        # Guard: already exited enough contracts for KL TP
                        closed_so_far = initial_qty - remaining_qty
                        if closed_so_far < kl_qty:
                            tp_result = check_take_profit(
                                take_profit_points=kl_target_points,
                                current_price=current_price,
                                entry_price=entry_price,
                                direction=direction,
                            )
                            if tp_result.triggered:
                                actual_qty = min(kl_qty - closed_so_far, remaining_qty)
                                level_name = kl_tp.get("level_name", "key_level")
                                # Strip trailing price from FVG names for clean aggregation
                                reason_name = level_name
                                if level_name.startswith("fvg_"):
                                    parts = level_name.rsplit("_", 1)
                                    if len(parts) == 2:
                                        try:
                                            float(parts[1])
                                            reason_name = parts[0]
                                        except ValueError:
                                            pass
                                result.scale_out_exits.append(
                                    ScaleOutExitDecision(
                                        trade_id=trade["id"],
                                        trade=trade,
                                        quantity=actual_qty,
                                        exit_price=current_price,
                                        exit_reason=f"key_level_tp:{reason_name}",
                                    )
                                )
                                remaining_qty -= actual_qty

            # =================================================================
            # REMAINDER TAKE PROFIT (close all remaining at fixed points)
            # =================================================================
            if exit_settings_dict and remaining_qty > 0:
                tp_settings = exit_settings_dict.get("take_profit")
                if tp_settings and isinstance(tp_settings, dict):
                    remainder = tp_settings.get("remainder")
                    if remainder and isinstance(remainder, dict) and remainder.get("enabled"):
                        raw_pts = remainder.get("points", 40.0)
                        remainder_points = (
                            float(raw_pts) if isinstance(raw_pts, (int, float)) else 40.0
                        )
                        tp_result = check_take_profit(
                            take_profit_points=remainder_points,
                            current_price=current_price,
                            entry_price=entry_price,
                            direction=direction,
                        )
                        if tp_result.triggered:
                            result.scale_out_exits.append(
                                ScaleOutExitDecision(
                                    trade_id=trade["id"],
                                    trade=trade,
                                    quantity=remaining_qty,
                                    exit_price=current_price,
                                    exit_reason="remainder_tp",
                                )
                            )
                            remaining_qty = 0

            # =================================================================
            # SCALE-OUT EXITS (HLS strategy — internal multi-target exits)
            # =================================================================
            if exit_settings_dict and remaining_qty > 0:
                scale_out = exit_settings_dict.get("scale_out")
                if scale_out and isinstance(scale_out, dict) and scale_out.get("enabled"):
                    try:
                        scale_out_settings = ScaleOutSettings.model_validate(scale_out)
                        scale_out_exits = self._check_scale_out_exits(
                            trade=trade,
                            current_price=current_price,
                            scale_out_settings=scale_out_settings,
                        )
                        for exit_action in scale_out_exits:
                            result.scale_out_exits.append(
                                ScaleOutExitDecision(
                                    trade_id=trade["id"],
                                    trade=trade,
                                    quantity=exit_action["quantity"],
                                    exit_price=exit_action["exit_price"],
                                    exit_reason=exit_action["exit_reason"],
                                )
                            )
                        # If scale-out handled this trade, skip other exit checks
                        if scale_out_exits:
                            # Check if tighter stop should be triggered from scale-out
                            if (
                                scale_out_settings.tighter_stop_trigger is not None
                                and not tighter_stop_triggered
                                and pnl_points >= scale_out_settings.tighter_stop_trigger
                            ):
                                result.tighter_stop_triggers.append(
                                    (trade["id"], scale_out_settings.tighter_stop_points)
                                )
                            continue
                    except Exception as e:  # noqa: BLE001 - scale-out parse failure
                        log_error(
                            f"Failed to parse scale_out settings for trade {trade['id']}: {e}"
                        )

            # =================================================================
            # CONDITION-BASED EXITS
            # =================================================================
            if exit_settings_dict:
                try:
                    exit_settings = ExitSettings.model_validate(exit_settings_dict)
                except Exception as e:  # noqa: BLE001 - exit settings parse failure
                    log_error(f"Failed to parse exit_settings for trade {trade['id']}: {e}")
                    exit_settings = None

                if exit_settings:
                    context_time = current_timestamp
                    trade_logger = TradeLogger(self.repos)

                    # Check stop_loss
                    if exit_settings.stop_loss_points is not None:
                        stop_result = check_stop_loss(
                            stop_loss_points=exit_settings.stop_loss_points,
                            current_price=current_price,
                            entry_price=entry_price,
                            direction=direction,
                        )
                        if stop_result.triggered:
                            stop_exit_price = stop_result.exit_price or current_price
                            # When tighter stop was triggered, stop_loss_points was reduced.
                            # Use "tighter_stop" reason for frontend styling.
                            exit_reason = "tighter_stop" if tighter_stop_triggered else "stop_loss"
                            await trade_logger.log_exit_triggered(
                                trade_id=trade["id"],
                                reason=exit_reason,
                                exit_price=stop_exit_price,
                                context_time=context_time,
                            )
                            result.exits.append(
                                TradeExitDecision(
                                    trade_id=trade["id"],
                                    trade=trade,
                                    reason=exit_reason,
                                    exit_underlying=Decimal(str(stop_exit_price)),
                                )
                            )
                            continue

                    # Check tighter stop TRIGGER — moves stop closer when profit threshold reached
                    if exit_settings.take_profit:
                        ts = exit_settings.take_profit.tighter_stop
                        if ts and ts.enabled:
                            ts_result = check_tighter_stop(
                                trigger_points=ts.trigger_points,
                                stop_points=ts.stop_points,
                                current_price=current_price,
                                entry_price=entry_price,
                                direction=direction,
                                already_triggered=tighter_stop_triggered,
                            )
                            if ts_result.triggered:
                                result.tighter_stop_triggers.append(
                                    (trade["id"], ts_result.stop_points)
                                )
                                log_info(
                                    f"Tighter stop triggered: up {ts.trigger_points} pts, "
                                    f"stop moved to {ts.stop_points} pts against entry"
                                )
                                await trade_logger.log_tighter_stop_triggered(
                                    trade_id=trade["id"],
                                    trigger_points=ts.trigger_points,
                                    stop_points=ts.stop_points,
                                    context_time=context_time,
                                )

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
                                    if ema_at_open is not None:
                                        if is_long:
                                            has_ema = entry_price >= ema_at_open
                                        else:
                                            has_ema = entry_price <= ema_at_open
                                        state = "has EMA" if has_ema else "needs reclaim"
                                        delta = entry_price - ema_at_open
                                        log_debug(
                                            f"EMA tracking: trade {trade_uuid} entry ${entry_price:.2f} "
                                            f"vs {ema_name} ${ema_at_open:.2f} ({delta:+.2f} pts) - {state}"
                                        )
                                    else:
                                        side = "above" if ema_result.price_vs_ema > 0 else "below"
                                        log_debug(
                                            f"EMA tracking: trade {trade_uuid} price {current_price:.2f} "
                                            f"{side} {ticker} {ema_name} ({ema_level:.2f}) - no ema_at_open"
                                        )
                                else:
                                    log_debug(
                                        f"EMA tracking: trade {trade_uuid} - no {ticker} {ema_name} level"
                                    )

                            # Handle EMA state transitions
                            if ema_result.should_exit:
                                loss_buffer = getattr(ema_settings, "loss_buffer_points", 3.0)
                                log_debug(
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
                                        trade=trade,
                                        reason="lost_ema",
                                        exit_underlying=Decimal(str(current_price)),
                                    )
                                )
                                continue

                            elif ema_result.start_reclaim_window:
                                log_debug(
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
                                elapsed = 0.0
                                if ema_reclaim_start:
                                    elapsed = (
                                        context_time - ema_reclaim_start
                                    ).total_seconds() / 60.0
                                log_debug(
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
                                log_debug(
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

                        except Exception:  # noqa: BLE001 - EMA check failure
                            log_error(
                                f"EMA check failed for trade {trade['id']}: {trade.get('ticker')}"
                            )
                            # PROTECTIVE EXIT: EMA is critical protection - exit if check fails
                            log_warning(
                                f"Protective exit for trade {trade['id']} due to EMA check failure"
                            )
                            result.exits.append(
                                TradeExitDecision(
                                    trade_id=trade["id"],
                                    trade=trade,
                                    reason="protection_degraded",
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
        Get current EMA level from database, time context, or computed from prices.

        Priority order:
        1. Pre-loaded levels (backtest) or DB levels (live) for the ticker
        2. Compute from price data (backtest: TimeContext.prices, live: DB prices)

        The compute-from-prices fallback enables EMA periods that TradingView
        doesn't send (e.g., period 5) — it Just Works with any period/timeframe.

        Args:
            ticker: Ticker symbol (position ticker)
            timeframe: EMA timeframe (e.g., "5m")
            period: EMA period (e.g., 8)
            time_context: For backtesting (provides historical levels and prices)

        Returns:
            EMA level value or None if not found
        """
        level_name = f"{timeframe}{period}EMA"

        # Use time context for backtesting (only if it has levels pre-loaded)
        # A TimeContext with levels means backtesting; without levels means live trading
        if time_context and time_context.levels:
            ema_level = time_context.get_level(ticker, level_name)
            if ema_level is not None:
                log_debug(f"EMA check using {ticker} {level_name}: {ema_level}")
                return ema_level

            # Compute from price data (backtest mode)
            computed = time_context.get_computed_ema(ticker, timeframe, period)
            if computed is not None:
                log_debug(f"EMA check using computed {ticker} {level_name}: {computed:.2f}")
                return computed

            log_debug(f"No EMA level found for {ticker} {level_name}")
            return None

        # Live mode - query database
        level = await self.repos.levels.get_level_by_name(ticker, level_name)
        if level:
            ema_level = float(level["price"])
            log_debug(f"EMA check using {ticker} {level_name}: {ema_level}")
            return ema_level

        # Compute from today's price data (live mode)
        computed = await self._compute_ema_from_db_prices(ticker, timeframe, period)
        if computed is not None:
            log_debug(f"EMA check using computed {ticker} {level_name}: {computed:.2f}")
            return computed

        log_debug(f"No EMA level found for {ticker} {level_name}")
        return None

    async def _compute_ema_from_db_prices(
        self,
        ticker: str,
        timeframe: str,
        period: int,
    ) -> Optional[float]:
        """
        Compute EMA from recent price data in the database (live mode fallback).

        Loads 7 calendar days of prices (today + 6 prior days) so the EMA
        is properly seeded rather than starting cold. Results are cached with
        a TTL matching the candle interval to avoid recomputation on every tick.
        """
        from datetime import timedelta

        from utils.indicators import build_candles_from_ticks, compute_ema, parse_timeframe_minutes

        # Check cache first
        cache_key = (ticker, timeframe, period)
        now = datetime.now(self.tz)
        cached = self._ema_cache.get(cache_key)
        if cached is not None:
            value, expiry = cached
            if now < expiry:
                return value

        today = now.date()

        # Load prices for each of the last 7 calendar days
        all_ticks: list[tuple[datetime, float]] = []
        for days_ago in range(7, -1, -1):  # 7 days ago → today, chronological
            target_date = today - timedelta(days=days_ago)
            price_rows = await self.repos.prices.get_prices_for_date(
                ticker, target_date, timezone=str(self.tz)
            )
            for row in price_rows:
                all_ticks.append((row["timestamp"], row["price"]))

        if not all_ticks:
            return None

        interval_minutes = parse_timeframe_minutes(timeframe)
        candles = build_candles_from_ticks(all_ticks, interval_minutes)

        if not candles:
            return None

        closes = [c for _, c in candles]
        ema_values = compute_ema(closes, period)

        # Return the last computed EMA value
        result: Optional[float] = None
        for val in reversed(ema_values):
            if val is not None:
                result = val
                break

        # Cache with TTL = candle interval
        if result is not None:
            ttl = timedelta(minutes=interval_minutes)
            self._ema_cache[cache_key] = (result, now + ttl)

        return result

    async def _get_vwap_level(
        self,
        ticker: str,
        level_name: str,
        time_context: Optional[TimeContext] = None,
    ) -> Optional[float]:
        """
        Get current VWAP level value.

        Priority order:
        1. Backtest: time_context.get_level() (returns computed VWAP via fallback)
        2. Live DB: query levels table (TV-sourced values)
        3. Live compute: compute from today's price+volume data in DB

        Args:
            ticker: Ticker symbol
            level_name: VWAP level name (e.g., "rvw_d", "rvw_dalt", "2dvw")
            time_context: For backtesting

        Returns:
            VWAP level value or None if not found
        """
        # Backtest path — get_level() handles computed VWAP fallback
        if time_context and time_context.levels:
            value = time_context.get_level(ticker, level_name)
            if value is not None:
                log_debug(f"VWAP check using {ticker} {level_name}: {value:.2f}")
                return value
            return None

        # Live mode — query DB for TV-sourced value first
        level = await self.repos.levels.get_level_by_name(ticker, level_name)
        if level:
            value = float(level["price"])
            log_debug(f"VWAP check using DB {ticker} {level_name}: {value:.2f}")
            return value

        # Live compute fallback from DB prices with volume
        computed = await self._compute_vwap_from_db_prices(ticker, level_name)
        if computed is not None:
            log_debug(f"VWAP check using computed {ticker} {level_name}: {computed:.2f}")
            return computed

        log_debug(f"No VWAP level found for {ticker} {level_name}")
        return None

    async def _compute_vwap_from_db_prices(
        self,
        ticker: str,
        level_name: str,
    ) -> Optional[float]:
        """
        Compute VWAP from today's price+volume data in DB (live mode fallback).

        Results are cached with a 5-second TTL since VWAP changes with every trade.
        """
        from datetime import timedelta

        from context.time import _VWAP_LEVEL_MAP
        from utils.indicators import compute_vwap, compute_vwap_2d, get_vwap_anchor_resets

        # Check cache first (reuse _ema_cache with a string key)
        cache_key = (ticker, level_name, 0)  # 0 as dummy period
        now = datetime.now(self.tz)
        cached = self._ema_cache.get(cache_key)
        if cached is not None:
            value, expiry = cached
            if now < expiry:
                return value

        # Determine anchor type from level name
        vwap_def = _VWAP_LEVEL_MAP.get(level_name)
        if not vwap_def:
            return None

        anchor_type, band = vwap_def
        today = now.date()

        # Load today's prices with volume (and yesterday for 2DVW)
        if anchor_type == "2d":
            days_back = 2
        elif anchor_type == "w":
            days_back = 7
        else:
            days_back = 1
        all_bars: list[tuple[datetime, float, int]] = []
        for days_ago in range(days_back, -1, -1):
            target_date = today - timedelta(days=days_ago)
            price_rows = await self.repos.prices.get_prices_for_date(
                ticker, target_date, timezone=str(self.tz)
            )
            for row in price_rows:
                vol = row.get("volume")
                if vol is not None and vol > 0:
                    all_bars.append((row["timestamp"], row["price"], vol))

        if not all_bars:
            return None

        if anchor_type == "2d":
            # Rolling 2-session VWAP: use every session reset (dalt) + dedicated function
            anchor_resets = get_vwap_anchor_resets(all_bars[0][0], all_bars[-1][0], "dalt")
        else:
            anchor_resets = get_vwap_anchor_resets(all_bars[0][0], all_bars[-1][0], anchor_type)

        if band is None:
            # Plain VWAP
            if anchor_type == "2d":
                vwap_series = compute_vwap_2d(all_bars, anchor_resets)
            else:
                vwap_series = compute_vwap(all_bars, anchor_resets)
            if not vwap_series:
                return None
            result = vwap_series[-1][1]
        else:
            # Band
            from utils.indicators import compute_vwap_bands

            mult = float(band.lstrip("+-"))
            is_upper = band.startswith("+")
            bands_result = compute_vwap_bands(all_bars, anchor_resets, [mult])
            if mult not in bands_result or not bands_result[mult]:
                return None
            last_entry = bands_result[mult][-1]
            result = last_entry[1] if is_upper else last_entry[2]

        # Cache with 5s TTL
        self._ema_cache[cache_key] = (result, now + timedelta(seconds=5))
        return result

    def _parse_time(self, time_str: str) -> time:
        """Parse time string (HH:MM) to time object."""
        parts = time_str.split(":")
        return time(int(parts[0]), int(parts[1]))

    def _check_scale_out_exits(
        self,
        trade: TradeRow,
        current_price: float,
        scale_out_settings: ScaleOutSettings,
    ) -> list[ScaleOutExitActionDict]:
        """
        Check if any scale-out profit targets are hit (HLS strategy).

        Scale-out is purely for taking profits at multiple levels.
        Stop loss is handled separately via exit_settings.stop_loss_points.

        Args:
            trade: Trade dict with entry_price, direction, remaining_quantity, etc.
            current_price: Current market price
            scale_out_settings: ScaleOutSettings from exit_settings

        Returns:
            List of exit action dicts with quantity, exit_price, exit_reason
        """
        if not scale_out_settings.enabled:
            return []

        exits: list[ScaleOutExitActionDict] = []
        entry_price = float(trade["entry_price"])
        remaining = trade.get("remaining_quantity", trade.get("quantity", 1))
        initial = trade.get("initial_quantity", trade.get("quantity", 1))
        direction = trade.get("direction", "long")
        tighter_stop_triggered = trade.get("tighter_stop_triggered", False)

        if remaining <= 0:
            return []

        # Calculate P&L in points based on direction
        if direction in ("long", "bullish"):
            pnl_points = current_price - entry_price
        else:
            pnl_points = entry_price - current_price

        # Track how many contracts have been closed already
        closed_so_far = initial - remaining

        # Check each profit target in sequence
        for i, target in enumerate(scale_out_settings.targets):
            # Calculate cumulative quantity that should be closed by this target
            target_qty_cumulative = sum(t.quantity for t in scale_out_settings.targets[: i + 1])

            # If we haven't closed enough yet AND we've hit the target price
            if closed_so_far < target_qty_cumulative and pnl_points >= target.points:
                # Close the target quantity (or remaining if less)
                qty_to_close = min(target.quantity, remaining - sum(e["quantity"] for e in exits))
                if qty_to_close <= 0:
                    continue

                exit_action: ScaleOutExitActionDict = {
                    "quantity": qty_to_close,
                    "exit_price": current_price,
                    "exit_reason": f"target_{i + 1}",
                }

                exits.append(exit_action)
                # Update closed_so_far for next iteration
                closed_so_far += qty_to_close

        # Check tighter stop exit (if triggered and price returns to stop level)
        if tighter_stop_triggered:
            remaining_after_exits = remaining - sum(e["quantity"] for e in exits)
            stop_pts = scale_out_settings.tighter_stop_points
            if pnl_points <= -stop_pts and remaining_after_exits > 0:
                exits.append(
                    {
                        "quantity": remaining_after_exits,
                        "exit_price": current_price,
                        "exit_reason": "tighter_stop",
                    }
                )

        # Over-exit guard: ensure total exit quantity never exceeds remaining
        total_exit_qty = sum(e["quantity"] for e in exits)
        if total_exit_qty > remaining:
            log_warning(
                f"Scale-out would exceed remaining qty ({total_exit_qty} > {remaining}), capping"
            )
            overage = total_exit_qty - remaining
            while overage > 0 and exits:
                last = exits[-1]
                if last["quantity"] <= overage:
                    overage -= last["quantity"]
                    exits.pop()
                else:
                    last["quantity"] -= overage
                    overage = 0

        return exits
