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
- GapDetectedEvent: Frontend notifications

Usage:
    from events import get_event_bus
    from subscribers import register_subscribers

    register_subscribers(
        event_bus=get_event_bus(),
        get_trading_engine=get_trading_engine,
    )
"""

from __future__ import annotations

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
    TradeOpenedEvent,
    TradePendingEvent,
    TradeScaleOutEvent,
    TradeTriggeredEvent,
    TradeSettingsChangedEvent,
)
from utils.instruments import get_trade_pnl_dollars, is_market_hours_for_ticker
from utils.logger import log_debug, log_error, log_info, log_warning
from services.pushover_service import send_push
from services.tts_service import announce
from utils.transformers import serialize_for_json, transform_target_fields
from utils.tts_formatters import (
    format_pending_trade_for_tts,
    format_qualification_result_for_tts,
    format_scale_out_for_tts,
    format_trade_alert_for_tts,
    format_trade_close_for_tts,
    format_trade_open_for_tts,
)

if TYPE_CHECKING:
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
        get_profile_config_service: Optional[Callable[[], ProfileConfigService | None]] = None,
    ):
        self.get_trading_engine = get_trading_engine
        self.get_profile_config_service = get_profile_config_service

    async def handle(self, event: PriceUpdatedEvent) -> None:
        """Check trades on price update (if market hours or backtesting)."""
        trading_engine = self.get_trading_engine() if self.get_trading_engine is not None else None
        if not trading_engine:
            return

        is_backtest = event.time_context is not None

        # Resolve management flags — ProfileConfigService handles both
        # live (DB lookup) and backtest (override set by backtest_service).
        allow_opening_ext = False
        close_at_eod = True  # Business default: close trades at EOD
        daily_loss_limit: float | None = None
        if self.get_profile_config_service:
            pcs = self.get_profile_config_service()
            if pcs:
                try:
                    mgmt = await pcs.get_management_settings()
                    if mgmt:
                        allow_opening_ext = mgmt.allow_opening_trades_during_extended_hours
                        close_at_eod = mgmt.close_trades_at_end_of_rth
                        daily_loss_limit = mgmt.daily_loss_limit
                except Exception:  # noqa: BLE001 - event handler boundary
                    log_warning("Failed to load management settings, skipping tick")
                    return

        # Only check during market hours for this ticker (skip check for backtests)
        # Need extended hours if opening trades in ext hours OR if trades carry over (no EOD close)
        if not is_backtest and not is_market_hours_for_ticker(
            event.ticker, allow_extended_hours=(allow_opening_ext or not close_at_eod)
        ):
            return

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
                close_trades_at_end_of_rth=close_at_eod,
                daily_loss_limit=daily_loss_limit,
                backtest_run_id=backtest_run_uuid,
            )
            closed_trades.extend(closed or [])

            # Check live trades (broker order status) - skip during backtest
            if not is_backtest:
                live_closed = await trading_engine.check_live_trades(event.ticker)
                closed_trades.extend(live_closed)

                # Check for trades stuck in closing state (awaiting IBKR fill)
                await trading_engine.check_closing_timeouts(event.ticker)

            # Announce closed trades via TTS (skip during backtest)
            # Log is handled by trade_service.py close_trade (canonical log point)
            if closed_trades and not is_backtest:
                for trade in closed_trades:
                    announce(format_trade_close_for_tts(trade))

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


class PositionReconciliationSubscriber:
    """Periodically compares IBKR positions vs Keryx trades (every 5 minutes)."""

    def __init__(
        self,
        get_db_pool: Callable[[], asyncpg.Pool | None],
    ):
        self.get_db_pool = get_db_pool
        self._last_check: float = 0.0
        self._interval: float = 300.0  # 5 minutes

    async def handle(self, event: PriceUpdatedEvent) -> None:
        """Check position reconciliation periodically (skip during backtest)."""
        if event.time_context is not None:
            return

        now = time.monotonic()
        if now - self._last_check < self._interval:
            return
        self._last_check = now

        db_pool = self.get_db_pool() if self.get_db_pool is not None else None
        if not db_pool:
            return

        try:
            from main import _get_ibkr_client
            from services.position_reconciliation_service import PositionReconciliationService
            from services.notification_service import notify

            ibkr_client = _get_ibkr_client()
            if not ibkr_client or not ibkr_client.is_connected():
                return

            service = PositionReconciliationService(db_pool, ibkr_client)
            mismatches = await service.check()
            if mismatches:
                for m in mismatches:
                    log_warning(
                        f"POSITION MISMATCH: {m['ticker']} "
                        f"IBKR={m['ibkr_quantity']} Keryx={m['keryx_quantity']}"
                    )
                notify(f"Position mismatch: {len(mismatches)} ticker(s) diverge")
        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Position reconciliation check failed: {e}")


# =============================================================================
# Trade Lifecycle Event Subscribers
# =============================================================================


class TradePendingSubscriber:
    """Handles TradePendingEvent: WebSocket broadcast and TTS."""

    def __init__(
        self,
        get_db_pool: Optional[Callable[[], asyncpg.Pool | None]] = None,
        get_trading_engine: Optional[Callable[[], TradeService | None]] = None,
    ):
        self.get_db_pool = get_db_pool
        self.get_trading_engine = get_trading_engine

    async def handle(self, event: TradePendingEvent) -> None:
        """Handle pending trade: broadcast event (frontend fetches fresh data)."""
        if event.time_context is not None:
            return

        try:
            if not should_suppress_broadcast():
                await send_to_frontend("TradePendingEvent", serialize_for_json(event.trade))
                # No snapshot - frontend calls fetchAll() on trade events (REST authoritative)

            # Log is handled by trade_service.py (canonical log point)
            trade = event.trade
            ticker = trade.get("ticker", "unknown")
            direction = trade.get("direction", "unknown")
            limit_price = float(trade.get("limit_price") or trade.get("entry_price", 0))
            announce(format_pending_trade_for_tts(ticker, direction, limit_price), icons="⏳")

        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error in TradePendingSubscriber: {e}")


class TradeTriggeredSubscriber:
    """Handles TradeTriggeredEvent: WebSocket broadcast and TTS."""

    def __init__(
        self,
        get_db_pool: Optional[Callable[[], asyncpg.Pool | None]] = None,
    ):
        self.get_db_pool = get_db_pool

    async def handle(self, event: TradeTriggeredEvent) -> None:
        """Handle triggered trade: broadcast and announce."""
        if event.time_context is not None:
            return

        try:
            if not should_suppress_broadcast():
                await send_to_frontend("TradeTriggeredEvent", serialize_for_json(event.trade))

            # Log is handled by trade_service.py (canonical log point)
            announce(format_trade_open_for_tts(event.trade), icons="⚡")

        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error in TradeTriggeredSubscriber: {e}")


class TradeOpenedSubscriber:
    """Handles TradeOpenedEvent: WebSocket broadcast and TTS."""

    def __init__(
        self,
        get_db_pool: Optional[Callable[[], asyncpg.Pool | None]] = None,
        get_trading_engine: Optional[Callable[[], TradeService | None]] = None,
    ):
        self.get_db_pool = get_db_pool
        self.get_trading_engine = get_trading_engine

    async def handle(self, event: TradeOpenedEvent) -> None:
        """Handle opened trade: broadcast event with alert metadata (frontend fetches fresh data)."""
        if event.time_context is not None:
            return

        try:
            if not should_suppress_broadcast():
                payload = serialize_for_json(event.trade)
                # Include alert metadata so frontend can add the alert to the
                # alerts store with has_trade=true (replaces TradeAlertQualifiedEvent)
                if event.alert_metadata:
                    payload["alert_metadata"] = event.alert_metadata
                await send_to_frontend("TradeOpenedEvent", payload)
                # No snapshot - frontend calls fetchAll() on trade events (REST authoritative)

            # Log is handled by trade_service.py (canonical log point)
            announce(format_trade_open_for_tts(event.trade), icons="🎯")

            # Push notification
            try:
                trade = event.trade
                ticker = trade.get("ticker", "?")
                direction = trade.get("direction", "?")
                entry_price = float(trade.get("entry_price", 0) or 0)
                trade_id = str(trade.get("id", ""))[:8]
                source = event.alert_source or "?"
                ibkr_id = trade.get("entry_order_id")
                body = f"{ticker} {direction.capitalize()} @ {entry_price:.2f}\n"
                body += f"Source: {source} | ID: {trade_id}"
                if ibkr_id:
                    body += f" | IBKR: {ibkr_id}"
                await send_push("Trade Opened", body)
            except Exception:  # noqa: BLE001 - push must never block
                log_error("Failed to send trade opened push notification")

        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error in TradeOpenedSubscriber: {e}")


class TradeClosedSubscriber:
    """Handles TradeClosedEvent: WebSocket broadcast and TTS."""

    def __init__(
        self,
        get_db_pool: Optional[Callable[[], asyncpg.Pool | None]] = None,
        get_trading_engine: Optional[Callable[[], TradeService | None]] = None,
    ):
        self.get_db_pool = get_db_pool
        self.get_trading_engine = get_trading_engine

    async def handle(self, event: TradeClosedEvent) -> None:
        """Handle closed trade: broadcast event (frontend fetches fresh data)."""
        if event.time_context is not None:
            return

        try:
            if not should_suppress_broadcast():
                await send_to_frontend("TradeClosedEvent", serialize_for_json(event.trade))
                # No snapshot - frontend calls fetchAll() on trade events (REST authoritative)

            # Log is handled by trade_service.py close_trade (canonical log point)
            announce(format_trade_close_for_tts(event.trade))

            # Push notification
            try:
                trade = event.trade
                ticker = trade.get("ticker", "?")
                direction = trade.get("direction", "?")
                exit_price = float(trade.get("exit_price", 0) or 0)
                pnl_points = float(trade.get("pnl_points", 0) or 0)
                pnl_dollars = get_trade_pnl_dollars(trade)
                trade_id = str(trade.get("id", ""))[:8]
                ibkr_id = trade.get("entry_order_id")
                exit_reason = event.exit_reason
                sign = "+" if pnl_points >= 0 else ""
                body = (
                    f"{ticker} {direction.capitalize()} closed @ {exit_price:.2f} ({exit_reason})\n"
                )
                body += f"{sign}{pnl_points:.2f} pts / {sign}${pnl_dollars:.2f}\n"
                body += f"ID: {trade_id}"
                if ibkr_id:
                    body += f" | IBKR: {ibkr_id}"
                await send_push("Trade Closed", body)
            except Exception:  # noqa: BLE001 - push must never block
                log_error("Failed to send trade closed push notification")

        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error in TradeClosedSubscriber: {e}")


class TradeScaleOutSubscriber:
    """Handles TradeScaleOutEvent: WebSocket broadcast and TTS."""

    def __init__(
        self,
        get_trading_engine: Optional[Callable[[], TradeService | None]] = None,
    ):
        self.get_trading_engine = get_trading_engine

    async def handle(self, event: TradeScaleOutEvent) -> None:
        """Handle scale-out: broadcast event (frontend fetches fresh data) and TTS."""
        if event.time_context is not None:
            return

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
            announce(
                format_scale_out_for_tts(
                    ticker=event.ticker,
                    direction=event.direction,
                    quantity=event.quantity,
                    remaining_quantity=event.remaining_quantity,
                    exit_reason=event.exit_reason,
                    pnl_points=event.pnl_points,
                    pnl_dollars=event.pnl_dollars,
                ),
                icons="📤",
            )

            # Push notification
            try:
                trade_id = str(event.trade_id)[:8]
                sign = "+" if event.pnl_points >= 0 else ""
                body = (
                    f"{event.ticker} {event.direction.capitalize()}: "
                    f"{event.quantity} contracts @ {event.exit_price:.2f} ({event.exit_reason})\n"
                    f"{sign}{event.pnl_points:.2f} pts / {sign}${event.pnl_dollars:.2f} | "
                    f"{event.remaining_quantity} remaining\n"
                    f"ID: {trade_id}"
                )
                await send_push("Scale-Out", body)
            except Exception:  # noqa: BLE001 - push must never block
                log_error("Failed to send scale-out push notification")

        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error in TradeScaleOutSubscriber: {e}")


class TradeSettingsChangedSubscriber:
    """Handles TradeSettingsChangedEvent: WebSocket broadcast only (no TTS for settings changes)."""

    async def handle(self, event: TradeSettingsChangedEvent) -> None:
        """Handle trade update: broadcast only."""
        try:
            if not should_suppress_broadcast():
                trade_data = serialize_for_json(event.trade)
                trade_data.update(transform_target_fields(event.trade))
                await send_to_frontend("TradeSettingsChangedEvent", trade_data)
        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error in TradeSettingsChangedSubscriber: {e}")


# =============================================================================
# Alert Event Subscribers
# =============================================================================


class TradeAlertQualifiedSubscriber:
    """No-op for frontend: alert data is piggybacked onto TradeOpenedEvent instead.

    The internal event bus still routes TradeAlertQualifiedEvent to
    TradeOpeningSubscriber for trade execution. This subscriber previously
    broadcast to the frontend, but that caused alerts to appear with
    has_trade=false (trade hadn't opened yet). Now the frontend learns about
    qualified alerts via TradeOpenedEvent.alert_metadata.
    """

    async def handle(self, event: TradeAlertQualifiedEvent) -> None:
        """No-op — frontend broadcast moved to TradeOpenedSubscriber."""
        pass


class TradeAlertDisqualifiedSubscriber:
    """Forwards disqualified trade alert events to frontend and TTS."""

    async def handle(self, event: TradeAlertDisqualifiedEvent) -> None:
        """Send disqualified alert notification to frontend and announce via TTS."""
        if event.time_context is not None:
            return

        try:
            if not should_suppress_broadcast():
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

            # Skip TTS for alerts disqualified because the type is disabled —
            # the user doesn't want to hear about these at all
            if event.disqualification_reason.startswith("alert_type_disabled"):
                return

            msg = format_qualification_result_for_tts(
                source=event.source,
                direction=event.direction,
                reason=event.disqualification_reason,
                qualified=False,
            )
            announce(msg, icons="🚫")

        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error broadcasting disqualified alert: {e}")


class TradeAlertTTSSubscriber:
    """Announces trade alerts via TTS when they are stored."""

    def __init__(
        self,
        get_profile_config_service: Optional[Callable[[], ProfileConfigService | None]] = None,
    ):
        self.get_profile_config_service = get_profile_config_service

    async def handle(self, event: TradeAlertStoredEvent) -> None:
        """Announce trade alert via TTS (skip during backtest)."""
        if event.time_context is not None:
            return

        try:
            # Check if this alert source is enabled in the active profile
            if self.get_profile_config_service:
                pcs = self.get_profile_config_service()
                if pcs:
                    try:
                        settings = await pcs.get_profile_settings()
                        from services.data_availability import ALERT_TYPE_TO_SOURCES

                        source_to_type = {
                            s: t for t, codes in ALERT_TYPE_TO_SOURCES.items() for s in codes
                        }
                        alert_type_key = source_to_type.get(event.source)
                        if alert_type_key:
                            config = getattr(
                                settings.qualification.alert_types, alert_type_key, None
                            )
                            if config and not config.enabled:
                                log_debug(f"Skipping TTS for disabled alert type: {event.source}")
                                return
                    except Exception as e:  # noqa: BLE001 - fail closed: skip TTS if check fails
                        log_error(f"Error checking alert type enabled status, skipping TTS: {e}")
                        return

            msg = format_trade_alert_for_tts(
                source=event.source,
                ticker=event.ticker,
                direction=event.direction,
                price=event.price,
                message=event.message,
            )
            log_info(f"Alert received: {msg}")
            announce(msg, icons=event.icons)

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
    ):
        self.get_profile_config_service = get_profile_config_service

    async def handle(self, event: ProfileConfigChangedEvent) -> None:
        """Handle profile config changes: invalidate cache, reload config, announce via TTS."""
        profile_config = (
            self.get_profile_config_service()
            if self.get_profile_config_service is not None
            else None
        )

        try:
            if profile_config:
                profile_config.invalidate_cache()
                # Re-validate by loading fresh settings into cache
                await profile_config.get_profile_settings()
                log_info(f"Profile '{event.profile_name}' cache invalidated and reloaded")

            if event.reason == "activated":
                msg = f"Trading profile changed to {event.profile_name}"
                announce(msg, icons="⚙️")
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
# Level Touch Subscriber
# =============================================================================


class LevelTouchSubscriber:
    """
    Detects level touches on price updates and generates internal trade alerts.

    This subscriber is ALWAYS-ON — it monitors price updates and generates HLS
    alerts whenever price touches key levels (PrevHigh, PrevLow, etc.), regardless
    of whether HLS is enabled in the trading profile. Trade gating happens
    downstream in AlertQualifierSubscriber (disabled HLS → "Ignored" in UI).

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
        # Skip during backtesting (HLS detection is integrated into the backtest event loop in backtest_service.py)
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

        # HLS detection is always-on — alerts are always generated and stored.
        # Trade gating happens downstream: AlertQualifierSubscriber checks hls.enabled
        # and disqualifies alerts with "alert_type_disabled: HLS" if disabled in profile.

        # Build config from profile's alert_types.hls (levels) + hls_strategy (tuning)
        hls_config = settings.qualification.alert_types.hls
        strategy = settings.hls_strategy
        config = LevelTouchConfig(
            enabled=True,
            levels=hls_config.levels,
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
    get_profile_config_service: Optional[Callable[[], ProfileConfigService | None]] = None,
) -> None:
    """
    Register all event subscribers.

    Args:
        event_bus: EventBus instance to subscribe to
        get_trading_engine: Function returning trading engine (TradeService)
        get_db_pool: Function returning database connection pool
        get_profile_config_service: Function returning ProfileConfigService
    """
    # Price event subscribers
    # skip_during_backtest=True: WebSocket broadcast, skipped in backtest (~15k calls/day saved)
    price_updated = PriceUpdatedSubscriber()
    event_bus.subscribe("PriceUpdatedEvent", price_updated.handle, skip_during_backtest=True)

    if get_trading_engine is not None:
        monitoring = TradeMonitoringSubscriber(
            get_trading_engine=get_trading_engine,
            get_profile_config_service=get_profile_config_service,
        )
        event_bus.subscribe("PriceUpdatedEvent", monitoring.handle)  # Does work in backtest

    # skip_during_backtest=True: P&L broadcast + level touch detection, skipped in backtest
    if get_db_pool and get_trading_engine:
        positions_snapshot = PositionsSnapshotSubscriber(
            get_db_pool=get_db_pool,
            get_trading_engine=get_trading_engine,
        )
        event_bus.subscribe(
            "PriceUpdatedEvent", positions_snapshot.handle, skip_during_backtest=True
        )

    if get_db_pool and get_profile_config_service:
        level_touch = LevelTouchSubscriber(
            get_db_pool=get_db_pool,
            get_profile_config_service=get_profile_config_service,
        )
        event_bus.subscribe("PriceUpdatedEvent", level_touch.handle, skip_during_backtest=True)

    # Position reconciliation (IBKR vs Keryx) — every 5 minutes, live only
    if get_db_pool:
        recon = PositionReconciliationSubscriber(get_db_pool=get_db_pool)
        event_bus.subscribe("PriceUpdatedEvent", recon.handle, skip_during_backtest=True)

    # Trade lifecycle event subscribers (all skip_during_backtest — WebSocket + TTS)
    trade_pending = TradePendingSubscriber(
        get_db_pool=get_db_pool,
        get_trading_engine=get_trading_engine,
    )
    event_bus.subscribe("TradePendingEvent", trade_pending.handle, skip_during_backtest=True)

    trade_triggered = TradeTriggeredSubscriber(
        get_db_pool=get_db_pool,
    )
    event_bus.subscribe("TradeTriggeredEvent", trade_triggered.handle, skip_during_backtest=True)

    trade_opened = TradeOpenedSubscriber(
        get_db_pool=get_db_pool,
        get_trading_engine=get_trading_engine,
    )
    event_bus.subscribe("TradeOpenedEvent", trade_opened.handle, skip_during_backtest=True)

    trade_closed = TradeClosedSubscriber(
        get_db_pool=get_db_pool,
        get_trading_engine=get_trading_engine,
    )
    event_bus.subscribe("TradeClosedEvent", trade_closed.handle, skip_during_backtest=True)

    trade_scale_out = TradeScaleOutSubscriber(
        get_trading_engine=get_trading_engine,
    )
    event_bus.subscribe("TradeScaleOutEvent", trade_scale_out.handle, skip_during_backtest=True)

    trade_updated = TradeSettingsChangedSubscriber()
    event_bus.subscribe(
        "TradeSettingsChangedEvent", trade_updated.handle, skip_during_backtest=True
    )

    # Alert event subscribers - TTS announcement (skip_during_backtest)
    alert_tts = TradeAlertTTSSubscriber(
        get_profile_config_service=get_profile_config_service,
    )
    event_bus.subscribe("TradeAlertStoredEvent", alert_tts.handle, skip_during_backtest=True)

    # Alert event subscribers - WebSocket broadcast (skip_during_backtest — always no-op anyway)
    alert_qualified = TradeAlertQualifiedSubscriber()
    event_bus.subscribe(
        "TradeAlertQualifiedEvent", alert_qualified.handle, skip_during_backtest=True
    )

    alert_disqualified = TradeAlertDisqualifiedSubscriber()
    event_bus.subscribe(
        "TradeAlertDisqualifiedEvent", alert_disqualified.handle, skip_during_backtest=True
    )

    # Config event subscribers (skip_during_backtest — not fired during backtest)
    profile_config = ProfileConfigChangedSubscriber(
        get_profile_config_service=get_profile_config_service,
    )
    event_bus.subscribe(
        "ProfileConfigChangedEvent", profile_config.handle, skip_during_backtest=True
    )

    # Market event subscribers (skip_during_backtest — not fired during backtest)
    market_conditions = MarketConditionsChangedSubscriber()
    event_bus.subscribe(
        "MarketConditionsChangedEvent", market_conditions.handle, skip_during_backtest=True
    )

    gap_detected = GapDetectedSubscriber()
    event_bus.subscribe("GapDetectedEvent", gap_detected.handle, skip_during_backtest=True)

    log_info(
        "Event subscribers registered: PriceUpdatedEvent, TradePendingEvent, "
        "TradeTriggeredEvent, TradeOpenedEvent, TradeClosedEvent, TradeScaleOutEvent, TradeSettingsChangedEvent, "
        "TradeAlertStoredEvent (TTS), TradeAlertQualifiedEvent, TradeAlertDisqualifiedEvent, "
        "ProfileConfigChangedEvent, MarketConditionsChangedEvent, GapDetectedEvent, "
        "LevelTouchSubscriber, PositionReconciliationSubscriber"
    )


# Backward compatibility alias
register_price_subscribers = register_subscribers
