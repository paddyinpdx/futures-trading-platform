"""
Event Subscribers

Handlers that subscribe to events from the EventBus.
Event names ALWAYS match the class name exactly.

Subscribers:
- PriceUpdatedEvent: WebSocket broadcast, trade monitoring, positions snapshot
- Trade lifecycle events: WebSocket broadcast, TTS announcements
- TradeAlertQualifiedEvent/TradeAlertDisqualifiedEvent: Frontend notifications
- MarketConditionsChangedEvent: Dashboard updates
- ProfileConfigChangedEvent: Config reload, TTS
- GapDetectedEvent, ErrorRaisedEvent, TradeConfirmationRequiredEvent: Frontend notifications

Usage:
    from events import get_event_bus
    from subscribers import register_subscribers

    register_subscribers(
        event_bus=get_event_bus(),
        get_trading_engine=get_trading_engine,
        get_kokoro_tts=get_kokoro_tts,
        get_error_service=get_error_service,
    )
"""

import asyncio
from typing import TYPE_CHECKING, Callable

from services.positions_service import PositionsService
from utils.broadcaster import send_to_frontend, should_suppress_broadcast
from events import (
    ErrorRaisedEvent,
    EventBus,
    GapDetectedEvent,
    MarketConditionsChangedEvent,
    PriceUpdatedEvent,
    ProfileConfigChangedEvent,
    TradeAlertDisqualifiedEvent,
    TradeAlertQualifiedEvent,
    TradeAlertStoredEvent,
    TradeClosedEvent,
    TradeConfirmationRequiredEvent,
    TradeOpenedEvent,
    TradePendingEvent,
    TradeTriggeredEvent,
    TradeSettingsChangedEvent,
)
from utils.instruments import is_market_hours_for_ticker
from utils.logger import log_debug, log_error, log_info
from utils.speech import process_and_broadcast_alert, select_icons, select_voice
from utils.transformers import serialize_for_json
from utils.tts_formatters import format_trade_close_for_tts, format_trade_open_for_tts

if TYPE_CHECKING:
    pass


# =============================================================================
# Shared Helpers
# =============================================================================


async def broadcast_positions_snapshot(
    get_db_pool: Callable,
    get_trading_engine: Callable,
) -> None:
    """
    Shared helper to broadcast positions snapshot to frontend.

    Used by multiple subscribers to ensure consistent behavior.
    Uses PositionsService.get_positions_snapshot() which automatically
    applies backtest run filtering for open trades.
    """
    if should_suppress_broadcast():
        return

    db_pool = get_db_pool() if get_db_pool else None
    trading_engine = get_trading_engine() if get_trading_engine else None

    if not db_pool or not trading_engine:
        return

    async def price_provider(ticker: str):
        if trading_engine and trading_engine.price_provider:
            return await trading_engine.price_provider.get_price(ticker)
        return None

    positions_service = PositionsService(
        db_pool=db_pool,
        price_provider=price_provider,
        tz=trading_engine.tz if trading_engine else None,
    )

    # get_positions_snapshot() fetches filtered open trades internally
    snapshot = await positions_service.get_positions_snapshot()
    await send_to_frontend("PositionsSnapshotEvent", snapshot)


# =============================================================================
# Price Event Subscribers
# =============================================================================


class PriceUpdatedSubscriber:
    """Broadcasts price updates to WebSocket clients."""

    def __init__(self, get_error_service: Callable = None):
        self.get_error_service = get_error_service

    async def handle(self, event: PriceUpdatedEvent) -> None:
        """Broadcast to WebSocket clients (skip during backtest)."""
        if event.time_context is not None:
            return

        if should_suppress_broadcast():
            return

        try:
            log_debug(f"Broadcasting price: {event.ticker} @ {event.price}")
            await send_to_frontend(
                "PriceUpdatedEvent",
                {
                    "ticker": event.ticker,
                    "price": event.price,
                    "timestamp": event.timestamp.isoformat(),
                },
            )
        except Exception as e:
            error_service = self.get_error_service() if self.get_error_service else None
            if error_service:
                await error_service.report_warning(
                    exception=e,
                    context="price_subscriber",
                    error_code="PRICE_BROADCAST_FAILED",
                    details={"ticker": event.ticker},
                )
            else:
                log_error(f"Failed to broadcast price update: {e}")


