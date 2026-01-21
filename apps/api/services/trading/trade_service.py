"""
Trade Service - Public API for trade management

Manages trade lifecycle: qualification, entry, monitoring, exit.
This is the ONLY public API for trade operations.

Usage:
    from services.trading import TradeService

    trade_service = TradeService(db_pool=db_pool, config=config)

    # Open a trade
    trade = await trade_service.open_trade(alert, profile)

    # Check for exits
    closed = await trade_service.check_exits(ticker, price, levels)

    # Close a trade
    trade = await trade_service.close_trade(trade_id, reason, exit_price)
"""

import json
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Dict, List, Optional
from uuid import UUID

import asyncpg
import pytz

from core.historical_time_context import HistoricalTimeContext
from domain import Trade, TradeAlert
from repositories import Repositories
from repositories.alerts import AlertRepository
from repositories.trades import TradeRepository
from schemas.trading_profiles import ExitSettings
from services.alert_processing import TradeAlertProcessingService
from services.profile_config import get_profile_config_service
from utils.config import TradingConfig
from utils.instruments import get_contract_multiplier, get_instrument_type
from events import (
    TradeClosedEvent,
    TradeOpenedEvent,
    TradePendingEvent,
    TradeTriggeredEvent,
    get_event_bus,
)
from utils.logger import log_debug, log_error, log_info, log_warning
from utils.price_provider import PriceProvider

# Import private modules (internal use only)
from ._exit_rules import (
    ExitCheckResult,
    check_condition_based_exits,
    check_ema_exit,
    check_price_exit,
)
from ._qualification import TradeAlertQualificationResult, TradeAlertQualifier

# Type checking imports
if TYPE_CHECKING:
    pass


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
class PendingTradeDecision:
    """Decision to trigger a pending trade."""

    pending_trade: dict
    trigger_price: float
    confidence_id: Optional[UUID] = None
    alert_id: Optional[UUID] = None


@dataclass
class TradeMonitoringResult:
    """Results from monitoring open and pending trades."""

    exits: List[TradeExitDecision] = field(default_factory=list)
    pending_triggers: List[PendingTradeDecision] = field(default_factory=list)
    breakeven_triggers: List[UUID] = field(default_factory=list)
    peak_pnl_updates: List[tuple] = field(default_factory=list)
    max_drawdown_updates: List[tuple] = field(default_factory=list)


