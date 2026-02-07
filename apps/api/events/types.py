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

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, List, Optional

from domain.types import TradeRow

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
    # Account filter for trade monitoring (e.g., "Backtest" for backtesting)
    account_name: Optional[str] = None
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
class TradeScaleOutEvent:
    """
    Trade scale-out - partial exit at target.

    Publishers:
        - services/trading/trade_service.py (scale-out exit)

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
class TradeSettingsChangedEvent:
    """
    Trade settings changed - stop/target/breakeven settings modified on open trade.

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
    raw_score: int  # Raw score from indicator (pre-qualification)
    price: Optional[float]
    icons: str
    timestamp: datetime
    # For backtesting: provides historical data lookups
    time_context: Optional["TimeContext"] = None
    # Backtest run ID: when present, use profile from backtest_runs table
    backtest_run_id: Optional[str] = None
    # Skip full qualification pipeline (multi-day backtest optimization)
    skip_qualification: bool = False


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
    raw_score: int
    qualified_score: int
    price: Optional[float]
    icons: str
    timestamp: datetime
    trade_alert_qualification_id: Optional[str] = None  # UUID of stored qualification record
    qualification_details: Optional[dict] = None
    qualification_tags: Optional[List[str]] = None
    # If a trade was opened as a result
    trade_opened: bool = False
    trade_id: Optional[str] = None
    # For backtesting: provides historical data lookups
    time_context: Optional["TimeContext"] = None
    # Backtest run ID: when present, use profile from backtest_runs table
    backtest_run_id: Optional[str] = None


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
    raw_score: int
    qualified_score: int
    price: Optional[float]
    icons: str
    timestamp: datetime
    disqualification_reason: str
    qualification_details: Optional[dict] = None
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
class MarketConditionsChangedEvent:
    """
    Market conditions changed - emitted when TradingView sends conditions update.

    Publishers:
        - handlers/alerts.py (MAC alert type)

    Subscribers:
        - WebSocket broadcast
    """

    ticker: str
    conditions: dict  # opinion_score, momentum, volatility, etc.
    timestamp: datetime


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


# =============================================================================
# Error Events
# =============================================================================


@dataclass
class ErrorRaisedEvent:
    """
    Error raised - emitted when an error occurs that the frontend should know about.

    Publishers:
        - ErrorService (centralized error reporting)
        - Various error handlers (legacy)

    Subscribers:
        - WebSocket broadcast (ErrorRaisedSubscriber)
    """

    message: str
    timestamp: datetime
    context: Optional[str] = None  # e.g., "alert_processing", "trade_execution"
    severity: str = "error"  # "critical", "error", "warning"
    error_code: Optional[str] = None  # e.g., "EMA_CHECK_FAILED"
    details: Optional[dict] = None  # Additional context (trade_id, ticker, etc.)
    traceback: Optional[str] = None  # Full stack trace (for critical errors)
    id: Optional[str] = None  # Database ID for unique error (for dismiss functionality)


# =============================================================================
# Confirmation Events
# =============================================================================


@dataclass
class TradeConfirmationRequiredEvent:
    """
    Trade confirmation required - emitted when a trade needs manual approval.

    Publishers:
        - handlers/alerts.py (when trade is past last entry time)

    Subscribers:
        - WebSocket broadcast
    """

    alert_id: str
    alert: dict
    qualified_score: int
    qualification_tags: List[str]
    reason: str
    timestamp: datetime
