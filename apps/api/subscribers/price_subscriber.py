"""
Event Subscribers

Handlers that subscribe to events from the EventBus.
Event names ALWAYS match the class name exactly.

Subscribers:
- PriceUpdatedEvent: WebSocket broadcast, trade monitoring, positions snapshot
- Trade lifecycle events: WebSocket broadcast, TTS announcements
- TradeAlertQualifiedEvent/TradeAlertDisqualifiedEvent: Frontend notifications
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

import asyncio
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Callable, Optional, cast

import asyncpg

from domain.types import JsonValue, TradeRow
from services.broadcaster import send_to_frontend, should_suppress_broadcast
from events import (
    EventBus,
    GapDetectedEvent,
    PriceUpdatedEvent,
    ProfileConfigChangedEvent,
    TradeAlertDisqualifiedEvent,
    TradeAlertStoredEvent,
    TradeCancelledEvent,
    TradeClosedEvent,
    TradeClosingEvent,
    TradeClosingRevertedEvent,
    TradeOpenedEvent,
    TradePendingApprovalEvent,
    TradePendingEvent,
    TradePartialCloseEvent,
    TradePromotedToOpenEvent,
    TradeTriggeredEvent,
    TradeSettingsChangedEvent,
)
from utils.instruments import get_trade_pnl_dollars, is_market_open
from utils.logger import log_debug, log_error, log_info, log_warning
from services.pushover_service import send_push
from services.tts_preferences import tts_enabled
from services.tts_service import announce
from utils.transformers import serialize_for_json, transform_target_fields
from utils.tts_formatters import (
    format_pending_approval_trade_for_tts,
    format_pending_trade_for_tts,
    format_qualification_result_for_tts,
    format_partial_close_for_tts,
    format_trade_alert_for_tts,
    format_trade_close_for_tts,
    format_trade_open_for_tts,
)

if TYPE_CHECKING:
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
        close_pre_on = True  # Business default: flat before ON session
        go_flat_friday = True
        daily_loss_limit: float | None = None
        max_open_contracts_overnight: int | None = None
        if self.get_profile_config_service:
            pcs = self.get_profile_config_service()
            if pcs:
                try:
                    mgmt = await pcs.get_management_settings()
                    if mgmt:
                        allow_opening_ext = mgmt.allow_opening_trades_during_extended_hours
                        close_pre_on = mgmt.close_trades_before_on_session
                        go_flat_friday = mgmt.go_flat_friday
                        daily_loss_limit = mgmt.daily_loss_limit
                        max_open_contracts_overnight = mgmt.max_open_contracts_overnight
                except Exception:  # noqa: BLE001 - event handler boundary
                    log_warning("Failed to load management settings, skipping tick")
                    return

        # Only check during market hours for this ticker (skip check for backtests).
        # Need extended hours if opening trades in ext hours OR if trades carry through the ON session.
        if not is_backtest and not is_market_open(
            event.ticker, allow_extended_hours=(allow_opening_ext or not close_pre_on)
        ):
            return

        closed_trades: list[TradeRow] = []

        try:
            # Trigger pending limit orders that hit their price
            await trading_engine.trigger_pending_orders(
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
                close_trades_before_on_session=close_pre_on,
                go_flat_friday=go_flat_friday,
                daily_loss_limit=daily_loss_limit,
                backtest_run_id=backtest_run_uuid,
                max_open_contracts_overnight=max_open_contracts_overnight,
            )
            closed_trades.extend(closed or [])

            # Check live trades (broker order status) - skip during backtest
            if not is_backtest:
                live_closed = await trading_engine.check_live_orders(event.ticker)
                closed_trades.extend(live_closed)

                # Check for trades stuck in closing state (awaiting IBKR fill)
                await trading_engine.check_closing_timeouts(event.ticker)

            # Announce closed trades via TTS (skip during backtest)
            # Log is handled by trade_service.py close_trade (canonical log point)
            if closed_trades and not is_backtest:
                if await tts_enabled("tts_trade_closes", event.ticker):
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

            trade = event.trade
            ticker = trade.get("ticker", "unknown")
            if await tts_enabled("tts_trade_opens", ticker):
                direction = trade.get("direction", "unknown")
                # limit_price arrives via the pending-trades LATERAL join from
                # keryx_orders; fall back to entry_price if absent.
                raw_lp = trade.get("limit_price")
                raw_ep = trade.get("entry_price")
                src = raw_lp if raw_lp is not None else (raw_ep or 0)
                limit_price = float(src) if isinstance(src, (int, float, Decimal, str)) else 0.0
                announce(format_pending_trade_for_tts(ticker, direction, limit_price), icons="⏳")

        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error in TradePendingSubscriber: {e}")


class TradePendingApprovalSubscriber:
    """Handles TradePendingApprovalEvent: WebSocket broadcast and TTS.

    Fires when a qualified alert lands inside the active profile's approval
    window. No broker order has been placed; the operator must approve via
    POST /trades/{id}/approve. The spoken message deliberately differs from
    the normal trade-open phrasing so the operator hears that action is
    required ("Approval is required").
    """

    def __init__(
        self,
        get_db_pool: Optional[Callable[[], asyncpg.Pool | None]] = None,
    ):
        self.get_db_pool = get_db_pool

    async def handle(self, event: TradePendingApprovalEvent) -> None:
        if event.time_context is not None:
            return

        try:
            if not should_suppress_broadcast():
                await send_to_frontend("TradePendingApprovalEvent", serialize_for_json(event.trade))

            if await tts_enabled("tts_trade_opens", event.trade.get("ticker")):
                announce(
                    format_pending_approval_trade_for_tts(event.trade, event.alert_source),
                    icons="⚠",
                )

            # Push notification — same shape as TradeOpenedEvent so the
            # operator's phone surfaces approval-required entries.
            try:
                trade = event.trade
                ticker = trade.get("ticker", "?")
                direction = trade.get("direction", "?")
                entry_price = float(trade.get("entry_price", 0) or 0)
                trade_id = str(trade.get("id", ""))[:8]
                source = event.alert_source or "?"
                body = (
                    f"{ticker} {direction.capitalize()} @ {entry_price:.2f} (APPROVAL REQUIRED)\n"
                )
                body += f"Source: {source} | ID: {trade_id}"
                await send_push("Trade Approval Required", body)
            except Exception:  # noqa: BLE001 - push must never block
                log_error("Failed to send pending-approval push notification")

        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error in TradePendingApprovalSubscriber: {e}")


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

            if await tts_enabled("tts_trade_opens", event.trade.get("ticker")):
                announce(
                    format_trade_open_for_tts(
                        event.trade, cast(Optional[str], event.trade.get("alert_source"))
                    ),
                    icons="⚡",
                )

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

            if await tts_enabled("tts_trade_opens", event.trade.get("ticker")):
                announce(format_trade_open_for_tts(event.trade, event.alert_source), icons="🎯")

            # Push notification
            try:
                trade = event.trade
                ticker = trade.get("ticker", "?")
                direction = trade.get("direction", "?")
                entry_price = float(trade.get("entry_price", 0) or 0)
                trade_id = str(trade.get("id", ""))[:8]
                source = event.alert_source or "?"
                body = f"{ticker} {direction.capitalize()} @ {entry_price:.2f}\n"
                body += f"Source: {source} | ID: {trade_id}"
                await send_push("Trade Opened", body)
            except Exception:  # noqa: BLE001 - push must never block
                log_error("Failed to send trade opened push notification")

        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error in TradeOpenedSubscriber: {e}")


# 5-second window for buffering TradePartialCloseEvents per trade_id before
# TTS announce. A bracket-pair close fires N partials followed by one
# TradeClosedEvent (closure_ready fires AFTER the final partial); without
# this buffer the user hears each partial-exit stutter before the
# trade-close summary. On TradeClosedEvent the buffer flushes WITHOUT
# speaking the partials; on timeout the partials were genuinely solo
# (e.g. one bracket hit TP, the other still working) and get spoken.
_EXIT_COALESCE_TIMEOUT_SECONDS = 5.0


@dataclass
class _PendingExitBundle:
    trade_id: str
    ticker: str
    partials: list[TradePartialCloseEvent] = field(default_factory=list)
    task: Optional[asyncio.Task[None]] = None
    # Bumped on every add_partial. A flush task captures the version it was
    # scheduled with and bails on resume if the bundle has been touched
    # since — closes the race where a new partial arrives while the prior
    # 5s timer is mid-fire (post-sleep, pre-pop). Without this guard the
    # stale flush would pop the bundle and speak all partials including
    # the just-added one, defeating the coalesce.
    version: int = 0


class TtsExitCoalescer:
    """Buffers paired partial-close events per trade for TTS dedup.

    Wired between TradePartialCloseSubscriber.handle (adds partials) and
    TradeClosedSubscriber.handle (drains the buffer and speaks ONE
    aggregated close announcement). Independent of WebSocket / push
    surfaces — those still fire immediately on each event.
    """

    def __init__(self, timeout_seconds: float = _EXIT_COALESCE_TIMEOUT_SECONDS) -> None:
        self._timeout = timeout_seconds
        self._bundles: dict[str, _PendingExitBundle] = {}

    def add_partial(self, event: TradePartialCloseEvent) -> None:
        bundle = self._bundles.get(event.trade_id)
        if bundle is None:
            bundle = _PendingExitBundle(trade_id=event.trade_id, ticker=event.ticker)
            self._bundles[event.trade_id] = bundle
        bundle.partials.append(event)
        bundle.version += 1
        if bundle.task is not None and not bundle.task.done():
            bundle.task.cancel()
        bundle.task = asyncio.create_task(self._flush_on_timeout(event.trade_id, bundle.version))

    async def _flush_on_timeout(self, trade_id: str, scheduled_version: int) -> None:
        try:
            await asyncio.sleep(self._timeout)
        except asyncio.CancelledError:
            return
        bundle = self._bundles.get(trade_id)
        if bundle is None or bundle.version != scheduled_version:
            return
        self._bundles.pop(trade_id, None)
        for partial in bundle.partials:
            if not await tts_enabled("tts_trade_closes", partial.ticker):
                continue
            announce(
                format_partial_close_for_tts(
                    ticker=partial.ticker,
                    direction=partial.direction,
                    quantity=partial.quantity,
                    remaining_quantity=partial.remaining_quantity,
                    exit_reason=partial.exit_reason,
                    pnl_points=partial.pnl_points,
                    pnl_dollars=partial.pnl_dollars,
                ),
                icons="📤",
            )

    def consume_for_close(self, trade_id: str) -> Optional[_PendingExitBundle]:
        bundle = self._bundles.pop(trade_id, None)
        if bundle is None:
            return None
        if bundle.task is not None and not bundle.task.done():
            bundle.task.cancel()
        return bundle


_tts_exit_coalescer: Optional[TtsExitCoalescer] = None


def get_tts_exit_coalescer() -> TtsExitCoalescer:
    global _tts_exit_coalescer
    if _tts_exit_coalescer is None:
        _tts_exit_coalescer = TtsExitCoalescer()
    return _tts_exit_coalescer


def reset_tts_exit_coalescer() -> None:
    """Test hook — drop the module-level coalescer between tests so per-test
    timers don't leak across the suite."""
    global _tts_exit_coalescer
    _tts_exit_coalescer = None


