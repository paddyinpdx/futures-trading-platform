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
- GapDetectedEvent, TradeConfirmationRequiredEvent: Frontend notifications

Usage:
    from events import get_event_bus
    from subscribers import register_subscribers

    register_subscribers(
        event_bus=get_event_bus(),
        get_trading_engine=get_trading_engine,
        get_kokoro_tts=get_kokoro_tts,
    )
"""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING, Callable, Optional, cast

import asyncpg

from domain.types import JsonValue, TradeRow
from services.broadcaster import send_to_frontend, should_suppress_broadcast
from events import (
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
    TradeScaleOutEvent,
    TradeTriggeredEvent,
    TradeSettingsChangedEvent,
)
from utils.instruments import is_market_hours_for_ticker
from utils.logger import log_debug, log_error, log_info
from services.tts_service import process_and_broadcast_alert, select_icons, select_voice
from utils.transformers import serialize_for_json
from utils.tts_formatters import (
    format_scale_out_for_tts,
    format_trade_close_for_tts,
    format_trade_open_for_tts,
)

if TYPE_CHECKING:
    from kokoro_onnx import Kokoro

    from services.level_touch_detector import LevelTouchDetector
    from services.profile_config import ProfileConfigService
    from services.trading import TradeService


# =============================================================================
# Shared Helpers
# =============================================================================


async def broadcast_positions_pnl_update(
    get_trading_engine: Callable[[], TradeService | None],
    ticker: str = "unknown",
) -> None:
    """
    Broadcast lightweight P&L update to frontend.

    Per CLAUDE-decisions.md: REST authoritative, WebSocket incremental.
    Only sends frequently-changing fields (price, P&L). Frontend merges
    into existing state. Structure comes from REST API.
    """
    if should_suppress_broadcast():
        log_debug(f"[PNL_BROADCAST] Suppressed for ticker={ticker}")
        return

    trading_engine = get_trading_engine() if get_trading_engine is not None else None

    if not trading_engine:
        log_debug(f"[PNL_BROADCAST] No trading engine for ticker={ticker}")
        return

    pnl_update = await trading_engine.get_positions_pnl_update()
    open_count = len(pnl_update.get("open_positions", []))

    # Debug logging to trace P&L update issues (visible when LOG_LEVEL=DEBUG)
    if open_count > 0:
        log_debug(
            f"[PNL_BROADCAST] {ticker}: open={open_count}, "
            f"pnl=${pnl_update.get('summary', {}).get('total_pnl_dollars', 0):.2f}"
        )

    await send_to_frontend("PositionsSnapshotEvent", cast(dict[str, JsonValue], pnl_update))


# =============================================================================
# Price Event Subscribers
# =============================================================================


class PriceUpdatedSubscriber:
    """Broadcasts price updates to WebSocket clients."""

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
        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Failed to broadcast price update: {e}")


class TradeMonitoringSubscriber:
    """Checks trade exit conditions when prices update."""

    def __init__(
        self,
        get_trading_engine: Callable[[], TradeService | None],
        get_kokoro_tts: Optional[Callable[[], Kokoro | None]] = None,
        get_profile_config_service: Optional[Callable[[], ProfileConfigService | None]] = None,
    ):
        self.get_trading_engine = get_trading_engine
        self.get_kokoro_tts = get_kokoro_tts
        self.get_profile_config_service = get_profile_config_service

    async def handle(self, event: PriceUpdatedEvent) -> None:
        """Check trades on price update (if market hours or backtesting)."""
        trading_engine = self.get_trading_engine() if self.get_trading_engine is not None else None
        if not trading_engine:
            return

        is_backtest = event.time_context is not None

        # Resolve management flags from profile (live) or cached config (backtest)
        allow_opening_ext = False
        close_at_eod = True
        daily_loss_limit: float | None = None
        if is_backtest and event.backtest_run_id:
            from subscribers.alert_subscriber import get_cached_backtest_config

            cached = get_cached_backtest_config(str(event.backtest_run_id))
            if cached:
                allow_opening_ext = cached.management.allow_opening_trades_during_extended_hours
                close_at_eod = cached.management.close_trades_at_end_of_rth
                daily_loss_limit = cached.management.daily_loss_limit
        elif not is_backtest and self.get_profile_config_service:
            pcs = self.get_profile_config_service()
            if pcs:
                try:
                    mgmt = await pcs.get_management_settings()
                    if mgmt:
                        allow_opening_ext = mgmt.allow_opening_trades_during_extended_hours
                        close_at_eod = mgmt.close_trades_at_end_of_rth
                        daily_loss_limit = mgmt.daily_loss_limit
                except Exception:  # noqa: BLE001 - graceful fallback
                    pass

        # Only check during market hours for this ticker (skip check for backtests)
        # Need extended hours if opening trades in ext hours OR if trades carry over (no EOD close)
        if not is_backtest and not is_market_hours_for_ticker(
            event.ticker, allow_extended_hours=(allow_opening_ext or not close_at_eod)
        ):
            return

        # Skip TTS during backtesting
        kokoro_tts = (
            None
            if is_backtest
            else (self.get_kokoro_tts() if self.get_kokoro_tts is not None else None)
        )
        closed_trades: list[TradeRow] = []

        try:
            # Trigger pending limit orders that hit their price
            await trading_engine.check_pending_trades(
                event.ticker, event.price, time_context=event.time_context
            )

            # Check simulation trades (price-based exit conditions)
            backtest_run_uuid = None
            if event.backtest_run_id:
                from uuid import UUID

                backtest_run_uuid = (
                    UUID(event.backtest_run_id)
                    if isinstance(event.backtest_run_id, str)
                    else event.backtest_run_id
                )
            closed = await trading_engine.check_open_trades(
                event.ticker,
                event.price,
                time_context=event.time_context,
                account_name=event.account_name,
                close_trades_at_end_of_rth=close_at_eod,
                daily_loss_limit=daily_loss_limit,
                backtest_run_id=backtest_run_uuid,
            )
            closed_trades.extend(closed or [])

            # Check live trades (broker order status) - skip during backtest
            if not is_backtest:
                live_closed = await trading_engine.check_live_trades(event.ticker)
                closed_trades.extend(live_closed)

            # Announce closed trades via TTS (skip during backtest)
            # Log is handled by trade_service.py close_trade (canonical log point)
            if closed_trades and not is_backtest and kokoro_tts:
                for trade in closed_trades:
                    msg = format_trade_close_for_tts(trade)
                    icons = select_icons(msg)
                    voice = select_voice(msg)
                    asyncio.create_task(process_and_broadcast_alert(kokoro_tts, msg, voice, icons))

        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error in trade monitoring: {e}")


class PositionsSnapshotSubscriber:
    """Broadcasts lightweight P&L updates on price changes for live display.

    Throttled to max 1 broadcast per second to prevent WebSocket message flood
    (each broadcast involves ~9 DB queries and a full P&L recomputation).
    """

    def __init__(
        self,
        get_db_pool: Callable[[], asyncpg.Pool | None],
        get_trading_engine: Callable[[], TradeService | None],
    ):
        self.get_db_pool = get_db_pool
        self.get_trading_engine = get_trading_engine
        self._last_broadcast: float = 0.0
        self._min_interval: float = 1.0  # seconds

    async def handle(self, event: PriceUpdatedEvent) -> None:
        """Broadcast P&L update on price change (skip during backtest, throttled)."""
        if event.time_context is not None:
            return

        now = time.monotonic()
        if now - self._last_broadcast < self._min_interval:
            return
        self._last_broadcast = now

        try:
            # Use lightweight P&L update for periodic broadcasts
            # Full snapshots only sent on trade lifecycle events
            await broadcast_positions_pnl_update(self.get_trading_engine, ticker=event.ticker)
        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"[POSITIONS_SNAPSHOT] EXCEPTION for {event.ticker}: {type(e).__name__}: {e}")


# =============================================================================
# Trade Lifecycle Event Subscribers
# =============================================================================


class TradePendingSubscriber:
    """Handles TradePendingEvent: WebSocket broadcast and TTS."""

    def __init__(
        self,
        get_db_pool: Optional[Callable[[], asyncpg.Pool | None]] = None,
        get_trading_engine: Optional[Callable[[], TradeService | None]] = None,
        get_kokoro_tts: Optional[Callable[[], Kokoro | None]] = None,
    ):
        self.get_db_pool = get_db_pool
        self.get_trading_engine = get_trading_engine
        self.get_kokoro_tts = get_kokoro_tts

    async def handle(self, event: TradePendingEvent) -> None:
        """Handle pending trade: broadcast event (frontend fetches fresh data)."""
        if event.time_context is not None:
            return

        kokoro_tts = self.get_kokoro_tts() if self.get_kokoro_tts is not None else None

        try:
            if not should_suppress_broadcast():
                await send_to_frontend("TradePendingEvent", serialize_for_json(event.trade))
                # No snapshot - frontend calls fetchAll() on trade events (REST authoritative)

            # Log is handled by trade_service.py (canonical log point)
            if kokoro_tts:
                trade = event.trade
                ticker = trade.get("ticker", "unknown")
                direction = trade.get("direction", "unknown")
                limit_price = trade.get("limit_price") or trade.get("entry_price", 0)
                msg = f"Pending {ticker} {direction} order at {float(limit_price):.2f}"
                voice = select_voice(msg)
                asyncio.create_task(process_and_broadcast_alert(kokoro_tts, msg, voice, "⏳"))

        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error in TradePendingSubscriber: {e}")


class TradeTriggeredSubscriber:
    """Handles TradeTriggeredEvent: WebSocket broadcast and TTS."""

    def __init__(
        self,
        get_db_pool: Optional[Callable[[], asyncpg.Pool | None]] = None,
        get_kokoro_tts: Optional[Callable[[], Kokoro | None]] = None,
    ):
        self.get_db_pool = get_db_pool
        self.get_kokoro_tts = get_kokoro_tts

    async def handle(self, event: TradeTriggeredEvent) -> None:
        """Handle triggered trade: broadcast and announce."""
        if event.time_context is not None:
            return

        kokoro_tts = self.get_kokoro_tts() if self.get_kokoro_tts is not None else None

        try:
            if not should_suppress_broadcast():
                await send_to_frontend("TradeTriggeredEvent", serialize_for_json(event.trade))

            # Log is handled by trade_service.py (canonical log point)
            if kokoro_tts:
                msg = format_trade_open_for_tts(event.trade)
                voice = select_voice(msg)
                asyncio.create_task(process_and_broadcast_alert(kokoro_tts, msg, voice, "⚡"))

        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error in TradeTriggeredSubscriber: {e}")


class TradeOpenedSubscriber:
    """Handles TradeOpenedEvent: WebSocket broadcast and TTS."""

    def __init__(
        self,
        get_db_pool: Optional[Callable[[], asyncpg.Pool | None]] = None,
        get_trading_engine: Optional[Callable[[], TradeService | None]] = None,
        get_kokoro_tts: Optional[Callable[[], Kokoro | None]] = None,
    ):
        self.get_db_pool = get_db_pool
        self.get_trading_engine = get_trading_engine
        self.get_kokoro_tts = get_kokoro_tts

    async def handle(self, event: TradeOpenedEvent) -> None:
        """Handle opened trade: broadcast event (frontend fetches fresh data)."""
        if event.time_context is not None:
            return

        kokoro_tts = self.get_kokoro_tts() if self.get_kokoro_tts is not None else None

        try:
            if not should_suppress_broadcast():
                await send_to_frontend("TradeOpenedEvent", serialize_for_json(event.trade))
                # No snapshot - frontend calls fetchAll() on trade events (REST authoritative)

            # Log is handled by trade_service.py (canonical log point)
            if kokoro_tts:
                msg = format_trade_open_for_tts(event.trade)
                voice = select_voice(msg)
                asyncio.create_task(process_and_broadcast_alert(kokoro_tts, msg, voice, "🎯"))

        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error in TradeOpenedSubscriber: {e}")


class TradeClosedSubscriber:
    """Handles TradeClosedEvent: WebSocket broadcast and TTS."""

    def __init__(
        self,
        get_db_pool: Optional[Callable[[], asyncpg.Pool | None]] = None,
        get_trading_engine: Optional[Callable[[], TradeService | None]] = None,
        get_kokoro_tts: Optional[Callable[[], Kokoro | None]] = None,
    ):
        self.get_db_pool = get_db_pool
        self.get_trading_engine = get_trading_engine
        self.get_kokoro_tts = get_kokoro_tts

    async def handle(self, event: TradeClosedEvent) -> None:
        """Handle closed trade: broadcast event (frontend fetches fresh data)."""
        if event.time_context is not None:
            return

        kokoro_tts = self.get_kokoro_tts() if self.get_kokoro_tts is not None else None

        try:
            if not should_suppress_broadcast():
                await send_to_frontend("TradeClosedEvent", serialize_for_json(event.trade))
                # No snapshot - frontend calls fetchAll() on trade events (REST authoritative)

            # Log is handled by trade_service.py close_trade (canonical log point)
            if kokoro_tts:
                msg = format_trade_close_for_tts(event.trade)
                voice = select_voice(msg)
                icons = select_icons(msg)
                asyncio.create_task(process_and_broadcast_alert(kokoro_tts, msg, voice, icons))

        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error in TradeClosedSubscriber: {e}")


class TradeScaleOutSubscriber:
    """Handles TradeScaleOutEvent: WebSocket broadcast and TTS."""

    def __init__(
        self,
        get_trading_engine: Optional[Callable[[], TradeService | None]] = None,
        get_kokoro_tts: Optional[Callable[[], Kokoro | None]] = None,
    ):
        self.get_trading_engine = get_trading_engine
        self.get_kokoro_tts = get_kokoro_tts

    async def handle(self, event: TradeScaleOutEvent) -> None:
        """Handle scale-out: broadcast event (frontend fetches fresh data) and TTS."""
        if event.time_context is not None:
            return

        kokoro_tts = self.get_kokoro_tts() if self.get_kokoro_tts is not None else None

        try:
            if not should_suppress_broadcast():
                await send_to_frontend(
                    "TradeScaleOutEvent",
                    {
                        "trade_id": event.trade_id,
                        "ticker": event.ticker,
                        "direction": event.direction,
                        "quantity": event.quantity,
                        "remaining_quantity": event.remaining_quantity,
                        "exit_price": event.exit_price,
                        "exit_reason": event.exit_reason,
                        "pnl_points": event.pnl_points,
                        "pnl_dollars": event.pnl_dollars,
                        "timestamp": event.timestamp.isoformat(),
                    },
                )

            # Log is handled by trade_service.py partial_close_trade (canonical log point)
            if kokoro_tts:
                msg = format_scale_out_for_tts(
                    ticker=event.ticker,
                    direction=event.direction,
                    quantity=event.quantity,
                    remaining_quantity=event.remaining_quantity,
                    exit_reason=event.exit_reason,
                    pnl_points=event.pnl_points,
                    pnl_dollars=event.pnl_dollars,
                )
                voice = select_voice(msg)
                asyncio.create_task(process_and_broadcast_alert(kokoro_tts, msg, voice, "📤"))

        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error in TradeScaleOutSubscriber: {e}")


class TradeSettingsChangedSubscriber:
    """Handles TradeSettingsChangedEvent: WebSocket broadcast only (no TTS for settings changes)."""

    async def handle(self, event: TradeSettingsChangedEvent) -> None:
        """Handle trade update: broadcast only."""
        try:
            if not should_suppress_broadcast():
                await send_to_frontend("TradeSettingsChangedEvent", serialize_for_json(event.trade))
        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error in TradeSettingsChangedSubscriber: {e}")


# =============================================================================
# Alert Event Subscribers
# =============================================================================


class TradeAlertQualifiedSubscriber:
    """Forwards qualified trade alert events to frontend."""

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
                    "price": event.price,
                    "icons": event.icons,
                    "timestamp": event.timestamp.isoformat(),
                    "qualification_details": event.qualification_details,
                    "qualification_tags": cast(list[JsonValue], event.qualification_tags),
                    "trade_opened": event.trade_opened,
                    "trade_id": event.trade_id,
                },
            )
        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error broadcasting qualified alert: {e}")


class TradeAlertDisqualifiedSubscriber:
    """Forwards disqualified trade alert events to frontend."""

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
                    "price": event.price,
                    "icons": event.icons,
                    "timestamp": event.timestamp.isoformat(),
                    "disqualification_reason": event.disqualification_reason,
                    "qualification_details": event.qualification_details,
                },
            )
        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error broadcasting disqualified alert: {e}")


class TradeAlertTTSSubscriber:
    """Announces trade alerts via TTS when they are stored."""

    def __init__(
        self,
        get_kokoro_tts: Optional[Callable[[], Kokoro | None]] = None,
    ):
        self.get_kokoro_tts = get_kokoro_tts

    async def handle(self, event: TradeAlertStoredEvent) -> None:
        """Announce trade alert via TTS (skip during backtest)."""
        # Skip TTS during backtesting
        if event.time_context is not None:
            return

        kokoro_tts = self.get_kokoro_tts() if self.get_kokoro_tts is not None else None
        if not kokoro_tts:
            return

        try:
            message = event.message
            icons = event.icons or select_icons(message)
            voice = select_voice(message)

            log_info(f"Alert received: {message}")
            asyncio.create_task(process_and_broadcast_alert(kokoro_tts, message, voice, icons))

        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error in TradeAlertTTSSubscriber: {e}")


# =============================================================================
# Config Event Subscribers
# =============================================================================


class ProfileConfigChangedSubscriber:
    """Handles profile configuration changes: reload config and TTS announcements."""

    def __init__(
        self,
        get_profile_config_service: Optional[Callable[[], ProfileConfigService | None]] = None,
        get_kokoro_tts: Optional[Callable[[], Kokoro | None]] = None,
    ):
        self.get_profile_config_service = get_profile_config_service
        self.get_kokoro_tts = get_kokoro_tts

    async def handle(self, event: ProfileConfigChangedEvent) -> None:
        """Handle profile config changes: reload config and announce via TTS."""
        profile_config = (
            self.get_profile_config_service()
            if self.get_profile_config_service is not None
            else None
        )
        kokoro_tts = self.get_kokoro_tts() if self.get_kokoro_tts is not None else None

        try:
            if profile_config:
                # Validate new profile settings (no caching, so no need to "reload")
                await profile_config.get_profile_settings()
                log_info(f"Profile '{event.profile_name}' validated and now active")

            if kokoro_tts and event.reason == "activated":
                msg = f"Trading profile changed to {event.profile_name}"
                voice = select_voice(msg)
                asyncio.create_task(process_and_broadcast_alert(kokoro_tts, msg, voice, "⚙️"))
                log_info(f"Profile activated: {msg}")

        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error in ProfileConfigChangedSubscriber: {e}")


# =============================================================================
# Market Event Subscribers
# =============================================================================


class MarketConditionsChangedSubscriber:
    """Broadcasts market conditions updates to WebSocket clients."""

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
        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error broadcasting market conditions: {e}")


class GapDetectedSubscriber:
    """Forwards gap detection events to frontend."""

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
        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error broadcasting gap detection: {e}")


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
                    "qualification_tags": cast(list[JsonValue], event.qualification_tags),
                    "reason": event.reason,
                    "timestamp": event.timestamp.isoformat(),
                },
            )
        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error broadcasting trade confirmation required: {e}")


# =============================================================================
# Level Touch Subscriber
# =============================================================================


class LevelTouchSubscriber:
    """
    Detects level touches on price updates and generates internal trade alerts.

    This subscriber monitors price updates and checks if price has touched any
    key levels (PrevHigh, PrevLow, etc.) that qualify for the level reversal strategy.

    The generated alerts flow through the normal alert pipeline (qualification,
    trade decision). Exit behavior comes from the trading profile's settings.
    """

    def __init__(
        self,
        get_db_pool: Optional[Callable[[], asyncpg.Pool | None]] = None,
        get_profile_config_service: Optional[Callable[[], ProfileConfigService | None]] = None,
    ):
        self.get_db_pool = get_db_pool
        self.get_profile_config_service = get_profile_config_service
        # Lazy-loaded detector (needs config from profile)
        self._detector: Optional["LevelTouchDetector"] = None
        # Track if we've already logged "not enabled" to avoid spam
        self._logged_not_enabled = False

    async def handle(self, event: PriceUpdatedEvent) -> None:
        """Handle price update by checking for level touches."""
        # Skip during backtesting (backtester has its own level touch handling)
        if event.time_context is not None:
            return

        # Read allow_opening_trades_during_extended_hours from active profile
        allow_opening_ext = False
        if self.get_profile_config_service:
            pcs = self.get_profile_config_service()
            if pcs:
                try:
                    mgmt = await pcs.get_management_settings()
                    if mgmt:
                        allow_opening_ext = mgmt.allow_opening_trades_during_extended_hours
                except Exception:  # noqa: BLE001 - graceful fallback
                    pass

        # Only check during market hours
        if not is_market_hours_for_ticker(event.ticker, allow_extended_hours=allow_opening_ext):
            return

        # Get config from profile (lazy initialization)
        if self._detector is None:
            await self._init_detector(event.ticker)

        if self._detector is None:
            return  # Level touch detection not enabled

        try:
            await self._detector.handle_price_update(
                ticker=event.ticker,
                price=event.price,
                timestamp=event.timestamp,
                time_context=event.time_context,
            )
        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error in level touch detection: {e}")

    async def _init_detector(self, ticker: str) -> None:
        """Initialize the level touch detector from profile config."""
        from services.level_touch_detector import LevelTouchConfig, LevelTouchDetector

        db_pool = self.get_db_pool() if self.get_db_pool is not None else None
        if not db_pool:
            return

        # Get profile config service and fetch settings asynchronously
        profile_config_service = (
            self.get_profile_config_service()
            if self.get_profile_config_service is not None
            else None
        )
        if not profile_config_service:
            if not self._logged_not_enabled:
                log_debug("Level touch detection: no profile config service")
                self._logged_not_enabled = True
            return

        try:
            settings = await profile_config_service.get_profile_settings()
        except Exception as e:  # noqa: BLE001 - profile may not be configured
            if not self._logged_not_enabled:
                log_debug(f"Level touch detection: failed to get profile settings: {e}")
                self._logged_not_enabled = True
            return

        # Check if HLS is enabled in the profile
        alert_types = settings.qualification.alert_types
        if not alert_types.hls.enabled:
            if not self._logged_not_enabled:
                log_debug("Level touch detection not enabled in profile")
                self._logged_not_enabled = True
            return

        # Build config from profile's hls_strategy
        strategy = settings.hls_strategy
        config = LevelTouchConfig(
            enabled=True,
            levels=strategy.levels,
            min_travel_points=strategy.min_travel_points,
            touch_threshold_points=strategy.touch_threshold_points,
        )

        self._detector = LevelTouchDetector(
            db_pool=db_pool,
            ticker=ticker,
            config=config,
        )
        log_info(f"Level touch detector initialized for {ticker}")


# =============================================================================
# Registration
# =============================================================================


def register_subscribers(
    event_bus: EventBus,
    get_trading_engine: Optional[Callable[[], TradeService | None]] = None,
    get_db_pool: Optional[Callable[[], asyncpg.Pool | None]] = None,
    get_kokoro_tts: Optional[Callable[[], Kokoro | None]] = None,
    get_profile_config_service: Optional[Callable[[], ProfileConfigService | None]] = None,
) -> None:
    """
    Register all event subscribers.

    Args:
        event_bus: EventBus instance to subscribe to
        get_trading_engine: Function returning trading engine (TradeService)
        get_db_pool: Function returning database connection pool
        get_kokoro_tts: Function returning TTS instance
        get_profile_config_service: Function returning ProfileConfigService
    """
    # Price event subscribers
    price_updated = PriceUpdatedSubscriber()
    event_bus.subscribe("PriceUpdatedEvent", price_updated.handle)

    if get_trading_engine is not None:
        monitoring = TradeMonitoringSubscriber(
            get_trading_engine=get_trading_engine,
            get_kokoro_tts=get_kokoro_tts,
            get_profile_config_service=get_profile_config_service,
        )
        event_bus.subscribe("PriceUpdatedEvent", monitoring.handle)

    if get_db_pool and get_trading_engine:
        positions_snapshot = PositionsSnapshotSubscriber(
            get_db_pool=get_db_pool,
            get_trading_engine=get_trading_engine,
        )
        event_bus.subscribe("PriceUpdatedEvent", positions_snapshot.handle)

    # Level touch subscriber (internal alert generation for level reversal strategy)
    if get_db_pool and get_profile_config_service:
        level_touch = LevelTouchSubscriber(
            get_db_pool=get_db_pool,
            get_profile_config_service=get_profile_config_service,
        )
        event_bus.subscribe("PriceUpdatedEvent", level_touch.handle)

    # Trade lifecycle event subscribers
    trade_pending = TradePendingSubscriber(
        get_db_pool=get_db_pool,
        get_trading_engine=get_trading_engine,
        get_kokoro_tts=get_kokoro_tts,
    )
    event_bus.subscribe("TradePendingEvent", trade_pending.handle)

    trade_triggered = TradeTriggeredSubscriber(
        get_db_pool=get_db_pool,
        get_kokoro_tts=get_kokoro_tts,
    )
    event_bus.subscribe("TradeTriggeredEvent", trade_triggered.handle)

    trade_opened = TradeOpenedSubscriber(
        get_db_pool=get_db_pool,
        get_trading_engine=get_trading_engine,
        get_kokoro_tts=get_kokoro_tts,
    )
    event_bus.subscribe("TradeOpenedEvent", trade_opened.handle)

    trade_closed = TradeClosedSubscriber(
        get_db_pool=get_db_pool,
        get_trading_engine=get_trading_engine,
        get_kokoro_tts=get_kokoro_tts,
    )
    event_bus.subscribe("TradeClosedEvent", trade_closed.handle)

    trade_scale_out = TradeScaleOutSubscriber(
        get_trading_engine=get_trading_engine,
        get_kokoro_tts=get_kokoro_tts,
    )
    event_bus.subscribe("TradeScaleOutEvent", trade_scale_out.handle)

    trade_updated = TradeSettingsChangedSubscriber()
    event_bus.subscribe("TradeSettingsChangedEvent", trade_updated.handle)

    # Alert event subscribers - TTS announcement
    if get_kokoro_tts is not None:
        alert_tts = TradeAlertTTSSubscriber(
            get_kokoro_tts=get_kokoro_tts,
        )
        event_bus.subscribe("TradeAlertStoredEvent", alert_tts.handle)

    # Alert event subscribers - WebSocket broadcast
    alert_qualified = TradeAlertQualifiedSubscriber()
    event_bus.subscribe("TradeAlertQualifiedEvent", alert_qualified.handle)

    alert_disqualified = TradeAlertDisqualifiedSubscriber()
    event_bus.subscribe("TradeAlertDisqualifiedEvent", alert_disqualified.handle)

    # Config event subscribers
    profile_config = ProfileConfigChangedSubscriber(
        get_profile_config_service=get_profile_config_service,
        get_kokoro_tts=get_kokoro_tts,
    )
    event_bus.subscribe("ProfileConfigChangedEvent", profile_config.handle)

    # Market event subscribers
    market_conditions = MarketConditionsChangedSubscriber()
    event_bus.subscribe("MarketConditionsChangedEvent", market_conditions.handle)

    gap_detected = GapDetectedSubscriber()
    event_bus.subscribe("GapDetectedEvent", gap_detected.handle)

    # Confirmation event subscribers
    confirmation_required = TradeConfirmationRequiredSubscriber()
    event_bus.subscribe("TradeConfirmationRequiredEvent", confirmation_required.handle)

    log_info(
        "Event subscribers registered: PriceUpdatedEvent, TradePendingEvent, "
        "TradeTriggeredEvent, TradeOpenedEvent, TradeClosedEvent, TradeScaleOutEvent, TradeSettingsChangedEvent, "
        "TradeAlertStoredEvent (TTS), TradeAlertQualifiedEvent, TradeAlertDisqualifiedEvent, "
        "ProfileConfigChangedEvent, MarketConditionsChangedEvent, GapDetectedEvent, "
        "TradeConfirmationRequiredEvent, LevelTouchSubscriber"
    )


# Backward compatibility alias
register_price_subscribers = register_subscribers
