"""
Event Subscribers

Handlers that subscribe to events from the EventBus.
Event names ALWAYS match the class name exactly.

Subscribers:
- PriceUpdatedEvent: WebSocket broadcast, trade monitoring, positions snapshot
- Trade lifecycle events: WebSocket broadcast, TTS announcements
- TradeAlertQualifiedEvent/TradeAlertDisqualifiedEvent: Frontend notifications
- ProfileConfigChangedEvent: Config reload, TTS
- GapDetectedEvent / GapFilledEvent: Frontend notifications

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
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import TYPE_CHECKING, Callable, Optional, cast

import asyncpg

from domain.types import JsonValue, TradeRow
from services.broadcaster import send_to_frontend, should_suppress_broadcast
from events import (
    EventBus,
    FvgNewEvent,
    GapDetectedEvent,
    GapFilledEvent,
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
from schemas.notifications import event_for_source
from services.notification_preferences import send_event_push, tts_enabled
from services.tts_service import announce
from utils.transformers import serialize_for_json, transform_target_fields
from utils.tts_formatters import (
    format_nwc_for_push,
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
                if await tts_enabled("lifecycle.closes"):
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
            if await tts_enabled("lifecycle.opens"):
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

            if await tts_enabled("lifecycle.approval"):
                announce(
                    format_pending_approval_trade_for_tts(
                        event.trade,
                        event.alert_source,
                        approval_reasons=event.approval_reasons,
                        approval_window_end=event.approval_window_end,
                    ),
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
                await send_event_push("lifecycle.approval", "Trade Approval Required", body)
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

            if await tts_enabled("lifecycle.opens"):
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

            if await tts_enabled("lifecycle.opens"):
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
                await send_event_push("lifecycle.opens", "Trade Opened", body)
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
            # A remaining=0 partial is the terminal bracket fill — the
            # TradeClosedEvent always covers it (and publishes either just
            # before this partial, defeating consume_for_close, or shortly
            # after once closure_ready flips). Never solo-announce it; doing
            # so produced the duplicate "Closed N contracts … 0 remaining"
            # noise after the trade-close summary already spoke. Only a
            # genuinely-asymmetric partial (one bracket TP'd, the other still
            # working → remaining>0) is spoken solo here.
            if partial.remaining_quantity == 0:
                continue
            if not await tts_enabled("lifecycle.partials"):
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
    event's own reason. The close event's reason is now meaningful for
    Path 1/2 closes too (`_resolve_close_reason` derives it from the
    trade_exits rows), so this buffer-derived path is a redundant cross-check
    rather than the only signal.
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
            if await tts_enabled("lifecycle.closes"):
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
                await send_event_push("lifecycle.closes", "Trade Closed", body)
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
            if await tts_enabled("lifecycle.partials"):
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
                    await send_event_push("lifecycle.partials", "Partial Close", body)
                except Exception:  # noqa: BLE001 - push must never block
                    log_error("Failed to send partial close push notification")

        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error in TradePartialCloseSubscriber: {e}")  # noqa: E501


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

            if await tts_enabled("lifecycle.opens"):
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
            if await tts_enabled("lifecycle.cancels"):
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

            if not await tts_enabled(event_for_source(event.source)):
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


def _adzx_lines(event: TradeAlertStoredEvent) -> tuple[str, str, str, str]:
    """Resolve (line, weighted_dir, unweighted_dir, weighted_dir_or_unwtd) for an
    ADZX cross. On a composite ("both") the two AD values' signs at the cross
    give each line's fresh direction; otherwise event.direction is the crossing
    line's direction.
    """
    meta = event.metadata or {}
    line = str(meta.get("line", "weighted"))
    primary = "bullish" if event.direction == "bullish" else "bearish"
    w = meta.get("weighted_ad")
    uw = meta.get("unweighted_ad")
    w_dir = ("bullish" if w >= 0 else "bearish") if isinstance(w, (int, float)) else primary
    uw_dir = ("bullish" if uw >= 0 else "bearish") if isinstance(uw, (int, float)) else primary
    return line, w_dir, uw_dir, primary


def _adzx_tts(event: TradeAlertStoredEvent) -> str:
    """Spoken text for an ADZX zero-line cross. 'A.D.' is dotted so Polly says
    'ay-dee'; the line that crossed is named (weighted = histogram, unweighted =
    blue line) — never a bare 'A.D.'."""
    line, w_dir, uw_dir, primary = _adzx_lines(event)
    if line == "weighted":
        return f"Weighted A.D. {primary} zero cross on {event.ticker}."
    if line == "unweighted":
        return f"Unweighted A.D. {primary} zero cross on {event.ticker}."
    if w_dir == uw_dir:
        return f"Weighted and unweighted A.D. {w_dir} zero cross on {event.ticker}."
    return (
        f"Weighted and unweighted A.D. divergent zero cross on {event.ticker} — "
        f"weighted {w_dir}, unweighted {uw_dir}."
    )


def _adzx_push(event: TradeAlertStoredEvent) -> tuple[str, str]:
    """(title, body) for the ADZX P1 push. Body carries both signed AD values."""
    line, w_dir, uw_dir, primary = _adzx_lines(event)
    meta = event.metadata or {}
    w = meta.get("weighted_ad")
    uw = meta.get("unweighted_ad")
    w_str = f"{w:+.1f}" if isinstance(w, (int, float)) else "?"
    uw_str = f"{uw:+.1f}" if isinstance(uw, (int, float)) else "?"
    if line == "weighted":
        title = f"{event.ticker} — Weighted AD {primary} zero cross @ {event.price:.2f}"
        body = f"wtd {w_str} · unwtd {uw_str}"
    elif line == "unweighted":
        title = f"{event.ticker} — Unweighted AD {primary} zero cross @ {event.price:.2f}"
        body = f"wtd {w_str} · unwtd {uw_str}"
    elif w_dir == uw_dir:
        title = f"{event.ticker} — Weighted + unweighted AD {w_dir} zero cross @ {event.price:.2f}"
        body = f"wtd {w_str} · unwtd {uw_str}"
    else:
        title = f"{event.ticker} — Divergent AD zero cross @ {event.price:.2f}"
        body = f"wtd {w_dir} {w_str} · unwtd {uw_dir} {uw_str}"
    return title, body


def _dual_shape_meta(event: TradeAlertStoredEvent) -> tuple[Mapping[str, object], bool]:
    """Return (source_dict, is_confirmed) for LRCTAG/HTFPVTSWP pushes. The raw
    tag/sweep carries flat metadata; the confirmed reversal nests it under
    `htf_mean_reversion`. Callers read the returned dict regardless of shape."""
    meta = event.metadata or {}
    hmr = meta.get("htf_mean_reversion")
    if isinstance(hmr, dict):
        return hmr, True
    return meta, False


_DIRECTION_LABELS = {"bullish": "Bullish", "bearish": "Bearish", "neutral": "Neutral"}


def _trc_event_phrase(event: TradeAlertStoredEvent, *, tts: bool = False) -> str:
    """Noun phrase for a TRC alert by its trigger: the regime flip ("initial")
    → "trend regime change"; the emergence re-entry ("re-entry") → "trend regime
    re-entry". Absent trigger → the regime-change phrasing.

    `tts=True` respells "regime" phonetically — the Polly generative engine says
    "REH-jim" otherwise; "reh-jeem" yields the intended "ruh-JEEM". Same plain-text
    pronunciation workaround used for "B B reversal" / "A.D." (no reliable SSML on
    generative). The push (read on a phone screen) keeps the real spelling."""
    meta = event.metadata or {}
    word = "reh-jeem" if tts else "regime"
    suffix = "re-entry" if meta.get("trigger") == "re-entry" else "change"
    return f"trend {word} {suffix}"


class TradeAlertTTSSubscriber:
    """Announces trade alerts via TTS + dispatches per-source push notifications."""

    async def handle(self, event: TradeAlertStoredEvent) -> None:
        """Announce trade alert via TTS + push (skip during backtest)."""
        if event.time_context is not None:
            return

        try:
            # TTS is the baseline alert mechanism — every trade alert flows
            # here, gated by per-source tts_enabled() preference. Push (below)
            # is a special subset on top: a phone notification for sources
            # that warrant escalation beyond TTS.
            if await tts_enabled(event_for_source(event.source)):
                direction_label = _DIRECTION_LABELS.get(event.direction or "", "Bearish")
                if event.source == "TRC":
                    msg = (
                        f"{direction_label} {_trc_event_phrase(event, tts=True)} on "
                        f"{event.ticker} at {event.price:.2f}"
                    )
                elif event.source == "ADZX":
                    msg = _adzx_tts(event)
                else:
                    msg = format_trade_alert_for_tts(
                        source=event.source,
                        ticker=event.ticker,
                        direction=event.direction,
                        price=event.price,
                        message=event.message,
                    )
                announce(msg, icons="💥")

            # Push notification for SPX 0DTE reversal alerts (manual options signals)
            if event.source in ("SPX_0DTE_REV_CROSS", "SPX_0DTE_REV_DIV"):
                atm = round(event.price / 5) * 5 if event.price else 0
                cp = "C" if event.direction == "bullish" else "P"
                sig = "CROSS" if event.source == "SPX_0DTE_REV_CROSS" else "DIV"
                direction_label = "Bullish" if event.direction == "bullish" else "Bearish"
                title = f"SPX 0DTE {sig} ({direction_label})"
                body = f"Buy {atm}{cp}"
                await send_event_push(event_for_source(event.source), title, body)

            # Push for TRC regime change — P1 (Apple Watch buzz, not
            # screen-takeover). Regime changes are context, not actionable on
            # their own. TRC is the sole "trend regime change" voice (VMVTREG's
            # TTS + push were retired 2026-06-13 — it lagged too much). Only the
            # INITIAL flip pushes; emergence re-entries (trigger="re-entry") are
            # lower-conviction re-fires that stay TTS + Alerts-page only.
            if event.source == "TRC" and (event.metadata or {}).get("trigger") != "re-entry":
                direction_label = _DIRECTION_LABELS.get(event.direction or "", "Bearish")
                push_title = (
                    f"{direction_label} {_trc_event_phrase(event)} on "
                    f"{event.ticker} at {event.price:.2f}"
                )
                await send_event_push(event_for_source(event.source), push_title, push_title)

            # Push for LRCTAG — linreg band tag/reversal. P1 to buzz the Apple
            # Watch. Title carries the tagged side (upper/lower) + price; body
            # shows the channel slope so the operator can tell with-trend
            # overextension from counter-trend pullback at a glance. The raw tag
            # carries flat metadata; the confirmed reversal nests everything
            # under `htf_mean_reversion` — read whichever shape is present.
            if event.source == "LRCTAG":
                src, confirmed = _dual_shape_meta(event)
                side = src.get("side") or ("upper" if event.direction == "bearish" else "lower")
                slope_dir = src.get("slope_dir", "")
                kind = "reversal" if confirmed else "tag"
                title = f"{event.ticker} LRC {side} band {kind} at {event.price:.2f}"
                body = f"{slope_dir} channel" if slope_dir else title
                await send_event_push(event_for_source(event.source), title, body)

            # Push for HTFPVTSWP — HTF pivot sweep (External Range Liquidity).
            # P1 to buzz the Apple Watch. Title carries direction-friendly
            # framing (low taken = bull setup, high taken = bear setup). Same
            # dual-shape metadata as LRCTAG: raw sweep is flat, confirmed
            # reversal nests under `htf_mean_reversion`.
            if event.source == "HTFPVTSWP":
                src, confirmed = _dual_shape_meta(event)
                tf = src.get("chart_tf", "")
                side = "low" if event.direction == "bullish" else "high"
                setup = "Bull" if event.direction == "bullish" else "Bear"
                kind = "reversal" if confirmed else "sweep"
                tf_label = f"{tf} " if tf else ""
                title = f"{event.ticker} HTF pivot {kind} — {tf_label}{side} at {event.price:.2f}"
                body = f"{setup} setup (HTF {side} taken)"
                await send_event_push(event_for_source(event.source), title, body)

            # Push for ADZX — PB Weighted AD zero-line cross. P1 (Apple Watch
            # buzz). Title names the line(s) that crossed; body carries both AD
            # values so the divergence is readable without expanding.
            if event.source == "ADZX":
                title, body = _adzx_push(event)
                await send_event_push(event_for_source(event.source), title, body)

            # Push for NWC — the indicator stamps metadata.push only for TFs at/above its
            # push threshold (≥15m); 5m/lower formations stay TTS-only. send_event_push
            # no-ops when the operator has NWC push toggled off (master kill-switch).
            meta = event.metadata or {}
            if event.source == "NWC" and meta.get("push"):
                title, body = format_nwc_for_push(
                    event.ticker,
                    str(meta.get("label") or "noteworthy candle"),
                    event.direction,
                    str(meta.get("tf") or ""),
                    event.price,
                )
                await send_event_push(event_for_source(event.source), title, body)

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


class GapDetectedSubscriber:
    """Forwards gap detection events to frontend + TTS."""

    async def handle(self, event: GapDetectedEvent) -> None:
        try:
            if not should_suppress_broadcast():
                await send_to_frontend(
                    "GapDetectedEvent",
                    {
                        "ticker": event.ticker,
                        "distance": event.distance,
                        "direction": event.direction,
                        "fill_price": event.fill_price,
                        "created_at": event.created_at.isoformat(),
                    },
                )

            if await tts_enabled("market.gaps"):
                announce(
                    f"{event.ticker} gap {event.direction}. {abs(event.distance):.1f} points.",
                    icons="📊",
                )
        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error broadcasting gap detection: {e}")


class GapFilledSubscriber:
    """Forwards gap fills to frontend so the dashboard drops the closed gap."""

    async def handle(self, event: GapFilledEvent) -> None:
        try:
            if not should_suppress_broadcast():
                await send_to_frontend(
                    "GapFilledEvent",
                    {
                        "ticker": event.ticker,
                        "distance": event.distance,
                        "direction": event.direction,
                        "fill_price": event.fill_price,
                        "created_at": event.created_at.isoformat(),
                        "filled_at": event.filled_at.isoformat(),
                    },
                )
        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error broadcasting gap fill: {e}")


class FvgNewSubscriber:
    """TTS + P1 push when a new FVG zone is confirmed by the indicator."""

    async def handle(self, event: FvgNewEvent) -> None:
        try:
            if not should_suppress_broadcast():
                await send_to_frontend(
                    "FvgNewEvent",
                    {
                        "ticker": event.ticker,
                        "zone_id": event.zone_id,
                        "zone_type": event.zone_type,
                        "top_price": event.top_price,
                        "bottom_price": event.bottom_price,
                        "timestamp": event.timestamp.isoformat(),
                    },
                )

            low, high = event.bottom_price, event.top_price
            if await tts_enabled("market.fvg_new"):
                announce(
                    f"{event.ticker} new {event.zone_type} zone, {low:.0f} to {high:.0f}.",
                    icons="🎯",
                )

            title = f"{event.ticker} — new {event.zone_type} FVG zone"
            body = f"{low:.2f} – {high:.2f} (width {high - low:.2f})"
            await send_event_push("market.fvg_new", title, body)
        except Exception as e:  # noqa: BLE001 - event handler boundary
            log_error(f"Error in FvgNewSubscriber: {e}")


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

    # EMATAG native detector — emits trade alerts off the price stream.
    # Runs in both live and backtest (the backtester replays PriceUpdatedEvent),
    # so it generates its own alerts during a backtest with no pre-seeding.
    if get_db_pool is not None and get_profile_config_service is not None:
        from subscribers.ematag_detector_subscriber import EMATagDetectorSubscriber

        ematag_detector = EMATagDetectorSubscriber(
            get_db_pool=get_db_pool,
            get_profile_config_service=get_profile_config_service,
        )
        event_bus.subscribe("PriceUpdatedEvent", ematag_detector.handle)  # Both live and backtest

    # Native confluence detector — advisory CONF notifications off the price stream.
    # LIVE ONLY (skip_during_backtest): reads levels + directional overlays, never
    # opens a trade (publish_event=False).
    if get_db_pool is not None:
        from subscribers.confluence_detector_subscriber import ConfluenceDetectorSubscriber

        confluence_detector = ConfluenceDetectorSubscriber(get_db_pool=get_db_pool)
        event_bus.subscribe(
            "PriceUpdatedEvent", confluence_detector.handle, skip_during_backtest=True
        )

        from subscribers.level_cross_subscriber import LevelCrossSubscriber

        level_cross = LevelCrossSubscriber(get_db_pool=get_db_pool)
        event_bus.subscribe("PriceUpdatedEvent", level_cross.handle, skip_during_backtest=True)

        # Opening-gap fill detection. LIVE ONLY: backtests read gap state from
        # TimeContext, and `gaps` has no backtest_run_id to isolate a replay's writes.
        from subscribers.gap_fill_subscriber import GapFillSubscriber

        gap_fill = GapFillSubscriber(get_db_pool=get_db_pool)
        event_bus.subscribe("PriceUpdatedEvent", gap_fill.handle, skip_during_backtest=True)

        # Native scenario detectors — advisory setup alerts (Prior-RTH Failed Breakout).
        # LIVE ONLY: aggregates the price stream into 5m bars, never opens a trade.
        from subscribers.scenario_detector_subscriber import ScenarioDetectorSubscriber

        scenario_detector = ScenarioDetectorSubscriber(get_db_pool=get_db_pool)
        event_bus.subscribe(
            "PriceUpdatedEvent", scenario_detector.handle, skip_during_backtest=True
        )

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

    # Market event subscribers (skip_during_backtest — not fired during backtest)
    gap_detected = GapDetectedSubscriber()
    event_bus.subscribe("GapDetectedEvent", gap_detected.handle, skip_during_backtest=True)

    gap_filled = GapFilledSubscriber()
    event_bus.subscribe("GapFilledEvent", gap_filled.handle, skip_during_backtest=True)

    fvg_new = FvgNewSubscriber()
    event_bus.subscribe("FvgNewEvent", fvg_new.handle, skip_during_backtest=True)

    log_info(
        "Event subscribers registered: PriceUpdatedEvent, TradePendingEvent, "
        "TradeTriggeredEvent, TradeOpenedEvent, TradeClosedEvent, TradePartialCloseEvent, TradeSettingsChangedEvent, "
        "TradeAlertStoredEvent (TTS), TradeAlertQualifiedEvent, TradeAlertDisqualifiedEvent, "
        "ProfileConfigChangedEvent, GapDetectedEvent, FvgNewEvent, "
        "PositionReconciliationSubscriber, OnCompressionSubscriber"
    )
