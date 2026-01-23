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
from typing import Callable
from uuid import UUID

import pytz

from events import (
    EventBus,
    TradeAlertStoredEvent,
    TradeAlertQualifiedEvent,
    TradeAlertDisqualifiedEvent,
    get_event_bus,
)
from utils.logger import log_debug, log_info, log_error, log_warning


class AlertQualifierSubscriber:
    """
    Qualifies trade alerts and publishes qualification results.

    Subscribes to: TradeAlertStoredEvent
    Publishes: TradeAlertQualifiedEvent or TradeAlertDisqualifiedEvent
    """

    def __init__(
        self,
        get_db_pool: Callable,
        get_profile_config_service: Callable,
    ):
        """
        Initialize alert qualifier.

        Args:
            get_db_pool: Function returning database connection pool
            get_profile_config_service: Function returning ProfileConfigService instance
        """
        self.get_db_pool = get_db_pool
        self.get_profile_config_service = get_profile_config_service

    def _create_qualifier(self, config: dict):
        """Create a fresh qualifier instance with current config."""
        from services.trading._qualification import TradeAlertQualifier

        tz = pytz.timezone(config.get("timezone", "America/Los_Angeles"))
        qualifier_config = config.get("trade_alert_qualification", {})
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
        from services.trading._qualification import (
            get_active_fvg_zones,
            get_latest_levels_async,
            get_latest_market_conditions,
        )

        db_pool = self.get_db_pool()
        if not db_pool:
            log_error("AlertQualifierSubscriber: No database pool available")
            return {
                "action": "error",
                "qualified_confidence": event.confidence,
                "reason": "no_db_pool",
                "qualification_tags": [],
                "trade_alert_qualification_id": None,
            }

        # Get fresh config from profile service (no caching - always current)
        profile_config_service = self.get_profile_config_service()
        if profile_config_service:
            config = await profile_config_service.get_config()
        else:
            log_warning("AlertQualifierSubscriber: No profile config service, using empty config")
            config = {}

        alert_repo = AlertRepository(db_pool)

        try:
            ticker = event.ticker
            raw_confidence = event.confidence
            current_price = event.price or 0.0

            # Skip qualification for alerts without confidence (informational)
            if raw_confidence <= 0:
                log_debug(f"Skipping qualification for informational alert: {event.alert_id}")
                # Still publish qualified event (with same confidence) for downstream
                await self._publish_qualified(event, raw_confidence, [], None)
                return {
                    "action": "qualified",
                    "qualified_confidence": raw_confidence,
                    "qualification_tags": [],
                    "trade_alert_qualification_id": None,
                }

            # Get context data - use time_context if provided (backtesting)
            if event.time_context:
                levels = event.time_context.get_levels(ticker)
                fvg_zones = event.time_context.get_active_zones(ticker)
                market_conditions = event.time_context.get_market_conditions(ticker)
            else:
                # Live mode - query database
                levels = await get_latest_levels_async(db_pool, ticker)
                fvg_zones = await get_active_fvg_zones(db_pool, ticker)
                market_conditions = await get_latest_market_conditions(db_pool, ticker)

            # Create fresh qualifier with current config (no caching)
            qualifier = self._create_qualifier(config)
            result = qualifier.process(
                alert={
                    "direction": event.direction,
                    "confidence": raw_confidence,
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
                alert_id, raw_confidence, result
            )

            qualified_confidence = result.confidence
            qualification_tags = result.tags

            log_info(
                f"Alert qualified: {raw_confidence} → {qualified_confidence}, "
                f"tags: {qualification_tags}"
            )

            # Check if qualification resulted in skip (hard rejection)
            if result.action == "skip":
                await self._publish_disqualified(
                    event, qualified_confidence, result.skip_reason, result
                )
                # Store skip reason
                await alert_repo.set_trade_skip_reason(alert_id, result.skip_reason)
                return {
                    "action": "disqualified",
                    "qualified_confidence": qualified_confidence,
                    "reason": result.skip_reason,
                    "qualification_tags": qualification_tags,
                    "trade_alert_qualification_id": str(trade_alert_qualification_id)
                    if trade_alert_qualification_id
                    else None,
                }
            else:
                await self._publish_qualified(
                    event,
                    qualified_confidence,
                    qualification_tags,
                    result,
                    trade_alert_qualification_id,
                )
                return {
                    "action": "qualified",
                    "qualified_confidence": qualified_confidence,
                    "qualification_tags": qualification_tags,
                    "trade_alert_qualification_id": str(trade_alert_qualification_id)
                    if trade_alert_qualification_id
                    else None,
                }

        except Exception as e:
            log_error(f"Error qualifying alert {event.alert_id}: {e}")
            # Publish disqualified on error
            await self._publish_disqualified(
                event, event.confidence, f"qualification_error: {e}", None
            )
            return {
                "action": "error",
                "qualified_confidence": event.confidence,
                "reason": f"qualification_error: {e}",
                "qualification_tags": [],
                "trade_alert_qualification_id": None,
            }

    async def _publish_qualified(
        self,
        event: TradeAlertStoredEvent,
        qualified_confidence: int,
        tags: list,
        result,
        trade_alert_qualification_id: UUID = None,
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
                raw_confidence=event.confidence,
                qualified_confidence=qualified_confidence,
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
            ),
        )

    async def _publish_disqualified(
        self,
        event: TradeAlertStoredEvent,
        qualified_confidence: int,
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
                raw_confidence=event.confidence,
                qualified_confidence=qualified_confidence,
                price=event.price,
                icons=event.icons,
                timestamp=datetime.now(pytz.UTC),
                disqualification_reason=reason,
                qualification_details=result.to_dict() if result else None,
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
        get_trading_engine: Callable,
        get_profile_config_service: Callable,
        get_db_pool: Callable,
    ):
        """
        Initialize trade opening subscriber.

        Args:
            get_trading_engine: Function returning trading engine (TradeService/TradeManagementService)
            get_profile_config_service: Function returning ProfileConfigService instance
            get_db_pool: Function returning database connection pool
        """
        self.get_trading_engine = get_trading_engine
        self.get_profile_config_service = get_profile_config_service
        self.get_db_pool = get_db_pool

    async def handle(
        self,
        event: TradeAlertQualifiedEvent,
        skip_late_entry_check: bool = False,
        time_context=None,
        account_name: str = None,
        backtest_run_id: str = None,
        position_config: dict = None,
    ) -> dict:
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
            position_config: Position configuration override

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

        # Get fresh config from profile service (no caching - always current)
        profile_config_service = self.get_profile_config_service()
        if profile_config_service:
            config = await profile_config_service.get_config()
        else:
            log_warning("TradeOpeningSubscriber: No profile config service, using empty config")
            config = {}

        db_pool = self.get_db_pool()
        alert_repo = AlertRepository(db_pool) if db_pool else None
        trade_repo = TradeRepository(db_pool) if db_pool else None

        ticker = event.ticker
        qualified_confidence = event.qualified_confidence
        alert_id = UUID(event.alert_id) if isinstance(event.alert_id, str) else event.alert_id

        async def set_skip_reason(reason: str):
            """Helper to set skip reason in DB."""
            if alert_repo:
                try:
                    await alert_repo.set_trade_skip_reason(alert_id, reason)
                except Exception as e:
                    log_warning(f"Failed to set skip reason: {e}")

        # Check market hours (ticker-aware: futures have extended hours)
        timezone = config.get("timezone", "America/Los_Angeles")
        tz = pytz.timezone(timezone)
        now = datetime.now(tz)

        if not is_market_hours_for_ticker(ticker, now, timezone):
            log_debug(f"Outside market hours for {ticker}, skipping alert {event.alert_id}")
            await set_skip_reason("outside_market_hours")
            return {
                "action": "skip",
                "reason": "outside_market_hours",
                "trade": None,
            }

        # Check allowed tickers
        allowed = config.get("allowed_tickers", [])
        if allowed and ticker not in allowed:
            log_debug(f"Ticker {ticker} not in allowed list, skipping alert {event.alert_id}")
            await set_skip_reason(f"ticker_{ticker}_not_allowed")
            return {
                "action": "skip",
                "reason": f"ticker_{ticker}_not_allowed",
                "trade": None,
            }

        # Check minimum confidence threshold
        min_confidence = config.get("trade_alert_qualification", {}).get("min_confidence", 0)
        if qualified_confidence < min_confidence:
            log_debug(
                f"Confidence {qualified_confidence} below minimum {min_confidence}, "
                f"skipping alert {event.alert_id}"
            )
            await set_skip_reason(f"confidence_below_minimum_{min_confidence}")
            return {
                "action": "skip",
                "reason": f"confidence_below_minimum_{min_confidence}",
                "trade": None,
            }

        # Check max open trades
        if trade_repo:
            open_trades = await trade_repo.get_open_trades_by_ticker(None, True)
            max_trades = config.get("max_open_trades", 1)
            if len(open_trades) >= max_trades:
                log_debug(f"Max trades ({max_trades}) reached, skipping alert {event.alert_id}")
                await set_skip_reason(f"max_trades_{max_trades}_reached")
                return {
                    "action": "skip",
                    "reason": f"max_trades_{max_trades}_reached",
                    "trade": None,
                }

        # Check past last entry time (skip for backtesting)
        if not skip_late_entry_check:
            last_entry_str = config.get("last_entry_time", "12:30")
            parts = last_entry_str.split(":")
            last_entry_time = time(int(parts[0]), int(parts[1]))
            current_time = now.time()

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
                            "confidence": event.raw_confidence,
                            "price": event.price,
                            "icons": event.icons,
                        },
                        qualified_confidence=qualified_confidence,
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

        # All checks passed - open the trade
        try:
            alert_data = {
                "ticker": ticker,
                "source": event.source,
                "message": event.message,
                "direction": event.direction,
                "confidence": event.raw_confidence,
                "price": event.price,
                "icons": event.icons,
            }

            # Parse trade_alert_qualification_id from event
            trade_alert_qualification_id = (
                UUID(event.trade_alert_qualification_id)
                if event.trade_alert_qualification_id
                else None
            )

            # Call open_trade_from_qualified_alert - skips re-qualification
            # since AlertQualifierSubscriber already did it
            result = await trading_engine.open_trade_from_qualified_alert(
                alert_id=alert_id,
                alert=alert_data,
                trade_alert_qualification_id=trade_alert_qualification_id,
                qualification_tags=event.qualification_tags,
                account_name=account_name,
                time_context=time_context,
                backtest_run_id=backtest_run_id,
                position_config=position_config,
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

        except Exception as e:
            log_error(f"Error opening trade from alert {event.alert_id}: {e}")
            await set_skip_reason(f"trade_open_error: {e}")
            return {
                "action": "error",
                "reason": f"trade_open_error: {e}",
                "trade": None,
            }


def register_alert_subscribers(
    event_bus: EventBus,
    get_db_pool: Callable,
    get_profile_config_service: Callable,
    get_trading_engine: Callable = None,
) -> None:
    """
    Register alert-related subscribers.

    Args:
        event_bus: EventBus instance
        get_db_pool: Function returning database connection pool
        get_profile_config_service: Function returning ProfileConfigService instance
        get_trading_engine: Function returning trading engine
    """
    # Alert qualifier - qualifies stored alerts
    qualifier = AlertQualifierSubscriber(
        get_db_pool=get_db_pool,
        get_profile_config_service=get_profile_config_service,
    )
    event_bus.subscribe("TradeAlertStoredEvent", qualifier.handle)

    # Trade opener - opens trades from qualified alerts
    if get_trading_engine:
        opener = TradeOpeningSubscriber(
            get_trading_engine=get_trading_engine,
            get_profile_config_service=get_profile_config_service,
            get_db_pool=get_db_pool,
        )
        event_bus.subscribe("TradeAlertQualifiedEvent", opener.handle)

    log_info("Alert subscribers registered")