class TradeMonitoringSubscriber:
    """Checks trade exit conditions when prices update."""

    def __init__(
        self,
        get_trading_engine: Callable,
        get_kokoro_tts: Callable = None,
        get_error_service: Callable = None,
    ):
        self.get_trading_engine = get_trading_engine
        self.get_kokoro_tts = get_kokoro_tts
        self.get_error_service = get_error_service

    async def handle(self, event: PriceUpdatedEvent) -> None:
        """Check trades on price update (if market hours or backtesting)."""
        trading_engine = self.get_trading_engine() if self.get_trading_engine else None
        if not trading_engine:
            return

        is_backtest = event.time_context is not None

        # Only check during market hours for this ticker (skip check for backtests)
        if not is_backtest and not is_market_hours_for_ticker(event.ticker):
            return

        # Skip TTS during backtesting
        kokoro_tts = (
            None if is_backtest else (self.get_kokoro_tts() if self.get_kokoro_tts else None)
        )
        closed_trades = []

        try:
            # Trigger pending limit orders that hit their price
            await trading_engine.check_pending_trades(event.ticker, event.price)

            # Check simulation trades (price-based exit conditions)
            closed = await trading_engine.check_open_trades(
                event.ticker,
                event.price,
                time_context=event.time_context,
                account_name=event.account_name,
            )
            closed_trades.extend(closed or [])

            # Check live trades (broker order status) - skip during backtest
            if not is_backtest:
                live_closed = await trading_engine.check_live_trades(event.ticker)
                closed_trades.extend(live_closed)

            # Announce closed trades via TTS (skip during backtest)
            if closed_trades and not is_backtest:
                log_info(
                    f"Trade monitor: Price ${event.price:.2f} triggered {len(closed_trades)} exit(s)"
                )
                for trade in closed_trades:
                    msg = format_trade_close_for_tts(trade)
                    log_info(f"TTS: {msg}", "🔊")
                    if kokoro_tts:
                        icons = select_icons(msg)
                        voice = select_voice(msg)
                        asyncio.create_task(
                            process_and_broadcast_alert(kokoro_tts, msg, voice, icons)
                        )

        except Exception as e:
            error_service = self.get_error_service() if self.get_error_service else None
            if error_service:
                await error_service.report_critical(
                    exception=e,
                    context="trade_monitoring",
                    error_code="TRADE_MONITORING_FAILED",
                    details={"ticker": event.ticker, "price": event.price},
                )
            else:
                log_error(f"Error in trade monitoring: {e}")


class PositionsSnapshotSubscriber:
    """Broadcasts positions snapshot on price updates for live P&L display."""

    def __init__(
        self,
        get_db_pool: Callable,
        get_trading_engine: Callable,
        get_error_service: Callable = None,
    ):
        self.get_db_pool = get_db_pool
        self.get_trading_engine = get_trading_engine
        self.get_error_service = get_error_service

    async def handle(self, event: PriceUpdatedEvent) -> None:
        """Broadcast positions snapshot on price update (skip during backtest)."""
        if event.time_context is not None:
            return

        try:
            await broadcast_positions_snapshot(self.get_db_pool, self.get_trading_engine)
        except Exception as e:
            error_service = self.get_error_service() if self.get_error_service else None
            if error_service:
                await error_service.report_error(
                    exception=e,
                    context="positions_snapshot",
                    error_code="POSITIONS_BROADCAST_FAILED",
                    details={"ticker": event.ticker},
                )
            else:
                log_error(f"Failed to broadcast positions snapshot: {e}")


# =============================================================================
# Trade Lifecycle Event Subscribers
# =============================================================================


