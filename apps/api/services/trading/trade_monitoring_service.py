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

import os
from datetime import datetime, time
from decimal import Decimal
from typing import TYPE_CHECKING, Optional
from uuid import UUID

import pytz

from constants.market import (
    FRIDAY_FLAT_TIME,
    GLOBEX_MAINTENANCE_END,
    PRE_ON_BE_WINDOW_START,
    PRE_ON_FLAT_TIME,
    is_bbrev_source,
)
from context import TimeContext
from repositories import Repositories
from services.trading.trade_logger import TradeLogger
from utils.logger import log_debug, log_info
from utils.time import session_range_utc, to_pt, trading_date_for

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
    - Manage the pre-ON window (BE move 13:00-14:15 PT, force flat 14:15 PT)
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

        # Previous price per ticker, updated at the end of each check_exits.
        # Used by evaluate_trade → check_stop_loss to distinguish a clean
        # stop cross (fill at stop_price) from a stop already past the
        # market (fill at current_price). Without this, 5-sec BT downsampling
        # of fast moves produces phantom slippage of tens of points.
        self._prev_price_by_ticker: dict[str, float] = {}

        # Profit milestones already pushed per open trade (live only). In-memory:
        # an API restart re-fires already-passed milestones once (benign — a single
        # "+250 pts" re-buzz). Pruned when a trade exits via monitoring.
        self._milestones_notified: dict[UUID, set[float]] = {}

        self.market_close = self._parse_time(system_config.market_close)

    # =========================================================================
    # PUBLIC API
    # =========================================================================

    async def check_exits(
        self,
        ticker: str,
        current_price: float,
        time_context: Optional[TimeContext] = None,
        close_trades_before_on_session: bool = True,
        go_flat_friday: bool = True,
        daily_loss_limit: Optional[float] = None,
        backtest_run_id: Optional[UUID] = None,
        max_open_contracts_overnight: Optional[int] = None,
    ) -> TradeMonitoringResult:
        """
        Check all open trades for exit conditions.

        Evaluates exits in priority order:
        0. Daily loss circuit breaker (closes ALL trades when combined P&L exceeds limit)
        1. Pre-ON forced flat (14:15 PT) and Friday weekend-flat
        2. Pre-ON best-effort BE move (13:00-14:15 PT, tighter_stop only)
        3. Key Level TP (partial close at structural level)
        4. Remainder TP (close remaining at fixed points)
        5. Scale-out targets (manual price targets set via UI)
        6. Stop loss
        7. Tighter stop trigger (move stop, no exit)

        Args:
            ticker: Ticker symbol to check
            current_price: Current price
            time_context: TimeContext providing current_time. If None, creates one with current time.
            close_trades_before_on_session: If True, manage open trades into the
                pre-ON window — best-effort move stop to entry on profit from 13:00 PT,
                force-close everything still open at 14:15 PT.
            go_flat_friday: If True, force-close trades at 13:55 PT on Fridays so
                nothing carries over the weekend. Runs independently of
                close_trades_before_on_session.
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

        check_time_pt = to_pt(current_timestamp)
        check_time_of_day = check_time_pt.time()

        # Pre-ON window spans RTH close (13:00 PT) through ON session start
        # (15:00 PT). Within it:
        #   [13:00, 14:15)  → best-effort BE move when setting is enabled
        #   [14:15, 15:00)  → force flat when setting is enabled
        # Fake-broker manual sim drives trades at arbitrary wall-clock times, so the
        # real-time-of-day forced exits (pre-ON flat, Friday flat) must not fire under
        # it. Gated to LIVE fake mode only (backtest_run_id is None) — a backtest
        # spawned from a fake-mode API inherits the env var via spawn but keeps its
        # real forced-flat behavior. Inert in prod (env var unset).
        suppress_time_exits = backtest_run_id is None and os.environ.get("KERYX_FAKE_BROKER") == "1"

        in_pre_on_window = (not suppress_time_exits) and (
            PRE_ON_BE_WINDOW_START <= check_time_of_day < GLOBEX_MAINTENANCE_END
        )
        is_pre_on_be_window = (
            not suppress_time_exits
            and close_trades_before_on_session
            and PRE_ON_BE_WINDOW_START <= check_time_of_day < PRE_ON_FLAT_TIME
        )
        in_pre_on_flat_window = (
            not suppress_time_exits
            and close_trades_before_on_session
            and PRE_ON_FLAT_TIME <= check_time_of_day < GLOBEX_MAINTENANCE_END
        )
        # Keyed to weekday()==4 (Friday) and tick-driven. KNOWN, ACCEPTED limitation:
        # on a full-day Friday market holiday (e.g. Good Friday) there are no Friday
        # ticks, so this never fires and a Thursday position carries the long weekend
        # to the Sunday reopen. Not fixed by design — it's ~1 trade/yr, the position
        # still has its GTC stop at IBKR (not naked), and the operator manages it live.
        is_friday_close = (
            not suppress_time_exits
            and go_flat_friday
            and check_time_pt.weekday() == 4
            and check_time_of_day >= FRIDAY_FLAT_TIME
        )
        # is_eod kept as the trade_service signal to cancel pending orders whenever
        # we're inside the pre-ON window or Friday flat, regardless of setting.
        result.is_eod = in_pre_on_window or is_friday_close
        is_pre_on_flat_time = in_pre_on_flat_window or is_friday_close
        if is_pre_on_flat_time:
            log_debug(f"Pre-ON flat time reached ({check_time_of_day}), will close all open trades")

        prev_price = self._prev_price_by_ticker.get(ticker)

        for trade in open_trades:
            # Pure evaluation — all decision logic, no side effects
            evaluation = evaluate_trade(
                trade=trade,
                current_price=current_price,
                current_time=current_timestamp,
                is_pre_on_flat_time=is_pre_on_flat_time,
                is_friday_close=is_friday_close,
                prev_price=prev_price,
                is_pre_on_be_window=is_pre_on_be_window,
            )

            # Apply evaluation results
            self._apply_pnl_updates(evaluation, result)
            self._apply_partial_closes(evaluation, result)

            if evaluation.exit:
                result.exits.append(evaluation.exit)
                # Log exits that need it
                await self._log_exit(evaluation, trade, current_price, current_timestamp)
                continue

            # SMA exit: BBREV trades when sma_exit is in exit_settings
            if is_bbrev_source(trade.get("alert_source")):
                exit_settings_dict = parse_exit_settings_json(trade) or {}
                sma_cfg = exit_settings_dict.get("sma_exit")
                if isinstance(sma_cfg, dict) and sma_cfg.get("enabled"):
                    sma_exit = await self._check_sma_exit(
                        trade, current_price, current_timestamp, time_context
                    )
                    if sma_exit:
                        result.exits.append(sma_exit)
                        continue

            # 8/21-EMA cross exit: EMATAG trends-continuation trades
            if trade.get("alert_source") == "EMATAG":
                exit_settings_dict = parse_exit_settings_json(trade) or {}
                ema_cfg = exit_settings_dict.get("ema_cross")
                if isinstance(ema_cfg, dict) and ema_cfg.get("enabled"):
                    ema_exit = await self._check_ema_cross(
                        trade, current_price, current_timestamp, time_context
                    )
                    if ema_exit:
                        result.exits.append(ema_exit)
                        continue

            if evaluation.tighter_stop:
                result.tighter_stop_triggers.append(evaluation.tighter_stop)
                await self._log_tighter_stop(evaluation, trade, current_timestamp)
            elif evaluation.tighter_stop_skip:
                # Profit threshold reached but existing stop is already tighter —
                # mark as triggered so we don't re-evaluate, but don't move the stop
                (skip_trade_id,) = evaluation.tighter_stop_skip
                await self.repos.trades.mark_tighter_stop_triggered(skip_trade_id)

            # Trade has no exit_settings and not pre-ON flat time - will exit at flat
            if not trade.get("exit_settings") and not is_pre_on_flat_time:
                log_debug(f"Trade {trade['id']} has no exit_settings - will exit at pre-ON flat")

            # Profit-milestone P1 push — LIVE ONLY (a backtest would fire thousands).
            if time_context is None and self.system_config.profit_milestone_enabled:
                await self._check_profit_milestones(trade, ticker, current_price)

        # =================================================================
        # PRE-ON MARGIN TRIMMING: Close excess trades to meet overnight limit.
        # Runs across the whole pre-ON window regardless of
        # close_trades_before_on_session. If forced flat already closed all
        # trades, this is a no-op.
        # =================================================================
        if (
            in_pre_on_window
            and max_open_contracts_overnight is not None
            and not is_pre_on_flat_time
        ):
            closed_ids = {e.trade_id for e in result.exits}
            full_margin_exits, partial_margin_exits = evaluate_margin_trim(
                open_trades=open_trades,
                already_closed_ids=closed_ids,
                current_price=current_price,
                max_open_contracts_overnight=max_open_contracts_overnight,
            )
            if full_margin_exits or partial_margin_exits:
                result.exits.extend(full_margin_exits)
                result.partial_close_exits.extend(partial_margin_exits)
                trimmed_contracts = sum(p.quantity for p in partial_margin_exits)
                log_info(
                    f"Pre-ON margin trim: closing {len(full_margin_exits)} trades "
                    f"and partial-closing {trimmed_contracts} contracts on "
                    f"{len(partial_margin_exits)} trades to meet overnight limit "
                    f"{max_open_contracts_overnight}"
                )

        self._prev_price_by_ticker[ticker] = current_price

        # Drop milestone state for trades that closed this tick (bound memory).
        for exit_decision in result.exits:
            self._milestones_notified.pop(exit_decision.trade_id, None)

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

        if reason in ("stop_loss", "tighten_on_in_profit", "tighten_on_tp"):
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
        _, new_stop_price, _level = evaluation.tighter_stop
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

    async def _check_sma_exit(
        self,
        trade: "TradeRow",
        current_price: float,
        current_time: datetime,
        time_context: Optional[TimeContext] = None,
    ) -> Optional[TradeExitDecision]:
        """Check if a trade should exit due to price losing the 1m SMA.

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

        # Grace period: give the trade time to develop before checking SMA exit.
        grace_minutes = sma_cfg.get("grace_minutes", 15)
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
                f"SMA exit: long lost 1m {period} SMA "
                f"(price={current_price:.2f}, sma={sma_value:.2f}, threshold={threshold})"
            )
            return TradeExitDecision(
                trade_id=trade["id"],
                trade=trade,
                reason="tp:1m_sma_exit",
                exit_underlying=Decimal(str(current_price)),
            )
        elif direction == "short" and current_price > sma_value + threshold:
            log_info(
                f"SMA exit: short lost 1m {period} SMA "
                f"(price={current_price:.2f}, sma={sma_value:.2f}, threshold={threshold})"
            )
            return TradeExitDecision(
                trade_id=trade["id"],
                trade=trade,
                reason="tp:1m_sma_exit",
                exit_underlying=Decimal(str(current_price)),
            )

        return None

    async def _check_ema_cross(
        self,
        trade: "TradeRow",
        current_price: float,
        current_time: datetime,
        time_context: Optional[TimeContext] = None,
    ) -> Optional[TradeExitDecision]:
        """EMATAG trend-death exit: close when the 5m fast EMA has crossed to the
        FAR side of the slow EMA against the trade by >= min_separation_pts.

        The primary EMATAG exit (paired with a wide backstop SL and no fixed TP):
        ride the trend until the 8/21 cross says it's over. Evaluated on the same
        5m-bar EMAs in live and backtest via the shared candle-close helper.
        """
        exit_settings = parse_exit_settings_json(trade)
        if not exit_settings:
            return None
        cfg = exit_settings.get("ema_cross")
        if not isinstance(cfg, dict) or not cfg.get("enabled"):
            return None

        fast = int(cfg.get("ema_fast", 8))
        slow = int(cfg.get("ema_slow", 21))
        timeframe = cfg.get("timeframe", "5m")
        min_sep = float(cfg.get("min_separation_pts", 20.0))

        ticker = trade.get("ticker", "")
        levels = await self._get_ema_levels(ticker, timeframe, fast, slow, time_context)
        if levels is None:
            return None
        ema_fast, ema_slow = levels

        direction = trade.get("direction", "long")
        # long: fast crossed below slow; short: fast crossed above slow
        crossed = (
            (ema_slow - ema_fast) >= min_sep
            if direction == "long"
            else (ema_fast - ema_slow) >= min_sep
        )
        if crossed:
            log_info(
                f"EMA-cross exit: {direction} 8/21 crossed "
                f"(fast={ema_fast:.2f}, slow={ema_slow:.2f}, sep>={min_sep})"
            )
            return TradeExitDecision(
                trade_id=trade["id"],
                trade=trade,
                reason="ema_cross",
                exit_underlying=Decimal(str(current_price)),
            )
        return None

    async def _check_profit_milestones(
        self,
        trade: "TradeRow",
        ticker: str,
        current_price: float,
    ) -> None:
        """Push a P1 the first time an open trade's unrealized profit crosses each
        configured points milestone. One push per tick for the highest newly-crossed
        level; ``bypass_quiet_downgrade`` so a deep overnight winner still buzzes the
        watch. Caller gates this to live mode (never runs in backtest)."""
        thresholds = self.system_config.profit_milestone_thresholds
        if not thresholds:
            return

        entry = float(trade["entry_price"])
        direction = trade.get("direction", "long")
        unrealized_pts = current_price - entry if direction == "long" else entry - current_price
        if unrealized_pts < min(thresholds):
            return

        fired = self._milestones_notified.setdefault(trade["id"], set())
        newly = [t for t in thresholds if t <= unrealized_pts and t not in fired]
        if not newly:
            return
        fired.update(newly)

        from services.pushover_service import send_push

        hit = max(newly)
        source = trade.get("alert_source") or "trade"
        await send_push(
            title=f"{ticker} +{hit:.0f} pts",
            message=(
                f"{direction.upper()} {source} up {unrealized_pts:.0f} pts "
                f"(entry {entry:.2f}, now {current_price:.2f})"
            ),
            channel="trades",
            priority=1,
            bypass_quiet_downgrade=True,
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

    async def _get_ema_levels(
        self,
        ticker: str,
        timeframe: str,
        fast: int,
        slow: int,
        time_context: Optional[TimeContext] = None,
    ) -> Optional[tuple[float, float]]:
        """The (fast, slow) EMA values at current_time.

        Backtest: read from TimeContext's pre-computed EMA series — built ONCE per
        (timeframe, period) and bisect-looked-up at current_time (same pattern as
        sma_1m_200). This avoids rebuilding 5m candles on every monitor tick, which
        is the historical backtest bottleneck. Live: build from recent candles."""
        if time_context and time_context.current_time:
            ema_fast = time_context.get_computed_ema(ticker, timeframe, fast)
            ema_slow = time_context.get_computed_ema(ticker, timeframe, slow)
            if ema_fast is None or ema_slow is None:
                return None
            return ema_fast, ema_slow

        from utils.indicators import compute_ema

        closes = await self._get_candle_closes(
            ticker, timeframe, slow + 1, time_context, warmup_days=7
        )
        if not closes:
            return None

        def _last(vals: list[Optional[float]]) -> Optional[float]:
            return next((v for v in reversed(vals) if v is not None), None)

        ema_fast = _last(compute_ema(closes, fast))
        ema_slow = _last(compute_ema(closes, slow))
        if ema_fast is None or ema_slow is None:
            return None
        return ema_fast, ema_slow

    def clear_backtest_caches(self) -> None:
        """Clear caches between backtest days to prevent unbounded growth."""
        self._ema_cache.clear()

    def _parse_time(self, time_str: str) -> time:
        """Parse time string (HH:MM) to time object."""
        parts = time_str.split(":")
        return time(int(parts[0]), int(parts[1]))
