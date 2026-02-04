"""
Alert Subscribers - Event-driven alert processing

Handles the flow: TradeAlertStoredEvent → qualification → TradeAlertQualifiedEvent → trade opening

AlertQualifierSubscriber:
    - Subscribes to TradeAlertStoredEvent
    - Fetches levels, zones, market conditions
    - Runs qualification pipeline
    - Publishes TradeAlertQualifiedEvent or TradeAlertDisqualifiedEvent

TradeOpeningSubscriber:
    - Subscribes to TradeAlertQualifiedEvent
    - Checks trading restrictions (enabled, market hours, max trades)
    - Calls TradeManagementService.open_trade() if all checks pass
"""

from datetime import datetime, time
from typing import Any, Callable, Optional, cast
from uuid import UUID

import pytz

from domain.types import QualificationConfigDict
from events import (
    EventBus,
    TradeAlertStoredEvent,
    TradeAlertQualifiedEvent,
    TradeAlertDisqualifiedEvent,
    get_event_bus,
)
from repositories.backtest_runs import BacktestRunRepository
from repositories.prices import PriceRepository
from schemas.trading_profiles import ExitSettings, PositionSettings, ProfileSettings
from services.data_availability import _build_usable_alert_pairs
from services.profile_config import ProfileValidationError
from utils.logger import log_debug, log_info, log_error, log_warning