def _aggregate_close_exit_reason(bundle: Optional[_PendingExitBundle], fallback: str) -> str:
    """Pick a meaningful trade-level close reason for the TTS announcement.

    If every buffered partial shares one exit_reason, use it (e.g. both
    brackets hit stop → "stop_loss"). Otherwise fall back to the close
    event's own reason. Until B3.5 lands, finalize_close passes "unknown"
    for Path 1/2 closes — so the buffered partials are the only signal.
    """
    if bundle is None or not bundle.partials:
        return fallback
    counter = Counter(p.exit_reason for p in bundle.partials)
    most_common, hits = counter.most_common(1)[0]
    if hits == len(bundle.partials):
        return most_common
    return fallback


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

            # TTS dedup: consume any buffered TradePartialCloseEvents for this
            # trade and speak ONE close announcement. If buffered partials all
            # share an exit_reason (e.g. both brackets stopped out), use it as
            # the trade-level reason — masks Chunk-4's "unknown" Path-1/2 label.
            trade_id_str = str(event.trade.get("id", ""))
            bundle = get_tts_exit_coalescer().consume_for_close(trade_id_str)
            if await tts_enabled("tts_trade_closes", event.trade.get("ticker")):
                aggregated_reason = _aggregate_close_exit_reason(bundle, event.exit_reason)
                trade_for_tts = cast(TradeRow, {**event.trade, "exit_reason": aggregated_reason})
                announce(format_trade_close_for_tts(trade_for_tts))

            # Push notification
            try:
                trade = event.trade
                ticker = trade.get("ticker", "?")
                direction = trade.get("direction", "?")
                exit_price = float(trade.get("exit_price", 0) or 0)
                pnl_points = float(trade.get("pnl_points", 0) or 0)
                pnl_dollars = get_trade_pnl_dollars(trade)
                trade_id = str(trade.get("id", ""))[:8]
                exit_reason = event.exit_reason
                sign = "+" if pnl_points >= 0 else ""
                body = (
                    f"{ticker} {direction.capitalize()} closed @ {exit_price:.2f} ({exit_reason})\n"
                )
                body += f"{sign}{pnl_points:.2f} pts / {sign}${pnl_dollars:.2f}\n"
                body += f"ID: {trade_id}"
                await send_push("Trade Closed", body)
            except Exception:  # noqa: BLE001 - push must never block
                log_error("Failed to send trade closed push notification")

        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error in TradeClosedSubscriber: {e}")


