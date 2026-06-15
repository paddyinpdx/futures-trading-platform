"""
Event Types - Dataclass definitions for all application events.

Naming convention: [Resource][PastTenseVerb]Event
- The event class name IS the event name used everywhere
- publish("PriceUpdatedEvent", event)
- subscribe("PriceUpdatedEvent", handler)
- send_to_frontend("PriceUpdatedEvent", data)
- Frontend type: "PriceUpdatedEvent"

Keep in sync with apps/web/src/types/events.ts for WebSocket events.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, List, Optional

from domain.types import JsonValue, TradeAlertMetadataDict, TradeRow

if TYPE_CHECKING:
    from context import TimeContext


# =============================================================================
# Price Events
# =============================================================================


@dataclass
class PriceUpdatedEvent:
    """
    Price updated - emitted on every price tick from data providers.

    Publishers:
        - services/price_processor.py
        - Backtester (historical price replay)

    Subscribers:
        - WebSocket broadcast (PriceUpdate to frontend)
        - Trade monitoring (check exits)
        - Positions snapshot (P&L updates)
    """

    ticker: str
    price: float
    timestamp: datetime
    source: Optional[str] = None
    # For backtesting: provides time-aware data lookups at simulated time
    time_context: Optional["TimeContext"] = None
    # Backtest run ID: when present, use profile from backtest_runs table
    backtest_run_id: Optional[str] = None


# =============================================================================
# Trade Lifecycle Events
# =============================================================================


@dataclass
class TradePendingEvent:
    """
    Trade pending - limit order created, waiting for trigger price.

    Publishers:
        - handlers/alerts.py (when entry_price_mode is limit)

    Subscribers:
        - WebSocket broadcast
        - TTS announcement
    """

    trade: TradeRow  # Full trade data
    timestamp: datetime
    time_context: Optional["TimeContext"] = None
    backtest_run_id: Optional[str] = None
    alert_source: Optional[str] = None  # Trade alert source (FVGREV, BBREV, PWR, etc.)


@dataclass
class TradePendingApprovalEvent:
    """
    Trade created in pending_approval state — qualified alert arrived while
    the active profile's approval window was active. No IBKR order has been
    placed; the operator must approve via POST /trades/{id}/approve to
    promote the trade to 'pending' and submit a LMT bracket to the broker.

    Publishers:
        - services/trading/trade_service.py (create_limit_order_for_approval_required_trade_alert)

    Subscribers:
        - WebSocket broadcast
        - TTS announcement
    """

    trade: TradeRow  # Full trade data
    timestamp: datetime
    time_context: Optional["TimeContext"] = None
    alert_source: Optional[str] = None  # Trade alert source (FVGREV, BBREV, PWR, etc.)
    # Why approval is required (rendered into the TTS heads-up): any of
    # "window" (approval_window), "bias" (directional_bias), "gated" (indicator).
    approval_reasons: list[str] = field(default_factory=list)
    approval_window_end: Optional[str] = None  # HH:MM PT, when "window" is a reason


@dataclass
class TradeTriggeredEvent:
    """
    Trade triggered - pending limit order hit its price, now opening.

    Publishers:
        - services/trading/trade_service.py (pending order monitoring)

    Subscribers:
        - WebSocket broadcast
        - TTS announcement
    """

    trade: TradeRow  # Full trade data
    timestamp: datetime
    time_context: Optional["TimeContext"] = None
    backtest_run_id: Optional[str] = None
    alert_source: Optional[str] = None  # Trade alert source (FVGREV, BBREV, PWR, etc.)


@dataclass
class TradeOpenedEvent:
    """
    Trade opened - trade entry executed.

    Publishers:
        - handlers/alerts.py (immediate entry)
        - services/trading/trade_service.py (triggered from pending)

    Subscribers:
        - WebSocket broadcast
        - TTS announcement
        - Positions snapshot update
    """

    trade: TradeRow  # Full trade data
    timestamp: datetime
    time_context: Optional["TimeContext"] = None
    backtest_run_id: Optional[str] = None
    alert_source: Optional[str] = None  # Trade alert source (FVGREV, BBREV, PWR, etc.)
    # Alert metadata for frontend broadcast (alert data + qualification details)
    alert_metadata: Optional[dict[str, JsonValue]] = None


@dataclass
class TradeClosedEvent:
    """
    Trade closed - trade exited (stop, target, manual, EOD).

    Publishers:
        - services/trading/trade_service.py (exit conditions)
        - routers/trading.py (manual close)

    Subscribers:
        - WebSocket broadcast
        - TTS announcement
        - Positions snapshot update
        - Backtester (result collection)
    """

    trade: TradeRow  # Full trade data including exit info
    exit_reason: str  # "stop_loss", "profit_target", "manual", "eod", etc.
    timestamp: datetime
    time_context: Optional["TimeContext"] = None
    backtest_run_id: Optional[str] = None


@dataclass
class TradePartialCloseEvent:
    """
    Trade partial close - partial exit at take-profit target.

    Publishers:
        - services/trading/trade_service.py (partial close)

    Subscribers:
        - WebSocket broadcast
        - TTS announcement
    """

    trade_id: str
    ticker: str
    direction: str
    quantity: int  # contracts closed
    remaining_quantity: int
    exit_price: float
    exit_reason: str  # "target_1", "target_2", etc.
    pnl_points: float
    pnl_dollars: float
    timestamp: datetime
    time_context: Optional["TimeContext"] = None


@dataclass
class TradePromotedToOpenEvent:
    """
    Trade promoted from pending → open via LMT entry-bracket fill.

    Distinct from TradeOpenedEvent (which fires on initial trade creation).
    A LMT trade is created at status='pending'; when the broker fills the
    entry parent, BracketController flips status to 'open'. The
    awaiting_entry → open substep is derived from keryx_orders /
    ibkr_orders (see services.trading.bracket_state_derivation).

    Published by: services.trading.trade_state_service.promote_pending_to_open

    Subscribers:
        - WebSocket broadcast (position_promoted)
        - TTS announcement
    """

    trade: TradeRow
    timestamp: datetime
    time_context: Optional["TimeContext"] = None
    backtest_run_id: Optional[str] = None
    alert_source: Optional[str] = None


@dataclass
class TradeClosingEvent:
    """
    Trade entering 'closing' state — exit market order in flight.

    Status: open → closing. Bookkeeping is pinned; IBKR has been asked to
    flatten the remaining position; finalize fires on the exit fill.

    Published by: services.trading.trade_state_service.enter_closing

    Subscribers:
        - WebSocket broadcast (drives the "Closing…" badge on the position card)
    """

    trade: TradeRow
    reason: str  # 'operator_close', 'eod', 'circuit_breaker', etc.
    timestamp: datetime
    time_context: Optional["TimeContext"] = None
    backtest_run_id: Optional[str] = None


@dataclass
class TradeClosingRevertedEvent:
    """
    Trade reverted from 'closing' back to 'open' — exit order failed/aborted.

    Status: closing → open. The exit order send failed (broker rejection,
    position guard tripped, etc.) so we restore the trade to its prior state.

    Published by: services.trading.trade_state_service.revert_closing

    Subscribers:
        - WebSocket broadcast (clears the "Closing…" badge)
    """

    trade: TradeRow
    timestamp: datetime
    reason: Optional[str] = None
    time_context: Optional["TimeContext"] = None
    backtest_run_id: Optional[str] = None


@dataclass
class TradeCancelledEvent:
    """
    Trade cancelled.

    Pending LMT trades that never filled. The status enum has a single
    'cancelled' terminal-for-pending value; substate distinctions are
    carried by `reason`.

    Published by: services.trading.trade_state_service.cancel

    Subscribers:
        - WebSocket broadcast (position_removed)
        - TTS announcement
    """

    trade: TradeRow
    reason: str  # 'manual', 'eod', 'price_invalidated', 'expired', etc.
    timestamp: datetime
    time_context: Optional["TimeContext"] = None
    backtest_run_id: Optional[str] = None


@dataclass
class TradeSettingsChangedEvent:
    """
    Trade settings changed - stop/target/exit settings modified on open trade.

    Publishers:
        - routers/trading.py (PATCH endpoints)

    Subscribers:
        - WebSocket broadcast
    """

    trade: TradeRow  # Full trade data
    timestamp: datetime
    changed_fields: Optional[List[str]] = None


# =============================================================================
# Alert Events
# =============================================================================


@dataclass
class TradeAlertStoredEvent:
    """
    Trade alert stored - raw alert received and persisted, ready for qualification.

    This is the entry point for the event-driven alert flow:
    1. Handler receives webhook → calls AlertService.store_trade_alert()
    2. AlertService stores alert → publishes TradeAlertStoredEvent
    3. AlertQualifierSubscriber qualifies → publishes TradeAlertQualifiedEvent
    4. TradeSubscriber decides → calls TradeManagementService.open_trade()

    For backtesting, the backtester publishes this event for historical alerts.

    Publishers:
        - services/alerts/alert_service.py (after storing)
        - Backtester (historical alert replay)

    Subscribers:
        - subscribers/alert_qualifier_subscriber.py (qualification)
        - subscribers/tts_subscriber.py (TTS announcement)
    """

    alert_id: str
    ticker: str
    source: str
    message: str
    direction: Optional[str]
    price: Optional[float]
    icons: str
    timestamp: datetime
    # For backtesting: provides historical data lookups
    time_context: Optional["TimeContext"] = None
    # Backtest run ID: when present, use profile from backtest_runs table
    backtest_run_id: Optional[str] = None
    # Skip full qualification pipeline (multi-day backtest optimization)
    skip_qualification: bool = False
    # Alert-specific metadata (FVGREV: zone data, NWC: candle OHLC)
    metadata: Optional[TradeAlertMetadataDict] = None


@dataclass
class TradeAlertQualifiedEvent:
    """
    Trade alert qualified - alert passed qualification, may open trade.

    Publishers:
        - AlertQualifierSubscriber (after qualification)

    Subscribers:
        - TradeOpeningSubscriber (opens trade)
        - WebSocket broadcast (alert list update)
    """

    alert_id: str
    ticker: str
    source: str
    message: str
    direction: Optional[str]
    price: Optional[float]
    icons: str
    timestamp: datetime
    trade_alert_qualification_id: Optional[str] = None  # UUID of stored qualification record
    qualification_details: Optional[dict[str, JsonValue]] = None
    qualification_tags: Optional[List[str]] = None
    # If a trade was opened as a result
    trade_opened: bool = False
    trade_id: Optional[str] = None
    # For backtesting: provides historical data lookups
    time_context: Optional["TimeContext"] = None
    # Backtest run ID: when present, use profile from backtest_runs table
    backtest_run_id: Optional[str] = None
    # Alert-specific metadata (FVGREV: zone data, NWC: candle OHLC)
    metadata: Optional[TradeAlertMetadataDict] = None


@dataclass
class TradeAlertDisqualifiedEvent:
    """
    Trade alert disqualified - alert failed qualification, no trade.

    Publishers:
        - AlertQualifierSubscriber (after qualification)

    Subscribers:
        - WebSocket broadcast (alert list update)
    """

    alert_id: str
    ticker: str
    source: str
    message: str
    direction: Optional[str]
    price: Optional[float]
    icons: str
    timestamp: datetime
    disqualification_reason: str
    qualification_details: Optional[dict[str, JsonValue]] = None
    # For backtesting: provides historical data lookups
    time_context: Optional["TimeContext"] = None
    # Backtest run ID: when present, use profile from backtest_runs table
    backtest_run_id: Optional[str] = None


# =============================================================================
# Configuration Events
# =============================================================================


@dataclass
class ProfileConfigChangedEvent:
    """
    Profile configuration changed - emitted on profile activation or settings update.

    Publishers:
        - routers/trading_profiles.py (profile activation/update)

    Subscribers:
        - Config reload
        - TTS announcement
    """

    profile_name: str
    reason: str  # "activated", "settings_updated"
    timestamp: datetime
    changed_fields: Optional[List[str]] = None


# =============================================================================
# Market Events
# =============================================================================


@dataclass
class ZoneFilledEvent:
    """
    Zone filled - price filled an FVG or gap zone.

    Publishers:
        - schedulers/prices.py (zone fill detection)

    Subscribers:
        - WebSocket broadcast (future)
    """

    ticker: str
    zone_id: str
    zone_type: str  # "fvg_up", "fvg_down", "gap_up", "gap_down"
    top_price: float
    bottom_price: float
    fill_price: float
    timestamp: datetime


@dataclass
class LevelUpdatedEvent:
    """
    Level updated - short-period VWAP level (rvw_d, 2dvw) received a new price.

    Publishers:
        - services/alerts/context_alert_service.py (after storing level)

    Subscribers:
        - subscribers/dynamic_level_subscriber.py (updates open trades)
    """

    ticker: str
    level_name: str  # "rvw_d" or "2dvw"
    new_price: float  # Already tick-rounded
    source: str  # "RVW" or "2DVW"
    timestamp: datetime


@dataclass
class GapDetectedEvent:
    """
    Session gap detected - emitted at market open when price gaps.

    Publishers:
        - handlers/alerts.py (gap detection from TradingView)

    Subscribers:
        - WebSocket broadcast
    """

    ticker: str
    gap_type: str  # "gap_up", "gap_down"
    gap_size: float
    open_price: float
    previous_close: float
    timestamp: datetime


@dataclass
class FvgNewEvent:
    """
    New FVG zone confirmed by the indicator.

    Publishers:
        - services/alerts/context_alert_service.py (after FVGNEW zone insert)

    Subscribers:
        - subscribers/price_subscriber.py (FvgNewSubscriber: TTS, push, frontend)
    """

    ticker: str
    zone_id: str
    zone_type: str  # "demand" or "supply"
    top_price: float
    bottom_price: float
    timestamp: datetime


@dataclass
class GapFilledEvent:
    """
    Session gap filled - emitted when price fills the opening gap.

    Publishers:
        - schedulers/prices.py (gap fill detection)

    Subscribers:
        - WebSocket broadcast
    """

    ticker: str
    gap_type: str  # "gap_up", "gap_down"
    gap_size: float
    fill_price: float
    timestamp: datetime
