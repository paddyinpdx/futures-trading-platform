"""
Trade Manager for Keryx

Manages simulated trades for futures (MES1, MNQ1) and stocks/ETFs (SPY, QQQ).
Handles trade entry, exit logic, P&L tracking, and daily reporting.
"""

from datetime import datetime, time, timedelta
from decimal import Decimal
from uuid import UUID

import asyncpg
import pytz

from core.historical_time_context import HistoricalTimeContext
from repositories.alerts import AlertRepository
from repositories.trades import TradeRepository
from services.profile_config import get_profile_config_service
from services.alert_processing import TradeAlertProcessingService
from services.trade_monitoring import TradeMonitoringService
from utils.logger import log_error, log_info, log_warning
from utils.price_provider import PriceProvider


class TradeManager:
    """
    Manages simulated trades for futures and stocks/ETFs.

    Flow:
    1. Trade alert arrives with confidence score
    2. If confidence >= threshold, open simulated trade
    3. Monitor price updates, check stop/target based on management mode
    4. Close trade when target/stop hit or at EOD
    5. Generate daily report
    """

    def __init__(
        self,
        db_pool: asyncpg.Pool,
        config: dict,
        schwab_clients: dict = None,
        price_provider: PriceProvider = None,
    ):
        """
        Initialize trade manager with multi-account support.

        Args:
            db_pool: asyncpg connection pool
            config: Trading configuration dict
            schwab_clients: Dict of account_name -> SchwabClient instances (for future use)
            price_provider: Provider for cached underlying prices (breaks circular import)
        """
        self.db = db_pool
        self.config = config
        self.tz = pytz.timezone(config.get("timezone", "America/Los_Angeles"))

        # Multi-account configuration
        from utils.config import TradingConfig

        self.trading_config = TradingConfig(config)

        # Schwab clients (for future stock trading)
        self.schwab_clients = schwab_clients or {}
        self.live_trading = config.get("live_trading", False)

        # Price provider for alert qualification
        self.price_provider = price_provider

        # Parse times
        self.market_open = self._parse_time(config.get("market_open", "06:30"))
        self.market_close = self._parse_time(config.get("market_close", "13:00"))
        self.last_entry_time = self._parse_time(config.get("last_entry_time", "12:30"))

        # Initialize trade alert processing service (handles qualification pipeline)
        self.alert_service = TradeAlertProcessingService(db_pool, config, price_provider)

        # Initialize trade monitoring service
        self.monitoring_service = TradeMonitoringService(db_pool, config, schwab_clients)

        # Initialize repositories
        self.alert_repo = AlertRepository(db_pool)
        self.trade_repo = TradeRepository(db_pool)

        execution_mode = "LIVE" if self.live_trading else "PAPER"
        schwab_status = "connected" if self.schwab_clients else "not connected"
        account_count = len(self.schwab_clients)
        log_info(
            f"TradeManager initialized: execution={execution_mode}, schwab={schwab_status}, "
            f"accounts={account_count}, active={self.trading_config.active_account_name}"
        )

    def _parse_time(self, time_str: str) -> time:
        """Parse HH:MM string to time object."""
        parts = time_str.split(":")
        return time(int(parts[0]), int(parts[1]))

    def _now(self) -> datetime:
        """Get current time in configured timezone."""
        # Check for mock RTH time (for testing outside RTH hours)
        mock_time_value = self.config.get("mock_rth_start_time")
        if mock_time_value:
            # Parse HHMM format (e.g., 1930 = 19:30, 630 = 06:30)
            mock_time_str = str(mock_time_value).zfill(4)  # Pad to 4 digits: 630 -> 0630
            mock_hour = int(mock_time_str[:2])
            mock_minute = int(mock_time_str[2:])
            mock_time_obj = time(mock_hour, mock_minute)

            # Use today's date with the mocked time
            base_date = datetime.now(self.tz).date()
            mock_dt = datetime.combine(base_date, mock_time_obj)
            mock_dt = self.tz.localize(mock_dt)

            # Adjust to Monday if today is weekend
            weekday = mock_dt.weekday()
            if weekday >= 5:  # Saturday or Sunday
                days_until_monday = (7 - weekday) % 7
                mock_dt = mock_dt + timedelta(days=days_until_monday)
            return mock_dt
        return datetime.now(self.tz)

    def _current_time(self) -> time:
        """Get current time (just time component)."""
        return self._now().time()

    def is_trading_enabled(self) -> bool:
        """Check if trading is enabled."""
        return self.config.get("enabled", False)

    def is_market_hours(self, check_time: time = None) -> bool:
        """Check if within market hours.

        Args:
            check_time: Optional time to check. If None, uses current time.
        """
        current = check_time if check_time else self._current_time()
        return self.market_open <= current < self.market_close

    def is_past_last_entry(self) -> bool:
        """Check if past last entry time (no new trades)."""
        return self._current_time() >= self.last_entry_time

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
        1. Explicit ticker (passed directly to the method)
        2. Profile position setting (e.g., MES1 from trading profile)
        3. Account default ticker
        4. Alert ticker (where the signal came from, e.g., SPX)
        5. Fallback to SPX

        Args:
            explicit_ticker: Ticker passed directly to the calling method
            position_config: Position settings from profile (has 'ticker' key)
            account: Account object (has 'default_ticker' attribute) or None
            alert: Alert dict (has 'ticker' key for signal source)

        Returns:
            Resolved ticker string
        """
        return (
            explicit_ticker
            or position_config.get("ticker")
            or (account.default_ticker if account else None)
            or alert.get("ticker")
            or "SPX"
        )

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
                # Price-based restriction
                ticker = restriction.get("ticker", "SPX")

                # Get current price from DB
                current_price = None
                if self.price_provider:
                    current_price = await self.price_provider.get_price(ticker)

                if current_price is None:
                    # Can't check restriction without price - default to requiring approval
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
                # Time-based restriction (value is "HH:MM" in PT)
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
    # Database Operations (delegated to TradeAlertProcessingService)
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

    async def get_open_trades(
        self,
        ticker: str = None,
        include_live: bool = True,
        account_name: str = None,
        today_start: datetime = None,
    ) -> list:
        """
        Get open trades, optionally filtered by ticker and account.

        Args:
            ticker: Filter by ticker symbol
            include_live: Include live trades
            account_name: Filter by account (e.g., "Backtest" for backtest trades)
            today_start: If provided, only returns trades opened on or after this time.
                        Used by dashboard to show only current day's trades.
        """
        return await self.trade_repo.get_open_trades_by_ticker(
            ticker, include_live, account_name=account_name, today_start=today_start
        )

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
    # Trade Alert Processing (delegated to TradeAlertProcessingService)
    # =========================================================================

    async def process_trade_alert(
        self,
        alert: dict,
        historical_context: HistoricalTimeContext = None,
        require_approval: bool = False,
        # Backtest-specific parameters
        account_name: str = None,
        backtest_run_id: str = None,
        existing_alert_id: str = None,
        position_config: dict = None,
    ) -> dict:
        """
        Process incoming trade alert and potentially open trade.

        Delegates alert processing to TradeAlertProcessingService, then handles
        trade opening/pending based on the result.

        Args:
            alert: Alert data dictionary
            historical_context: HistoricalTimeContext for backtesting/simulation.
                               When provided, context.current_time is the authority
                               for all time-dependent operations.
            require_approval: If True, create pending order instead of opening immediately
            account_name: Account to use (e.g., "Backtest" for backtesting)
            backtest_run_id: UUID of backtest run (for linking trades to runs)
            existing_alert_id: Use existing alert ID instead of storing new (for backtesting)
            position_config: Position settings override (ticker, quantity, instrument_type).
                            Used by backtester to pass the backtest profile's settings.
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
                # Convert internal reason format to user-friendly format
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
                    entry_price_mode="limit_spx",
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
                    entry_price_mode="limit_spx",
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
            trade = await self.open_trade(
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
            historical_context: HistoricalTimeContext for backtesting/simulation.
                               When provided, context.current_time is used for opened_at.
            position_config: Position settings override (ticker, quantity).
                            Used by backtester to pass the backtest profile's settings.
        """
        # Get position config from profile or use provided override
        if position_config is None:
            position_config = {"ticker": "SPX", "quantity": 1}
            config_service = get_profile_config_service()
            if config_service:
                position_config = await config_service.get_position_settings()

        # Determine account
        # Special case: "Backtest" is a virtual account for simulation/backtesting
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

        # Extract timestamp from historical context if provided (for backtesting)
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
                # For backtesting, use simulation_timestamp as opened_at
                "opened_at": simulation_timestamp,
            }
        )

        log_info(f"⏳ Created pending {direction} order for {ticker} at ${limit_price}")

        return trade

    async def open_trade(
        self,
        alert_id: UUID,
        alert: dict,
        confidence_id: UUID = None,
        qualification_tags: list = None,
        account_name: str = None,
        ticker: str = None,
        # Parameters for manual trades to override
        price_profit_target: float = None,
        price_stop_loss: float = None,
        breakeven_mode: str = None,
        price_breakeven: float = None,
        historical_context: HistoricalTimeContext = None,
        backtest_run_id: str = None,
        position_config: dict = None,
    ) -> dict:
        """
        Open a new trade (simulated or live).

        Args:
            alert_id: Alert UUID
            alert: Alert data dict
            confidence_id: UUID of confidence record (replaces qualified_confidence)
            qualification_tags: List of qualification tag strings
            account_name: Account to use (uses active account if not specified)
            ticker: Ticker to trade (uses account default or alert ticker if not specified)
            price_profit_target: Profit target price (overrides config calculation)
            price_stop_loss: Stop loss price (overrides config calculation)
            historical_context: HistoricalTimeContext for backtesting/simulation.
                               When provided, context.current_time is the authority
                               for all timestamps (opened_at, etc.)
            breakeven_mode: "price_level" or "price_pct" (overrides config default)
            price_breakeven: Breakeven price (overrides config calculation)
            backtest_run_id: UUID of the backtest run (for linking trades to runs)
            position_config: Position settings override (ticker, quantity).
                            Used by backtester to pass the backtest profile's settings.
        """
        # Extract timestamp from historical context if provided
        simulation_timestamp = historical_context.current_time if historical_context else None

        # Get position config from profile or use provided override
        if position_config is None:
            position_config = {"ticker": "MES1", "quantity": 1, "instrument_type": "future"}
            config_service = get_profile_config_service()
            if config_service:
                position_config = await config_service.get_position_settings()

        # Determine account (use active if not specified)
        # Special case: "Backtest" is a virtual account for simulation/backtesting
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

        # Get quantity from position config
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
                    trade["id"], entry_price, "direction_change", historical_context
                )
                log_info(
                    f"Closed {trade.get('direction')} trade due to direction change to {direction}"
                )

        # Get management settings directly from config (set by ProfileConfigService)
        profit_target = self.config.get("profit_target_pct")
        stop_loss = self.config.get("stop_loss_pct", 30.0)

        # profit_target can be None (no fixed target - let it run)
        profit_target_pct = Decimal(str(profit_target)) if profit_target is not None else None
        stop_loss_pct = Decimal(str(stop_loss))

        # Determine breakeven mode (manual override or default to price-based)
        if breakeven_mode is None:
            be_config = self.config.get("breakeven", {})
            breakeven_mode = be_config.get("mode", "price_pct")

        # Calculate price-based stop loss if not manually provided
        if price_stop_loss is None:
            # Use point-based stop (default 30 points)
            stop_points = self.config.get("stop_loss_points", 30)
            if direction == "bullish":
                price_stop_loss = float(entry_price) - stop_points
            else:
                price_stop_loss = float(entry_price) + stop_points

        # Calculate price-based profit target if not manually provided
        if price_profit_target is None:
            # Use point-based target (default 50 points)
            target_points = self.config.get("profit_target_points", 50)
            if direction == "bullish":
                price_profit_target = float(entry_price) + target_points
            else:
                price_profit_target = float(entry_price) - target_points

        # Calculate breakeven price if enabled and not manually provided
        if price_breakeven is None:
            be_config = self.config.get("breakeven", {})
            if be_config.get("enabled"):
                trigger_offset = be_config.get("trigger_offset", 20)
                if direction == "bullish":
                    price_breakeven = float(entry_price) + trigger_offset
                else:
                    price_breakeven = float(entry_price) - trigger_offset

        # Determine price source: 'backtest' for simulation, else 'simulated'
        # Note: Live trading for futures/stocks not yet implemented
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

        import json

        config_json = json.dumps(config_snapshot)

        # Determine if this is a manual trade (no confidence_id means manually opened)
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
            "live": False,  # Live trading not yet implemented for futures/stocks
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
            # For backtesting, use simulation_timestamp as opened_at
            "opened_at": simulation_timestamp,
            # Link to backtest run (for persistent backtest history)
            "backtest_run_id": backtest_run_id,
        }

        # Create trade via repository
        # For backtest trades, use upsert to avoid duplicates when re-running backtests.
        # This ensures live trades (is_live=true) are never touched.
        if is_backtest:
            trade = await self.trade_repo.upsert_backtest_trade(trade_data)
        else:
            trade = await self.trade_repo.create_trade(trade_data)

        # Build log message
        target_str = f"{profit_target_pct}%" if profit_target_pct else "runner"
        stop_str = f"{stop_loss_pct}%"

        log_info(
            f"[PAPER] Opened trade: {ticker} {direction} @ ${entry_price:.2f} "
            f"(target: {target_str}, stop: {stop_str})"
        )

        return trade

    async def check_open_trades(
        self,
        ticker: str,
        current_price: float,
        historical_context: HistoricalTimeContext = None,
        account_name: str = None,
    ) -> list:
        """
        Check open trades against current price for stop/target based on management mode.

        Delegates monitoring to TradeMonitoringService and acts on decisions.

        Args:
            ticker: Ticker symbol
            current_price: Current underlying price
            historical_context: HistoricalTimeContext for backtesting/simulation.
                               When provided, context.current_time is the authority
                               for all time-dependent operations.
            account_name: Optional account filter (e.g., "Backtest" for backtesting)
        """
        # Delegate monitoring to service
        result = await self.monitoring_service.check_open_trades(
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
                decision.exit_underlying,
                decision.reason,
                historical_context,  # Pass through for backtest timestamp
            )
            closed.append(closed_trade)

            # Publish trade closed event (subscriber handles WebSocket + positions snapshot)
            from datetime import datetime

            import pytz

            from events import TradeClosedEvent, get_event_bus

            trade_event = TradeClosedEvent(
                trade=closed_trade,
                exit_reason=decision.reason,
                timestamp=datetime.now(pytz.UTC),
                historical_context=historical_context,
            )
            await get_event_bus().publish("TradeClosedEvent", trade_event)

        return closed

    async def check_pending_trades(self, ticker: str, current_price: float) -> list:
        """
        Check pending limit orders and trigger them when limit price is reached.

        Delegates monitoring to TradeMonitoringService and acts on decisions.

        Args:
            ticker: Ticker symbol
            current_price: Current SPX price

        Returns:
            List of trades that were triggered and opened
        """
        # Delegate monitoring to service
        decisions = await self.monitoring_service.check_pending_trades(ticker, current_price)

        if not decisions:
            return []

        triggered = []

        for decision in decisions:
            pending = decision.pending_trade
            direction = pending["direction"]

            # Delete pending trade
            await self.trade_repo.delete_pending_trade(pending["id"])

            # Open the actual trade
            trade = await self.open_trade(
                decision.alert_id,
                {
                    "ticker": ticker,
                    "direction": direction,
                    "price": decision.trigger_price,
                },
                confidence_id=decision.confidence_id,
                account_name=pending.get("trading_account"),
                ticker=ticker,
                target_mode=pending.get("target_mode"),
                spx_profit_target=float(pending["price_profit_target"])
                if pending.get("price_profit_target")
                else None,
                spx_stop_loss=float(pending["price_stop_loss"])
                if pending.get("price_stop_loss")
                else None,
                breakeven_mode=pending.get("breakeven_mode"),
                spx_breakeven_price=float(pending["price_breakeven"])
                if pending.get("price_breakeven")
                else None,
            )

            triggered.append(trade)

        return triggered

    async def check_live_trades(self, ticker: str) -> list:
        """
        Check live trades by querying broker order status.

        Delegates to TradeMonitoringService.

        Args:
            ticker: Ticker symbol to check trades for

        Returns:
            List of closed trades (if any stop/target orders filled)
        """
        return await self.monitoring_service.check_live_trades(ticker)

    async def close_trade(
        self,
        trade_id: UUID,
        exit_price: Decimal,
        reason: str,
        historical_context: HistoricalTimeContext = None,
    ) -> dict:
        """Close an open trade.

        Supports futures (MES1, MNQ1) and stocks/ETFs (SPY, QQQ).

        Args:
            trade_id: Trade UUID to close
            exit_price: Price at exit
            reason: Exit reason (target, stop_loss, direction_change, etc.)
            historical_context: HistoricalTimeContext for backtesting/simulation.
                               When provided, context.current_time is used for closed_at.
        """
        # Extract timestamp from historical context if provided
        simulation_timestamp = historical_context.current_time if historical_context else None

        trade = await self.trade_repo.get_trade_by_id(trade_id)
        if not trade:
            log_error(f"Cannot close trade: trade {trade_id} not found")
            raise ValueError(f"Trade {trade_id} not found")

        # Derive instrument type and contract multiplier from ticker
        from utils.instruments import get_contract_multiplier, get_instrument_type

        ticker = trade.get("ticker", "MES1")
        instrument_type = get_instrument_type(ticker)
        contract_multiplier = get_contract_multiplier(ticker)

        underlying_pnl = exit_price - trade["entry_price"]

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

        # If final P&L is negative and worse than current drawdown, update it
        if final_pnl_pct < current_drawdown:
            max_drawdown_pct = final_pnl_pct
        else:
            max_drawdown_pct = current_drawdown

        # Ensure peak P&L is at least equal to final P&L for profitable trades
        # Peak might have been tracked during trade lifetime, but we ensure consistency
        current_peak = float(trade.get("peak_pnl_pct") or 0)
        if final_pnl_pct > current_peak:
            peak_pnl_pct = final_pnl_pct
        else:
            peak_pnl_pct = current_peak

        # Close trade via repository
        updated = await self.trade_repo.close_trade(
            trade_id,
            {
                "exit_price": exit_price,
                "exit_reason": reason,
                "underlying_pnl": underlying_pnl,
                "pnl_pct": pnl_pct,
                "pnl_dollars": pnl_dollars,
                "max_drawdown_pct": Decimal(str(max_drawdown_pct)),
                "peak_pnl_pct": Decimal(str(peak_pnl_pct)),
                # For backtesting, use simulation_timestamp as closed_at
                "closed_at": simulation_timestamp,
            },
        )

        log_info(
            f"[PAPER] Closed {instrument_type} trade ({reason}): {trade['ticker']} "
            f"@ ${exit_price:.2f} (P&L: {pnl_pct:+.1f}%, ${pnl_dollars:+.2f})",
            "💰" if pnl_pct > 0 else "📉",
        )

        return dict(updated)

    async def close_all_eod(
        self, current_price: float, simulation_timestamp: datetime = None
    ) -> list:
        """
        Close all open trades at end of day.

        Args:
            current_price: Settlement price (SPX or reference price)
            simulation_timestamp: Timestamp for historical simulation (if in simulation mode)
        """
        closed_trades = []

        open_trades = await self.trade_repo.get_all_open_trades()

        for trade in open_trades:
            # Get ticker-specific price if available
            ticker = trade.get("ticker", "MES1")
            ticker_price = (
                await self.price_provider.get_price(ticker) if self.price_provider else None
            )
            if ticker_price:
                exit_price = Decimal(str(ticker_price))
            else:
                exit_price = Decimal(str(current_price))  # Fallback to provided price

            # Create historical context if simulation_timestamp provided
            historical_context = None
            if simulation_timestamp:
                historical_context = HistoricalTimeContext(current_time=simulation_timestamp)

            result = await self.close_trade(
                trade["id"], exit_price, "settlement", historical_context
            )
            closed_trades.append(result)

        if closed_trades:
            log_info(f"Settlement: Closed {len(closed_trades)} positions")

        return closed_trades

    async def close_risky_eod_positions(
        self, current_price: float, simulation_timestamp: datetime = None
    ) -> list:
        """
        Close positions near end of day.

        Note: This was originally for options ITM checking. For futures/stocks,
        this now just returns an empty list as the concept doesn't apply.

        Args:
            current_price: Current underlying price (unused)
            simulation_timestamp: Timestamp for historical simulation (unused)
        """
        # EOD risk close was for options ITM checking - not applicable to futures/stocks
        return []

    # =========================================================================
    # =========================================================================
    # TTS Formatting
    # =========================================================================

    async def format_trade_open_for_tts(self, trade: dict) -> str:
        """
        Format trade open for TTS announcement.

        Args:
            trade: Trade dict with keys: ticker, direction, entry_price,
                   trade_alert_qualification_id

        Returns:
            TTS-friendly string
        """
        # Fetch confidence if this trade has a trade_alert_qualification_id
        confidence_text = ""
        if trade.get("trade_alert_qualification_id"):
            confidence_row = await self.db.fetchrow(
                """
                SELECT qualified_score FROM trade_alert_qualifications WHERE id = $1
            """,
                trade["trade_alert_qualification_id"],
            )
            if confidence_row:
                confidence_text = f"Confidence {confidence_row['qualified_score']}. "

        ticker = trade.get("ticker", "futures")
        direction = trade.get("direction", "")
        entry_price = trade.get("entry_price", 0)
        return f"Opened {ticker} {direction} at {entry_price:.2f}. {confidence_text}"

    def format_trade_close_for_tts(self, trade: dict) -> str:
        """
        Format trade close for TTS announcement.

        Args:
            trade: Trade dict with keys: ticker, direction, exit_reason,
                   pnl_pct, pnl_dollars

        Returns:
            TTS-friendly string
        """
        pnl_word = "profit" if trade["pnl_dollars"] >= 0 else "loss"

        reason_map = {
            "target": "target hit",
            "stop_loss": "stop loss",
            "breakeven": "break even stop",
            "trailing_stop": "trailing stop",
            "eod_close": "end of day",
            "settlement": "settlement",
            "direction_change": "direction change",
            "manual": "manually closed",
            "price_target": "price target hit",
            "price_stop": "price stop loss",
            "price_breakeven": "price break even stop",
            # EMA exit reasons (dynamically generated as lost_5m{period}ema)
            "lost_5m8ema": "lost the 5 minute 8 E M A",
            "lost_5m21ema": "lost the 5 minute 21 E M A",
            "lost_ema": "lost the E M A",
        }
        reason_text = reason_map.get(trade["exit_reason"], trade["exit_reason"])

        # Fallback for any EMA exit reason not in map (e.g., lost_5m13ema)
        if reason_text == trade["exit_reason"] and trade["exit_reason"].startswith("lost_"):
            if "ema" in trade["exit_reason"].lower():
                reason_text = "lost the 5 minute E M A"

        ticker = trade.get("ticker", "futures")
        direction = trade.get("direction", "")
        return (
            f"Closed {ticker} {direction}. "
            f"{reason_text}. "
            f"{abs(trade['pnl_pct']):.0f} percent {pnl_word}. "
            f"{abs(trade['pnl_dollars']):.0f} dollars."
        )