class TradePendingSubscriber:
    """Handles TradePendingEvent: WebSocket broadcast and TTS."""

    def __init__(
        self,
        get_db_pool: Callable = None,
        get_trading_engine: Callable = None,
        get_kokoro_tts: Callable = None,
        get_error_service: Callable = None,
    ):
        self.get_db_pool = get_db_pool
        self.get_trading_engine = get_trading_engine
        self.get_kokoro_tts = get_kokoro_tts
        self.get_error_service = get_error_service

    async def handle(self, event: TradePendingEvent) -> None:
        """Handle pending trade: broadcast and announce."""
        if event.time_context is not None:
            return

        kokoro_tts = self.get_kokoro_tts() if self.get_kokoro_tts else None

        try:
            if not should_suppress_broadcast():
                await send_to_frontend("TradePendingEvent", serialize_for_json(event.trade))
                await broadcast_positions_snapshot(self.get_db_pool, self.get_trading_engine)

            if kokoro_tts:
                trade = event.trade
                ticker = trade.get("ticker", "unknown")
                direction = trade.get("direction", "unknown")
                limit_price = trade.get("limit_price") or trade.get("entry_price", 0)
                msg = f"Pending {ticker} {direction} order at {float(limit_price):.2f}"
                voice = select_voice(msg)
                asyncio.create_task(process_and_broadcast_alert(kokoro_tts, msg, voice, "⏳"))
                log_info(f"TTS: {msg}", "⏳")

        except Exception as e:
            error_service = self.get_error_service() if self.get_error_service else None
            if error_service:
                await error_service.report_error(
                    exception=e,
                    context="trade_pending_subscriber",
                    error_code="TRADE_PENDING_FAILED",
                    details={"trade_id": str(event.trade.get("id", "unknown"))},
                )
            else:
                log_error(f"Error in TradePendingSubscriber: {e}")


class TradeTriggeredSubscriber:
    """Handles TradeTriggeredEvent: WebSocket broadcast and TTS."""

    def __init__(
        self,
        get_db_pool: Callable = None,
        get_kokoro_tts: Callable = None,
        get_error_service: Callable = None,
    ):
        self.get_db_pool = get_db_pool
        self.get_kokoro_tts = get_kokoro_tts
        self.get_error_service = get_error_service

    async def handle(self, event: TradeTriggeredEvent) -> None:
        """Handle triggered trade: broadcast and announce."""
        if event.time_context is not None:
            return

        db_pool = self.get_db_pool() if self.get_db_pool else None
        kokoro_tts = self.get_kokoro_tts() if self.get_kokoro_tts else None

        try:
            if not should_suppress_broadcast():
                await send_to_frontend("TradeTriggeredEvent", serialize_for_json(event.trade))

            if kokoro_tts and db_pool:
                msg = await format_trade_open_for_tts(event.trade, db_pool)
                voice = select_voice(msg)
                asyncio.create_task(process_and_broadcast_alert(kokoro_tts, msg, voice, "⚡"))
                log_info(f"TTS: Pending order triggered - {msg}", "⚡")

        except Exception as e:
            error_service = self.get_error_service() if self.get_error_service else None
            if error_service:
                await error_service.report_error(
                    exception=e,
                    context="trade_triggered_subscriber",
                    error_code="TRADE_TRIGGERED_FAILED",
                    details={"trade_id": str(event.trade.get("id", "unknown"))},
                )
            else:
                log_error(f"Error in TradeTriggeredSubscriber: {e}")


class TradeOpenedSubscriber:
    """Handles TradeOpenedEvent: WebSocket broadcast, positions snapshot, and TTS."""

    def __init__(
        self,
        get_db_pool: Callable = None,
        get_trading_engine: Callable = None,
        get_kokoro_tts: Callable = None,
        get_error_service: Callable = None,
    ):
        self.get_db_pool = get_db_pool
        self.get_trading_engine = get_trading_engine
        self.get_kokoro_tts = get_kokoro_tts
        self.get_error_service = get_error_service

    async def handle(self, event: TradeOpenedEvent) -> None:
        """Handle opened trade: broadcast, snapshot, and announce."""
        if event.time_context is not None:
            return

        db_pool = self.get_db_pool() if self.get_db_pool else None
        kokoro_tts = self.get_kokoro_tts() if self.get_kokoro_tts else None

        try:
            if not should_suppress_broadcast():
                await send_to_frontend("TradeOpenedEvent", serialize_for_json(event.trade))
                await broadcast_positions_snapshot(self.get_db_pool, self.get_trading_engine)

            if kokoro_tts and db_pool:
                msg = await format_trade_open_for_tts(event.trade, db_pool)
                voice = select_voice(msg)
                asyncio.create_task(process_and_broadcast_alert(kokoro_tts, msg, voice, "🎯"))
                log_info(f"TTS: Trade opened - {msg}", "🎯")

        except Exception as e:
            error_service = self.get_error_service() if self.get_error_service else None
            if error_service:
                await error_service.report_error(
                    exception=e,
                    context="trade_opened_subscriber",
                    error_code="TRADE_OPENED_FAILED",
                    details={"trade_id": str(event.trade.get("id", "unknown"))},
                )
            else:
                log_error(f"Error in TradeOpenedSubscriber: {e}")


