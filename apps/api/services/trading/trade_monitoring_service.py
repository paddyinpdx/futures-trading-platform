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

from datetime import datetime, time
from decimal import Decimal
from typing import TYPE_CHECKING, Optional
from uuid import UUID

import pytz

from context import TimeContext
from repositories import Repositories
from services.trading.trade_logger import TradeLogger
from utils.logger import log_debug, log_info, log_warning

from ._exit_orchestration import (
    EMATransition,
    TradeExitDecision,
    TradeEvaluation,
    TradeMonitoringResult,
    evaluate_margin_trim,
    evaluate_trade,
    get_ema_config,
    parse_exit_settings_json,
)

# Type checking imports
if TYPE_CHECKING:
    import asyncpg
    from domain.types import TradeRow
    from schemas.system_config import SystemConfig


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
        close_trades_at_end_of_rth: bool = True,
        daily_loss_limit: Optional[float] = None,
        backtest_run_id: Optional[UUID] = None,
        max_open_contracts_overnight: Optional[int] = None,
    ) -> TradeMonitoringResult:
        """
        Check all open trades for exit conditions.

        Evaluates exits in priority order:
        0. Daily loss circuit breaker (closes ALL trades when combined P&L exceeds limit)
        1. EOD close (1 minute before market close)
        2. Key Level TP (partial close at structural level)
        3. Remainder TP (close remaining at fixed points)
        4. Scale-out targets (manual price targets set via UI)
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
            # Pre-fetch EMA level if trade has EMA exit settings
            ema_level = await self._resolve_ema_level(trade, ticker, time_context)

            # Pure evaluation — all decision logic, no side effects
            evaluation = evaluate_trade(
                trade=trade,
                current_price=current_price,
                current_time=current_timestamp,
                is_eod_close_time=is_eod_close_time,
                ema_level=ema_level,
            )

            # Apply evaluation results
            self._apply_pnl_updates(evaluation, result)
            self._apply_partial_closes(evaluation, result)

            if evaluation.exit:
                result.exits.append(evaluation.exit)
                # Log exits that need it
                await self._log_exit(evaluation, trade, current_price, current_timestamp, ema_level)
                continue

            if evaluation.tighter_stop:
                result.tighter_stop_triggers.append(evaluation.tighter_stop)
                await self._log_tighter_stop(evaluation, trade, current_timestamp)

            # Handle EMA state transitions (DB writes + logging)
            if evaluation.ema_transition:
                await self._apply_ema_transition(
                    evaluation, trade, current_price, current_timestamp, ema_level
                )

            # Log initial EMA state (once per trade, observational only)
            await self._log_initial_ema_state(
                trade, current_price, ema_level, time_context, current_timestamp
            )

            # Trade has no exit_settings and not EOD time - will exit at EOD
            if not trade.get("exit_settings") and not is_eod_close_time:
                log_debug(f"Trade {trade['id']} has no exit_settings - will exit at EOD")

        # =================================================================
        # EOD MARGIN TRIMMING: Close excess trades to meet overnight limit.
        # Runs at EOD regardless of close_trades_at_end_of_rth. If EOD close
        # already closed all trades, this is a no-op.
        # =================================================================
        if is_eod and max_open_contracts_overnight is not None and not is_eod_close_time:
            closed_ids = {e.trade_id for e in result.exits}
            margin_exits = evaluate_margin_trim(
                open_trades=open_trades,
                already_closed_ids=closed_ids,
                current_price=current_price,
                max_open_contracts_overnight=max_open_contracts_overnight,
            )
            if margin_exits:
                result.exits.extend(margin_exits)
                log_info(
                    f"EOD margin trim: closing {len(margin_exits)} trades "
                    f"to meet overnight limit {max_open_contracts_overnight}"
                )

        return result

    # =========================================================================
    # PRIVATE - Apply Evaluation Results
    # =========================================================================

    def _apply_pnl_updates(
        self, evaluation: TradeEvaluation, result: TradeMonitoringResult
    ) -> None:
        """Transfer P&L updates from evaluation to result."""
        if evaluation.peak_pnl_update:
            result.peak_pnl_updates.append(evaluation.peak_pnl_update)
        if evaluation.max_drawdown_update:
            result.max_drawdown_updates.append(evaluation.max_drawdown_update)

    def _apply_partial_closes(
        self, evaluation: TradeEvaluation, result: TradeMonitoringResult
    ) -> None:
        """Transfer partial close decisions from evaluation to result."""
        result.partial_close_exits.extend(evaluation.partial_closes)

    async def _log_exit(
        self,
        evaluation: TradeEvaluation,
        trade: TradeRow,
        current_price: float,
        context_time: datetime,
        ema_level: Optional[float],
    ) -> None:
        """Log exit-related events based on the exit reason."""
        assert evaluation.exit is not None
        trade_logger = TradeLogger(self.repos)
        reason = evaluation.exit.reason

        if reason in ("stop_loss", "tighter_stop"):
            await trade_logger.log_exit_triggered(
                trade_id=trade["id"],
                reason=reason,
                exit_price=float(evaluation.exit.exit_underlying),
                context_time=context_time,
            )
        elif reason == "lost_ema" and ema_level is not None:
            direction = trade.get("direction", "long")
            # Parse loss_buffer from exit settings for logging
            es_dict = parse_exit_settings_json(trade)
            loss_buffer = 3.0
            if es_dict and es_dict.get("ema_exit"):
                ema_cfg = es_dict["ema_exit"]
                if isinstance(ema_cfg, dict):
                    loss_buffer = float(ema_cfg.get("loss_buffer_points", 3.0))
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
        elif reason == "protection_degraded":
            log_warning(f"Protective exit for trade {trade['id']} due to EMA check failure")

    async def _log_tighter_stop(
        self,
        evaluation: TradeEvaluation,
        trade: TradeRow,
        context_time: datetime,
    ) -> None:
        """Log tighter stop trigger."""
        assert evaluation.tighter_stop is not None
        _, new_stop_price = evaluation.tighter_stop
        trade_logger = TradeLogger(self.repos)

        es_dict = parse_exit_settings_json(trade)
        if es_dict:
            try:
                from schemas.trading_profiles import ExitSettings

                exit_settings = ExitSettings.model_validate(es_dict)
                if exit_settings.stop_loss and exit_settings.stop_loss.tighter:
                    ts = exit_settings.stop_loss.tighter
                    log_info(
                        f"Tighter stop triggered: up {ts.trigger_points} pts, "
                        f"stop moved to ${new_stop_price:.2f}"
                    )
                    await trade_logger.log_tighter_stop_triggered(
                        trade_id=trade["id"],
                        trigger_points=ts.trigger_points,
                        stop_points=ts.stop_points,
                        context_time=context_time,
                    )
            except Exception:  # noqa: BLE001
                pass

    async def _apply_ema_transition(
        self,
        evaluation: TradeEvaluation,
        trade: TradeRow,
        current_price: float,
        context_time: datetime,
        ema_level: Optional[float],
    ) -> None:
        """Apply EMA state transitions: DB writes + logging."""
        transition = evaluation.ema_transition
        if transition is None:
            return

        direction = trade.get("direction", "long")
        trade_logger = TradeLogger(self.repos)

        if transition == EMATransition.RECLAIM_STARTED:
            log_debug(
                f"EMA reclaim started: trade {trade['id']} price {current_price:.2f} "
                f"crossed to right side of EMA {ema_level}"
            )
            await self.repos.trades.start_ema_reclaim_window(trade["id"], context_time)
            await trade_logger.log_ema_reclaim_started(
                trade_id=trade["id"],
                ema_price=ema_level,
                current_price=current_price,
                direction=direction,
                context_time=context_time,
            )

        elif transition == EMATransition.RECLAIM_CONFIRMED:
            ema_reclaim_start = trade.get("ema_reclaim_start")
            elapsed = 0.0
            if ema_reclaim_start:
                elapsed = (context_time - ema_reclaim_start).total_seconds() / 60.0
            es_dict = parse_exit_settings_json(trade)
            reclaim_minutes = 0
            if es_dict and es_dict.get("ema_exit"):
                ema_cfg = es_dict["ema_exit"]
                if isinstance(ema_cfg, dict):
                    reclaim_minutes = int(ema_cfg.get("reclaim_minutes", 0))
            log_debug(
                f"EMA RECLAIMED: trade {trade['id']} held right side "
                f"for {elapsed:.1f}min (required: {reclaim_minutes}min)"
            )
            await self.repos.trades.mark_ema_reclaimed(trade["id"])
            await trade_logger.log_ema_reclaimed(
                trade_id=trade["id"],
                elapsed_minutes=elapsed,
                reclaim_minutes=reclaim_minutes,
                context_time=context_time,
            )

        elif transition == EMATransition.RECLAIM_FAILED:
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

    async def _log_initial_ema_state(
        self,
        trade: TradeRow,
        current_price: float,
        ema_level: Optional[float],
        time_context: Optional[TimeContext],
        current_timestamp: datetime,
    ) -> None:
        """Log initial EMA state once per trade (observational, for debugging)."""
        es_dict = parse_exit_settings_json(trade)
        if not es_dict or not es_dict.get("ema_exit"):
            return

        trade_uuid = trade["id"]
        if trade_uuid in self._ema_initial_logged:
            return

        self._ema_initial_logged.add(trade_uuid)
        direction = trade.get("direction", "long")
        entry_price = float(trade["entry_price"])

        ema_cfg = es_dict["ema_exit"]
        if isinstance(ema_cfg, dict):
            timeframe = ema_cfg.get("timeframe", "5m")
            period = ema_cfg.get("period", 8)
            ema_name = f"{timeframe} {period} EMA"
        else:
            ema_name = "EMA"

        ticker = trade.get("ticker", "")

        if ema_level:
            ema_at_open_raw = trade.get("ema_at_open")
            if ema_at_open_raw is not None:
                ema_at_open = float(ema_at_open_raw)
                is_long = direction in ("long", "bullish")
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
                price_vs_ema = current_price - ema_level
                side = "above" if price_vs_ema > 0 else "below"
                log_debug(
                    f"EMA tracking: trade {trade_uuid} price {current_price:.2f} "
                    f"{side} {ticker} {ema_name} ({ema_level:.2f}) - no ema_at_open"
                )
        else:
            log_debug(f"EMA tracking: trade {trade_uuid} - no {ticker} {ema_name} level")

    # =========================================================================
    # PRIVATE - Data Fetching
    # =========================================================================

    async def _resolve_ema_level(
        self,
        trade: TradeRow,
        ticker: str,
        time_context: Optional[TimeContext],
    ) -> Optional[float]:
        """Pre-fetch EMA level if the trade has EMA exit settings."""
        es_dict = parse_exit_settings_json(trade)
        if not es_dict:
            return None
        ema_config = get_ema_config(es_dict)
        if not ema_config:
            return None
        timeframe, period = ema_config
        return await self._get_ema_level(ticker, timeframe, period, time_context)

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

        # Live mode — query DB for TV-sourced value
        level = await self.repos.levels.get_level_by_name(ticker, level_name)
        if level:
            value = float(level["price"])
            log_debug(f"VWAP check using DB {ticker} {level_name}: {value:.2f}")
            return value

        log_debug(f"No VWAP level found for {ticker} {level_name}")
        return None

    def _parse_time(self, time_str: str) -> time:
        """Parse time string (HH:MM) to time object."""
        parts = time_str.split(":")
        return time(int(parts[0]), int(parts[1]))
