"""
Trade Manager for Keryx

Manages simulated 0DTE option trades based on indicator alerts.
Handles trade entry, exit logic, P&L tracking, and daily reporting.

Now supports live Schwab data via options_service with simulator fallback.
"""

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from uuid import UUID

import asyncpg
import pytz

from core.pnl_calculator import calculate_pnl
from core.historical_time_context import HistoricalTimeContext
from core.exit_condition_checker import resolve_entry_relative_conditions
from options.types import OptionQuote
from repositories.alerts import AlertRepository
from repositories.trades import TradeRepository
from services.option_pricing import OptionPricingService
from services.profile_config import get_profile_config_service
from services.alert_processing import TradeAlertProcessingService
from services.trade_monitoring import TradeMonitoringService
from utils.instruments import get_contract_multiplier, get_instrument_type
from utils.logger import log_error, log_info, log_warning
from utils.price_provider import PriceProvider
from utils.transformers import build_quote_source_metadata


class TradeManager:
    """
    Manages simulated options trades.

    Flow:
    1. Signal arrives with confidence score
    2. If confidence >= threshold, open simulated trade
    3. Monitor price updates, check stop/target based on management mode
    4. Close trade when target/stop hit or at EOD
    5. Generate daily report

    Uses live Schwab data when available, falls back to simulator.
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
            schwab_clients: Dict of account_name -> SchwabClient instances
            price_provider: Provider for cached underlying prices (breaks circular import)
        """
        self.db = db_pool
        self.config = config
        self.tz = pytz.timezone(config.get("timezone", "America/Los_Angeles"))

        # Multi-account configuration
        from utils.config import TradingConfig

        self.trading_config = TradingConfig(config)

        # Schwab clients for live data and orders (one per account)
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

        # Initialize option pricing service
        self.pricing_service = OptionPricingService(db_pool, schwab_clients)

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

        restrictions = config_service.get_restrictions()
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

                # Get current price from cache
                current_price = None
                if self.price_provider:
                    current_price = self.price_provider.get_price(ticker)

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
    # Option Quote Helpers (delegated to OptionPricingService)
    # =========================================================================

    async def _get_historical_quote(
        self, underlying: Decimal, strike: Decimal, option_type: str, timestamp: datetime
    ) -> OptionQuote:
        """Delegate to pricing service."""
        return await self.pricing_service.get_historical_quote(
            underlying, strike, option_type, timestamp
        )

    async def _get_option_quote(
        self,
        underlying: Decimal,
        strike: Decimal,
        option_type: str,
        current_time: time,
        option_symbol: str = None,
        schwab_client=None,
        simulation_timestamp: datetime = None,
        skip_thetadata: bool = False,
    ) -> OptionQuote:
        """Delegate to pricing service."""
        return await self.pricing_service.get_option_quote(
            underlying,
            strike,
            option_type,
            current_time,
            option_symbol,
            schwab_client,
            simulation_timestamp,
            skip_thetadata,
        )

    async def _get_atm_quote(
        self,
        underlying: Decimal,
        direction: str,
        current_time: time,
        schwab_client=None,
        simulation_timestamp: datetime = None,
    ) -> tuple:
        """Delegate to pricing service."""
        return await self.pricing_service.get_atm_quote(
            underlying, direction, current_time, schwab_client, simulation_timestamp
        )

    def _calc_intrinsic(self, underlying, strike, option_type) -> Decimal:
        """Delegate to pricing service."""
        return self.pricing_service.calc_intrinsic(underlying, strike, option_type)

    def is_using_live_data(self) -> bool:
        """Delegate to pricing service."""
        return self.pricing_service.is_using_live_data()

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

    async def get_option_quote(
        self,
        underlying: Decimal,
        strike: Decimal,
        option_type: str,
        current_time: time = None,
        simulation_timestamp: datetime = None,
    ) -> dict:
        """
        Get option quote for pricing.

        Public wrapper around internal pricing service.

        Args:
            underlying: Underlying price
            strike: Strike price
            option_type: "call" or "put"
            current_time: Time of day (defaults to market_close for historical)
            simulation_timestamp: Historical timestamp for backtesting

        Returns:
            Dict with bid, ask, mid, intrinsic, time_value, etc.
        """
        if current_time is None:
            current_time = self.market_close

        quote = await self._get_option_quote(
            underlying=underlying,
            strike=strike,
            option_type=option_type,
            current_time=current_time,
            simulation_timestamp=simulation_timestamp,
        )
        return quote.to_dict() if quote else None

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
        entry_price_mode: str = "limit_spx",
        confidence_id: UUID = None,
        account_name: str = None,
        ticker: str = None,
        target_mode: str = None,
        spx_profit_target: float = None,
        spx_stop_loss: float = None,
        breakeven_mode: str = None,
        spx_breakeven_price: float = None,
        approval_required: bool = False,
        historical_context: HistoricalTimeContext = None,
    ) -> dict:
        """
        Create a pending limit order that will open when limit price is reached.

        Args:
            alert_id: Alert UUID
            alert: Alert data dict
            limit_price: SPX or option price to wait for
            entry_price_mode: 'limit_spx' or 'limit_option'
            confidence_id: UUID of confidence record
            account_name: Account to use
            ticker: Ticker symbol
            target_mode, spx_profit_target, etc: Trade parameters (same as open_trade)
            historical_context: HistoricalTimeContext for backtesting/simulation.
                               When provided, context.current_time is used for opened_at.
        """
        # Get position config from profile
        position_config = {"ticker": "SPX", "quantity": 1}
        config_service = get_profile_config_service()
        if config_service:
            position_config = config_service.get_position_settings()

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
        option_type = "call" if direction == "bullish" else "put"

        # Determine target_mode (default to option_pct)
        if target_mode is None:
            target_mode = "option_pct"

        # Determine breakeven_mode from config
        if breakeven_mode is None:
            be_config = self.config.get("breakeven", {})
            breakeven_mode = be_config.get("mode", "option_pct")

        # Extract timestamp from historical context if provided (for backtesting)
        simulation_timestamp = historical_context.current_time if historical_context else None

        # Create pending trade via repository
        trade = await self.trade_repo.create_pending_trade(
            {
                "trade_alert_qualification_id": confidence_id,
                "ticker": ticker,
                "direction": direction,
                "option_type": option_type,
                "entry_price": Decimal(str(limit_price)),
                "entry_price_mode": entry_price_mode,
                "limit_price": Decimal(str(limit_price)),
                "trading_account": account_name,
                "quantity": trade_quantity,
                "target_mode": target_mode,
                "breakeven_mode": breakeven_mode,
                "spx_profit_target": Decimal(str(spx_profit_target)) if spx_profit_target else None,
                "spx_stop_loss": Decimal(str(spx_stop_loss)) if spx_stop_loss else None,
                "spx_breakeven_price": Decimal(str(spx_breakeven_price))
                if spx_breakeven_price
                else None,
                "approval_required": approval_required,
                # For backtesting, use simulation_timestamp as opened_at
                "opened_at": simulation_timestamp,
            }
        )

        log_info(f"⏳ Created pending {direction} order for {ticker} at SPX ${limit_price}")

        return trade

    async def open_trade(
        self,
        alert_id: UUID,
        alert: dict,
        confidence_id: UUID = None,
        qualification_tags: list = None,
        account_name: str = None,
        ticker: str = None,
        # NEW PARAMETERS (for manual trades to override)
        target_mode: str = None,
        spx_profit_target: float = None,
        spx_stop_loss: float = None,
        breakeven_mode: str = None,
        spx_breakeven_price: float = None,
        historical_context: HistoricalTimeContext = None,
        backtest_run_id: str = None,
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
            target_mode: "spx_price" or "option_pct" (overrides config default)
            spx_profit_target: SPX profit target price (overrides config calculation)
            spx_stop_loss: SPX stop loss price (overrides config calculation)
            historical_context: HistoricalTimeContext for backtesting/simulation.
                               When provided, context.current_time is the authority
                               for all timestamps (opened_at, etc.)
            breakeven_mode: "spx_price" or "option_pct" (overrides config default)
            spx_breakeven_price: SPX breakeven price (overrides config calculation)
            backtest_run_id: UUID of the backtest run (for linking trades to runs)
        """
        # Extract timestamp from historical context if provided
        simulation_timestamp = historical_context.current_time if historical_context else None

        # Get position config from profile (ticker, quantity, instrument_type)
        position_config = {"ticker": "SPX", "quantity": 1, "instrument_type": "option"}
        config_service = get_profile_config_service()
        if config_service:
            position_config = config_service.get_position_settings()

        # Determine account (use active if not specified)
        # Special case: "Backtest" is a virtual account for simulation/backtesting
        is_backtest = account_name == "Backtest"

        if is_backtest:
            account = None
            schwab_client = None
        elif account_name is None:
            account = self.trading_config.get_active_account()
            account_name = account.name
            schwab_client = self.schwab_clients.get(account_name)
        else:
            account = self.trading_config.get_account(account_name)
            if not account:
                raise ValueError(f"Unknown account: {account_name}")
            if not account.enabled:
                raise ValueError(f"Account disabled: {account_name}")
            schwab_client = self.schwab_clients.get(account_name)

        ticker = self._resolve_ticker(ticker, position_config, account, alert)

        # Get quantity from position config
        trade_quantity = position_config.get("quantity", 1)

        direction = alert.get("direction", "bullish")
        entry_price = Decimal(str(alert["price"]))
        tags = ",".join(qualification_tags) if qualification_tags else ""
        current_time = self._current_time()

        # Determine instrument type (option, future, stock)
        instrument_type = get_instrument_type(ticker)
        contract_multiplier = get_contract_multiplier(ticker)

        # For options: get ATM quote with strike, Greeks, etc.
        # For futures/stocks: no option quote needed
        if instrument_type == "option":
            # Get ATM quote (returns tuple now)
            quote, option_symbol = await self._get_atm_quote(
                entry_price, direction, current_time, schwab_client, simulation_timestamp
            )
            trade_direction = direction  # bullish or bearish (market direction)
            option_type = "call" if direction == "bullish" else "put"
        else:
            # Futures/stocks: no option quote, use underlying price directly
            quote = None
            option_symbol = None
            trade_direction = direction  # bullish or bearish (market direction)
            option_type = None

        # Close opposite direction trades before opening new one
        open_trades = await self.get_open_trades(ticker)

        if instrument_type == "option":
            opposite_type = "put" if option_type == "call" else "call"
            for trade in open_trades:
                if trade.get("option_type") == opposite_type:
                    trade_client = self.schwab_clients.get(trade.get("trading_account"))
                    exit_quote = await self._get_option_quote(
                        entry_price,
                        trade["strike"],
                        trade["option_type"],
                        current_time,
                        trade.get("option_symbol"),
                        trade_client,
                        simulation_timestamp,
                    )
                    await self.close_trade(
                        trade["id"], entry_price, exit_quote, "direction_change", historical_context
                    )
                    log_info(
                        f"Closed {opposite_type} trade due to direction change to {option_type}"
                    )
        else:
            # For futures: close trades in opposite direction
            opposite_direction = "bearish" if direction == "bullish" else "bullish"
            for trade in open_trades:
                if trade.get("direction") in (
                    opposite_direction,
                    "short" if direction == "bullish" else "long",
                ):
                    await self.close_trade(
                        trade["id"], entry_price, None, "direction_change", historical_context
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

        # Determine target_mode (manual override or default to option_pct)
        if target_mode is None:
            target_mode = "option_pct"

        # Determine breakeven mode (manual override or config default)
        if breakeven_mode is None:
            be_config = self.config.get("breakeven", {})
            breakeven_mode = be_config.get("mode", "option_pct")

        # Calculate SPX breakeven price if in spx_price mode and not manually provided
        if breakeven_mode == "spx_price" and spx_breakeven_price is None:
            be_config = self.config.get("breakeven", {})
            if be_config.get("enabled"):
                trigger_offset = be_config.get("trigger_offset", 20)
                if direction == "bullish":
                    spx_breakeven_price = float(entry_price) + trigger_offset
                else:
                    spx_breakeven_price = float(entry_price) - trigger_offset

        # Place real order if live trading is enabled
        entry_order_id = None
        live = False

        # CRITICAL SAFETY CHECK: Demo/Backtest accounts NEVER place real orders
        # Also: Futures cannot place orders (Schwab doesn't support)
        if is_backtest:
            can_place_orders = False
        elif instrument_type == "future":
            # Schwab doesn't support futures orders - always simulated
            can_place_orders = False
        elif account and account.is_demo():
            if self.live_trading:
                log_warning(
                    f"⚠️ SAFETY: Demo account '{account_name}' blocked from placing real orders"
                )
            can_place_orders = False
        else:
            can_place_orders = self.live_trading and schwab_client and option_symbol

        if can_place_orders:
            try:
                order_result = schwab_client.place_option_order(
                    option_symbol=option_symbol, direction="BUY", quantity=trade_quantity
                )
                entry_order_id = order_result.order_id
                live = True
                log_info(
                    f"🔴 LIVE ORDER PLACED: {option_symbol} x{trade_quantity} on {account_name}, "
                    f"Order ID: {entry_order_id}"
                )
            except Exception as e:
                log_error(f"Failed to place live order: {e}")
                log_info("Falling back to simulated trade")

        # Determine price source: 'backtest' for simulation, 'live' if we have schwab_client, else 'simulated'
        if is_backtest:
            price_source = "backtest"
        elif schwab_client and option_symbol:
            price_source = "live"
        else:
            price_source = "simulated"

        # For simulated/backtest OPTIONS trades, calculate IV and Gamma if missing
        # Futures don't have Greeks
        if (
            instrument_type == "option"
            and price_source in ("simulated", "backtest")
            and quote
            and (
                not hasattr(quote, "iv")
                or not hasattr(quote, "gamma")
                or quote.iv is None
                or quote.gamma is None
            )
        ):
            from core.greeks_calculator import calculate_greeks_for_simulation

            iv, gamma = calculate_greeks_for_simulation(
                underlying_price=float(entry_price),
                strike=float(quote.strike),
                option_price=float(quote.price),
                option_type=option_type,
                minutes_to_expiry=150,  # Typical 2.5 hours for intraday entry
            )
            if iv is not None and gamma is not None:
                quote.iv = iv
                quote.gamma = gamma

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

        # Get exit_settings from direction-specific profile (long/short)
        # Falls back to base profile if direction profile has no exit_settings
        exit_settings_json = None
        config_service = get_profile_config_service()
        if config_service:
            profile_exit_settings = config_service.get_exit_settings_for_direction(direction)
            if profile_exit_settings:
                from schemas.trading_profiles import ExitSettings

                # Parse and resolve entry-relative conditions
                exit_settings_obj = ExitSettings(**profile_exit_settings)
                resolved_exit_settings = resolve_entry_relative_conditions(
                    exit_settings_obj,
                    float(entry_price),
                    ticker,
                )
                exit_settings_json = resolved_exit_settings.model_dump(exclude_none=True)

        # Determine if this is a manual trade (no confidence_id means manually opened)
        is_manual = confidence_id is None

        # Build trade data dict
        import json as json_module

        trade_data = {
            "ticker": ticker,
            "trading_account": account_name,
            "direction": trade_direction,
            "entry_price": entry_price,
            # Instrument type fields
            "instrument_type": instrument_type,
            "contract_multiplier": contract_multiplier,
            "quantity": trade_quantity,
            "trade_alert_qualification_id": confidence_id,
            "manual": is_manual,
            # Option-specific fields (None for futures/stocks)
            "option_type": option_type,
            "strike": quote.strike if quote else None,
            "entry_option_price": quote.price if quote else None,
            "entry_delta": quote.delta if quote else None,
            "entry_time_value": quote.extrinsic if quote else None,
            "entry_iv": (quote.iv if hasattr(quote, "iv") else None) if quote else None,
            "entry_gamma": (quote.gamma if hasattr(quote, "gamma") else None) if quote else None,
            "profit_target_pct": profit_target_pct,
            "stop_loss_pct": stop_loss_pct,
            "management_mode": None,  # Deprecated - settings come from profile
            "option_symbol": option_symbol,
            "entry_order_id": entry_order_id,
            "live": live,
            "tags": tags,
            "price_source": price_source,
            "config_snapshot": config_json,
            "target_mode": target_mode,
            "spx_profit_target": Decimal(str(spx_profit_target))
            if spx_profit_target is not None
            else None,
            "spx_stop_loss": Decimal(str(spx_stop_loss)) if spx_stop_loss is not None else None,
            "breakeven_mode": breakeven_mode,
            "spx_breakeven_price": Decimal(str(spx_breakeven_price))
            if spx_breakeven_price is not None
            else None,
            # Quote source metadata for transparency (None for futures)
            "entry_quote_source": json_module.dumps(build_quote_source_metadata(quote))
            if quote
            else None,
            # For backtesting, use simulation_timestamp as opened_at
            "opened_at": simulation_timestamp,
            # Link to backtest run (for persistent backtest history)
            "backtest_run_id": backtest_run_id,
            # Condition-based exit settings (copied from profile at entry)
            "exit_settings": exit_settings_json,
        }

        # Create trade via repository
        # For backtest trades, use upsert to avoid duplicates when re-running backtests.
        # This ensures live trades (is_live=true) are never touched.
        if is_backtest:
            trade = await self.trade_repo.upsert_backtest_trade(trade_data)
        else:
            trade = await self.trade_repo.create_trade(trade_data)

        # NOTE: Previously marked alert as traded, but now "traded" status
        # is derived from existence of a trade via JOIN, not a stored column

        execution_mode = "LIVE" if live else "PAPER"

        # Build log message based on instrument type
        target_str = f"{profit_target_pct}%" if profit_target_pct else "runner"
        stop_str = f"{stop_loss_pct}%"

        if instrument_type == "option":
            log_info(
                f"[{execution_mode}] Opened trade: {option_type.upper()} {quote.strike} @ ${quote.price:.2f} "
                f"(underlying: {entry_price}, target: {target_str}, stop: {stop_str})"
            )
        else:
            # Futures/stocks: simpler log message
            log_info(
                f"[{execution_mode}] Opened {instrument_type} trade: {ticker} {direction} @ ${entry_price:.2f} "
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
                decision.exit_quote,
                decision.reason,
                historical_context,  # Pass through for backtest timestamp
            )
            closed.append(closed_trade)

            # Broadcast trade update for UI (suppressed during backtests at broadcast layer)
            from utils.broadcaster import broadcast_trade_update

            await broadcast_trade_update(closed_trade)

        # Broadcast position snapshot for real-time P&L updates (suppressed during backtests at broadcast layer)
        from utils.broadcaster import broadcast_positions_snapshot

        await broadcast_positions_snapshot(self.db, self)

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
                spx_profit_target=float(pending["spx_profit_target"])
                if pending.get("spx_profit_target")
                else None,
                spx_stop_loss=float(pending["spx_stop_loss"])
                if pending.get("spx_stop_loss")
                else None,
                breakeven_mode=pending.get("breakeven_mode"),
                spx_breakeven_price=float(pending["spx_breakeven_price"])
                if pending.get("spx_breakeven_price")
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
        exit_underlying: Decimal,
        exit_quote: OptionQuote,
        reason: str,
        historical_context: HistoricalTimeContext = None,
    ) -> dict:
        """Close an open trade (simulated or live).

        Supports both options (SPX, SPY) and direct instruments (futures like MES1, MNQ1).

        Args:
            trade_id: Trade UUID to close
            exit_underlying: Underlying price at exit
            exit_quote: Option quote at exit (None for futures/stocks)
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

        instrument_type = trade.get("instrument_type", "option")

        underlying_pnl = exit_underlying - trade["entry_price"]

        # Calculate P&L based on instrument type
        if instrument_type == "option" and exit_quote:
            # Options: P&L based on option price
            _, pnl_pct, pnl_dollars = calculate_pnl(
                trade["entry_option_price"], exit_quote.price, use_decimal=True
            )
            exit_option_price = exit_quote.price

            # For simulated trades, calculate IV and Gamma if missing
            price_source = trade.get("price_source", "schwab")
            if price_source == "simulated" and (
                not hasattr(exit_quote, "iv")
                or not hasattr(exit_quote, "gamma")
                or exit_quote.iv is None
                or exit_quote.gamma is None
            ):
                from core.greeks_calculator import calculate_greeks_for_simulation

                iv, gamma = calculate_greeks_for_simulation(
                    underlying_price=float(exit_underlying),
                    strike=float(trade["strike"]),
                    option_price=float(exit_quote.price),
                    option_type=trade["option_type"],
                    minutes_to_expiry=30,  # Assume minimal time remaining at exit
                )
                if iv is not None and gamma is not None:
                    exit_quote.iv = iv
                    exit_quote.gamma = gamma
        else:
            # Futures/stocks: P&L based on underlying price change
            entry_price = float(trade["entry_price"])
            exit_price = float(exit_underlying)
            direction = trade.get("direction", "bullish")
            contract_multiplier = trade.get("contract_multiplier", 1)
            quantity = trade.get("quantity", 1)

            # Calculate P&L based on direction
            if direction in ("bullish", "long"):
                raw_pnl = exit_price - entry_price
            else:
                raw_pnl = entry_price - exit_price

            pnl_pct = Decimal(str((raw_pnl / entry_price) * 100))
            pnl_dollars = Decimal(str(raw_pnl * contract_multiplier * quantity))
            exit_option_price = None

        # Get Schwab client for this trade's account
        trade_client = self.schwab_clients.get(trade.get("trading_account"))

        # Update max drawdown if final P&L is worse than previous drawdown
        current_drawdown = float(trade.get("max_drawdown_pct") or 0)
        final_pnl_pct = float(pnl_pct)

        # If final P&L is negative and worse than current drawdown, update it
        if final_pnl_pct < current_drawdown:
            max_drawdown_pct = final_pnl_pct
        else:
            max_drawdown_pct = current_drawdown

        # Place real exit order if this is a live OPTIONS trade
        # (Futures don't have live orders via Schwab)
        exit_order_id = None
        if (
            instrument_type == "option"
            and trade.get("live")
            and trade_client
            and trade.get("option_symbol")
        ):
            try:
                exit_quantity = trade.get("quantity", 1)
                order_result = trade_client.place_option_order(
                    option_symbol=trade["option_symbol"], direction="SELL", quantity=exit_quantity
                )
                exit_order_id = order_result.order_id
                log_info(
                    f"🔴 LIVE EXIT ORDER PLACED: {trade['option_symbol']} x{exit_quantity}, "
                    f"Order ID: {exit_order_id}"
                )
            except Exception as e:
                log_error(f"Failed to place live exit order: {e}")

        # Close trade via repository
        import json as json_module

        updated = await self.trade_repo.close_trade(
            trade_id,
            {
                "exit_price": exit_underlying,
                "exit_option_price": exit_option_price,
                "exit_iv": (exit_quote.iv if hasattr(exit_quote, "iv") else None)
                if exit_quote
                else None,
                "exit_gamma": (exit_quote.gamma if hasattr(exit_quote, "gamma") else None)
                if exit_quote
                else None,
                "exit_reason": reason,
                "underlying_pnl": underlying_pnl,
                "pnl_pct": pnl_pct,
                "pnl_dollars": pnl_dollars,
                "exit_order_id": exit_order_id,
                "max_drawdown_pct": Decimal(str(max_drawdown_pct)),
                # Quote source metadata for transparency (None for futures)
                "exit_quote_source": json_module.dumps(build_quote_source_metadata(exit_quote))
                if exit_quote
                else None,
                # For backtesting, use simulation_timestamp as closed_at
                "closed_at": simulation_timestamp,
            },
        )

        # Log message based on instrument type
        execution_mode = "LIVE" if trade.get("live") else "PAPER"

        if instrument_type == "option" and exit_quote:
            log_info(
                f"[{execution_mode}] Closed trade ({reason}): {trade['option_type'].upper()} {trade['strike']} "
                f"@ ${exit_quote.price:.2f} (P&L: {pnl_pct:+.1f}%, ${pnl_dollars:+.2f})",
                "💰" if pnl_pct > 0 else "📉",
            )
        else:
            log_info(
                f"[{execution_mode}] Closed {instrument_type} trade ({reason}): {trade['ticker']} "
                f"@ ${exit_underlying:.2f} (P&L: {pnl_pct:+.1f}%, ${pnl_dollars:+.2f})",
                "💰" if pnl_pct > 0 else "📉",
            )

        return dict(updated)

    async def close_all_eod(
        self, current_price: float, simulation_timestamp: datetime = None
    ) -> list:
        """
        Close all open trades at end of day using settlement.

        Args:
            current_price: Settlement price
            simulation_timestamp: Timestamp for historical simulation (if in simulation mode)
        """
        current_price = Decimal(str(current_price))
        expiry_time = self.market_close
        closed_trades = []

        open_trades = await self.trade_repo.get_all_open_trades()

        for trade in open_trades:
            instrument_type = trade.get("instrument_type", "option")

            if instrument_type == "future":
                # Futures: close using current ticker price, no option quote needed
                ticker = trade.get("ticker", "MES1")
                ticker_price = (
                    self.price_provider.get_price(ticker) if self.price_provider else None
                )
                if ticker_price:
                    exit_underlying = Decimal(str(ticker_price))
                else:
                    exit_underlying = current_price  # Fallback to SPX price
                exit_quote = None
            else:
                # Options: get settlement quote
                trade_client = self.schwab_clients.get(trade.get("trading_account"))
                exit_quote = await self._get_option_quote(
                    underlying=current_price,
                    strike=trade["strike"],
                    option_type=trade["option_type"],
                    current_time=expiry_time,
                    option_symbol=trade.get("option_symbol"),
                    schwab_client=trade_client,
                    simulation_timestamp=simulation_timestamp,
                )
                exit_underlying = current_price

            result = await self.close_trade(trade["id"], exit_underlying, exit_quote, "settlement")
            closed_trades.append(result)

        if closed_trades:
            log_info(f"Settlement: Closed {len(closed_trades)} positions at intrinsic value")

        return closed_trades

    async def close_risky_eod_positions(
        self, current_price: float, simulation_timestamp: datetime = None
    ) -> list:
        """
        Close positions near expiry that aren't sufficiently ITM.

        Args:
            current_price: Current underlying price
            simulation_timestamp: Timestamp for historical simulation (if in simulation mode)
        """
        risk_config = self.config.get("eod_risk_close", {})
        if not risk_config.get("enabled", False):
            return []

        minutes_before = risk_config.get("minutes_before_close", 1)
        risk_time = (
            datetime.combine(date.today(), self.market_close) - timedelta(minutes=minutes_before)
        ).time()

        current = self._current_time()
        if current < risk_time:
            return []

        current_price_dec = Decimal(str(current_price))
        min_itm = Decimal(str(risk_config.get("min_itm_points", 5.0)))
        closed = []

        open_trades = await self.get_open_trades()

        for trade in open_trades:
            # Skip non-options (futures don't have strikes/ITM concept)
            if trade.get("instrument_type") != "option":
                continue

            strike = trade["strike"]
            option_type = trade["option_type"]

            if option_type == "call":
                itm_amount = current_price_dec - strike
            else:
                itm_amount = strike - current_price_dec

            if itm_amount < min_itm:
                trade_client = self.schwab_clients.get(trade.get("trading_account"))
                exit_quote = await self._get_option_quote(
                    current_price_dec,
                    strike,
                    option_type,
                    current,
                    trade.get("option_symbol"),
                    trade_client,
                    simulation_timestamp,
                )

                result = await self.close_trade(
                    trade["id"], current_price_dec, exit_quote, "eod_risk"
                )
                closed.append(result)
                log_info(
                    f"Closed {option_type} {strike} for EOD risk management "
                    f"({itm_amount:.1f} pts ITM, need {min_itm})"
                )

        return closed

    # =========================================================================
    # =========================================================================
    # TTS Formatting
    # =========================================================================

    async def format_trade_open_for_tts(self, trade: dict) -> str:
        """
        Format trade open for TTS announcement.

        Args:
            trade: Trade dict with keys: option_type, strike, entry_option_price,
                   trade_alert_qualification_id
                   For futures: ticker, direction, entry_price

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

        # Branch on instrument type for TTS formatting
        instrument_type = trade.get("instrument_type", "option")
        if instrument_type == "future":
            ticker = trade.get("ticker", "futures")
            direction = trade.get("direction", "")
            entry_price = trade.get("entry_price", 0)
            return f"Opened {ticker} {direction} at {entry_price:.2f}. {confidence_text}"
        else:
            # Options formatting
            return (
                f"Opened {trade['option_type']} at {trade['strike']:.0f} strike "
                f"for {trade['entry_option_price']:.2f} dollars. "
                f"{confidence_text}"
            )

    def format_trade_close_for_tts(self, trade: dict) -> str:
        """
        Format trade close for TTS announcement.

        Args:
            trade: Trade dict with keys: option_type, strike, exit_reason,
                   pnl_pct, pnl_dollars
                   For futures: ticker, direction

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
            "eod_risk": "E O D risk close",
            "settlement": "settlement",
            "direction_change": "direction change",
            "manual": "manually closed",
            "spx_target": "S P X target hit",
            "spx_stop": "S P X stop loss",
            "spx_breakeven": "S P X break even stop",
            "option_price_target": "option price target",
            "option_price_stop": "option price stop",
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

        # Branch on instrument type for TTS formatting
        instrument_type = trade.get("instrument_type", "option")
        if instrument_type == "future":
            ticker = trade.get("ticker", "futures")
            direction = trade.get("direction", "")
            return (
                f"Closed {ticker} {direction}. "
                f"{reason_text}. "
                f"{abs(trade['pnl_pct']):.0f} percent {pnl_word}. "
                f"{abs(trade['pnl_dollars']):.0f} dollars."
            )
        else:
            # Options formatting (original)
            return (
                f"Closed {trade['option_type']} at {trade['strike']:.0f}. "
                f"{reason_text}. "
                f"{abs(trade['pnl_pct']):.0f} percent {pnl_word}. "
                f"{abs(trade['pnl_dollars']):.0f} dollars."
            )