class TradeClosedSubscriber:
    """Handles TradeClosedEvent: WebSocket broadcast, positions snapshot, and TTS."""

    def __init__(
        self,
        get_db_pool: Callable = None,
        get_trading_engine: Callable = None,
        get_kokoro_tts: Callable = None,
        get_error_service: Callable = None,
    ):
        self.get_db_pool = get_db_pool
        self.get_trading_engine = get_trading_engine
        self.get_kokoro_tts = get_kokoro_tts
        self.get_error_service = get_error_service

    async def handle(self, event: TradeClosedEvent) -> None:
        """Handle closed trade: broadcast, snapshot, and announce."""
        if event.time_context is not None:
            return

        kokoro_tts = self.get_kokoro_tts() if self.get_kokoro_tts else None

        try:
            if not should_suppress_broadcast():
                await send_to_frontend("TradeClosedEvent", serialize_for_json(event.trade))
                await broadcast_positions_snapshot(self.get_db_pool, self.get_trading_engine)

            if kokoro_tts:
                msg = format_trade_close_for_tts(event.trade)
                voice = select_voice(msg)
                icons = select_icons(msg)
                asyncio.create_task(process_and_broadcast_alert(kokoro_tts, msg, voice, icons))
                log_info(f"TTS: Trade closed - {msg}", icons)

        except Exception as e:
            error_service = self.get_error_service() if self.get_error_service else None
            if error_service:
                await error_service.report_error(
                    exception=e,
                    context="trade_closed_subscriber",
                    error_code="TRADE_CLOSED_FAILED",
                    details={"trade_id": str(event.trade.get("id", "unknown"))},
                )
            else:
                log_error(f"Error in TradeClosedSubscriber: {e}")


class TradeSettingsChangedSubscriber:
    """Handles TradeSettingsChangedEvent: WebSocket broadcast only (no TTS for settings changes)."""

    def __init__(self, get_error_service: Callable = None):
        self.get_error_service = get_error_service

    async def handle(self, event: TradeSettingsChangedEvent) -> None:
        """Handle trade update: broadcast only."""
        try:
            if not should_suppress_broadcast():
                await send_to_frontend("TradeSettingsChangedEvent", serialize_for_json(event.trade))
        except Exception as e:
            error_service = self.get_error_service() if self.get_error_service else None
            if error_service:
                await error_service.report_warning(
                    exception=e,
                    context="trade_settings_subscriber",
                    error_code="TRADE_SETTINGS_BROADCAST_FAILED",
                    details={"trade_id": str(event.trade.get("id", "unknown"))},
                )
            else:
                log_error(f"Error in TradeSettingsChangedSubscriber: {e}")


# =============================================================================
# Alert Event Subscribers
# =============================================================================


class TradeAlertQualifiedSubscriber:
    """Forwards qualified trade alert events to frontend."""

    def __init__(self, get_error_service: Callable = None):
        self.get_error_service = get_error_service

    async def handle(self, event: TradeAlertQualifiedEvent) -> None:
        """Send qualified alert notification to frontend."""
        if should_suppress_broadcast():
            return

        try:
            await send_to_frontend(
                "TradeAlertQualifiedEvent",
                {
                    "alert_id": event.alert_id,
                    "ticker": event.ticker,
                    "source": event.source,
                    "message": event.message,
                    "direction": event.direction,
                    "raw_confidence": event.raw_confidence,
                    "qualified_confidence": event.qualified_confidence,
                    "price": event.price,
                    "icons": event.icons,
                    "timestamp": event.timestamp.isoformat(),
                    "qualification_details": event.qualification_details,
                    "qualification_tags": event.qualification_tags,
                    "trade_opened": event.trade_opened,
                    "trade_id": event.trade_id,
                },
            )
        except Exception as e:
            error_service = self.get_error_service() if self.get_error_service else None
            if error_service:
                await error_service.report_error(
                    exception=e,
                    context="alert_qualified_subscriber",
                    error_code="ALERT_QUALIFIED_BROADCAST_FAILED",
                    details={"alert_id": event.alert_id},
                )
            else:
                log_error(f"Error broadcasting qualified alert: {e}")


