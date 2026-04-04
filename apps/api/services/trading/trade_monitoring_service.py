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
from utils.logger import log_debug, log_info

from ._exit_orchestration import (
    TradeExitDecision,
    TradeEvaluation,
    TradeMonitoringResult,
    evaluate_margin_trim,
    evaluate_trade,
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
        self._trade_logger = TradeLogger(self.repos)

        self._ema_cache: dict[object, tuple[float | list[float], datetime]] = {}

        self.market_close = self._parse_time(system_config.market_close)
        close_parts = system_config.market_close.split(":")
        close_hour = int(close_parts[0])
        close_minute = int(close_parts[1])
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
        # DAILY LOSS CIRCUIT BREAKER: Highest priority — close LOSING trades
        # when combined daily P&L (realized + unrealized) exceeds limit.
        # Profitable trades are spared (keep their own exit logic).
        # Session-based (3PM PT), cross-ticker: includes carryover trades.
        # =================================================================
        if daily_loss_limit is not None:
            from utils.time import session_range_utc, trading_date_for

            today_start, _ = session_range_utc(trading_date_for(current_timestamp))

            # Get realized P&L for all trades closed today (including carryover)
            realized_pnl = await self.repos.trades.get_daily_realized_pnl(
                today_start, backtest_run_id
            )

            # Combined P&L: realized + unrealized for all open trades
            combined_pnl = await self.repos.trades.get_daily_combined_pnl(
                today_start=today_start,
                open_trades=open_trades,
                current_price=current_price,
                ticker=ticker,
                realized_pnl=realized_pnl,
            )

            if combined_pnl <= -daily_loss_limit:
                # Close trades whose remaining position is underwater — trades
                # currently in profit keep their own exit logic (stops, TPs).
                # Note: uses remaining-position direction only; banked partial-exit
                # profits are not considered (a trade +$1000 in partials but -$10
                # on the remainder still closes to cut underwater exposure).
                losing_trade_ids: set[str] = set()
                for trade in open_trades:
                    entry = float(trade["entry_price"])
                    direction = trade.get("direction", "long")
                    unrealized = (
                        current_price - entry if direction == "long" else entry - current_price
                    )
                    if unrealized <= 0:
                        losing_trade_ids.add(str(trade["id"]))

                log_info(
                    f"🚨 Daily loss circuit breaker triggered: ${abs(combined_pnl):.0f} "
                    f"combined loss (limit: ${daily_loss_limit:.0f}), "
                    f"closing {len(losing_trade_ids)}/{len(open_trades)} losing trades"
                )
                result.circuit_breaker_triggered = True
                # Log circuit breaker on each affected trade
                cb_logger = self._trade_logger
                for trade in open_trades:
                    is_losing = str(trade["id"]) in losing_trade_ids
                    status = "CLOSING" if is_losing else "SPARED (in profit)"
                    await cb_logger.log(
                        trade["id"],
                        f"CIRCUIT BREAKER {status}: daily loss ${abs(combined_pnl):.0f} "
                        f"exceeded limit ${daily_loss_limit:.0f}",
                        current_timestamp,
                    )
                # Close only losing trades — profitable trades continue with normal exits
                for trade in open_trades:
                    if str(trade["id"]) not in losing_trade_ids:
                        continue
                    result.exits.append(
                        TradeExitDecision(
                            trade_id=trade["id"],
                            trade=trade,
                            reason="daily_loss_circuit_breaker",
                            exit_underlying=Decimal(str(current_price)),
                        )
                    )
                return result

        from utils.time import to_pt

        check_time_pt = to_pt(current_timestamp)
        check_time_of_day = check_time_pt.time()

        # Track if we're past EOD exit time (1 min before market close)
        is_eod = check_time_of_day >= self.eod_exit_time
        # Friday: always go flat before the weekend
        from constants.market import FRIDAY_FLAT_TIME

        is_friday_close = check_time_pt.weekday() == 4 and check_time_of_day >= FRIDAY_FLAT_TIME
        result.is_eod = is_eod or is_friday_close
        # EOD close requires its own flag; Friday close is independent
        is_eod_close_time = (close_trades_at_end_of_rth and is_eod) or is_friday_close
        if is_eod_close_time:
            log_debug(f"EOD close time reached ({check_time_of_day}), will close all open trades")

        from constants.market import is_bbrev_source

        for trade in open_trades:
            # Pure evaluation — all decision logic, no side effects
            evaluation = evaluate_trade(
                trade=trade,
                current_price=current_price,
                current_time=current_timestamp,
                is_eod_close_time=is_eod_close_time,
            )

            # Apply evaluation results
            self._apply_pnl_updates(evaluation, result)
            self._apply_partial_closes(evaluation, result)

            if evaluation.exit:
                result.exits.append(evaluation.exit)
                # Log exits that need it
                await self._log_exit(evaluation, trade, current_price, current_timestamp)
                continue

            alert_source = trade.get("alert_source")
            exit_settings_dict = parse_exit_settings_json(trade) or {}

            # SMA exit: MAC trades always, BBREV trades when sma_exit is in exit_settings
            sma_cfg = exit_settings_dict.get("sma_exit")
            if alert_source == "MAC" or (
                is_bbrev_source(alert_source)
                and isinstance(sma_cfg, dict)
                and sma_cfg.get("enabled")
            ):
                sma_exit = await self._check_mac_sma_exit(
                    trade, current_price, current_timestamp, time_context
                )
                if sma_exit:
                    result.exits.append(sma_exit)
                    continue

            # BB %B exit: always for BBREV trades, opt-in for FVGREV (bb_exit flag)
            if is_bbrev_source(alert_source) or (
                alert_source == "FVGREV" and exit_settings_dict.get("bb_exit")
            ):
                bb_exit = await self._check_bb_pctb_exit(
                    trade, current_price, current_timestamp, time_context
                )
                if bb_exit:
                    result.exits.append(bb_exit)
                    continue

            if evaluation.tighter_stop:
                result.tighter_stop_triggers.append(evaluation.tighter_stop)
                await self._log_tighter_stop(evaluation, trade, current_timestamp)
            elif evaluation.tighter_stop_skip:
                # Profit threshold reached but existing stop is already tighter —
                # mark as triggered so we don't re-evaluate, but don't move the stop
                (skip_trade_id,) = evaluation.tighter_stop_skip
                await self.repos.trades.mark_tighter_stop_triggered(skip_trade_id)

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
    ) -> None:
        """Log exit-related events based on the exit reason."""
        assert evaluation.exit is not None
        trade_logger = self._trade_logger
        reason = evaluation.exit.reason

        if reason in ("stop_loss", "tighter_stop"):
            await trade_logger.log_exit_triggered(
                trade_id=trade["id"],
                reason=reason,
                exit_price=float(evaluation.exit.exit_underlying),
                context_time=context_time,
            )

    async def _log_tighter_stop(
        self,
        evaluation: TradeEvaluation,
        trade: TradeRow,
        context_time: datetime,
    ) -> None:
        """Log tighter stop trigger."""
        assert evaluation.tighter_stop is not None
        _, new_stop_price = evaluation.tighter_stop
        trade_logger = self._trade_logger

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

    async def _check_mac_sma_exit(
        self,
        trade: "TradeRow",
        current_price: float,
        current_time: datetime,
        time_context: Optional[TimeContext] = None,
    ) -> Optional[TradeExitDecision]:
        """Check if a MAC trade should exit due to price losing the 1m 200 SMA.

        Reads sma_exit config from the trade's exit_settings. Computes the SMA
        from price data and checks if price has breached the threshold.

        Returns:
            TradeExitDecision if SMA exit triggered, None otherwise.
        """
        exit_settings = parse_exit_settings_json(trade)
        if not exit_settings:
            return None

        sma_cfg = exit_settings.get("sma_exit")
        if not sma_cfg or not isinstance(sma_cfg, dict) or not sma_cfg.get("enabled"):
            return None

        period = sma_cfg.get("period", 200)
        threshold = sma_cfg.get("threshold_points", 5.0)

        # Grace period: MAC alerts fire near the SMA, so give the trade time
        # to develop before checking SMA exit. Default 10 × 5m candles = 50 min.
        grace_minutes = sma_cfg.get("grace_minutes", 50)
        opened_at = trade.get("opened_at")
        if opened_at and current_time:
            elapsed = (current_time - opened_at).total_seconds() / 60.0
            if elapsed < grace_minutes:
                return None

        # Compute 1m SMA from price data
        ticker = trade.get("ticker", "")
        sma_value = await self._get_sma_level(ticker, "1m", period, time_context)
        if sma_value is None:
            return None

        direction = trade.get("direction", "long")
        if direction == "long" and current_price < sma_value - threshold:
            log_info(
                f"MAC SMA exit: long lost 1m {period} SMA "
                f"(price={current_price:.2f}, sma={sma_value:.2f}, threshold={threshold})"
            )
            return TradeExitDecision(
                trade_id=trade["id"],
                trade=trade,
                reason="tp:mac_1m200sma_exit",
                exit_underlying=Decimal(str(current_price)),
            )
        elif direction == "short" and current_price > sma_value + threshold:
            log_info(
                f"MAC SMA exit: short lost 1m {period} SMA "
                f"(price={current_price:.2f}, sma={sma_value:.2f}, threshold={threshold})"
            )
            return TradeExitDecision(
                trade_id=trade["id"],
                trade=trade,
                reason="tp:mac_1m200sma_exit",
                exit_underlying=Decimal(str(current_price)),
            )

        return None

    async def _check_bb_pctb_exit(
        self,
        trade: "TradeRow",
        current_price: float,
        current_time: datetime,
        time_context: Optional[TimeContext] = None,
    ) -> Optional[TradeExitDecision]:
        """Check if an FVGREV trade should exit based on BB %B crossover.

        Computes 5m BB(20,2) %B. Exits when:
        - Long trade: %B crosses down through 1.0 (overextension reversal against trade)
        - Short trade: %B crosses up through 0.0 (overextension reversal against trade)
        """
        ticker = trade.get("ticker", "")
        pctb_values = await self._get_bb_pctb(ticker, time_context)
        if pctb_values is None or len(pctb_values) < 2:
            return None

        current_pctb = pctb_values[-1]
        prev_pctb = pctb_values[-2]
        if current_pctb is None or prev_pctb is None:
            return None

        direction = trade.get("direction", "long")
        triggered = False
        # Exit long: %B was >= 1.05 (overextended against trade), now <= 0.98
        if direction == "long" and prev_pctb >= 1.05 and current_pctb <= 0.98:
            triggered = True
        # Exit short: %B was <= -0.05 (overextended against trade), now >= 0.02
        elif direction == "short" and prev_pctb <= -0.05 and current_pctb >= 0.02:
            triggered = True

        if not triggered:
            return None

        log_info(
            f"BB %B exit: {direction} FVGREV, %B crossed "
            f"{'down through 1.0' if direction == 'long' else 'up through 0.0'} "
            f"(prev={prev_pctb:.3f}, curr={current_pctb:.3f})"
        )
        return TradeExitDecision(
            trade_id=trade["id"],
            trade=trade,
            reason="tp:bb_pctb_exit",
            exit_underlying=Decimal(str(current_price)),
        )

    async def _get_candle_closes(
        self,
        ticker: str,
        timeframe: str,
        min_candles: int,
        time_context: Optional[TimeContext] = None,
        warmup_days: int = 7,
    ) -> Optional[list[float]]:
        """Get close prices from candles, with caching. Shared by all indicator methods.

        Returns:
            List of close prices (chronological), or None if insufficient data.
        """
        from datetime import timedelta

        from utils.indicators import build_candles_from_ticks, parse_timeframe_minutes

        interval_minutes = parse_timeframe_minutes(timeframe)
        cache_key = (ticker, timeframe, min_candles, "closes")

        if time_context and time_context.prices and time_context.current_time:
            candle_boundary = time_context.current_time.replace(second=0, microsecond=0)
            bt_cache_key = (*cache_key, candle_boundary)
            if bt_cache_key in self._ema_cache:
                cached = self._ema_cache[bt_cache_key][0]
                return cached if isinstance(cached, list) else None

            cutoff = time_context.current_time
            source_prices = (
                time_context.conviction_prices
                if time_context.conviction_prices
                else time_context.prices
            )
            prices = [(ts, p) for ts, p in source_prices if ts <= cutoff]
            candles = build_candles_from_ticks(prices, interval_minutes)
            if len(candles) < min_candles:
                return None
            closes = [c[1] for c in candles]
            self._ema_cache[bt_cache_key] = (closes, datetime.now(self.tz))
            return closes

        # Live mode: check cache
        if cache_key in self._ema_cache:
            cached_val, cached_time = self._ema_cache[cache_key]
            now = datetime.now(self.tz)
            if now - cached_time < timedelta(minutes=interval_minutes):
                return cached_val if isinstance(cached_val, list) else None

        from services.price_fetch_service import get_price_fetch_service

        pfs = get_price_fetch_service()
        today = datetime.now(self.tz).date()
        if pfs:
            all_ticks = await pfs.get_continuous_prices(
                ticker, today, str(self.tz), warmup_days=warmup_days
            )
        else:
            all_ticks = []

        if not all_ticks:
            return None

        candles = build_candles_from_ticks(all_ticks, interval_minutes)
        if len(candles) < min_candles:
            return None

        closes = [c for _, c in candles]
        self._ema_cache[cache_key] = (closes, datetime.now(self.tz))
        return closes

    async def _get_sma_level(
        self,
        ticker: str,
        timeframe: str,
        period: int,
        time_context: Optional[TimeContext] = None,
    ) -> Optional[float]:
        """Get SMA value. Uses preloaded TimeContext data or computes from prices."""
        # Backtest mode: read from preloaded indicator series on TimeContext
        if (
            time_context
            and time_context.current_time
            and timeframe == "1m"
            and period == 200
            and time_context.sma_1m_200
        ):
            from bisect import bisect_right

            idx = bisect_right(time_context._sma_1m_200_ts, time_context.current_time) - 1
            if idx >= 0:
                return time_context.sma_1m_200[idx][1]
            return None

        from utils.indicators import compute_sma

        closes = await self._get_candle_closes(
            ticker, timeframe, period, time_context, warmup_days=7
        )
        if not closes:
            return None

        sma_values = compute_sma(closes, period)
        for val in reversed(sma_values):
            if val is not None:
                return val
        return None

    async def _get_bb_pctb(
        self,
        ticker: str,
        time_context: Optional[TimeContext] = None,
        period: int = 20,
    ) -> Optional[list[float | None]]:
        """Get BB %B values. Uses preloaded TimeContext data or computes from prices."""
        # Backtest mode: read from preloaded indicator series on TimeContext
        if time_context and time_context.current_time:
            bb_series = getattr(time_context, "bb_pctb", None)
            if bb_series:
                from bisect import bisect_right

                cutoff_idx = bisect_right(time_context._bb_pctb_ts, time_context.current_time)
                if cutoff_idx >= 2:
                    return [v for _, v in bb_series[:cutoff_idx]]
                return None

        # Live mode: compute from price data
        from utils.indicators import compute_bb_pctb

        closes = await self._get_candle_closes(ticker, "5m", period, time_context, warmup_days=2)
        if not closes:
            return None

        return compute_bb_pctb(closes, period)

    def clear_backtest_caches(self) -> None:
        """Clear caches between backtest days to prevent unbounded growth."""
        self._ema_cache.clear()

    def _parse_time(self, time_str: str) -> time:
        """Parse time string (HH:MM) to time object."""
        parts = time_str.split(":")
        return time(int(parts[0]), int(parts[1]))