class TradeService:
    """
    Manages trade lifecycle: qualification, entry, monitoring, exit.

    This service consolidates functionality from:
    - TradeManager (orchestration)
    - TradeMonitoringService (exit checking)

    Design principles:
    - Single public API for all trade operations
    - Does NOT call other services (orchestrator pattern)
    - All external data passed in via method parameters
    - Uses Repositories for data access
    """

    def __init__(
        self,
        db_pool: asyncpg.Pool,
        config: dict,
        schwab_clients: dict = None,
        price_provider: PriceProvider = None,
    ):
        """
        Initialize trade service.

        Args:
            db_pool: Database connection pool
            config: Trading configuration dict
            schwab_clients: Dict of account_name -> SchwabClient (for live trading)
            price_provider: Provider for cached underlying prices
        """
        self.db = db_pool
        self.config = config
        self.tz = pytz.timezone(config.get("timezone", "America/Los_Angeles"))
        self.schwab_clients = schwab_clients or {}
        self.live_trading = config.get("live_trading", False)

        # Initialize repositories
        self.repos = Repositories(db_pool)
        self.trade_repo = TradeRepository(db_pool)
        self.alert_repo = AlertRepository(db_pool)

        # Multi-account configuration
        self.trading_config = TradingConfig(config)

        # Price provider for alert qualification and exit checks
        self.price_provider = price_provider

        # Parse market times
        self.market_open = self._parse_time(config.get("market_open", "06:30"))
        self.market_close = self._parse_time(config.get("market_close", "13:00"))
        self.last_entry_time = self._parse_time(config.get("last_entry_time", "12:30"))

        # Initialize qualifier (for alert processing)
        self.qualifier = TradeAlertQualifier(config, self.tz)

        # Initialize alert processing service (handles qualification pipeline)
        self.alert_service = TradeAlertProcessingService(db_pool, config, price_provider)

        execution_mode = "LIVE" if self.live_trading else "PAPER"
        schwab_status = "connected" if self.schwab_clients else "not connected"
        account_count = len(self.schwab_clients)
        log_info(
            f"TradeService initialized: execution={execution_mode}, schwab={schwab_status}, "
            f"accounts={account_count}, active={self.trading_config.active_account_name}"
        )

    # =========================================================================
    # PUBLIC API - Trade Lifecycle
    # =========================================================================

    async def open_trade(
        self,
        alert: dict,
        historical_context=None,
        require_approval: bool = False,
        account_name: str = None,
        backtest_run_id: str = None,
        existing_alert_id: str = None,
        position_config: dict = None,
    ) -> dict:
        """
        Process a trade alert and potentially open a trade.

        This is the main entry point for opening trades. It:
        1. Processes the alert through qualification pipeline
        2. Checks profile restrictions
        3. Opens a trade or creates a pending order

        Args:
            alert: Alert data dictionary
            historical_context: For backtesting/simulation
            require_approval: Whether to require user approval
            account_name: Account to use (e.g., "Backtest")
            backtest_run_id: ID of backtest run if applicable
            existing_alert_id: Existing alert ID to link to
            position_config: Position configuration override

        Returns:
            Result dict with action, trade info, etc.
        """
        # Delegate alert processing to service
        result = await self.alert_service.process_trade_alert(
            alert, historical_context, require_approval, existing_alert_id
        )

        # Handle skip actions - return as-is with API-compatible format
        if result.action == "skip":
            response = {
                "action": "skip" if result.reason != "trading_disabled" else "disabled",
                "alert_id": str(result.alert_id) if result.alert_id else None,
            }
            if result.reason and result.reason != "trading_disabled":
                response["reason"] = result.reason.replace("_", " ")
            if result.confidence_id:
                response["confidence_id"] = str(result.confidence_id)
            if result.qualified_confidence is not None:
                response["qualified_confidence"] = result.qualified_confidence
            if result.qualification_tags:
                response["qualification_tags"] = result.qualification_tags
            if result.qualification_result:
                response["qualification"] = result.qualification_result.to_dict()
            return response

        # Handle requires_confirmation
        if result.action == "requires_confirmation":
            return {
                "action": "requires_confirmation",
                "alert_id": str(result.alert_id),
                "alert": result.alert,
                "qualified_confidence": result.qualified_confidence,
                "qualification_tags": result.qualification_tags,
                "confidence_id": str(result.confidence_id) if result.confidence_id else None,
                "reason": result.reason.replace("_", " ") if result.reason else None,
            }

        # Handle ready_to_trade - open the trade
        if result.action == "ready_to_trade":
            # FIRST: Check profile restrictions (short-circuit to pending if restricted)
            restrictions_apply = await self.check_restrictions()

            if restrictions_apply:
                # Restrictions not met - create pending order with approval_required=True
                current_price = float(alert.get("price", 0))
                trade = await self.create_pending_trade(
                    result.alert_id,
                    alert,
                    limit_price=current_price,
                    confidence_id=result.confidence_id,
                    account_name=account_name,
                    approval_required=True,
                    historical_context=historical_context,
                    position_config=position_config,
                )
                return {
                    "action": "approval_required",
                    "trade_id": str(trade["id"]),
                    "alert_id": str(result.alert_id),
                    "confidence_id": str(result.confidence_id) if result.confidence_id else None,
                    "trade": trade,
                    "reason": "profile restrictions",
                }

            # Legacy: If require_approval was passed (from old checkbox), create pending
            if require_approval:
                current_price = float(alert.get("price", 0))
                trade = await self.create_pending_trade(
                    result.alert_id,
                    alert,
                    limit_price=current_price,
                    confidence_id=result.confidence_id,
                    historical_context=historical_context,
                    position_config=position_config,
                )
                return {
                    "action": "pending",
                    "trade_id": str(trade["id"]),
                    "alert_id": str(result.alert_id),
                    "confidence_id": str(result.confidence_id) if result.confidence_id else None,
                    "trade": trade,
                    "reason": "require_approval enabled",
                }

            # Open the trade
            trade = await self._create_trade(
                result.alert_id,
                alert,
                confidence_id=result.confidence_id,
                qualification_tags=result.qualification_tags,
                historical_context=historical_context,
                account_name=account_name,
                backtest_run_id=backtest_run_id,
                position_config=position_config,
            )
            return {
                "action": "opened",
                "trade_id": str(trade["id"]),
                "alert_id": str(result.alert_id),
                "confidence_id": str(result.confidence_id) if result.confidence_id else None,
                "trade": trade,
            }

        # Unexpected action - log and return error
        log_error(f"Unexpected alert processing action: {result.action}")
        return {
            "action": "error",
            "reason": f"unexpected action: {result.action}",
        }

    async def process_trade_alert(
        self,
        alert: dict,
        historical_context=None,
        require_approval: bool = False,
        account_name: str = None,
        backtest_run_id: str = None,
        existing_alert_id: str = None,
        position_config: dict = None,
    ) -> dict:
        """
        Process incoming trade alert and potentially open trade.

        This is an alias for open_trade() for backward compatibility
        with code that used TradeManager.process_trade_alert().

        Args:
            alert: Alert data dictionary
            historical_context: For backtesting/simulation
            require_approval: Whether to require user approval
            account_name: Account to use (e.g., "Backtest")
            backtest_run_id: ID of backtest run if applicable
            existing_alert_id: Existing alert ID to link to
            position_config: Position configuration override

        Returns:
            Result dict with action, trade info, etc.
        """
        return await self.open_trade(
            alert=alert,
            historical_context=historical_context,
            require_approval=require_approval,
            account_name=account_name,
            backtest_run_id=backtest_run_id,
            existing_alert_id=existing_alert_id,
            position_config=position_config,
        )

    async def create_pending_trade(
        self,
        alert_id: UUID,
        alert: dict,
        limit_price: float,
        confidence_id: UUID = None,
        account_name: str = None,
        ticker: str = None,
        price_profit_target: float = None,
        price_stop_loss: float = None,
        breakeven_mode: str = None,
        price_breakeven: float = None,
        approval_required: bool = False,
        historical_context: HistoricalTimeContext = None,
        position_config: dict = None,
    ) -> dict:
        """
        Create a pending limit order that will open when limit price is reached.

        Args:
            alert_id: Alert UUID
            alert: Alert data dict
            limit_price: Price to wait for
            confidence_id: UUID of confidence record
            account_name: Account to use
            ticker: Ticker symbol
            price_profit_target, price_stop_loss, etc: Trade parameters
            historical_context: For backtesting (uses context.current_time for opened_at)
            position_config: Position settings override (ticker, quantity)
        """
        # Get position config from profile or use provided override
        if position_config is None:
            position_config = {"ticker": "SPX", "quantity": 1}
            config_service = get_profile_config_service()
            if config_service:
                position_config = await config_service.get_position_settings()

        # Determine account
        is_backtest = account_name == "Backtest"

        if is_backtest:
            account = None
        elif account_name is None:
            account = self.trading_config.get_active_account()
            account_name = account.name
        else:
            account = self.trading_config.get_account(account_name)
            if not account:
                raise ValueError(f"Unknown account: {account_name}")

        ticker = self._resolve_ticker(ticker, position_config, account, alert)
        trade_quantity = position_config.get("quantity", 1)
        direction = alert.get("direction", "bullish")

        # Determine breakeven_mode from config
        if breakeven_mode is None:
            be_config = self.config.get("breakeven", {})
            breakeven_mode = be_config.get("mode", "price_pct")

        # Extract timestamp from historical context if provided
        simulation_timestamp = historical_context.current_time if historical_context else None

        # Create pending trade via repository
        trade = await self.trade_repo.create_pending_trade(
            {
                "trade_alert_qualification_id": confidence_id,
                "ticker": ticker,
                "direction": direction,
                "entry_price": Decimal(str(limit_price)),
                "limit_price": Decimal(str(limit_price)),
                "trading_account": account_name,
                "quantity": trade_quantity,
                "breakeven_mode": breakeven_mode,
                "price_profit_target": Decimal(str(price_profit_target))
                if price_profit_target
                else None,
                "price_stop_loss": Decimal(str(price_stop_loss)) if price_stop_loss else None,
                "price_breakeven": Decimal(str(price_breakeven)) if price_breakeven else None,
                "approval_required": approval_required,
                "opened_at": simulation_timestamp,
            }
        )

        log_info(f"Created pending {direction} order for {ticker} at ${limit_price}")

        # Publish TradePendingEvent (subscribers handle WebSocket broadcast, TTS, positions snapshot)
        # Skip during backtesting to avoid noise
        is_backtest = account_name == "Backtest"
        if not is_backtest:
            await get_event_bus().publish(
                "TradePendingEvent",
                TradePendingEvent(
                    trade=dict(trade),
                    timestamp=simulation_timestamp or datetime.now(pytz.UTC),
                    historical_context=historical_context,
                ),
            )

        return trade

    async def close_trade(
        self,
        trade_id: UUID,
        exit_price: float,
        reason: str,
        closed_at: datetime = None,
        historical_context=None,
    ) -> dict:
        """
        Close an existing trade.

        Calculates P&L based on direction and contract multiplier.

        Args:
            trade_id: ID of trade to close
            exit_price: Price at which trade was closed
            reason: Exit reason (e.g., "price_target", "stop_loss", "manual")
            closed_at: When trade was closed (default: now)
            historical_context: For backtesting/simulation

        Returns:
            Updated trade dict
        """
        # Extract timestamp from historical context if provided
        simulation_timestamp = historical_context.current_time if historical_context else closed_at

        trade = await self.trade_repo.get_trade_by_id(trade_id)
        if not trade:
            log_error(f"Cannot close trade: trade {trade_id} not found")
            raise ValueError(f"Trade {trade_id} not found")

        # Derive instrument type and contract multiplier from ticker
        ticker = trade.get("ticker")
        if not ticker:
            raise ValueError(f"Trade {trade_id} missing required ticker field")
        instrument_type = get_instrument_type(ticker)
        contract_multiplier = get_contract_multiplier(ticker)

        exit_price_decimal = Decimal(str(exit_price))
        underlying_pnl = exit_price_decimal - trade["entry_price"]

        # Calculate P&L based on underlying price change
        entry_price = float(trade["entry_price"])
        exit_price_float = float(exit_price)
        direction = trade.get("direction", "bullish")
        quantity = trade.get("quantity", 1)

        # Calculate P&L based on direction
        if direction in ("bullish", "long"):
            raw_pnl = exit_price_float - entry_price
        else:
            raw_pnl = entry_price - exit_price_float

        pnl_pct = Decimal(str((raw_pnl / entry_price) * 100))
        pnl_dollars = Decimal(str(raw_pnl * contract_multiplier * quantity))

        # Update max drawdown if final P&L is worse than previous drawdown
        current_drawdown = float(trade.get("max_drawdown_pct") or 0)
        final_pnl_pct = float(pnl_pct)

        if final_pnl_pct < current_drawdown:
            max_drawdown_pct = final_pnl_pct
        else:
            max_drawdown_pct = current_drawdown

        # Ensure peak P&L is at least equal to final P&L for profitable trades
        current_peak = float(trade.get("peak_pnl_pct") or 0)
        if final_pnl_pct > current_peak:
            peak_pnl_pct = final_pnl_pct
        else:
            peak_pnl_pct = current_peak

        # Close trade via repository
        updated = await self.trade_repo.close_trade(
            trade_id,
            {
                "exit_price": exit_price_decimal,
                "exit_reason": reason,
                "underlying_pnl": underlying_pnl,
                "pnl_pct": pnl_pct,
                "pnl_dollars": pnl_dollars,
                "max_drawdown_pct": Decimal(str(max_drawdown_pct)),
                "peak_pnl_pct": Decimal(str(peak_pnl_pct)),
                "closed_at": simulation_timestamp,
            },
        )

        log_info(
            f"[PAPER] Closed {instrument_type} trade ({reason}): {trade['ticker']} "
            f"@ ${exit_price:.2f} (P&L: {pnl_pct:+.1f}%, ${pnl_dollars:+.2f})",
            "profit" if pnl_pct > 0 else "loss",
        )

        return dict(updated)

    async def check_exits(
        self,
        ticker: str,
        current_price: float,
        historical_context: HistoricalTimeContext = None,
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
            historical_context: For backtesting/simulation
            account_name: Filter by account (e.g., "Backtest")

        Returns:
            TradeMonitoringResult with exit decisions
        """
        # Extract simulation timestamp from context if provided
        simulation_timestamp = historical_context.current_time if historical_context else None

        log_debug(
            f"check_exits: ticker={ticker}, price={current_price}, "
            f"historical_time={simulation_timestamp}, account_name={account_name}"
        )

        result = TradeMonitoringResult()

        # Get all open trades (filtered by account if specified)
        open_trades = await self.repos.trades.get_open_trades_by_ticker(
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

        # =====================================================================
        # SETTLEMENT: Close all trades at/after market close
        # =====================================================================
        if check_time_of_day >= self.market_close:
            log_info(
                f"Settlement time reached ({check_time_of_day}), closing all {len(open_trades)} open trades"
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
                f"direction={direction}, entry_price={entry_price}"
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
                    # Build current prices dict for all tickers we might need
                    current_prices = {ticker: current_price}

                    # Get entry price for entry-relative conditions
                    entry_price_for_conditions = float(trade.get("entry_price") or 0)

                    # Check condition-based exits
                    is_candle_close = False  # TODO: Detect from price alert metadata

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
                        log_info(f"Condition-based breakeven triggered: {condition_result.details}")
                        continue

                    # Handle exit conditions
                    if condition_result.triggered:
                        log_info(
                            f"Condition-based exit: {condition_result.reason} - {condition_result.details}"
                        )
                        result.exits.append(
                            TradeExitDecision(
                                trade_id=trade["id"],
                                trade=dict(trade),
                                reason=condition_result.reason,
                                exit_underlying=Decimal(str(current_price)),
                            )
                        )
                        continue

                    # No condition triggered, skip legacy checks
                    continue

            # =================================================================
            # PRICE-BASED EXIT CHECKS
            # =================================================================
            log_debug(
                f"Trade {trade['id']}: "
                f"price_stop={trade.get('price_stop_loss')}, price_target={trade.get('price_profit_target')}"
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
                    f"Break even triggered for {trade['ticker']} {trade['direction']} at {pnl_pct:.1f}%"
                )

            # Check EMA exit (if configured and no other exit triggered)
            ema_exit_reason = None
            if not exit_result.should_exit:
                ema_exit_reason = await self._check_ema_exit(
                    trade=trade,
                    ticker=ticker,
                    direction=direction,
                    current_price=current_price,
                    historical_context=historical_context,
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

    async def check_and_apply_exits(
        self,
        ticker: str,
        current_price: float,
        historical_context: HistoricalTimeContext = None,
        account_name: str = None,
    ) -> list:
        """
        Check open trades for exits and apply all resulting changes.

        This is the main method for exit monitoring. It:
        1. Calls check_exits() to get exit decisions
        2. Applies peak P&L and drawdown updates
        3. Triggers breakeven stops
        4. Closes trades that should exit
        5. Broadcasts updates

        Args:
            ticker: Ticker symbol
            current_price: Current underlying price
            historical_context: For backtesting/simulation
            account_name: Optional account filter

        Returns:
            List of closed trades
        """
        # Get exit decisions
        result = await self.check_exits(
            ticker,
            current_price,
            historical_context=historical_context,
            account_name=account_name,
        )

        # Apply peak P&L updates
        for trade_id, peak_pnl in result.peak_pnl_updates:
            await self.trade_repo.update_peak_pnl(trade_id, peak_pnl)

        # Apply max drawdown updates
        for trade_id, drawdown in result.max_drawdown_updates:
            await self.trade_repo.update_max_drawdown(trade_id, drawdown)

        # Apply breakeven triggers
        for trade_id in result.breakeven_triggers:
            await self.trade_repo.update_breakeven_triggered(trade_id)

        # Execute exit decisions
        closed = []
        for decision in result.exits:
            closed_trade = await self.close_trade(
                decision.trade_id,
                float(decision.exit_underlying),
                decision.reason,
                historical_context=historical_context,
            )
            closed.append(closed_trade)

            # Publish trade closed event (subscriber handles WebSocket + TTS)
            from datetime import datetime

            import pytz

            trade_event = TradeClosedEvent(
                trade=closed_trade,
                exit_reason=decision.reason,
                timestamp=datetime.now(pytz.UTC),
                historical_context=historical_context,
            )
            await get_event_bus().publish("TradeClosedEvent", trade_event)

        return closed

    async def check_open_trades(
        self,
        ticker: str,
        current_price: float,
        historical_context: HistoricalTimeContext = None,
        account_name: str = None,
    ) -> list:
        """
        Check open trades against current price for stop/target.

        This is an alias for check_and_apply_exits() for backward compatibility
        with code that used TradeManager.check_open_trades().

        Args:
            ticker: Ticker symbol
            current_price: Current underlying price
            historical_context: For backtesting/simulation
            account_name: Optional account filter

        Returns:
            List of closed trades
        """
        return await self.check_and_apply_exits(
            ticker,
            current_price,
            historical_context=historical_context,
            account_name=account_name,
        )

    async def trigger_pending_orders(
        self,
        ticker: str,
        current_price: float,
        historical_context: Optional["HistoricalTimeContext"] = None,
    ) -> None:
        """
        Trigger pending limit orders when their limit price is reached.

        Converts pending orders to open trades when price conditions are met:
        - Bullish/long: triggers when price drops to/below limit (buy the dip)
        - Bearish/short: triggers when price rises to/above limit (sell the rally)

        Publishes TradeTriggeredEvent for each triggered trade (for TTS announcements).

        Args:
            ticker: Ticker symbol
            current_price: Current price
            historical_context: Optional context for backtesting (skips TTS)
        """
        # Get pending trades
        pending_trades = await self.trade_repo.get_pending_trades_by_ticker(ticker)
        if not pending_trades:
            return

        decisions = []

        for pending in pending_trades:
            limit_price = float(pending.get("limit_price") or pending.get("entry_price", 0))
            direction = pending.get("direction", "bullish")

            # Check if limit is reached based on direction
            # For bullish: trigger when price drops to/below limit (buy on dip)
            # For bearish: trigger when price rises to/above limit (sell on rally)
            should_trigger = False
            if direction in ("bullish", "long") and current_price <= limit_price:
                should_trigger = True
            elif direction in ("bearish", "short") and current_price >= limit_price:
                should_trigger = True

            if should_trigger:
                decisions.append(
                    PendingTradeDecision(
                        pending_trade=dict(pending),
                        trigger_price=current_price,
                        confidence_id=pending.get("trade_alert_qualification_id"),
                        alert_id=pending.get("alert_id"),
                    )
                )
                log_info(
                    f"Pending {direction} order triggered: limit ${limit_price} hit at ${current_price}"
                )

        if not decisions:
            return

        event_bus = get_event_bus()

        for decision in decisions:
            pending = decision.pending_trade
            direction = pending["direction"]

            # Delete pending trade
            await self.trade_repo.delete_pending_trade(pending["id"])

            # Open the actual trade
            trade = await self._create_trade(
                decision.alert_id,
                {
                    "ticker": ticker,
                    "direction": direction,
                    "price": decision.trigger_price,
                },
                confidence_id=decision.confidence_id,
                account_name=pending.get("trading_account"),
                ticker=ticker,
                price_profit_target=float(pending["price_profit_target"])
                if pending.get("price_profit_target")
                else None,
                price_stop_loss=float(pending["price_stop_loss"])
                if pending.get("price_stop_loss")
                else None,
                breakeven_mode=pending.get("breakeven_mode"),
                price_breakeven=float(pending["price_breakeven"])
                if pending.get("price_breakeven")
                else None,
            )

            # Publish trade event for TTS announcement
            await event_bus.publish(
                "TradeTriggeredEvent",
                TradeTriggeredEvent(
                    trade=trade,
                    timestamp=datetime.now(pytz.UTC),
                    historical_context=historical_context,
                ),
            )

    async def check_live_orders(
        self,
        ticker: str,
    ) -> List[dict]:
        """
        Check live broker orders for status updates.

        Queries Schwab API for order status and closes trades
        if stop/target orders have been filled.

        Args:
            ticker: Ticker symbol to check

        Returns:
            List of trades with updated status (if any stop/target orders filled)
        """
        # Get live trades (those with is_live=true)
        live_trades = await self.trade_repo.get_live_trades_by_ticker(ticker)
        if not live_trades:
            return []

        closed_trades = []

        for trade in live_trades:
            account_name = trade.get("trading_account")
            if not account_name or account_name not in self.schwab_clients:
                continue

            schwab_client = self.schwab_clients[account_name]

            # Check order status via Schwab API
            try:
                # Get the order ID from trade metadata
                order_id = trade.get("broker_order_id")
                if not order_id:
                    continue

                order_status = await schwab_client.get_order_status(order_id)

                if order_status.get("status") == "FILLED":
                    # Order was filled - close the trade
                    fill_price = order_status.get("filledPrice", float(trade["entry_price"]))
                    exit_reason = order_status.get("orderType", "broker_filled")

                    closed_trade = await self.close_trade(
                        trade["id"],
                        fill_price,
                        exit_reason,
                    )
                    closed_trades.append(closed_trade)
                    log_info(f"Live order filled: {ticker} @ ${fill_price}")

            except Exception as e:
                log_error(f"Error checking live order status: {e}")

        return closed_trades

    async def close_all_eod(
        self, current_price: float, simulation_timestamp: datetime = None
    ) -> list:
        """
        Close all open trades at end of day (settlement).

        Args:
            current_price: Settlement price (SPX or reference price)
            simulation_timestamp: Timestamp for historical simulation

        Returns:
            List of closed trades
        """
        closed_trades = []

        open_trades = await self.trade_repo.get_all_open_trades()

        for trade in open_trades:
            # Get ticker-specific price if available
            ticker = trade.get("ticker")
            if not ticker:
                log_error(f"Trade {trade['id']} missing ticker field - skipping EOD close")
                continue
            ticker_price = (
                await self.price_provider.get_price(ticker) if self.price_provider else None
            )
            if ticker_price:
                exit_price = ticker_price
            else:
                exit_price = current_price  # Fallback to provided price

            # Create historical context if simulation_timestamp provided
            historical_context = None
            if simulation_timestamp:
                historical_context = HistoricalTimeContext(current_time=simulation_timestamp)

            result = await self.close_trade(
                trade["id"], exit_price, "settlement", historical_context=historical_context
            )
            closed_trades.append(result)

        if closed_trades:
            log_info(f"Settlement: Closed {len(closed_trades)} positions")

        return closed_trades

    # =========================================================================
    # PUBLIC API - Trade Queries
    # =========================================================================

    async def get_open_trades(
        self,
        ticker: str = None,
        include_live: bool = True,
        account_name: str = None,
        today_start: datetime = None,
    ) -> List[dict]:
        """
        Get all open trades, optionally filtered.

        Args:
            ticker: Filter by ticker (optional)
            include_live: Include live trades
            account_name: Filter by trading account (optional)
            today_start: Only return trades opened on or after this time

        Returns:
            List of open trade dicts
        """
        return await self.trade_repo.get_open_trades_by_ticker(
            ticker, include_live, account_name=account_name, today_start=today_start
        )

    async def get_trade(self, trade_id: UUID) -> Optional[Trade]:
        """
        Get a specific trade by ID.

        Args:
            trade_id: Trade UUID

        Returns:
            Trade object or None if not found
        """
        return await self.repos.trades.get_by_id(trade_id)

    async def get_alert_confidence(self, alert_id: str) -> tuple | None:
        """
        Get existing confidence record for an alert.

        Args:
            alert_id: Alert ID (string UUID)

        Returns:
            Tuple of (confidence_id, alert_dict) or None if not found
        """
        return await self.alert_repo.get_confidence_with_alert(alert_id)

    # =========================================================================
    # PUBLIC API - Qualification
    # =========================================================================

    async def qualify_alert(
        self,
        alert: TradeAlert,
        levels: Dict[str, float],
        zones: List[dict] = None,
        market_conditions: dict = None,
    ) -> TradeAlertQualificationResult:
        """
        Qualify a trade alert through the rules pipeline.

        Args:
            alert: The trade alert to qualify
            levels: Dict of level_name -> price
            zones: List of active zones
            market_conditions: Current market conditions

        Returns:
            TradeAlertQualificationResult with confidence and action
        """
        return self.qualifier.process(
            alert=alert,
            levels=levels,
            zones=zones or [],
            market_conditions=market_conditions or {},
        )

    # =========================================================================
    # PUBLIC API - Utilities
    # =========================================================================

    def is_trading_enabled(self) -> bool:
        """Check if trading is enabled in config."""
        return self.config.get("enabled", False)

    def is_market_hours(self, check_time: time = None) -> bool:
        """
        Check if within market hours.

        Args:
            check_time: Time to check (default: current time)

        Returns:
            True if within market hours
        """
        current = check_time if check_time else self._current_time()
        return self.market_open <= current < self.market_close

    def is_past_last_entry(self) -> bool:
        """Check if past last entry time (no new trades allowed)."""
        return self._current_time() >= self.last_entry_time

    async def check_restrictions(self) -> bool:
        """
        Check if any auto-trade restrictions are not met.

        Evaluates profile restrictions against current prices and time.
        If ANY restriction is not met, returns True (approval required).

        Returns:
            True if trade requires approval (restrictions not met)
            False if auto-trading is allowed (all restrictions pass or no restrictions)
        """
        config_service = get_profile_config_service()
        if not config_service:
            return False

        restrictions = await config_service.get_restrictions()
        if not restrictions:
            return False

        current_time_pt = self._now()

        for restriction in restrictions:
            restriction_type = restriction.get("type")
            operator = restriction.get("operator")
            value = restriction.get("value")

            if restriction_type == "price":
                ticker = restriction.get("ticker")
                if not ticker:
                    log_warning("Price restriction missing ticker field - skipping")
                    continue

                # Get current price from DB
                current_price = None
                if self.price_provider:
                    current_price = await self.price_provider.get_price(ticker)

                if current_price is None:
                    log_warning(f"Cannot check price restriction: no price for {ticker}")
                    return True

                threshold = float(value)
                if operator == "above" and current_price <= threshold:
                    log_info(
                        f"Restriction triggered: {ticker} ${current_price:.2f} must be "
                        f"above ${threshold:.2f} for auto-trading"
                    )
                    return True
                elif operator == "below" and current_price >= threshold:
                    log_info(
                        f"Restriction triggered: {ticker} ${current_price:.2f} must be "
                        f"below ${threshold:.2f} for auto-trading"
                    )
                    return True

            elif restriction_type == "time":
                try:
                    time_parts = str(value).split(":")
                    threshold_time = time(int(time_parts[0]), int(time_parts[1]))
                    current_time_only = current_time_pt.time()

                    if operator == "after" and current_time_only <= threshold_time:
                        log_info(
                            f"Restriction triggered: time {current_time_only.strftime('%H:%M')} "
                            f"must be after {threshold_time.strftime('%H:%M')} PT for auto-trading"
                        )
                        return True
                    elif operator == "before" and current_time_only >= threshold_time:
                        log_info(
                            f"Restriction triggered: time {current_time_only.strftime('%H:%M')} "
                            f"must be before {threshold_time.strftime('%H:%M')} PT for auto-trading"
                        )
                        return True
                except (ValueError, IndexError) as e:
                    log_error(f"Invalid time restriction value '{value}': {e}")
                    return True

        return False

    # =========================================================================
    # PUBLIC API - Alert Storage (delegated to AlertService)
    # =========================================================================

    async def store_trade_alert(self, alert: dict) -> UUID:
        """Delegate to alert processing service."""
        return await self.alert_service.store_trade_alert(alert)

    async def store_level_alert(
        self,
        ticker: str,
        source: str,
        level_name: str,
        level_price: float,
        current_price: float,
        distance: float,
        proximity_type: str,
        tv_alert_message: str,
        icons: str = None,
    ) -> UUID:
        """Delegate to alert processing service."""
        return await self.alert_service.store_level_alert(
            ticker,
            source,
            level_name,
            level_price,
            current_price,
            distance,
            proximity_type,
            tv_alert_message,
            icons,
        )

    async def store_confidence(self, alert_id: UUID, raw_score: int, qualification_result) -> UUID:
        """Delegate to alert processing service."""
        return await self.alert_service.store_confidence(alert_id, raw_score, qualification_result)

    async def store_level(
        self,
        ticker: str,
        name: str,
        price: float,
        source: str = None,
        display_name: str = None,
        tv_alert_message: str = None,
    ):
        """Delegate to alert processing service."""
        return await self.alert_service.store_level(
            ticker, name, price, source, display_name, tv_alert_message
        )

    async def store_zone(
        self,
        ticker: str,
        zone_type: str,
        top: float,
        bottom: float,
        source: str = None,
        tv_alert_message: str = None,
    ):
        """Delegate to alert processing service."""
        return await self.alert_service.store_zone(
            ticker, zone_type, top, bottom, source, tv_alert_message
        )

    async def check_zone_fills(self, ticker: str, price: float):
        """Delegate to alert processing service."""
        return await self.alert_service.check_zone_fills(ticker, price)

    async def store_gap(
        self,
        ticker: str,
        distance: float,
        direction: str,
        fill_price: float,
        tv_alert_message: str = None,
    ):
        """Delegate to alert processing service."""
        return await self.alert_service.store_gap(
            ticker, distance, direction, fill_price, tv_alert_message
        )

    async def check_gap_fill(self, ticker: str, price: float):
        """Delegate to alert processing service."""
        return await self.alert_service.check_gap_fill(ticker, price)

    # =========================================================================
    # PUBLIC API - TTS Formatting
    # =========================================================================

    async def format_trade_open_for_tts(self, trade: dict) -> str:
        """Format trade open for TTS announcement."""
        from utils.tts_formatters import format_trade_open_for_tts

        return await format_trade_open_for_tts(trade, self.db)

    def format_trade_close_for_tts(self, trade: dict) -> str:
        """Format trade close for TTS announcement."""
        from utils.tts_formatters import format_trade_close_for_tts

        return format_trade_close_for_tts(trade)

    # =========================================================================
    # PRIVATE - Trade Creation
    # =========================================================================

    async def _create_trade(
        self,
        alert_id: UUID,
        alert: dict,
        confidence_id: UUID = None,
        qualification_tags: list = None,
        account_name: str = None,
        ticker: str = None,
        price_profit_target: float = None,
        price_stop_loss: float = None,
        breakeven_mode: str = None,
        price_breakeven: float = None,
        historical_context: HistoricalTimeContext = None,
        backtest_run_id: str = None,
        position_config: dict = None,
    ) -> dict:
        """
        Create and open a new trade (simulated or live).

        Args:
            alert_id: Alert UUID
            alert: Alert data dict
            confidence_id: UUID of confidence record
            qualification_tags: List of qualification tag strings
            account_name: Account to use
            ticker: Ticker to trade
            price_profit_target: Profit target price (overrides config)
            price_stop_loss: Stop loss price (overrides config)
            breakeven_mode: "price_level" or "price_pct"
            price_breakeven: Breakeven price (overrides config)
            historical_context: For backtesting
            backtest_run_id: UUID of the backtest run
            position_config: Position settings override
        """
        # Extract timestamp from historical context if provided
        simulation_timestamp = historical_context.current_time if historical_context else None

        # Get position config from profile or use provided override
        if position_config is None:
            position_config = {"ticker": "MES1", "quantity": 1, "instrument_type": "future"}
            config_service = get_profile_config_service()
            if config_service:
                position_config = await config_service.get_position_settings()

        # Determine account
        is_backtest = account_name == "Backtest"

        if is_backtest:
            account = None
        elif account_name is None:
            account = self.trading_config.get_active_account()
            account_name = account.name
        else:
            account = self.trading_config.get_account(account_name)
            if not account:
                raise ValueError(f"Unknown account: {account_name}")
            if not account.enabled:
                raise ValueError(f"Account disabled: {account_name}")

        ticker = self._resolve_ticker(ticker, position_config, account, alert)
        trade_quantity = position_config.get("quantity", 1)

        direction = alert.get("direction", "bullish")
        entry_price = Decimal(str(alert["price"]))
        tags = ",".join(qualification_tags) if qualification_tags else ""

        # Close opposite direction trades before opening new one
        open_trades = await self.get_open_trades(ticker)

        opposite_direction = "bearish" if direction == "bullish" else "bullish"
        for trade in open_trades:
            if trade.get("direction") in (
                opposite_direction,
                "short" if direction == "bullish" else "long",
            ):
                await self.close_trade(
                    trade["id"],
                    float(entry_price),
                    "direction_change",
                    historical_context=historical_context,
                )
                log_info(
                    f"Closed {trade.get('direction')} trade due to direction change to {direction}"
                )

        # Get management settings from config
        profit_target = self.config.get("profit_target_pct")
        stop_loss = self.config.get("stop_loss_pct", 30.0)

        profit_target_pct = Decimal(str(profit_target)) if profit_target is not None else None
        stop_loss_pct = Decimal(str(stop_loss))

        # Determine breakeven mode
        if breakeven_mode is None:
            be_config = self.config.get("breakeven", {})
            breakeven_mode = be_config.get("mode", "price_pct")

        # Calculate price-based stop loss if not provided
        if price_stop_loss is None:
            stop_points = self.config.get("stop_loss_points", 30)
            if direction == "bullish":
                price_stop_loss = float(entry_price) - stop_points
            else:
                price_stop_loss = float(entry_price) + stop_points

        # Calculate price-based profit target if not provided
        if price_profit_target is None:
            target_points = self.config.get("profit_target_points", 50)
            if direction == "bullish":
                price_profit_target = float(entry_price) + target_points
            else:
                price_profit_target = float(entry_price) - target_points

        # Calculate breakeven price if enabled and not provided
        if price_breakeven is None:
            be_config = self.config.get("breakeven", {})
            if be_config.get("enabled"):
                trigger_offset = be_config.get("trigger_offset", 20)
                if direction == "bullish":
                    price_breakeven = float(entry_price) + trigger_offset
                else:
                    price_breakeven = float(entry_price) - trigger_offset

        # Determine price source
        if is_backtest:
            price_source = "backtest"
        else:
            price_source = "simulated"

        # Capture config snapshot for audit trail
        config_snapshot = {
            "profit_target_pct": float(profit_target_pct) if profit_target_pct else None,
            "stop_loss_pct": float(stop_loss_pct),
            "max_open_trades": self.config.get("max_open_trades", 3),
            "breakeven": self.config.get("breakeven"),
            "trailing": self.config.get("trailing"),
            "exit_on_loss_of_ema": self.config.get("exit_on_loss_of_ema"),
            "eod_risk_close": self.config.get("eod_risk_close"),
        }

        config_json = json.dumps(config_snapshot)

        # Determine if this is a manual trade
        is_manual = confidence_id is None

        # Build trade data dict
        trade_data = {
            "ticker": ticker,
            "trading_account": account_name,
            "direction": direction,
            "entry_price": entry_price,
            "quantity": trade_quantity,
            "trade_alert_qualification_id": confidence_id,
            "manual": is_manual,
            "profit_target_pct": profit_target_pct,
            "stop_loss_pct": stop_loss_pct,
            "live": False,
            "tags": tags,
            "price_source": price_source,
            "config_snapshot": config_json,
            "price_profit_target": Decimal(str(price_profit_target))
            if price_profit_target is not None
            else None,
            "price_stop_loss": Decimal(str(price_stop_loss))
            if price_stop_loss is not None
            else None,
            "breakeven_mode": breakeven_mode,
            "price_breakeven": Decimal(str(price_breakeven))
            if price_breakeven is not None
            else None,
            "opened_at": simulation_timestamp,
            "backtest_run_id": backtest_run_id,
        }

        # Create trade via repository
        # All trades (backtest or live) use create_trade(). The backtest_run_id
        # field distinguishes backtest trades - no special upsert logic needed.
        trade = await self.trade_repo.create_trade(trade_data)

        # Log the trade
        target_str = f"{profit_target_pct}%" if profit_target_pct else "runner"
        stop_str = f"{stop_loss_pct}%"

        log_info(
            f"[PAPER] Opened trade: {ticker} {direction} @ ${entry_price:.2f} "
            f"(target: {target_str}, stop: {stop_str})"
        )

        # Publish TradeOpenedEvent (subscribers handle WebSocket broadcast, TTS, positions snapshot)
        # Skip during backtesting to avoid noise
        if not is_backtest:
            await get_event_bus().publish(
                "TradeOpenedEvent",
                TradeOpenedEvent(
                    trade=dict(trade),
                    timestamp=simulation_timestamp or datetime.now(pytz.UTC),
                    historical_context=historical_context,
                ),
            )

        return trade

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
        """Check price-based exit conditions for futures/stocks."""
        trade_label = f"{trade['ticker']} {direction}"

        price_profit_target = (
            float(trade["price_profit_target"]) if trade.get("price_profit_target") else None
        )
        price_stop_loss = float(trade["price_stop_loss"]) if trade.get("price_stop_loss") else None
        breakeven_triggered = trade.get("breakeven_triggered", False)
        breakeven_mode = trade.get("breakeven_mode", "price_pct")
        price_breakeven = float(trade["price_breakeven"]) if trade.get("price_breakeven") else None

        log_debug(
            f"Price exit check: {trade_label} @ {current_price:.2f}, "
            f"stop={price_stop_loss}, target={price_profit_target}, BE={breakeven_triggered}"
        )

        result = check_price_exit(
            direction=direction,
            current_price=current_price,
            price_profit_target=price_profit_target,
            price_stop_loss=price_stop_loss,
            pnl_pct=pnl_pct,
            peak_pnl_pct=peak_pnl_pct,
            breakeven_triggered=breakeven_triggered,
            breakeven_mode=breakeven_mode,
            price_breakeven=price_breakeven,
            breakeven_config=self.config.get("breakeven", {}),
            trailing_config=self.config.get("trailing", {}),
        )

        if result.should_exit:
            if result.exit_reason == "price_target":
                log_info(
                    f"Price target hit: {trade_label} target {price_profit_target} "
                    f"reached at {current_price:.2f}"
                )
            elif result.exit_reason in ("price_stop", "price_breakeven"):
                log_info(
                    f"Price stop hit: {trade_label} stop {result.effective_stop} "
                    f"triggered at {current_price:.2f}"
                )

        return result

    async def _check_ema_exit(
        self,
        trade: dict,
        ticker: str,
        direction: str,
        current_price: float,
        historical_context: HistoricalTimeContext = None,
        now: datetime = None,
    ) -> Optional[str]:
        """
        Check EMA-based exit conditions with reclaim tracking.

        Returns exit reason string if should exit, None otherwise.
        """
        ema_config = self.config.get("exit_on_loss_of_ema")
        if isinstance(ema_config, dict):
            ema_period = ema_config.get("ema")
            reclaim_minutes = ema_config.get("reclaim_minutes", 10)
        elif ema_config:
            ema_period = ema_config
            reclaim_minutes = 10
        else:
            return None

        if not ema_period:
            return None

        ema_name = f"5m{ema_period}EMA"
        ema_level = await self._get_ema_level(ticker, ema_name, historical_context)

        if not ema_level:
            return None

        trade_label = f"{trade['ticker']} {direction}"
        now = now or self._now()

        # Check if price is on favorable side of EMA
        price_favorable = (direction == "long" and current_price > ema_level) or (
            direction == "short" and current_price < ema_level
        )

        # Get EMA reclaim state from trade
        ema_reclaimed = trade.get("ema_reclaimed", False)
        ema_reclaim_start = trade.get("ema_reclaim_start")

        if price_favorable:
            if not ema_reclaimed:
                if ema_reclaim_start is None:
                    await self.repos.trades.update_ema_reclaim_start(trade["id"], now)
                    log_debug(
                        f"EMA reclaim started for {trade_label} "
                        f"(price={current_price:.2f} {'>' if direction == 'long' else '<'} EMA={ema_level:.2f})"
                    )
                else:
                    elapsed_minutes = (now - ema_reclaim_start).total_seconds() / 60
                    if elapsed_minutes >= reclaim_minutes:
                        await self.repos.trades.mark_ema_reclaimed(trade["id"])
                        log_info(f"EMA reclaimed for {trade_label} after {elapsed_minutes:.1f} min")
        else:
            if not ema_reclaimed:
                if ema_reclaim_start is not None:
                    await self.repos.trades.reset_ema_reclaim_start(trade["id"])
                    log_debug(
                        f"EMA reclaim reset for {trade_label} (price crossed back before reclaim)"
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
                    log_info(
                        f"EMA exit: {trade_label} lost 5m{ema_period}EMA "
                        f"(price={current_price:.2f}, EMA={ema_level:.2f})"
                    )
                    return ema_exit_reason

        return None

    async def _get_ema_level(
        self,
        ticker: str,
        ema_name: str,
        historical_context: HistoricalTimeContext = None,
    ) -> Optional[float]:
        """Get current EMA level from levels table or historical context."""
        if historical_context:
            return historical_context.get_level(ticker, ema_name)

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

    # =========================================================================
    # PRIVATE - Helpers
    # =========================================================================

    def _resolve_ticker(
        self,
        explicit_ticker: str | None,
        position_config: dict,
        account,
        alert: dict,
    ) -> str:
        """
        Resolve which ticker to use for a trade.

        Priority order (profile is the authority):
        1. Explicit ticker (passed directly)
        2. Profile position setting
        3. Account default ticker
        4. Alert ticker (signal source)
        5. Fallback to SPX
        """
        return (
            explicit_ticker
            or position_config.get("ticker")
            or (account.default_ticker if account else None)
            or alert.get("ticker")
            or "SPX"
        )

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

    # =========================================================================
    # Method Aliases (for backward compatibility with TradeManager API)
    # =========================================================================

    # Callers use check_pending_trades, TradeService uses trigger_pending_orders
    check_pending_trades = trigger_pending_orders

    # Callers use check_live_trades, TradeService uses check_live_orders
    check_live_trades = check_live_orders