class TradeAlertDisqualifiedSubscriber:
    """Forwards disqualified trade alert events to frontend."""

    def __init__(self, get_error_service: Callable = None):
        self.get_error_service = get_error_service

    async def handle(self, event: TradeAlertDisqualifiedEvent) -> None:
        """Send disqualified alert notification to frontend."""
        if should_suppress_broadcast():
            return

        try:
            await send_to_frontend(
                "TradeAlertDisqualifiedEvent",
                {
                    "alert_id": event.alert_id,
                    "ticker": event.ticker,
                    "source": event.source,
                    "message": event.message,
                    "direction": event.direction,
                    "raw_confidence": event.raw_confidence,
                    "qualified_confidence": event.qualified_confidence,
                    "price": event.price,
                    "icons": event.icons,
                    "timestamp": event.timestamp.isoformat(),
                    "disqualification_reason": event.disqualification_reason,
                    "qualification_details": event.qualification_details,
                },
            )
        except Exception as e:
            error_service = self.get_error_service() if self.get_error_service else None
            if error_service:
                await error_service.report_error(
                    exception=e,
                    context="alert_disqualified_subscriber",
                    error_code="ALERT_DISQUALIFIED_BROADCAST_FAILED",
                    details={"alert_id": event.alert_id},
                )
            else:
                log_error(f"Error broadcasting disqualified alert: {e}")


class TradeAlertTTSSubscriber:
    """Announces trade alerts via TTS when they are stored."""

    def __init__(self, get_kokoro_tts: Callable = None, get_error_service: Callable = None):
        self.get_kokoro_tts = get_kokoro_tts
        self.get_error_service = get_error_service

    async def handle(self, event: TradeAlertStoredEvent) -> None:
        """Announce trade alert via TTS (skip during backtest)."""
        # Skip TTS during backtesting
        if event.time_context is not None:
            return

        kokoro_tts = self.get_kokoro_tts() if self.get_kokoro_tts else None
        if not kokoro_tts:
            return

        try:
            message = event.message
            icons = event.icons or select_icons(message)
            voice = select_voice(message)

            log_info(f"Alert Received: {message}", icons)
            asyncio.create_task(process_and_broadcast_alert(kokoro_tts, message, voice, icons))

        except Exception as e:
            error_service = self.get_error_service() if self.get_error_service else None
            if error_service:
                await error_service.report_warning(
                    exception=e,
                    context="alert_tts_subscriber",
                    error_code="ALERT_TTS_FAILED",
                    details={"alert_id": event.alert_id},
                )
            else:
                log_error(f"Error in TradeAlertTTSSubscriber: {e}")


# =============================================================================
# Config Event Subscribers
# =============================================================================


class ProfileConfigChangedSubscriber:
    """Handles profile configuration changes: reload config and TTS announcements."""

    def __init__(
        self,
        get_profile_config_service: Callable = None,
        get_kokoro_tts: Callable = None,
        get_error_service: Callable = None,
    ):
        self.get_profile_config_service = get_profile_config_service
        self.get_kokoro_tts = get_kokoro_tts
        self.get_error_service = get_error_service

    async def handle(self, event: ProfileConfigChangedEvent) -> None:
        """Handle profile config changes: reload config and announce via TTS."""
        profile_config = (
            self.get_profile_config_service() if self.get_profile_config_service else None
        )
        kokoro_tts = self.get_kokoro_tts() if self.get_kokoro_tts else None

        try:
            if profile_config:
                # Validate new profile settings (no caching, so no need to "reload")
                await profile_config.get_profile_settings()
                log_info(f"Profile '{event.profile_name}' validated and now active")

            if kokoro_tts and event.reason == "activated":
                msg = f"Trading profile changed to {event.profile_name}"
                voice = select_voice(msg)
                asyncio.create_task(process_and_broadcast_alert(kokoro_tts, msg, voice, "⚙️"))
                log_info(f"TTS: {msg}", "⚙️")

        except Exception as e:
            error_service = self.get_error_service() if self.get_error_service else None
            if error_service:
                await error_service.report_warning(
                    exception=e,
                    context="profile_config_subscriber",
                    error_code="PROFILE_CONFIG_CHANGED_FAILED",
                    details={"profile_name": event.profile_name},
                )
            else:
                log_error(f"Error in ProfileConfigChangedSubscriber: {e}")


# =============================================================================
# Market Event Subscribers
# =============================================================================