class AlertQualifierSubscriber:
    """
    Qualifies trade alerts and publishes qualification results.

    Subscribes to: TradeAlertStoredEvent
    Publishes: TradeAlertQualifiedEvent or TradeAlertDisqualifiedEvent
    """

    def __init__(
        self,
        get_db_pool: Callable[..., Any],
        get_profile_config_service: Callable[..., Any],
        get_error_service: Optional[Callable[..., Any]] = None,
    ):
        """
        Initialize alert qualifier.

        Args:
            get_db_pool: Function returning database connection pool
            get_profile_config_service: Function returning ProfileConfigService instance
            get_error_service: Function returning ErrorService instance for error reporting
        """
        self.get_db_pool = get_db_pool
        self.get_profile_config_service = get_profile_config_service
        self.get_error_service = get_error_service

    def _create_qualifier(self, settings: ProfileSettings, system_config: dict[str, Any]):
        """
        Create a fresh qualifier instance with current config.

        Args:
            settings: Validated ProfileSettings from profile
            system_config: System config (contains timezone)
        """
        from services.trading._qualification import TradeAlertQualifier

        tz = pytz.timezone(system_config.get("timezone", "America/Los_Angeles"))
        # Build the qualifier config dict from typed settings
        # Cast to QualificationConfigDict since model_dump() returns dict[str, Any]
        qualifier_config: QualificationConfigDict = cast(
            QualificationConfigDict,
            {
                "min_qualified_trade_alert_score": settings.qualification.min_qualified_trade_alert_score,
                "level_context": settings.qualification.level_context.model_dump(),
                "fvg": settings.qualification.fvg.model_dump(),
                "hard_rejections": settings.qualification.hard_rejections.model_dump(),
                "conditions": settings.qualification.conditions.model_dump(),
            },
        )
        return TradeAlertQualifier(qualifier_config, tz)

    async def handle(self, event: TradeAlertStoredEvent) -> dict:
        """
        Qualify a stored trade alert.

        1. Fetch levels, zones, market conditions from DB
        2. Run qualification pipeline
        3. Store confidence record
        4. Publish TradeAlertQualifiedEvent or TradeAlertDisqualifiedEvent

        Returns:
            Dict with qualification result for callers that need synchronous processing
            (e.g., backtester). Event bus ignores return value.
        """
        from repositories.alerts import AlertRepository
        from repositories.conditions import ConditionsRepository
        from repositories.levels import LevelRepository
        from repositories.zones import ZoneRepository

        db_pool = self.get_db_pool()
        if not db_pool:
            log_error("AlertQualifierSubscriber: No database pool available")
            return {
                "action": "error",
                "qualified_score": event.raw_score,
                "reason": "no_db_pool",
                "qualification_tags": [],
                "trade_alert_qualification_id": None,
            }

        # Get settings via ProfileConfigService - single source of truth
        # Use typed ProfileSettings, not legacy dict format
        settings: Optional[ProfileSettings] = None
        effective_backtest_run_id: Optional[UUID] = (
            None  # UUID of backtest run for qualification storage
        )

        profile_config_service = self.get_profile_config_service()
        if not profile_config_service:
            log_warning("AlertQualifierSubscriber: No profile config service available")
            return {
                "action": "error",
                "reason": "no_profile_config_service",
                "qualified_score": event.raw_score,
                "qualification_tags": [],
                "trade_alert_qualification_id": None,
            }

        if event.backtest_run_id:
            # Backtest mode: use frozen config_snapshot, validate via ProfileConfigService
            backtest_repo = BacktestRunRepository(db_pool)
            effective_backtest_run_id = (
                UUID(event.backtest_run_id)
                if isinstance(event.backtest_run_id, str)
                else event.backtest_run_id
            )
            backtest_run = await backtest_repo.get_by_id(effective_backtest_run_id)
            if not backtest_run:
                log_warning(f"Backtest run {event.backtest_run_id} not found")
                return {
                    "action": "error",
                    "reason": "backtest_run_not_found",
                    "qualified_score": event.raw_score,
                    "qualification_tags": [],
                    "trade_alert_qualification_id": None,
                }

            config_snapshot = backtest_run.get("config_snapshot")
            if not config_snapshot:
                log_warning(f"Backtest run {event.backtest_run_id} has no config_snapshot")
                return {
                    "action": "error",
                    "reason": "no_config_snapshot",
                    "qualified_score": event.raw_score,
                    "qualification_tags": [],
                    "trade_alert_qualification_id": None,
                }

            try:
                # Validate frozen snapshot to typed ProfileSettings
                settings = profile_config_service.validate_snapshot(config_snapshot)
                log_debug(f"Using config_snapshot for backtest {event.backtest_run_id}")
            except ProfileValidationError as e:
                log_warning(f"Invalid config_snapshot for backtest: {e}")
                return {
                    "action": "error",
                    "reason": str(e),
                    "qualified_score": event.raw_score,
                    "qualification_tags": [],
                    "trade_alert_qualification_id": None,
                }
        else:
            # Live mode: use active profile
            try:
                settings = await profile_config_service.get_profile_settings()
            except ProfileValidationError as e:
                log_warning(f"Failed to load active profile: {e}")
                return {
                    "action": "error",
                    "reason": str(e),
                    "qualified_score": event.raw_score,
                    "qualification_tags": [],
                    "trade_alert_qualification_id": None,
                }

        if not settings:
            log_warning("AlertQualifierSubscriber: No profile settings, cannot qualify")
            return {
                "action": "error",
                "reason": "no_profile_settings",
                "qualified_score": event.raw_score,
                "qualification_tags": [],
                "trade_alert_qualification_id": None,
            }

        # Create alert repository early - needed for both skip and qualification paths
        alert_repo = AlertRepository(db_pool)

        # =======================================================================
        # (SOURCE, TICKER) VALIDATION
        # Check if this alert's (source, ticker) matches the profile's configured
        # alert types. This is the SINGLE SOURCE OF TRUTH for alert eligibility -
        # both live and backtest paths go through here.
        # =======================================================================
        # Use typed settings directly - no need for additional validation
        position_ticker = settings.position.ticker
        usable_pairs = _build_usable_alert_pairs(settings, position_ticker)

        alert_pair = (event.source, event.ticker)
        log_debug(
            f"Source/ticker validation: alert={alert_pair}, usable={usable_pairs}, "
            f"alert_types={settings.qualification.alert_types}"
        )
        if alert_pair not in usable_pairs:
            reason = f"alert_source_ticker_not_configured: {event.source}/{event.ticker}"
            log_info(
                f"Skipping alert {event.alert_id}: {alert_pair} "
                f"not in profile's configured pairs: {usable_pairs}"
            )
            # Store disqualification record so it appears in the UI with skip reason
            alert_id = UUID(event.alert_id) if isinstance(event.alert_id, str) else event.alert_id
            backtest_run_uuid = (
                UUID(effective_backtest_run_id)
                if isinstance(effective_backtest_run_id, str)
                else effective_backtest_run_id
            )
            qual_id = await alert_repo.store_early_disqualification(
                alert_id, event.raw_score, reason, backtest_run_uuid
            )
            await self._publish_disqualified(
                event,
                qualified_score=0,
                reason=reason,
                result=None,
            )
            return {
                "action": "disqualified",
                "qualified_score": 0,
                "reason": reason,
                "qualification_tags": [],
                "trade_alert_qualification_id": str(qual_id),
            }

        try:
            ticker = event.ticker
            raw_score = event.raw_score
            current_price = event.price or 0.0

            # Skip qualification for alerts without confidence (informational)
            if raw_score <= 0:
                log_debug(f"Skipping qualification for informational alert: {event.alert_id}")
                # Still publish qualified event (with same confidence) for downstream
                await self._publish_qualified(event, raw_score, [], None)
                return {
                    "action": "qualified",
                    "qualified_score": raw_score,
                    "qualification_tags": [],
                    "trade_alert_qualification_id": None,
                }

            # Get context data - use time_context if provided (backtesting)
            market_conditions: Optional[dict[str, Any]] = None
            if event.time_context:
                levels = event.time_context.get_levels(ticker)
                fvg_zones = event.time_context.get_active_zones(ticker)
                market_conditions = event.time_context.get_market_conditions(ticker)
            else:
                # Live mode - query database via repositories
                level_repo = LevelRepository(db_pool)
                zone_repo = ZoneRepository(db_pool)
                conditions_repo = ConditionsRepository(db_pool)
                levels = await level_repo.get_levels_as_dict(ticker)
                zones = await zone_repo.get_current_zones(ticker)
                fvg_zones = [dict(z) for z in zones]
                conditions_row = await conditions_repo.get_latest(ticker)
                market_conditions = dict(conditions_row) if conditions_row else None

            # Create fresh qualifier with current settings (no caching)
            qualifier = self._create_qualifier(settings, profile_config_service.system_config)
            result = qualifier.process(
                alert={
                    "direction": event.direction,
                    "raw_score": raw_score,
                    "price": current_price,
                },
                levels=levels,
                current_price=current_price,
                fvg_zones=fvg_zones,
                market_conditions=market_conditions,
                level_ticker=ticker,
            )

            # Store confidence record and capture the ID
            alert_id = UUID(event.alert_id) if isinstance(event.alert_id, str) else event.alert_id
            trade_alert_qualification_id = await alert_repo.store_confidence(
                alert_id, raw_score, result, backtest_run_id=effective_backtest_run_id
            )

            qualified_score = result.qualified_score
            qualification_tags = result.tags

            log_info(
                f"Alert qualified: {raw_score} → {qualified_score}, tags: {qualification_tags}"
            )

            # Check if qualification resulted in skip (hard rejection)
            if result.action == "skip":
                await self._publish_disqualified(event, qualified_score, result.skip_reason, result)
                return {
                    "action": "disqualified",
                    "qualified_score": qualified_score,
                    "reason": result.skip_reason,
                    "qualification_tags": qualification_tags,
                    "trade_alert_qualification_id": str(trade_alert_qualification_id)
                    if trade_alert_qualification_id
                    else None,
                }
            else:
                await self._publish_qualified(
                    event,
                    qualified_score,
                    qualification_tags,
                    result,
                    trade_alert_qualification_id,
                )
                return {
                    "action": "qualified",
                    "qualified_score": qualified_score,
                    "qualification_tags": qualification_tags,
                    "trade_alert_qualification_id": str(trade_alert_qualification_id)
                    if trade_alert_qualification_id
                    else None,
                }

        except Exception as e:  # noqa: BLE001 - event handler boundary
            # Report error via centralized ErrorService (logs, persists, notifies)
            error_service = self.get_error_service() if self.get_error_service is not None else None
            if error_service:
                from services.error_service import ErrorSeverity

                await error_service.report_error(
                    exception=e,
                    context="alert_qualification",
                    severity=ErrorSeverity.ERROR,
                    notify_user=True,
                    error_code="ALERT_QUALIFICATION_FAILED",
                    details={"alert_id": str(event.alert_id), "ticker": event.ticker},
                )
            else:
                log_error(f"Error qualifying alert {event.alert_id}: {e}")

            # Publish disqualified on error
            await self._publish_disqualified(
                event, event.raw_score, f"qualification_error: {e}", None
            )
            return {
                "action": "error",
                "qualified_score": event.raw_score,
                "reason": f"qualification_error: {e}",
                "qualification_tags": [],
                "trade_alert_qualification_id": None,
            }

    async def _publish_qualified(
        self,
        event: TradeAlertStoredEvent,
        qualified_score: int,
        tags: list[str],
        result: Any,
        trade_alert_qualification_id: Optional[UUID] = None,
    ) -> None:
        """Publish TradeAlertQualifiedEvent."""
        await get_event_bus().publish(
            "TradeAlertQualifiedEvent",
            TradeAlertQualifiedEvent(
                alert_id=event.alert_id,
                ticker=event.ticker,
                source=event.source,
                message=event.message,
                direction=event.direction,
                raw_score=event.raw_score,
                qualified_score=qualified_score,
                price=event.price,
                icons=event.icons,
                timestamp=datetime.now(pytz.UTC),
                trade_alert_qualification_id=str(trade_alert_qualification_id)
                if trade_alert_qualification_id
                else None,
                qualification_details=result.to_dict() if result else None,
                qualification_tags=tags,
                trade_opened=False,  # Not yet - TradeOpeningSubscriber handles this
                trade_id=None,
                # Propagate backtest context
                time_context=event.time_context,
                backtest_run_id=event.backtest_run_id,
            ),
        )

    async def _publish_disqualified(
        self,
        event: TradeAlertStoredEvent,
        qualified_score: int,
        reason: str,
        result,
    ) -> None:
        """Publish TradeAlertDisqualifiedEvent."""
        await get_event_bus().publish(
            "TradeAlertDisqualifiedEvent",
            TradeAlertDisqualifiedEvent(
                alert_id=event.alert_id,
                ticker=event.ticker,
                source=event.source,
                message=event.message,
                direction=event.direction,
                raw_score=event.raw_score,
                qualified_score=qualified_score,
                price=event.price,
                icons=event.icons,
                timestamp=datetime.now(pytz.UTC),
                disqualification_reason=reason,
                qualification_details=result.to_dict() if result else None,
                # Propagate backtest context
                time_context=event.time_context,
                backtest_run_id=event.backtest_run_id,
            ),
        )


