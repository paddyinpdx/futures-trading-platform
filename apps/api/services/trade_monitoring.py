"""
Trade Monitoring Service for Keryx

Monitors open trades and determines exit conditions.
Returns decisions for TradeManager to act upon (doesn't close trades directly).

===============================================================================
INTERNAL MODULE - Access only through TradeManager
===============================================================================
DO NOT import directly from backtester or other external code.
This is enforced by import-linter. Run `lint-imports` to check.

External code should use:
- TradeManager.check_open_trades() for trade monitoring
===============================================================================
"""

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Optional
from uuid import UUID

import asyncpg
import pytz

from core.exit_checker import (
    ExitCheckResult,
    check_ema_exit,
    check_exit_conditions,
    check_option_price_exit,
    check_spx_price_exit,
)
from core.exit_condition_checker import (
    check_exit_conditions as check_condition_based_exits,
)
from core.pnl_calculator import calculate_pnl_pct
from schemas.trading_profiles import ExitSettings
from core.historical_time_context import HistoricalTimeContext
from options.types import OptionQuote
from repositories import Repositories
from services.option_pricing import OptionPricingService
from utils.logger import log_debug, log_info


@dataclass
class TradeExitDecision:
    """Decision to exit a trade."""

    trade_id: UUID
    trade: dict
    reason: str
    exit_quote: Optional[OptionQuote]  # None for futures/stocks
    exit_underlying: Decimal


@dataclass
class PendingTradeDecision:
    """Decision to trigger a pending trade."""

    pending_trade: dict
    trigger_price: float
    confidence_id: Optional[UUID] = None
    alert_id: Optional[UUID] = None


@dataclass
class TradeMonitoringResult:
    """Results from monitoring open and pending trades."""

    exits: list[TradeExitDecision] = field(default_factory=list)
    pending_triggers: list[PendingTradeDecision] = field(default_factory=list)
    breakeven_triggers: list[UUID] = field(default_factory=list)
    peak_pnl_updates: list[tuple[UUID, Decimal]] = field(default_factory=list)
    max_drawdown_updates: list[tuple[UUID, Decimal]] = field(default_factory=list)