class MarketConditionsChangedSubscriber:
    """Broadcasts market conditions updates to WebSocket clients."""

    def __init__(self, get_error_service: Callable = None):
        self.get_error_service = get_error_service

    async def handle(self, event: MarketConditionsChangedEvent) -> None:
        """Broadcast market conditions to dashboard."""
        if should_suppress_broadcast():
            return

        try:
            conditions_data = {
                **event.conditions,
                "timestamp": event.timestamp.isoformat(),
            }
            await send_to_frontend("MarketConditionsChangedEvent", conditions_data)
        except Exception as e:
            error_service = self.get_error_service() if self.get_error_service else None
            if error_service:
                await error_service.report_warning(
                    exception=e,
                    context="market_conditions_subscriber",
                    error_code="MARKET_CONDITIONS_BROADCAST_FAILED",
                    details={"ticker": event.ticker},
                )
            else:
                log_error(f"Error broadcasting market conditions: {e}")


class GapDetectedSubscriber:
    """Forwards gap detection events to frontend."""

    def __init__(self, get_error_service: Callable = None):
        self.get_error_service = get_error_service

    async def handle(self, event: GapDetectedEvent) -> None:
        """Send gap detection to frontend."""
        if should_suppress_broadcast():
            return

        try:
            await send_to_frontend(
                "GapDetectedEvent",
                {
                    "ticker": event.ticker,
                    "gap_type": event.gap_type,
                    "gap_size": event.gap_size,
                    "open_price": event.open_price,
                    "previous_close": event.previous_close,
                    "timestamp": event.timestamp.isoformat(),
                },
            )
        except Exception as e:
            error_service = self.get_error_service() if self.get_error_service else None
            if error_service:
                await error_service.report_warning(
                    exception=e,
                    context="gap_detected_subscriber",
                    error_code="GAP_DETECTED_BROADCAST_FAILED",
                    details={"ticker": event.ticker},
                )
            else:
                log_error(f"Error broadcasting gap detection: {e}")


# =============================================================================
# Error Event Subscribers
# =============================================================================


class ErrorRaisedSubscriber:
    """Forwards error events to frontend."""

    async def handle(self, event: ErrorRaisedEvent) -> None:
        """Send error notification to frontend."""
        if should_suppress_broadcast():
            return

        try:
            await send_to_frontend(
                "ErrorRaisedEvent",
                {
                    "message": event.message,
                    "timestamp": event.timestamp.isoformat(),
                    "context": event.context,
                    "severity": event.severity,
                    "error_code": event.error_code,
                    "details": event.details,
                    # Only include traceback for critical errors (for debugging UI)
                    "traceback": event.traceback if event.severity == "critical" else None,
                },
            )
        except Exception as e:
            log_error(f"Error broadcasting error event: {e}")


# =============================================================================
# Confirmation Event Subscribers
# =============================================================================


class TradeConfirmationRequiredSubscriber:
    """Forwards trade confirmation required events to frontend."""

    async def handle(self, event: TradeConfirmationRequiredEvent) -> None:
        """Send trade confirmation request to frontend."""
        if should_suppress_broadcast():
            return

        try:
            await send_to_frontend(
                "TradeConfirmationRequiredEvent",
                {
                    "alert_id": event.alert_id,
                    "alert": event.alert,
                    "qualified_confidence": event.qualified_confidence,
                    "qualification_tags": event.qualification_tags,
                    "reason": event.reason,
                    "timestamp": event.timestamp.isoformat(),
                },
            )
        except Exception as e:
            log_error(f"Error broadcasting trade confirmation required: {e}")


# =============================================================================
# Registration
# =============================================================================