class TradeOpeningSubscriber:
    """
    Opens trades from qualified alerts.

    Subscribes to: TradeAlertQualifiedEvent
    Publishes: (none - TradeManagementService publishes TradeOpenedEvent)

    Checks:
    - Trading enabled
    - Market hours for ticker
    - Allowed tickers
    - Minimum confidence threshold
    - Max open trades
    - Past last entry time (requires confirmation)
    """

    def __init__(
        self,
        get_trading_engine: Callable[..., Any],
        get_profile_config_service: Callable[..., Any],
        get_db_pool: Callable[..., Any],
        get_error_service: Optional[Callable[..., Any]] = None,
    ):
        """
        Initialize trade opening subscriber.

        Args:
            get_trading_engine: Function returning trading engine (TradeService/TradeManagementService)
            get_profile_config_service: Function returning ProfileConfigService instance
            get_db_pool: Function returning database connection pool
            get_error_service: Function returning ErrorService instance for error reporting
        """
        self.get_trading_engine = get_trading_engine
        self.get_profile_config_service = get_profile_config_service
        self.get_db_pool = get_db_pool
        self.get_error_service = get_error_service

    async def handle(
        self,
        event: TradeAlertQualifiedEvent,
        skip_late_entry_check: bool = False,
        time_context: Any = None,
        account_name: Optional[str] = None,
        backtest_run_id: Optional[str] = None,
        position_config: Optional[PositionSettings] = None,
    ) -> dict[str, Any]:
        """
        Decide whether to open a trade from a qualified alert.

        1. Check trading restrictions
        2. Call TradeManagementService.open_trade() if all checks pass

        Args:
            event: Qualified trade alert event
            skip_late_entry_check: If True, skip the past-last-entry-time check
                                   (used for backtesting where confirmations don't apply)
            time_context: For backtesting - provides time context
            account_name: Account to use (e.g., "Backtest")
            backtest_run_id: ID of backtest run if applicable
            position_config: Position settings (ticker, quantity) - validated Pydantic model

        Returns:
            Dict with trade result for callers that need synchronous processing
            (e.g., backtester). Event bus ignores return value.
        """
        from repositories.alerts import AlertRepository
        from repositories.trades import TradeRepository
        from utils.instruments import is_market_hours_for_ticker
        from events import TradeConfirmationRequiredEvent

        trading_engine = self.get_trading_engine()
        if not trading_engine:
            log_debug("TradeOpeningSubscriber: No trading engine available")
            return {
                "action": "skip",
                "reason": "no_trading_engine",
                "trade": None,
            }

        db_pool = self.get_db_pool()
        alert_repo = AlertRepository(db_pool) if db_pool else None
        trade_repo = TradeRepository(db_pool) if db_pool else None

        # Get settings - from backtest_runs table if backtest_run_id present, otherwise active profile
        # Prefer event's backtest_run_id, fall back to parameter (legacy support during transition)
        effective_backtest_run_id = event.backtest_run_id or backtest_run_id
        effective_time_context = event.time_context or time_context

        profile_config_service = self.get_profile_config_service()
        if not profile_config_service:
            log_warning("TradeOpeningSubscriber: No profile config service")
            return {
                "action": "error",
                "reason": "no_profile_config_service",
                "trade": None,
            }

        # Use typed ProfileSettings, not legacy dict format
        settings: Optional[ProfileSettings] = None

        if effective_backtest_run_id:
            # Backtest mode: look up and validate config from backtest_runs table
            backtest_repo = BacktestRunRepository(db_pool)
            run_id = (
                UUID(effective_backtest_run_id)
                if isinstance(effective_backtest_run_id, str)
                else effective_backtest_run_id
            )
            backtest_run = await backtest_repo.get_by_id(run_id)
            if backtest_run and backtest_run.get("config_snapshot"):
                try:
                    # Validate to typed ProfileSettings
                    settings = profile_config_service.validate_snapshot(
                        backtest_run["config_snapshot"]
                    )
                    log_debug(
                        f"Using validated settings from backtest run {effective_backtest_run_id}"
                    )
                except ProfileValidationError as e:
                    log_warning(
                        f"Invalid config_snapshot for backtest {effective_backtest_run_id}: {e}"
                    )
                    return {
                        "action": "error",
                        "reason": f"invalid_config_snapshot: {e}",
                        "trade": None,
                    }
            else:
                log_warning(
                    f"Backtest run {effective_backtest_run_id} not found or has no config_snapshot"
                )
                return {
                    "action": "error",
                    "reason": "backtest_run_not_found",
                    "trade": None,
                }
        else:
            # Live mode: use active profile (validates automatically)
            try:
                settings = await profile_config_service.get_profile_settings()
            except ProfileValidationError as e:
                log_warning(f"Invalid active profile: {e}")
                return {
                    "action": "error",
                    "reason": f"invalid_profile: {e}",
                    "trade": None,
                }

        # Get system config for timezone, allowed_tickers, last_entry_time
        system_config = profile_config_service.system_config

        ticker = event.ticker
        qualified_score = event.qualified_score
        alert_id = UUID(event.alert_id) if isinstance(event.alert_id, str) else event.alert_id

        # Backtest mode: skip late entry check and use time_context for time-based checks
        is_backtest = bool(effective_backtest_run_id)
        effective_skip_late_entry = skip_late_entry_check or is_backtest

        async def set_skip_reason(reason: str):
            """Helper to set skip reason in DB."""
            if alert_repo:
                try:
                    backtest_uuid = (
                        UUID(effective_backtest_run_id) if effective_backtest_run_id else None
                    )
                    await alert_repo.set_trade_skip_reason(
                        alert_id, reason, backtest_run_id=backtest_uuid
                    )
                except Exception as e:  # noqa: BLE001 - DB failure (non-critical)
                    log_warning(f"Failed to set skip reason: {e}")

        # Check market hours (ticker-aware: futures have extended hours)
        # For backtesting, use time_context.current_time; for live, use now
        timezone = system_config.get("timezone", "America/Los_Angeles")
        tz = pytz.timezone(timezone)
        if effective_time_context and effective_time_context.current_time:
            check_time = effective_time_context.current_time
        else:
            check_time = datetime.now(tz)

        if not is_market_hours_for_ticker(ticker, check_time, timezone):
            log_debug(f"Outside market hours for {ticker}, skipping alert {event.alert_id}")
            await set_skip_reason("outside_market_hours")
            return {
                "action": "skip",
                "reason": "outside_market_hours",
                "trade": None,
            }

        # Check allowed tickers (from system config)
        allowed = system_config.get("allowed_tickers", [])
        if allowed and ticker not in allowed:
            log_debug(f"Ticker {ticker} not in allowed list, skipping alert {event.alert_id}")
            await set_skip_reason(f"ticker_{ticker}_not_allowed")
            return {
                "action": "skip",
                "reason": f"ticker_{ticker}_not_allowed",
                "trade": None,
            }

        # Check minimum score threshold (typed access)
        min_score = settings.qualification.min_qualified_trade_alert_score
        if qualified_score < min_score:
            log_debug(
                f"Score {qualified_score} below minimum {min_score}, "
                f"skipping alert {event.alert_id}"
            )
            await set_skip_reason(f"score_below_minimum_{min_score}")
            return {
                "action": "skip",
                "reason": f"score_below_minimum_{min_score}",
                "trade": None,
            }

        # Check max open trades (typed access)
        if trade_repo:
            open_trades = await trade_repo.get_open_trades_by_ticker(None, True)
            max_trades = settings.management.max_open_trades
            if len(open_trades) >= max_trades:
                log_debug(f"Max trades ({max_trades}) reached, skipping alert {event.alert_id}")
                await set_skip_reason(f"max_trades_{max_trades}_reached")
                return {
                    "action": "skip",
                    "reason": f"max_trades_{max_trades}_reached",
                    "trade": None,
                }

        # Check require_approval_always setting (skip for backtesting)
        if not effective_skip_late_entry and db_pool:
            from repositories.system_settings import SystemSettingsRepository

            settings_repo = SystemSettingsRepository(db_pool)
            require_approval = await settings_repo.get_bool(
                "require_approval_always", default=False
            )
            if require_approval:
                log_info(f"Require approval enabled, alert {event.alert_id} requires confirmation")
                await get_event_bus().publish(
                    "TradeConfirmationRequiredEvent",
                    TradeConfirmationRequiredEvent(
                        alert_id=str(alert_id),
                        alert={
                            "ticker": ticker,
                            "source": event.source,
                            "message": event.message,
                            "direction": event.direction,
                            "raw_score": event.raw_score,
                            "price": event.price,
                            "icons": event.icons,
                        },
                        qualified_score=qualified_score,
                        qualification_tags=event.qualification_tags or [],
                        reason="require_approval_enabled",
                        timestamp=datetime.now(pytz.UTC),
                    ),
                )
                return {
                    "action": "skip",
                    "reason": "require_approval_enabled",
                    "trade": None,
                }

        # Check past last entry time (skip for backtesting)
        if not effective_skip_late_entry:
            last_entry_str = system_config.get("last_entry_time", "12:30")
            parts = last_entry_str.split(":")
            last_entry_time = time(int(parts[0]), int(parts[1]))
            current_time = check_time.time()

            if current_time >= last_entry_time:
                log_info(f"Past last entry time, alert {event.alert_id} requires confirmation")
                # Publish confirmation required event
                await get_event_bus().publish(
                    "TradeConfirmationRequiredEvent",
                    TradeConfirmationRequiredEvent(
                        alert_id=str(alert_id),
                        alert={
                            "ticker": ticker,
                            "source": event.source,
                            "message": event.message,
                            "direction": event.direction,
                            "raw_score": event.raw_score,
                            "price": event.price,
                            "icons": event.icons,
                        },
                        qualified_score=qualified_score,
                        qualification_tags=event.qualification_tags or [],
                        reason="past_last_entry_time",
                        timestamp=datetime.now(pytz.UTC),
                    ),
                )
                return {
                    "action": "skip",
                    "reason": "past_last_entry_time",
                    "trade": None,
                }

        # Check MAC price movement (only for MAC alerts)
        # If price has moved against the intended direction since the cross, block the trade
        if event.source == "MAC":
            alert_price = event.price
            # Get current price: from time_context (backtest) or database (live)
            if effective_time_context:
                current_price = effective_time_context.get_price(ticker)
            elif db_pool:
                price_repo = PriceRepository(db_pool)
                current_price = await price_repo.get_ticker_price(ticker)
            else:
                current_price = None

            if current_price is not None and alert_price is not None:
                direction = event.direction.lower() if event.direction else ""
                # Bearish (Death Cross): block if price >= alert price (didn't drop)
                # Bullish (Golden Cross): block if price <= alert price (didn't rise)
                if direction == "bearish" and current_price >= alert_price:
                    reason = f"mac_price_moved_up_bearish:{alert_price:.2f}->{current_price:.2f}"
                    log_info(
                        f"MAC alert {event.alert_id} blocked: bearish but price moved up "
                        f"({alert_price:.2f} -> {current_price:.2f})"
                    )
                    await set_skip_reason(reason)
                    return {
                        "action": "skip",
                        "reason": reason,
                        "trade": None,
                    }
                elif direction == "bullish" and current_price <= alert_price:
                    reason = f"mac_price_moved_down_bullish:{alert_price:.2f}->{current_price:.2f}"
                    log_info(
                        f"MAC alert {event.alert_id} blocked: bullish but price moved down "
                        f"({alert_price:.2f} -> {current_price:.2f})"
                    )
                    await set_skip_reason(reason)
                    return {
                        "action": "skip",
                        "reason": reason,
                        "trade": None,
                    }

        # All checks passed - open the trade
        try:
            alert_data = {
                "ticker": ticker,
                "source": event.source,
                "message": event.message,
                "direction": event.direction,
                "raw_score": event.raw_score,
                "price": event.price,
                "icons": event.icons,
            }

            # Parse trade_alert_qualification_id from event
            trade_alert_qualification_id = (
                UUID(event.trade_alert_qualification_id)
                if event.trade_alert_qualification_id
                else None
            )

            # Reconstruct qualification_result from event.qualification_details
            # This is needed for logging the qualification summary in trade logs
            qualification_result = None
            if event.qualification_details:
                from services.trading._qualification import TradeAlertQualificationResult

                qd = event.qualification_details
                qualification_result = TradeAlertQualificationResult(
                    action=qd.get("action", "trade"),
                    qualified_score=qd.get("qualified_score", event.qualified_score),
                    raw_score=qd.get("raw_score", event.raw_score),
                    stop_loss_pct=qd.get("stop_loss_pct", 0),
                    profit_target_pct=qd.get("profit_target_pct", 0),
                    tags=qd.get("tags", []),
                    skip_reason=qd.get("skip_reason"),
                    nearest_support=qd.get("nearest_support"),
                    nearest_resistance=qd.get("nearest_resistance"),
                    confluence_count=qd.get("confluence_count", 0),
                    directional_bias=qd.get("directional_bias"),
                )

            # Call open_trade_from_qualified_alert - skips re-qualification
            # since AlertQualifierSubscriber already did it
            # For backtesting, use "Backtest" account and derive configs from typed settings
            effective_account = account_name or ("Backtest" if is_backtest else None)
            effective_position_config = position_config
            effective_exit_settings: ExitSettings | None = None
            if is_backtest and settings:
                # Extract configs from typed settings (from backtest config_snapshot)
                if effective_position_config is None:
                    effective_position_config = settings.position
                # Use typed exit_settings - this is the FIX for the missing target price bug
                # Previously used config.get("management", {}).get("exit_settings") which returned None
                # because _to_legacy_config() put exit_settings at top level, not under "management"
                effective_exit_settings = settings.management.exit_settings
            result = await trading_engine.open_trade_from_qualified_alert(
                alert_id=alert_id,
                alert=alert_data,
                trade_alert_qualification_id=trade_alert_qualification_id,
                qualification_tags=event.qualification_tags,
                qualification_result=qualification_result,
                account_name=effective_account,
                time_context=effective_time_context,
                backtest_run_id=effective_backtest_run_id,
                position_config=effective_position_config,
                exit_settings_config=effective_exit_settings,
            )

            if result.get("action") == "opened":
                log_info(f"Trade opened from alert {event.alert_id}: {result.get('trade_id')}")
            elif result.get("action") == "approval_required":
                log_info(
                    f"Pending order created from alert {event.alert_id}: {result.get('trade_id')}"
                )
            else:
                log_debug(f"Trade not opened for alert {event.alert_id}: {result.get('reason')}")

            return {
                "action": result.get("action", "opened"),
                "reason": result.get("reason"),
                "trade": result.get("trade"),
            }

        except Exception as e:  # noqa: BLE001 - event handler boundary
            # Report error via centralized ErrorService (logs, persists, notifies)
            error_service = self.get_error_service() if self.get_error_service is not None else None
            if error_service:
                from services.error_service import ErrorSeverity

                await error_service.report_error(
                    exception=e,
                    context="trade_opening",
                    severity=ErrorSeverity.ERROR,
                    notify_user=True,
                    error_code="TRADE_OPEN_FAILED",
                    details={"alert_id": str(event.alert_id), "ticker": event.ticker},
                )
            else:
                log_error(f"Error opening trade from alert {event.alert_id}: {e}")

            await set_skip_reason(f"trade_open_error: {e}")
            return {
                "action": "error",
                "reason": f"trade_open_error: {e}",
                "trade": None,
            }