class TradePartialCloseSubscriber:
    """Handles TradePartialCloseEvent: WebSocket broadcast and TTS."""

    def __init__(
        self,
        get_trading_engine: Optional[Callable[[], TradeService | None]] = None,
    ):
        self.get_trading_engine = get_trading_engine

    async def handle(self, event: TradePartialCloseEvent) -> None:
        """Handle partial close: broadcast event (frontend fetches fresh data) and TTS."""
        if event.time_context is not None:
            return

        try:
            if not should_suppress_broadcast():
                await send_to_frontend(
                    "TradePartialCloseEvent",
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

            # Buffer the partial for TTS dedup. TradeClosedSubscriber drains
            # the buffer and speaks ONE close announcement when remaining
            # hits 0; if no close arrives within the coalesce window, the
            # buffered partials get spoken as solo events (the asymmetric
            # case: one bracket TP filled, the other still working).
            if await tts_enabled("tts_trade_closes", event.ticker):
                get_tts_exit_coalescer().add_partial(event)

            # Push notification — only when contracts remain. On final close
            # trade_service publishes both TradePartialCloseEvent AND
            # TradeClosedEvent (see trade_service.py:1107-1110); the
            # TradeClosedSubscriber owns the push for that case. The
            # WebSocket + TTS above are intentionally not gated — those are
            # refresh signals where redundancy is harmless.
            if event.remaining_quantity > 0:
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
                    await send_push("Partial Close", body)
                except Exception:  # noqa: BLE001 - push must never block
                    log_error("Failed to send partial close push notification")

        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error in TradePartialCloseSubscriber: {e}")  # noqa: E501


class _EMATracker:
    """Maintains running 5m EMAs (8 and 21 period) from price ticks.

    Seeded from recent price history when started, then updated incrementally
    on each 5m bar close. Tracks slope of the 8 EMA (pts per bar).
    """

    def __init__(self, period_short: int = 8, period_long: int = 21):
        self.period_short = period_short
        self.period_long = period_long
        self.ema_short: float | None = None
        self.ema_long: float | None = None
        self.prev_ema_short: float | None = None
        self._mult_short = 2.0 / (period_short + 1)
        self._mult_long = 2.0 / (period_long + 1)
        self._current_bar_5m: int = -1
        self._bar_close: float = 0.0

    def seed(self, closes: list[float]) -> None:
        """Seed EMAs from a list of 5m candle closes (oldest first)."""
        if len(closes) < self.period_long:
            # Not enough data — use SMA as seed
            seed_len = min(len(closes), self.period_long)
            self.ema_short = sum(closes[:seed_len]) / seed_len
            self.ema_long = self.ema_short
        else:
            # Proper SMA seed then EMA forward
            self.ema_short = sum(closes[: self.period_short]) / self.period_short
            self.ema_long = sum(closes[: self.period_long]) / self.period_long
            for close in closes[self.period_long :]:
                self.ema_short = close * self._mult_short + self.ema_short * (1 - self._mult_short)
                self.ema_long = close * self._mult_long + self.ema_long * (1 - self._mult_long)
        self.prev_ema_short = self.ema_short

    def update_tick(self, price: float, current_time: datetime) -> bool:
        """Process a price tick. Returns True if a 5m bar just closed."""
        bar_5m = (current_time.hour * 60 + current_time.minute) // 5
        self._bar_close = price

        if self._current_bar_5m == -1:
            self._current_bar_5m = bar_5m
            return False

        if bar_5m != self._current_bar_5m:
            # 5m bar transition — update EMAs with the bar close
            self._current_bar_5m = bar_5m
            if self.ema_short is not None and self.ema_long is not None:
                self.prev_ema_short = self.ema_short
                self.ema_short = price * self._mult_short + self.ema_short * (1 - self._mult_short)
                self.ema_long = price * self._mult_long + self.ema_long * (1 - self._mult_long)
                return True
        return False

    @property
    def slope(self) -> float | None:
        """8 EMA slope in pts per bar (absolute value)."""
        if self.ema_short is None or self.prev_ema_short is None:
            return None
        return abs(self.ema_short - self.prev_ema_short)

    @property
    def gap(self) -> float | None:
        """Gap between 8 EMA and 21 EMA (absolute value)."""
        if self.ema_short is None or self.ema_long is None:
            return None
        return abs(self.ema_short - self.ema_long)


class TradeRippingSubscriber:
    """Detects strongly trending trades after TP1 and sends push + TTS notifications.

    After a trade hits its first TP, starts computing 5m EMAs from price ticks.
    When the 8 EMA slope is steep and price is far from the 21 EMA, sends
    TTS + push notification. Repeats at intervals (50 pts MNQ / 20 pts MES).

    EMA computation is self-contained — no dependency on the levels table.
    Seeded from recent price history on TP1, then maintained incrementally.
    """

    # 8 EMA slope threshold: pts/bar (MES base, ×2.5 for NQ)
    _MES_SLOPE_THRESHOLD = 3.0
    # Price-to-21EMA gap threshold (MES base, ×2.5 for NQ)
    _MES_EMA_GAP_THRESHOLD = 12.0
    # Notification repeat interval in pts
    _MES_REPEAT_PTS = 20.0
    _MNQ_REPEAT_PTS = 50.0
    # Stop checking after N consecutive non-ripping 5m bars
    _COOLDOWN_BARS = 6

    def __init__(
        self,
        get_trading_engine: Optional[Callable[[], "TradeService | None"]] = None,
    ):
        self.get_trading_engine = get_trading_engine
        # Per-trade state
        self._trackers: dict[str, _EMATracker] = {}
        self._trade_info: dict[str, dict[str, object]] = {}  # direction, entry_price, ticker
        self._last_notified_price: dict[str, float] = {}
        self._non_ripping_bars: dict[str, int] = {}

    def _is_nq(self, ticker: str) -> bool:
        return "NQ" in ticker.upper()

    def _scale(self, ticker: str) -> float:
        return 2.5 if self._is_nq(ticker) else 1.0

    async def handle_partial_close(self, event: TradePartialCloseEvent) -> None:
        """On TP hit: seed EMAs from recent prices and start tracking."""
        if event.time_context is not None:
            return

        trade_id = str(event.trade_id)
        if trade_id in self._trackers:
            return  # Already tracking (2nd TP hit etc.)

        trading_engine = self.get_trading_engine() if self.get_trading_engine else None
        if not trading_engine:
            return

        try:
            # Seed EMA from recent 5m candle closes (~3 hours = ~36 bars)
            closes = await trading_engine.repos.prices.get_recent_5m_closes(event.ticker)

            tracker = _EMATracker()
            if closes:
                tracker.seed(closes)
            else:
                tracker.ema_short = event.exit_price
                tracker.ema_long = event.exit_price
                tracker.prev_ema_short = event.exit_price

            self._trackers[trade_id] = tracker
            self._trade_info[trade_id] = {
                "direction": event.direction,
                "entry_price": event.exit_price,  # Will be overwritten on first tick
                "ticker": event.ticker,
            }
            self._non_ripping_bars[trade_id] = 0

            trade = await trading_engine.trade_repo.get_trade_by_id(
                __import__("uuid").UUID(trade_id)
            )
            if trade:
                self._trade_info[trade_id]["entry_price"] = float(trade["entry_price"])

            log_info(
                f"Ripping tracker started: {event.ticker} {event.direction} "
                f"trade {trade_id[:8]} (seeded from {len(closes)} bars)"
            )
        except Exception as e:  # noqa: BLE001
            log_error(f"Failed to start ripping tracker: {e}")

    async def handle_trade_closed(self, event: "TradeClosedEvent") -> None:
        """Clean up all state when a trade closes."""
        trade_id = str(event.trade["id"])
        self._trackers.pop(trade_id, None)
        self._trade_info.pop(trade_id, None)
        self._last_notified_price.pop(trade_id, None)
        self._non_ripping_bars.pop(trade_id, None)

    async def handle_price_update(self, event: PriceUpdatedEvent) -> None:
        """Update EMAs and check ripping on each price tick (live only)."""
        if event.time_context is not None:
            return

        if not self._trackers:
            return

        to_remove: list[str] = []
        for trade_id, tracker in self._trackers.items():
            info = self._trade_info.get(trade_id)
            if not info or info.get("ticker") != event.ticker:
                continue

            bar_closed = tracker.update_tick(event.price, event.timestamp)

            if not bar_closed:
                continue

            direction = str(info["direction"])
            entry_price = float(info["entry_price"])  # type: ignore[arg-type]
            ticker = event.ticker
            scale = self._scale(ticker)

            slope = tracker.slope
            if slope is None or tracker.ema_short is None or tracker.ema_long is None:
                continue

            # Directional gap: price should be trending away from 21 EMA
            if direction in ("long", "bullish"):
                ema_gap = event.price - tracker.ema_long
            else:
                ema_gap = tracker.ema_long - event.price

            slope_threshold = self._MES_SLOPE_THRESHOLD * scale
            gap_threshold = self._MES_EMA_GAP_THRESHOLD * scale

            is_ripping = slope >= slope_threshold and ema_gap >= gap_threshold

            if is_ripping:
                self._non_ripping_bars[trade_id] = 0

                # Check repeat interval
                repeat_pts = self._MNQ_REPEAT_PTS if self._is_nq(ticker) else self._MES_REPEAT_PTS
                last_price = self._last_notified_price.get(trade_id)

                should_notify = last_price is None or abs(event.price - last_price) >= repeat_pts

                if should_notify:
                    self._last_notified_price[trade_id] = event.price

                    if direction in ("long", "bullish"):
                        pnl = event.price - entry_price
                    else:
                        pnl = entry_price - event.price

                    sign = "+" if pnl >= 0 else ""
                    dir_label = "Long" if direction in ("long", "bullish") else "Short"

                    if await tts_enabled("tts_trade_momentum", ticker):
                        announce(
                            f"{ticker} {dir_label} is ripping. "
                            f"Currently {sign}{pnl:.0f} points from entry.",
                            icons="🚀",
                        )

                    try:
                        await send_push(
                            f"{ticker} Ripping",
                            f"{dir_label} trade {sign}{pnl:.0f} pts from entry\n"
                            f"Price: {event.price:.2f} | Entry: {entry_price:.2f}\n"
                            f"Slope: {slope:.1f} pts/bar | Gap: {ema_gap:.0f} pts",
                        )
                    except Exception:  # noqa: BLE001
                        log_error("Failed to send ripping push notification")

                    log_info(
                        f"Ripping notification: {ticker} {dir_label} "
                        f"{sign}{pnl:.0f} pts, slope={slope:.1f}, gap={ema_gap:.0f}"
                    )
            else:
                self._non_ripping_bars[trade_id] = self._non_ripping_bars.get(trade_id, 0) + 1
                if self._non_ripping_bars[trade_id] >= self._COOLDOWN_BARS:
                    log_debug(
                        f"Ripping tracker stopped for {trade_id[:8]}: "
                        f"{self._COOLDOWN_BARS} non-ripping bars"
                    )
                    to_remove.append(trade_id)

        for trade_id in to_remove:
            self._trackers.pop(trade_id, None)
            self._trade_info.pop(trade_id, None)
            self._last_notified_price.pop(trade_id, None)
            self._non_ripping_bars.pop(trade_id, None)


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
# Trade State Service Event Subscribers (Phase 1 of airtight plan — dormant
# until callers migrate. Wired now so the structural pairing holds: every
# TradeStateService verb has a downstream WebSocket/TTS handler ready.)
# =============================================================================


class TradePromotedToOpenSubscriber:
    """Handles TradePromotedToOpenEvent: WebSocket broadcast + TTS."""

    async def handle(self, event: TradePromotedToOpenEvent) -> None:
        if event.time_context is not None:
            return
        try:
            if not should_suppress_broadcast():
                await send_to_frontend("TradePromotedToOpenEvent", serialize_for_json(event.trade))

            if await tts_enabled("tts_trade_opens", event.trade.get("ticker")):
                announce(format_trade_open_for_tts(event.trade, event.alert_source), icons="🎯")
        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error in TradePromotedToOpenSubscriber: {e}")


class TradeClosingSubscriber:
    """Handles TradeClosingEvent: WebSocket broadcast (drives the 'Closing…' badge)."""

    async def handle(self, event: TradeClosingEvent) -> None:
        if event.time_context is not None:
            return
        try:
            if not should_suppress_broadcast():
                payload = serialize_for_json(event.trade)
                payload["closing_reason"] = event.reason
                await send_to_frontend("TradeClosingEvent", payload)
        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error in TradeClosingSubscriber: {e}")


class TradeClosingRevertedSubscriber:
    """Handles TradeClosingRevertedEvent: WebSocket broadcast (clears the 'Closing…' badge)."""

    async def handle(self, event: TradeClosingRevertedEvent) -> None:
        if event.time_context is not None:
            return
        try:
            if not should_suppress_broadcast():
                await send_to_frontend("TradeClosingRevertedEvent", serialize_for_json(event.trade))
        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error in TradeClosingRevertedSubscriber: {e}")


class TradeCancelledSubscriber:
    """Handles TradeCancelledEvent: WebSocket broadcast + TTS."""

    async def handle(self, event: TradeCancelledEvent) -> None:
        if event.time_context is not None:
            return
        try:
            if not should_suppress_broadcast():
                payload = serialize_for_json(event.trade)
                payload["cancel_reason"] = event.reason
                await send_to_frontend("TradeCancelledEvent", payload)

            ticker = event.trade.get("ticker", "?")
            direction = str(event.trade.get("direction", "")).capitalize() or "trade"
            label_map = {
                "manual": "cancelled",
                "eod": "expired",
                "price_invalidated": "invalidated",
                "expired": "expired",
            }
            label = label_map.get(event.reason, event.reason or "cancelled")
            if await tts_enabled("tts_trade_opens", ticker):
                announce(f"{ticker} {direction} order {label}.", icons="🚫")
        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error in TradeCancelledSubscriber: {e}")


# =============================================================================
# Alert Event Subscribers
# =============================================================================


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

            if event.disqualification_reason.startswith("alert_ticker_mismatch"):
                return

            tts_key = f"tts_trade_alerts_{event.source.lower()}"
            if not await tts_enabled(tts_key, event.ticker):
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

    async def handle(self, event: TradeAlertStoredEvent) -> None:
        """Announce trade alert via TTS (skip during backtest)."""
        if event.time_context is not None:
            return

        try:
            tts_key = f"tts_trade_alerts_{event.source.lower()}"
            if not await tts_enabled(tts_key, event.ticker):
                return

            msg = format_trade_alert_for_tts(
                source=event.source,
                ticker=event.ticker,
                direction=event.direction,
                price=event.price,
                message=event.message,
            )
            announce(msg, icons="💥")

            # Push notification for BBREV SPX alerts (manual trading signals)
            if event.source in ("BBREV_CROSS_SPX", "BBREV_DIV_SPX"):
                atm = round(event.price / 5) * 5 if event.price else 0
                cp = "C" if event.direction == "bullish" else "P"
                sig = "CROSS" if event.source == "BBREV_CROSS_SPX" else "DIV"
                direction_label = "Bullish" if event.direction == "bullish" else "Bearish"
                title = f"SPX BBREV {sig} ({direction_label})"
                body = f"Buy {atm}{cp}"
                await send_push(title, body)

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
                if await tts_enabled("tts_profile_changes"):
                    announce(msg, icons="⚙️")
                log_info(f"Profile activated: {msg}")

        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error in ProfileConfigChangedSubscriber: {e}")


# =============================================================================
# Market Event Subscribers
# =============================================================================


class GapDetectedSubscriber:
    """Forwards gap detection events to frontend."""

    async def handle(self, event: GapDetectedEvent) -> None:
        """Send gap detection to frontend and TTS."""
        try:
            if not should_suppress_broadcast():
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

            if await tts_enabled("tts_gaps", event.ticker):
                direction = "up" if event.gap_type == "gap_up" else "down"
                announce(
                    f"{event.ticker} gap {direction}. {abs(event.gap_size):.1f} points.",
                    icons="📊",
                )
        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error broadcasting gap detection: {e}")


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

    # Zone health tracking — runs in both live and backtest
    if get_db_pool is not None:
        from services.trading._zone_health_tracker import ZoneHealthSubscriber

        zone_health = ZoneHealthSubscriber(get_db_pool=get_db_pool)
        event_bus.subscribe("PriceUpdatedEvent", zone_health.handle)  # Both live and backtest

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

    trade_pending_approval = TradePendingApprovalSubscriber(get_db_pool=get_db_pool)
    event_bus.subscribe(
        "TradePendingApprovalEvent",
        trade_pending_approval.handle,
        skip_during_backtest=True,
    )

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

    trade_partial_close = TradePartialCloseSubscriber(
        get_trading_engine=get_trading_engine,
    )
    event_bus.subscribe(
        "TradePartialCloseEvent", trade_partial_close.handle, skip_during_backtest=True
    )

    # Ripping trade detection — TTS + push when trade is trending hard after TP1
    trade_ripping = TradeRippingSubscriber(
        get_trading_engine=get_trading_engine,
    )
    event_bus.subscribe(
        "TradePartialCloseEvent", trade_ripping.handle_partial_close, skip_during_backtest=True
    )
    event_bus.subscribe(
        "TradeClosedEvent", trade_ripping.handle_trade_closed, skip_during_backtest=True
    )
    event_bus.subscribe(
        "PriceUpdatedEvent", trade_ripping.handle_price_update, skip_during_backtest=True
    )

    # Level cross detection — TTS when 1m candle closes through structural levels
    if get_db_pool:
        from subscribers.level_cross_subscriber import LevelCrossSubscriber

        level_cross = LevelCrossSubscriber(get_db_pool=get_db_pool)
        event_bus.subscribe("PriceUpdatedEvent", level_cross.handle, skip_during_backtest=True)

    # SPX 0DTE BB %B detection — signals for manual options trading
    if get_db_pool:
        from services.detection.spx_bb_detector import SPXBBDetector

        spx_bb_detector = SPXBBDetector(get_db_pool=get_db_pool)
        event_bus.subscribe("PriceUpdatedEvent", spx_bb_detector.handle, skip_during_backtest=True)

    trade_updated = TradeSettingsChangedSubscriber()
    event_bus.subscribe(
        "TradeSettingsChangedEvent", trade_updated.handle, skip_during_backtest=True
    )

    # Trade state service events (Phase 1 of airtight plan — dormant until
    # callers migrate. Subscribers wired so the structural pairing holds.)
    trade_promoted = TradePromotedToOpenSubscriber()
    event_bus.subscribe(
        "TradePromotedToOpenEvent", trade_promoted.handle, skip_during_backtest=True
    )

    trade_closing = TradeClosingSubscriber()
    event_bus.subscribe("TradeClosingEvent", trade_closing.handle, skip_during_backtest=True)

    trade_closing_reverted = TradeClosingRevertedSubscriber()
    event_bus.subscribe(
        "TradeClosingRevertedEvent",
        trade_closing_reverted.handle,
        skip_during_backtest=True,
    )

    trade_cancelled = TradeCancelledSubscriber()
    event_bus.subscribe("TradeCancelledEvent", trade_cancelled.handle, skip_during_backtest=True)

    # Alert event subscribers - TTS announcement (skip_during_backtest)
    alert_tts = TradeAlertTTSSubscriber()
    event_bus.subscribe("TradeAlertStoredEvent", alert_tts.handle, skip_during_backtest=True)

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

    # Dynamic level updates (VWAP → open trade targets/stops) — live only
    if get_db_pool and get_trading_engine:
        from subscribers.dynamic_level_subscriber import DynamicLevelSubscriber

        dynamic_level = DynamicLevelSubscriber(
            get_db_pool=get_db_pool,
            get_trading_engine=get_trading_engine,
        )
        event_bus.subscribe("LevelUpdatedEvent", dynamic_level.handle, skip_during_backtest=True)

    # Market event subscribers (skip_during_backtest — not fired during backtest)
    gap_detected = GapDetectedSubscriber()
    event_bus.subscribe("GapDetectedEvent", gap_detected.handle, skip_during_backtest=True)

    log_info(
        "Event subscribers registered: PriceUpdatedEvent, TradePendingEvent, "
        "TradeTriggeredEvent, TradeOpenedEvent, TradeClosedEvent, TradePartialCloseEvent, TradeSettingsChangedEvent, "
        "TradeAlertStoredEvent (TTS), TradeAlertQualifiedEvent, TradeAlertDisqualifiedEvent, "
        "ProfileConfigChangedEvent, GapDetectedEvent, "
        "PositionReconciliationSubscriber, OnCompressionSubscriber"
    )