def register_subscribers(
    event_bus: EventBus,
    get_trading_engine: Callable = None,
    get_db_pool: Callable = None,
    get_kokoro_tts: Callable = None,
    get_profile_config_service: Callable = None,
    get_error_service: Callable = None,
) -> None:
    """
    Register all event subscribers.

    Args:
        event_bus: EventBus instance to subscribe to
        get_trading_engine: Function returning trading engine (TradeService)
        get_db_pool: Function returning database connection pool
        get_kokoro_tts: Function returning TTS instance
        get_profile_config_service: Function returning ProfileConfigService
        get_error_service: Function returning ErrorService for centralized error reporting
    """
    # Price event subscribers
    price_updated = PriceUpdatedSubscriber(get_error_service=get_error_service)
    event_bus.subscribe("PriceUpdatedEvent", price_updated.handle)

    if get_trading_engine:
        monitoring = TradeMonitoringSubscriber(
            get_trading_engine=get_trading_engine,
            get_kokoro_tts=get_kokoro_tts,
            get_error_service=get_error_service,
        )
        event_bus.subscribe("PriceUpdatedEvent", monitoring.handle)

    if get_db_pool and get_trading_engine:
        positions_snapshot = PositionsSnapshotSubscriber(
            get_db_pool=get_db_pool,
            get_trading_engine=get_trading_engine,
            get_error_service=get_error_service,
        )
        event_bus.subscribe("PriceUpdatedEvent", positions_snapshot.handle)

    # Trade lifecycle event subscribers
    trade_pending = TradePendingSubscriber(
        get_db_pool=get_db_pool,
        get_trading_engine=get_trading_engine,
        get_kokoro_tts=get_kokoro_tts,
        get_error_service=get_error_service,
    )
    event_bus.subscribe("TradePendingEvent", trade_pending.handle)

    trade_triggered = TradeTriggeredSubscriber(
        get_db_pool=get_db_pool,
        get_kokoro_tts=get_kokoro_tts,
        get_error_service=get_error_service,
    )
    event_bus.subscribe("TradeTriggeredEvent", trade_triggered.handle)

    trade_opened = TradeOpenedSubscriber(
        get_db_pool=get_db_pool,
        get_trading_engine=get_trading_engine,
        get_kokoro_tts=get_kokoro_tts,
        get_error_service=get_error_service,
    )
    event_bus.subscribe("TradeOpenedEvent", trade_opened.handle)

    trade_closed = TradeClosedSubscriber(
        get_db_pool=get_db_pool,
        get_trading_engine=get_trading_engine,
        get_kokoro_tts=get_kokoro_tts,
        get_error_service=get_error_service,
    )
    event_bus.subscribe("TradeClosedEvent", trade_closed.handle)

    trade_updated = TradeSettingsChangedSubscriber(get_error_service=get_error_service)
    event_bus.subscribe("TradeSettingsChangedEvent", trade_updated.handle)

    # Alert event subscribers - TTS announcement
    if get_kokoro_tts:
        alert_tts = TradeAlertTTSSubscriber(
            get_kokoro_tts=get_kokoro_tts,
            get_error_service=get_error_service,
        )
        event_bus.subscribe("TradeAlertStoredEvent", alert_tts.handle)

    # Alert event subscribers - WebSocket broadcast
    alert_qualified = TradeAlertQualifiedSubscriber(get_error_service=get_error_service)
    event_bus.subscribe("TradeAlertQualifiedEvent", alert_qualified.handle)

    alert_disqualified = TradeAlertDisqualifiedSubscriber(get_error_service=get_error_service)
    event_bus.subscribe("TradeAlertDisqualifiedEvent", alert_disqualified.handle)

    # Config event subscribers
    profile_config = ProfileConfigChangedSubscriber(
        get_profile_config_service=get_profile_config_service,
        get_kokoro_tts=get_kokoro_tts,
        get_error_service=get_error_service,
    )
    event_bus.subscribe("ProfileConfigChangedEvent", profile_config.handle)

    # Market event subscribers
    market_conditions = MarketConditionsChangedSubscriber(get_error_service=get_error_service)
    event_bus.subscribe("MarketConditionsChangedEvent", market_conditions.handle)

    gap_detected = GapDetectedSubscriber(get_error_service=get_error_service)
    event_bus.subscribe("GapDetectedEvent", gap_detected.handle)

    # Error event subscribers
    error_raised = ErrorRaisedSubscriber()
    event_bus.subscribe("ErrorRaisedEvent", error_raised.handle)

    # Confirmation event subscribers
    confirmation_required = TradeConfirmationRequiredSubscriber()
    event_bus.subscribe("TradeConfirmationRequiredEvent", confirmation_required.handle)

    log_info(
        "Event subscribers registered: PriceUpdatedEvent, TradePendingEvent, "
        "TradeTriggeredEvent, TradeOpenedEvent, TradeClosedEvent, TradeSettingsChangedEvent, "
        "TradeAlertStoredEvent (TTS), TradeAlertQualifiedEvent, TradeAlertDisqualifiedEvent, "
        "ProfileConfigChangedEvent, MarketConditionsChangedEvent, GapDetectedEvent, "
        "ErrorRaisedEvent, TradeConfirmationRequiredEvent"
    )


# Backward compatibility alias
register_price_subscribers = register_subscribers