def register_alert_subscribers(
    event_bus: EventBus,
    get_db_pool: Callable[..., Any],
    get_profile_config_service: Callable[..., Any],
    get_trading_engine: Optional[Callable[..., Any]] = None,
    get_error_service: Optional[Callable[..., Any]] = None,
) -> None:
    """
    Register alert-related subscribers.

    Args:
        event_bus: EventBus instance
        get_db_pool: Function returning database connection pool
        get_profile_config_service: Function returning ProfileConfigService instance
        get_trading_engine: Function returning trading engine
        get_error_service: Function returning ErrorService instance for error reporting
    """
    # Alert qualifier - qualifies stored alerts
    qualifier = AlertQualifierSubscriber(
        get_db_pool=get_db_pool,
        get_profile_config_service=get_profile_config_service,
        get_error_service=get_error_service,
    )
    event_bus.subscribe("TradeAlertStoredEvent", qualifier.handle)

    # Trade opener - opens trades from qualified alerts
    if get_trading_engine is not None:
        opener = TradeOpeningSubscriber(
            get_trading_engine=get_trading_engine,
            get_profile_config_service=get_profile_config_service,
            get_db_pool=get_db_pool,
            get_error_service=get_error_service,
        )
        event_bus.subscribe("TradeAlertQualifiedEvent", opener.handle)

    log_info("Alert subscribers registered")