class TradeMonitoringService:
    """
    Monitors open trades and determines when to exit.

    Responsibilities:
    - Check open trades against stop/target conditions
    - Check pending trades for limit price triggers
    - Track peak P&L and drawdown
    - Return decisions for TradeManager to execute

    Does NOT execute trades - that's TradeManager/TradeExecutionService.
    """

    def __init__(
        self,
        db_pool: asyncpg.Pool,
        config: dict,
        schwab_clients: dict = None,
    ):
        """
        Initialize trade monitoring service.

        Args:
            db_pool: asyncpg connection pool
            config: Trading configuration dict
            schwab_clients: Dict of account_name -> SchwabClient instances
        """
        self.db = db_pool
        self.config = config
        self.tz = pytz.timezone(config.get("timezone", "America/Los_Angeles"))
        self.schwab_clients = schwab_clients or {}

        # Initialize repositories container and services
        self.repos = Repositories.create(db_pool)
        self.trade_repo = self.repos.trades
        self.pricing_service = OptionPricingService(db_pool, schwab_clients)

        # Parse times
        self.market_close = self._parse_time(config.get("market_close", "13:00"))

        # EOD risk close config - close near-OTM options before market close
        eod_config = config.get("eod_risk_close", {})
        self.eod_risk_enabled = eod_config.get("enabled", True)
        self.eod_risk_minutes = eod_config.get("minutes_before_close", 1)
        self.eod_risk_min_itm = eod_config.get("min_itm_points", 5.0)

        log_info("TradeMonitoringService initialized")

    def _parse_time(self, time_str: str) -> time:
        """Parse HH:MM string to time object."""
        parts = time_str.split(":")
        return time(int(parts[0]), int(parts[1]))

    def _now(self) -> datetime:
        """Get current time in configured timezone."""
        mock_time_value = self.config.get("mock_rth_start_time")
        if mock_time_value:
            mock_time_str = str(mock_time_value).zfill(4)
            mock_hour = int(mock_time_str[:2])
            mock_minute = int(mock_time_str[2:])
            mock_time_obj = time(mock_hour, mock_minute)

            base_date = datetime.now(self.tz).date()
            mock_dt = datetime.combine(base_date, mock_time_obj)
            mock_dt = self.tz.localize(mock_dt)

            weekday = mock_dt.weekday()
            if weekday >= 5:
                days_until_monday = (7 - weekday) % 7
                mock_dt = mock_dt + timedelta(days=days_until_monday)
            return mock_dt
        return datetime.now(self.tz)

    def _current_time(self) -> time:
        """Get current time (just time component)."""
        return self._now().time()

    async def _get_ema_level(
        self,
        ticker: str,
        ema_name: str,
        historical_context: HistoricalTimeContext = None,
    ) -> Optional[float]:
        """
        Get current EMA level from levels table or historical context.

        Args:
            ticker: Ticker symbol (e.g., "SPX")
            ema_name: EMA name (e.g., "5m8EMA")
            historical_context: Optional context for historical lookups

        Returns:
            EMA price or None if not available
        """
        # Use historical context if provided (backtesting/simulation)
        if historical_context:
            return historical_context.get_level(ticker, ema_name)

        # Otherwise query live data
        async with self.db.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT price FROM levels
                WHERE ticker = $1 AND name = $2
                ORDER BY created_at DESC
                LIMIT 1
                """,
                ticker,
                ema_name,
            )
            return float(row["price"]) if row else None

    async def check_open_trades(
        self,
        ticker: str,
        current_price: float,
        historical_context: HistoricalTimeContext = None,
        account_name: str = None,
    ) -> TradeMonitoringResult:
        """
        Check open trades against exit conditions.

        Returns monitoring results with decisions for TradeManager to act upon.

        Args:
            ticker: Ticker symbol
            current_price: Current underlying price
            historical_context: Optional context for historical data lookups.
                               When provided, context.current_time is the authority
                               for all time-dependent operations.
            account_name: Optional account filter (e.g., "Backtest" for backtesting)
        """
        # Extract simulation timestamp from context if provided
        simulation_timestamp = historical_context.current_time if historical_context else None

        log_debug(
            f"check_open_trades: ticker={ticker}, price={current_price}, "
            f"historical_time={simulation_timestamp}, account_name={account_name}"
        )

        result = TradeMonitoringResult()

        # Get all open trades (filtered by account if specified)
        open_trades = await self.trade_repo.get_open_trades_by_ticker(
            ticker, include_live=True, account_name=account_name
        )
        log_debug(f"Found {len(open_trades)} open trades for {ticker}")

        if not open_trades:
            return result

        current_time = self._current_time()
        now = self._now()

        # Use simulation timestamp for time-based decisions in backtesting
        check_time = simulation_timestamp if simulation_timestamp else now
        check_time_of_day = check_time.time() if hasattr(check_time, "time") else current_time

        # Determine the date for market close calculation
        check_date = check_time.date() if hasattr(check_time, "date") else date.today()

        # Calculate minutes to close for time decay
        market_close_dt = datetime.combine(check_date, self.market_close)
        market_close_dt = self.tz.localize(market_close_dt)
        minutes_to_close = (market_close_dt - check_time).total_seconds() / 60
        scale_out_pct = self.config.get("scale_out_pct", 100)

        # =====================================================================
        # SETTLEMENT: Close all trades at/after market close
        # =====================================================================
        if check_time_of_day >= self.market_close:
            log_info(
                f"Settlement time reached ({check_time_of_day}), closing all {len(open_trades)} open trades"
            )
            for trade in open_trades:
                # Get exit quote using same pattern as regular exit checks
                if trade.get("instrument_type", "option") == "option":
                    strike = Decimal(str(trade["strike"]))
                    option_type = trade["option_type"]
                    trade_client = self.schwab_clients.get(trade.get("trading_account"))
                    quote = await self.pricing_service.get_option_quote(
                        Decimal(str(current_price)),
                        strike,
                        option_type,
                        current_time,
                        trade.get("option_symbol"),
                        trade_client,
                        simulation_timestamp,
                    )
                else:
                    quote = None  # Futures/stocks don't need option quote

                result.exits.append(
                    TradeExitDecision(
                        trade_id=trade["id"],
                        trade=dict(trade),
                        reason="settlement",
                        exit_quote=quote,
                        exit_underlying=Decimal(str(current_price)),
                    )
                )
            return result  # All trades settled, no need for further checks

        # =====================================================================
        # EOD RISK CLOSE: Close near-OTM options before market close
        # =====================================================================
        if self.eod_risk_enabled and minutes_to_close <= self.eod_risk_minutes:
            eod_closed_ids = set()
            for trade in open_trades:
                # Only applies to options
                if trade.get("instrument_type", "option") != "option":
                    continue

                strike = float(trade["strike"])
                opt_type = trade["option_type"]

                # Calculate ITM amount
                if opt_type == "call":
                    itm_amount = current_price - strike
                else:
                    itm_amount = strike - current_price

                # Close if not sufficiently ITM
                if itm_amount < self.eod_risk_min_itm:
                    trade_client = self.schwab_clients.get(trade.get("trading_account"))
                    quote = await self.pricing_service.get_option_quote(
                        Decimal(str(current_price)),
                        Decimal(str(strike)),
                        opt_type,
                        current_time,
                        trade.get("option_symbol"),
                        trade_client,
                        simulation_timestamp,
                    )
                    result.exits.append(
                        TradeExitDecision(
                            trade_id=trade["id"],
                            trade=dict(trade),
                            reason="eod_risk",
                            exit_quote=quote,
                            exit_underlying=Decimal(str(current_price)),
                        )
                    )
                    eod_closed_ids.add(trade["id"])
                    log_info(
                        f"EOD risk close: {opt_type.upper()} {strike} "
                        f"(ITM={itm_amount:.1f}, min={self.eod_risk_min_itm})"
                    )

            # Remove EOD-closed trades from further processing
            open_trades = [t for t in open_trades if t["id"] not in eod_closed_ids]
            if not open_trades:
                return result

        for trade in open_trades:
            breakeven_triggered = trade.get("breakeven_triggered", False)
            peak_pnl = float(trade.get("peak_pnl_pct", 0) or 0)

            # Get stop/target from trade
            profit_target = (
                float(trade["profit_target_pct"]) if trade["profit_target_pct"] else None
            )
            stop_loss = float(trade["stop_loss_pct"])

            # Check instrument type - futures/stocks have different P&L calculation
            instrument_type = trade.get("instrument_type", "option")
            log_debug(
                f"Processing trade {trade.get('id')}: ticker={trade.get('ticker')}, "
                f"instrument_type={instrument_type}, entry_option_price={trade.get('entry_option_price')}"
            )

            if instrument_type == "option":
                # Options: Get current option price and calculate P&L from option price change
                entry_option_price = float(trade["entry_option_price"])
                strike = Decimal(str(trade["strike"]))
                option_type = trade["option_type"]

                trade_client = self.schwab_clients.get(trade.get("trading_account"))
                quote = await self.pricing_service.get_option_quote(
                    Decimal(str(current_price)),
                    strike,
                    option_type,
                    current_time,
                    trade.get("option_symbol"),
                    trade_client,
                    simulation_timestamp,
                )
                current_option_price = float(quote.price)
            else:
                # Futures/stocks: P&L from underlying price change
                entry_option_price = float(trade["entry_price"])  # Use entry_price
                current_option_price = current_price  # Current underlying price
                option_type = None
                strike = None
                quote = None  # No option quote for futures

            # Calculate P&L (for futures, need to account for direction)
            if instrument_type != "option":
                # Futures: direction matters for P&L
                direction = trade.get("direction", "bullish")
                if direction in ("bullish", "long"):
                    pnl_pct = (current_option_price - entry_option_price) / entry_option_price * 100
                else:  # bearish/short
                    pnl_pct = (entry_option_price - current_option_price) / entry_option_price * 100
            else:
                # Options: just use price change (option going up is always good)
                pnl_pct = calculate_pnl_pct(entry_option_price, current_option_price)

            # Track peak P&L
            if pnl_pct > peak_pnl:
                peak_pnl = pnl_pct
                result.peak_pnl_updates.append((trade["id"], Decimal(str(peak_pnl))))

            # Track max drawdown
            current_drawdown = float(trade.get("max_drawdown_pct", 0) or 0)
            if pnl_pct < current_drawdown:
                result.max_drawdown_updates.append((trade["id"], Decimal(str(pnl_pct))))

            # Check option price stops/targets FIRST (highest priority)
            stop_loss_option_price = (
                float(trade["stop_loss_option_price"])
                if trade.get("stop_loss_option_price")
                else None
            )
            profit_target_option_price = (
                float(trade["profit_target_option_price"])
                if trade.get("profit_target_option_price")
                else None
            )

            exit_reason = check_option_price_exit(
                current_option_price=current_option_price,
                stop_loss_option_price=stop_loss_option_price,
                profit_target_option_price=profit_target_option_price,
            )

            if exit_reason:
                result.exits.append(
                    TradeExitDecision(
                        trade_id=trade["id"],
                        trade=dict(trade),
                        reason=exit_reason,
                        exit_quote=quote,
                        exit_underlying=Decimal(str(current_price)),
                    )
                )
                continue

            # =====================================================================
            # CONDITION-BASED EXITS (new system)
            # =====================================================================
            # If trade has exit_settings, use condition-based exits instead of legacy
            if trade.get("exit_settings"):
                exit_settings_dict = trade["exit_settings"]
                try:
                    exit_settings = ExitSettings(**exit_settings_dict)
                except Exception as e:
                    log_debug(f"Failed to parse exit_settings: {e}, falling back to legacy")
                    exit_settings = None

                if exit_settings:
                    # Build current prices dict for all tickers we might need
                    # For now, use the current price for the trade ticker
                    # TODO: Extend to support cross-ticker by fetching other ticker prices
                    current_prices = {ticker: current_price}

                    # Get entry price for entry-relative conditions (underlying price, not option price)
                    entry_price_for_conditions = float(trade.get("entry_price") or 0)

                    # Check condition-based exits
                    # TODO: Detect candle close from price alert metadata
                    is_candle_close = False

                    condition_result = await check_condition_based_exits(
                        exit_settings=exit_settings,
                        current_prices=current_prices,
                        entry_price=entry_price_for_conditions,
                        repos=self.repos,
                        breakeven_triggered=breakeven_triggered,
                        is_candle_close=is_candle_close,
                        as_of_time=simulation_timestamp,
                    )

                    # Handle breakeven trigger
                    if (
                        condition_result.triggered
                        and condition_result.reason == "breakeven_trigger"
                    ):
                        result.breakeven_triggers.append(trade["id"])
                        log_info(
                            f"🔒 Condition-based breakeven triggered: {condition_result.details}"
                        )
                        # Don't exit, just trigger breakeven
                        continue

                    # Handle exit conditions
                    if condition_result.triggered:
                        log_info(
                            f"📊 Condition-based exit: {condition_result.reason} - {condition_result.details}"
                        )
                        result.exits.append(
                            TradeExitDecision(
                                trade_id=trade["id"],
                                trade=dict(trade),
                                reason=condition_result.reason,
                                exit_quote=quote,
                                exit_underlying=Decimal(str(current_price)),
                            )
                        )
                        continue

                    # No condition triggered, skip legacy checks
                    continue

            # =====================================================================
            # LEGACY EXIT CHECKS (percentage-based)
            # =====================================================================
            # Check exit conditions by target_mode
            trade_target_mode = trade.get("target_mode", "option_pct")
            log_debug(
                f"Trade {trade['id']}: target_mode={trade_target_mode}, "
                f"spx_stop={trade.get('spx_stop_loss')}, spx_target={trade.get('spx_profit_target')}"
            )

            if trade_target_mode == "spx_price":
                exit_result = self._check_spx_price_exit(
                    trade=dict(trade),
                    current_spx_price=current_price,
                    pnl_pct=pnl_pct,
                    peak_pnl_pct=peak_pnl,
                    minutes_to_close=minutes_to_close,
                )
            else:
                exit_result = check_exit_conditions(
                    pnl_pct=pnl_pct,
                    peak_pnl_pct=peak_pnl,
                    profit_target=profit_target,
                    stop_loss=stop_loss,
                    breakeven_config=self.config.get("breakeven", {}),
                    trailing_config=self.config.get("trailing", {}),
                    breakeven_triggered=breakeven_triggered,
                    minutes_to_close=minutes_to_close,
                    num_open_trades=len(open_trades),
                    scale_out_pct=scale_out_pct,
                )

            # Track breakeven triggers
            if exit_result.breakeven_just_triggered:
                result.breakeven_triggers.append(trade["id"])
                # Log with appropriate format based on instrument type
                if instrument_type == "option":
                    log_info(
                        f"🔒 Break even triggered for {option_type.upper()} {strike} at {pnl_pct:.1f}%"
                    )
                else:
                    log_info(
                        f"🔒 Break even triggered for {trade['ticker']} {trade['direction']} at {pnl_pct:.1f}%"
                    )

            # Check EMA exit (if configured and no other exit triggered)
            ema_exit_reason = None
            if not exit_result.should_exit:
                ema_config = self.config.get("exit_on_loss_of_ema")
                # Support both old format (just number) and new format (dict)
                if isinstance(ema_config, dict):
                    ema_period = ema_config.get("ema")
                    reclaim_minutes = ema_config.get("reclaim_minutes", 10)
                elif ema_config:
                    # Legacy: just the EMA period number
                    ema_period = ema_config
                    reclaim_minutes = 10  # Default
                else:
                    ema_period = None
                    reclaim_minutes = 10

                if ema_period:
                    ema_name = f"5m{ema_period}EMA"  # e.g., "5m8EMA"
                    ema_level = await self._get_ema_level(ticker, ema_name, historical_context)

                    if ema_level:
                        # Determine direction - from option_type for options, direction field for futures
                        if instrument_type == "option":
                            direction = "bullish" if option_type == "call" else "bearish"
                        else:
                            direction = trade["direction"]  # "bullish" or "bearish" directly

                        # Check if price is on favorable side of EMA
                        price_favorable = (
                            direction == "bullish" and current_price > ema_level
                        ) or (direction == "bearish" and current_price < ema_level)

                        # Get EMA reclaim state from trade
                        ema_reclaimed = trade.get("ema_reclaimed", False)
                        ema_reclaim_start = trade.get("ema_reclaim_start")

                        if price_favorable:
                            # Price is on favorable side of EMA
                            if not ema_reclaimed:
                                if ema_reclaim_start is None:
                                    # First time crossing to favorable side
                                    await self.trade_repo.update_ema_reclaim_start(trade["id"], now)
                                    trade_label = (
                                        f"{option_type.upper()} {strike}"
                                        if instrument_type == "option"
                                        else f"{trade['ticker']} {direction}"
                                    )
                                    log_debug(
                                        f"EMA reclaim started for {trade_label} "
                                        f"(price={current_price:.2f} {'>' if direction == 'bullish' else '<'} EMA={ema_level:.2f})"
                                    )
                                else:
                                    # Check if we've been favorable long enough
                                    elapsed_minutes = (now - ema_reclaim_start).total_seconds() / 60
                                    if elapsed_minutes >= reclaim_minutes:
                                        await self.trade_repo.mark_ema_reclaimed(trade["id"])
                                        trade_label = (
                                            f"{option_type.upper()} {strike}"
                                            if instrument_type == "option"
                                            else f"{trade['ticker']} {direction}"
                                        )
                                        log_info(
                                            f"✅ EMA reclaimed for {trade_label} "
                                            f"after {elapsed_minutes:.1f} min"
                                        )
                        else:
                            # Price is on unfavorable side of EMA
                            if not ema_reclaimed:
                                # Haven't reclaimed yet - reset the start time
                                if ema_reclaim_start is not None:
                                    await self.trade_repo.reset_ema_reclaim_start(trade["id"])
                                    trade_label = (
                                        f"{option_type.upper()} {strike}"
                                        if instrument_type == "option"
                                        else f"{trade['ticker']} {direction}"
                                    )
                                    log_debug(
                                        f"EMA reclaim reset for {trade_label} "
                                        f"(price crossed back before reclaim)"
                                    )
                            else:
                                # HAD the EMA, now LOST it - trigger exit
                                ema_exit_reason = check_ema_exit(
                                    direction=direction,
                                    current_price=current_price,
                                    ema_price=ema_level,
                                )
                                if ema_exit_reason:
                                    ema_exit_reason = f"lost_5m{ema_period}ema"
                                    trade_label = (
                                        f"{option_type.upper()} {strike}"
                                        if instrument_type == "option"
                                        else f"{trade['ticker']} {direction}"
                                    )
                                    log_info(
                                        f"📉 EMA exit: {trade_label} lost 5m{ema_period}EMA "
                                        f"(price={current_price:.2f}, EMA={ema_level:.2f})"
                                    )

            if exit_result.should_exit or ema_exit_reason:
                # Use EMA exit reason if that's what triggered, otherwise use normal exit reason
                final_exit_reason = ema_exit_reason if ema_exit_reason else exit_result.exit_reason
                result.exits.append(
                    TradeExitDecision(
                        trade_id=trade["id"],
                        trade=dict(trade),
                        reason=final_exit_reason,
                        exit_quote=quote,
                        exit_underlying=Decimal(str(current_price)),
                    )
                )

        return result

    def _check_spx_price_exit(
        self,
        trade: dict,
        current_spx_price: float,
        pnl_pct: float,
        peak_pnl_pct: float,
        minutes_to_close: float,
    ) -> ExitCheckResult:
        """Check SPX price-based exit conditions."""
        instrument_type = trade.get("instrument_type", "option")

        # Determine option_type for exit logic:
        # - Options: use actual option_type (call/put)
        # - Futures: map direction to call/put equivalent
        if instrument_type == "option":
            option_type = trade["option_type"]
            trade_label = f"{option_type.upper()}"
        else:
            # Futures: bullish = call-like, bearish = put-like
            direction = trade["direction"]
            option_type = "call" if direction == "bullish" else "put"
            trade_label = f"{trade['ticker']} {direction}"

        spx_profit_target = (
            float(trade["spx_profit_target"]) if trade.get("spx_profit_target") else None
        )
        spx_stop_loss = float(trade["spx_stop_loss"]) if trade.get("spx_stop_loss") else None
        breakeven_triggered = trade.get("breakeven_triggered", False)
        breakeven_mode = trade.get("breakeven_mode", "option_pct")
        spx_breakeven_price = (
            float(trade["spx_breakeven_price"]) if trade.get("spx_breakeven_price") else None
        )

        log_debug(
            f"SPX exit check: {trade_label} @ SPX {current_spx_price:.2f}, "
            f"stop={spx_stop_loss}, target={spx_profit_target}, BE={breakeven_triggered}"
        )

        result = check_spx_price_exit(
            option_type=option_type,
            current_spx_price=current_spx_price,
            spx_profit_target=spx_profit_target,
            spx_stop_loss=spx_stop_loss,
            pnl_pct=pnl_pct,
            peak_pnl_pct=peak_pnl_pct,
            breakeven_triggered=breakeven_triggered,
            breakeven_mode=breakeven_mode,
            spx_breakeven_price=spx_breakeven_price,
            breakeven_config=self.config.get("breakeven", {}),
            trailing_config=self.config.get("trailing", {}),
        )

        if result.should_exit:
            if result.exit_reason == "spx_target":
                log_info(
                    f"🎯 SPX target hit: {trade_label} target {spx_profit_target} "
                    f"reached at SPX {current_spx_price:.2f}"
                )
            elif result.exit_reason in ("spx_stop", "spx_breakeven"):
                log_info(
                    f"🛑 SPX stop hit: {trade_label} stop {result.effective_stop} "
                    f"triggered at SPX {current_spx_price:.2f}"
                )

        return result

    async def check_pending_trades(
        self, ticker: str, current_price: float
    ) -> list[PendingTradeDecision]:
        """
        Check pending limit orders and return those ready to trigger.

        Args:
            ticker: Ticker symbol
            current_price: Current SPX price

        Returns:
            List of PendingTradeDecision for trades to open
        """
        pending_trades = await self.trade_repo.get_pending_trades_by_ticker(ticker)

        if not pending_trades:
            return []

        log_debug(
            f"Checking {len(pending_trades)} pending trades for {ticker} at ${current_price:.2f}"
        )

        decisions = []

        for pending in pending_trades:
            limit_price = float(pending["limit_price"])
            direction = pending["direction"]
            entry_price_mode = pending.get("entry_price_mode", "limit_spx")

            should_trigger = False

            if entry_price_mode == "limit_spx":
                if direction == "bullish":
                    should_trigger = current_price <= limit_price
                else:
                    should_trigger = current_price >= limit_price

            if should_trigger:
                log_info(
                    f"⚡ Pending {direction} order ready to trigger at SPX ${current_price:.2f} "
                    f"(limit: ${limit_price:.2f})"
                )

                # Get alert_id from confidence record if available
                confidence_id = pending.get("trade_alert_qualification_id")
                alert_id = None
                if confidence_id:
                    async with self.db.acquire() as conn:
                        row = await conn.fetchrow(
                            "SELECT trade_alert_id FROM trade_alert_qualifications WHERE id = $1",
                            confidence_id,
                        )
                        if row:
                            alert_id = row["trade_alert_id"]

                decisions.append(
                    PendingTradeDecision(
                        pending_trade=dict(pending),
                        trigger_price=current_price,
                        confidence_id=confidence_id,
                        alert_id=alert_id,
                    )
                )

        return decisions

    async def check_live_trades(self, ticker: str) -> list:
        """
        Check live trades via broker API.

        Currently a stub - live order status checking not yet implemented.

        Args:
            ticker: Ticker symbol

        Returns:
            List of closed trades (empty until implemented)
        """
        live_trades = await self.trade_repo.get_live_trades_by_ticker(ticker)

        if not live_trades:
            return []

        log_debug(f"Checking {len(live_trades)} live trades for {ticker}")

        # TODO: Implement broker order status checking
        # See: plans/solid-refactoring-plan.md

        return []
