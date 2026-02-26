"""
TypedDict definitions for internal data structures.

These provide static type checking without runtime validation overhead.
Use Pydantic (in schemas/) for data crossing system boundaries.

TypedDicts are used for:
- Database rows returned from repositories
- Internal data transformations
- Function parameters that accept structured dicts

Naming conventions:
- *Row: Raw database row (matches DB column names)
- *Dict: Transformed data for internal use
- *Input: Data for creating/updating records
"""

from collections.abc import Mapping
from datetime import date, datetime, time
from decimal import Decimal
from typing import (
    TYPE_CHECKING,
    Literal,
    NotRequired,
    Optional,
    Protocol,
    TypedDict,
    Union,
)

if TYPE_CHECKING:
    from context.time import TimeContext
    from repositories.trades import TradeRepository
from uuid import UUID

import pytz


# =============================================================================
# JSON-compatible type alias
# =============================================================================

# JsonValue represents any JSON-compatible Python value
JsonValue = Union[str, int, float, bool, None, list["JsonValue"], dict[str, "JsonValue"]]


# =============================================================================
# External Service Protocols
# =============================================================================


class TradingEngineProtocol(Protocol):
    """Protocol for trading engine interface used by price monitoring and backtesting."""

    # Properties for market timing and data access
    tz: pytz.BaseTzInfo
    market_open: time
    market_close: time
    trade_repo: "TradeRepository"

    # Methods for trade management
    async def check_pending_trades(
        self, ticker: str, price: float, time_context: Optional["TimeContext"] = None
    ) -> list["TradeRow"]: ...
    async def check_open_trades(
        self,
        ticker: str,
        price: float,
        time_context: Optional["TimeContext"] = None,
        close_trades_at_end_of_rth: bool = True,
        daily_loss_limit: Optional[float] = None,
        backtest_run_id: Optional[UUID] = None,
    ) -> list["TradeRow"]: ...
    async def check_live_trades(self, ticker: str) -> list["TradeRow"]: ...

    # Methods for backtest safety net (force-close leaked trades between days)
    async def get_open_trades_by_run_id(self, run_id: UUID) -> list["TradeRowWithContext"]: ...
    async def close_trade(
        self,
        trade_id: UUID,
        exit_price: float,
        reason: str,
        closed_at: Optional[datetime] = None,
        time_context: Optional["TimeContext"] = None,
    ) -> Optional["TradeRow"]: ...


# =============================================================================
# Trade-related TypedDicts
# =============================================================================


class OrderStatusDict(TypedDict):
    """IBKR order status returned by IBKRClient.get_order_status()."""

    status: str  # e.g. "Submitted", "Filled", "Cancelled"
    filled: float  # ib_async returns float for contract counts
    remaining: float
    avgFillPrice: float


class BrokerPositionDict(TypedDict):
    """IBKR position returned by IBKRClient.get_positions()."""

    ticker: str  # Keryx ticker (e.g., "MES")
    quantity: int  # Net position (positive=long, negative=short)
    avg_cost: float  # Average cost per contract
    unrealized_pnl: float  # Unrealized P&L from IBKR portfolio


class TradeRow(TypedDict, total=False):
    """Raw database row from trades table."""

    # Required fields
    id: UUID
    opened_at: datetime
    ticker: str
    direction: str  # "long" or "short"
    entry_price: Decimal
    trading_account: str

    # Optional/nullable fields
    closed_at: Optional[datetime]
    exit_price: Optional[Decimal]
    pnl_points: Optional[Decimal]
    status: str  # "open", "closed", "pending"
    tighter_stop_triggered: bool
    max_drawdown_pts: Decimal
    tags: str
    peak_pnl_pts: Decimal
    entry_order_id: Optional[str]
    stop_order_id: Optional[str]
    live: bool
    price_source: str
    config_snapshot: Optional[JsonValue]
    trade_alert_qualification_id: Optional[UUID]
    manual: bool
    limit_price: Optional[Decimal]
    ema_reclaimed: bool
    ema_reclaim_start: Optional[datetime]
    backtest_run_id: Optional[UUID]
    approval_required: bool
    quantity: int
    exit_settings: Optional[JsonValue]
    ema_at_open: Optional[Decimal]
    cancel_pending_price: Optional[Decimal]  # Price that invalidates pending order
    expires_at: Optional[datetime]  # Time-based expiration for pending orders
    # Scale-out fields
    remaining_quantity: int
    initial_quantity: int
    # Exit order tracking
    exit_order_ids: list[str]


class TradeRowWithContext(TradeRow):
    """Trade row with JOINed qualification and alert context.

    Most repository queries LEFT JOIN trade_alert_qualifications and trade_alerts
    to include these fields. Use this type for those query results.
    """

    qualification_details: Optional[JsonValue]
    qualification_trace: Optional[JsonValue]
    alert_source: Optional[str]


class TradePnlRow(TypedDict):
    """Partial trade row for P&L aggregation queries."""

    pnl_points: Optional[Decimal]
    ticker: str
    initial_quantity: int


class PendingOrderSummaryDict(TypedDict):
    """Partial trade row for pending limit orders summary."""

    id: UUID
    direction: str
    limit_price: Optional[Decimal]


class TradeExitRow(TypedDict):
    """Raw database row from trade_exits table (scale-out partial exits)."""

    id: UUID
    trade_id: UUID
    exit_sequence: int
    quantity: int
    exit_price: Decimal
    exit_reason: str
    pnl_points: Decimal
    closed_at: datetime
    created_at: datetime


class PartialExitDict(TypedDict):
    """Transformed partial exit for API response."""

    sequence: int
    quantity: int
    exit_price: float
    exit_reason: str
    points: float
    pnl_dollars: float
    closed_at: str  # ISO format


class ScaleOutFieldsDict(TypedDict, total=False):
    """Scale-out fields added to trade responses."""

    initial_quantity: int
    remaining_quantity: int
    partial_exits: list["PartialExitDict"]
    realized_pnl_dollars: float


class ScaleOutExitActionDict(TypedDict):
    """Scale-out exit action returned by trade monitoring."""

    quantity: int
    exit_price: float
    exit_reason: str


class TradeCreateInput(TypedDict, total=False):
    """Input data for creating a new trade."""

    ticker: str
    direction: str
    entry_price: Decimal
    trading_account: Optional[str]  # Optional for pending trades
    quantity: int
    live: bool
    price_source: str
    manual: bool
    tags: str  # Comma-separated tags
    limit_price: Optional[Decimal]
    exit_settings: Optional[JsonValue]
    trade_alert_qualification_id: Optional[UUID]
    backtest_run_id: Optional[UUID]
    approval_required: bool
    config_snapshot: Optional[JsonValue]
    opened_at: Optional[datetime]  # For backtests
    ema_at_open: Optional[Decimal]  # EMA price at trade entry for exit tracking
    cancel_pending_price: Optional[Decimal]  # Price that invalidates pending order
    expires_at: Optional[datetime]  # Time-based expiration for pending orders
    alert_source: Optional[str]  # Source (REV, FVGREV, etc.) — not a DB column, for cache only


class TradeCloseInput(TypedDict, total=False):
    """Input data for closing a trade."""

    exit_price: Decimal
    pnl_points: Decimal
    closed_at: Optional[datetime]  # For backtests
    max_drawdown_pts: Decimal  # Optional - updated on close
    peak_pnl_pts: Decimal  # Optional - updated on close


class TradeUpdateInput(TypedDict, total=False):
    """Input data for updating trade fields."""

    tighter_stop_triggered: bool
    max_drawdown_pts: Decimal
    peak_pnl_pts: Decimal
    ema_reclaimed: bool
    ema_reclaim_start: Optional[datetime]
    approval_required: bool
    status: str
    entry_order_id: Optional[str]
    stop_order_id: Optional[str]
    live: bool


class PendingTradeUpdateInput(TypedDict, total=False):
    """Input data for updating pending trade fields."""

    direction: Optional[str]
    limit_price: Optional[Decimal]
    entry_price: Optional[Decimal]
    price_stop_loss: Optional[Decimal]
    price_profit_target: Optional[Decimal]


class TradeActionResultDict(TypedDict, total=False):
    """
    Result of a trade action (open, skip, pending, etc.).

    This is a polymorphic type - different fields are present depending on action.
    The action field determines which other fields are present.
    """

    # Always present
    action: (
        str  # "opened", "skip", "disabled", "pending", "approval_required", "requires_confirmation"
    )

    # Present for most actions
    alert_id: Optional[str]
    trade_alert_qualification_id: Optional[str]

    # Present when trade created
    trade_id: Optional[str]
    trade: Optional["TradeRow"]

    # Present for skip/requires_confirmation
    reason: Optional[str]
    qualification_tags: Optional[list[str]]
    qualification: Optional[JsonValue]

    # Present for requires_confirmation
    alert: Optional["ParsedTradeAlertDict"]


class PriceUpdateResultDict(TypedDict):
    """Result of processing a price update through the price processor."""

    ticker: str
    price: float
    source: str
    stored: bool
    broadcast: bool


# =============================================================================
# Trade Alert TypedDicts
# =============================================================================


class TradeAlertMetadataDict(TypedDict, total=False):
    """Metadata for trade alerts (REV, FVGREV, FVGMO).

    REV fields (new format):
    - confidence: confidence score from indicator
    - alert_candle_open/high/low/close: alert candle OHLC

    Legacy REV fields:
    - cancel_pending_price: price that invalidates setup (alert candle extreme)
    - confirm_time: HH:MM in PT when bar confirms (FVGREV), ISO datetime (REV legacy)

    FVGREV/FVGMO fields:
    - zone_low, zone_high: FVG zone boundaries
    """

    # REV new format (alert candle OHLC)
    confidence: float  # Confidence score from indicator
    alert_candle_open: float  # Alert candle open
    alert_candle_high: float  # Alert candle high
    alert_candle_low: float  # Alert candle low
    alert_candle_close: float  # Alert candle close

    # Legacy REV / FVGREV fields
    cancel_pending_price: float  # Extreme low/high that invalidates setup
    confirm_time: str  # HH:MM in PT (FVGREV, e.g. "09:45") or ISO datetime (REV legacy)
    zone_low: float  # FVG zone lower boundary (FVGREV only)
    zone_high: float  # FVG zone upper boundary (FVGREV only)


# Keep old name as alias for backward compatibility in existing code
ParsedFVGRevAlertDict = TradeAlertMetadataDict


class ParsedTradeAlertDict(TypedDict, total=False):
    """
    Parsed trade alert from TradingView message.

    Output of parse_trade_alert(). Some fields may be None if parsing
    fails to extract them from the message.

    Note: When alerts are stored and retrieved from DB, additional fields
    like timestamp may be present.
    """

    # Always present (set by parser)
    type: str  # Always "trade_alert"
    message: str  # Original message

    # Extracted fields (may be None if not parseable)
    ticker: Optional[str]
    direction: Optional[str]  # "bullish" or "bearish"
    pattern_type: Optional[str]
    price: Optional[Union[float, Decimal]]  # Can be float from parser or Decimal from DB
    timeframe: Optional[str]
    source: Optional[str]  # "REV", "MAC", "ORB", "FVGREV", etc.
    icons: Optional[str]  # Display icons for the alert
    metadata: Optional[
        ParsedFVGRevAlertDict
    ]  # Alert metadata (REV: alert candle OHLC, FVGREV: zone data)

    # Added when alert is stored/retrieved from DB
    timestamp: Optional[str]  # ISO format timestamp string


class ParsedContextAlertDict(TypedDict, total=False):
    """
    Parsed context alert from TradingView message.

    Output of parse_context_alert(). Context alerts provide market data
    (levels, zones, conditions) rather than trade alerts.
    """

    type: str  # "level", "zone", "condition", "gap"
    ticker: Optional[str]
    timeframe: Optional[str]
    source: Optional[str]

    # Level-specific
    level_type: Optional[str]
    level_name: Optional[str]
    price: Optional[float]

    # Zone-specific
    zone_type: Optional[str]
    high: Optional[float]
    low: Optional[float]

    # Condition-specific
    condition_type: Optional[str]
    value: Optional[str]

    # Gap-specific
    gap_type: Optional[str]
    gap_size: Optional[float]


# =============================================================================
# Parsed Context Alert TypedDicts (output of _parser.py functions)
# =============================================================================


class LevelPriceEntryDict(TypedDict):
    """Single level entry in parsed levels alert (e.g., from KDL/MPL)."""

    price: float
    display_name: Optional[str]


class ParsedLevelsAlertDict(TypedDict, total=False):
    """
    Output of _parse_level_alert() for KDL/MPL alerts.

    Contains batch key:value levels from TradingView indicators.
    type is always "levels".
    """

    type: str  # "levels"
    alert_type: str  # e.g., "static"
    ticker: str
    current_price: Optional[float]
    levels: dict[str, LevelPriceEntryDict]
    gap: "GapMetadataDict"  # Optional gap data from KDL alerts
    source: str  # "KDL", "POC"


class ParsedZoneAlertDict(TypedDict):
    """
    Output of _parse_fvg_alert() for FVG alerts.

    Contains a single FVG zone. type is always "zone".
    """

    type: str  # "zone"
    zone_type: str  # "bull_fvg" or "bear_fvg"
    ticker: str
    top_price: float
    bottom_price: float
    source: str  # "FVGNEW" or "FVGFILL"


class ParsedZoneNewAlertDict(TypedDict):
    """
    Output of _parse_fvg_new_alert() and _parse_sr_zone_alert().

    Notification that a new zone was confirmed. type is always "zone_new".
    """

    type: str  # "zone_new"
    ticker: str
    zone_type: str  # "demand", "supply", "support", or "resistance"
    top_price: float
    bottom_price: float
    source: str  # "FVGNEW", "SUP", or "RES"


class ParsedZoneFillAlertDict(TypedDict):
    """
    Output of _parse_fvg_fill_alert() for FVGFILL alerts.

    Notification that an FVG zone was filled/mitigated. type is always "zone_fill".
    """

    type: str  # "zone_fill"
    ticker: str
    zone_type: str  # "demand" or "supply"
    direction: str  # "bull" or "bear"
    top_price: float
    bottom_price: float
    source: str  # "FVGFILL"


class ParsedSingleLevelAlertDict(TypedDict):
    """
    Output of _parse_ma_alert(), _parse_rvw_alert(), _parse_2dvw_alert().

    Contains a single level from MA/VWAP indicators. type is always "level".
    """

    type: str  # "level"
    level_type: str  # "ma" or "vwap"
    ticker: str
    name: str  # e.g., "5m8EMA", "rvw_d"
    display_name: str  # e.g., "5m 8 EMA", "Daily VWAP"
    price: float
    source: str  # "MA", "RVW", "2DVW"


class ParsedPriceAlertDict(TypedDict):
    """
    Output of _parse_price_alert() for PRICE alerts.

    Price updates for trade management. type is always "price".
    """

    type: str  # "price"
    ticker: str
    timeframe: str  # e.g., "1m", "5m"
    price: float
    source: str  # "PRICE"


class ParsedConditionsAlertDict(TypedDict, total=False):
    """
    Output of _parse_conditions_alert() for COND alerts.

    Market conditions from COND alerts. type is always "market_conditions".
    """

    type: str  # "market_conditions"
    ticker: str
    opinion_score: float
    overextension: float
    momentum_state: str
    volatility_percentile: int
    price_deviation: float
    source: str  # "COND"
    # Optional fields (newer enhanced version)
    volume_surge: bool
    price_structure: str
    time_multiplier: float
    session_progress: int
    # New condition metrics (for qualification gates)
    adx: float
    adx_exhausted: bool
    choppiness: float
    bull_conviction_fading: bool
    bear_conviction_fading: bool


# Union of all possible context alert return types
ParsedContextAlertResult = Union[
    ParsedLevelsAlertDict,
    ParsedZoneAlertDict,
    ParsedZoneNewAlertDict,
    ParsedZoneFillAlertDict,
    ParsedSingleLevelAlertDict,
    ParsedPriceAlertDict,
    ParsedConditionsAlertDict,
]


class TradeAlertRow(TypedDict, total=False):
    """Raw database row from trade_alerts table."""

    id: UUID
    created_at: datetime
    ticker: str
    source: str  # "REV", "MAC", "ORB", "FVGREV", etc.
    direction: str  # "bullish" or "bearish"
    price: Decimal
    tv_alert_message: str
    icons: Optional[str]
    metadata: Optional[
        ParsedFVGRevAlertDict
    ]  # Alert metadata (REV: alert candle OHLC, FVGREV: zone data)


class TradeAlertQualificationRow(TypedDict, total=False):
    """Raw database row from trade_alert_qualifications table."""

    id: UUID
    trade_alert_id: UUID
    qualification_details: Optional[JsonValue]
    created_at: datetime
    qualification_trace: Optional[JsonValue]
    backtest_run_id: Optional[UUID]
    trade_skip_reason: Optional[str]


class TradeAlertWithQualification(TypedDict, total=False):
    """Trade alert joined with its qualification data (from get_trade_alerts)."""

    # From trade_alerts
    id: UUID
    timestamp: datetime  # Aliased from created_at
    ticker: str
    source: str
    direction: str
    price: Decimal
    tv_alert_message: str
    icons: Optional[str]
    metadata: Optional[
        ParsedFVGRevAlertDict
    ]  # Alert metadata (REV: alert candle OHLC, FVGREV: zone data)

    # From trade_alert_qualifications (joined)
    trade_alert_qualification_id: Optional[UUID]  # Aliased from eq.id
    qualification_details: Optional[JsonValue]
    qualification_trace: Optional[JsonValue]
    trade_skip_reason: Optional[str]
    backtest_run_id: Optional[UUID]

    # Computed fields (EXISTS checks)
    trade_approval_required: bool
    traded: bool


class TradeAlertForBacktest(TypedDict, total=False):
    """Trade alert data for backtesting (from get_trade_alerts_for_backtest)."""

    id: UUID
    ticker: str
    direction: str
    price: Decimal
    source: str
    tv_alert_message: str
    timestamp: datetime  # Aliased from created_at


class LevelAlertRow(TypedDict, total=False):
    """Raw database row from level_alerts table."""

    id: UUID
    timestamp: datetime  # Aliased from created_at
    ticker: str
    source: str
    level_name: str
    level_price: Decimal
    current_price: Decimal
    distance: Decimal
    proximity_type: str
    tv_alert_message: str
    icons: Optional[str]


class QualificationStatsDict(TypedDict):
    """Qualification statistics for a day or backtest run."""

    alerts_total: int
    alerts_traded: int
    alerts_skipped: int


class TradeAlertGroupedRow(TypedDict):
    """Trade alert count grouped by ticker and source."""

    ticker: str
    source: str
    count: int


# =============================================================================
# Level TypedDicts
# =============================================================================


class LevelRow(TypedDict):
    """Raw database row from levels table."""

    id: int
    created_at: datetime
    ticker: str
    name: str
    price: Decimal
    source: Optional[str]
    display_name: Optional[str]
    tv_alert_message: Optional[str]


class LevelDict(TypedDict, total=False):
    """Level data for API responses (may include computed fields)."""

    id: int
    ticker: str
    name: str
    price: float  # Converted from Decimal
    source: Optional[str]
    display_name: Optional[str]
    icons: Optional[str]  # Computed based on level type


class LevelSummaryRow(TypedDict):
    """Partial level row for summary queries (get_current_levels)."""

    name: str
    display_name: Optional[str]
    price: Decimal
    source: Optional[str]
    timestamp: datetime  # Aliased from created_at


class LevelNearPriceRow(TypedDict):
    """Level with distance from a reference price."""

    name: str
    display_name: Optional[str]
    price: Decimal
    source: Optional[str]
    timestamp: datetime
    distance: Decimal


class LevelAtTimeRow(TypedDict, total=False):
    """Partial level row for time-based queries."""

    name: str
    price: Decimal
    display_name: Optional[str]
    created_at: datetime


class LevelLookupDict(TypedDict):
    """Level data in dict-keyed format for lookups."""

    price: float
    display_name: str
    created_at: datetime
    ticker: str


class EnrichedLevelDict(LevelLookupDict, total=False):
    """Level with optional FVG zone metadata from inject_fvg_boundaries."""

    fvg_zone_health: float
    fvg_zone_depth: float
    fvg_zone_dir: str
    fvg_edge: str


# =============================================================================
# Zone TypedDicts
# =============================================================================


class ZoneRow(TypedDict):
    """Raw database row from zones table."""

    id: UUID
    created_at: datetime
    ticker: str
    zone_type: str
    high_price: Decimal
    low_price: Decimal
    source: Optional[str]
    name: Optional[str]


class ZoneSummaryRow(TypedDict):
    """Partial zone row for summary queries."""

    zone_type: str
    direction: str
    top: Decimal
    bottom: Decimal
    timestamp: datetime
    source: str


class ZoneAtTimeRow(TypedDict):
    """Partial zone row for time-based queries."""

    name: str
    top: Decimal
    bottom: Decimal
    created_at: datetime


# =============================================================================
# Gap TypedDicts
# =============================================================================


class GapRow(TypedDict, total=False):
    """Raw database row from gaps table."""

    id: UUID
    ticker: str
    distance: Decimal
    direction: str  # "up" or "down"
    fill_price: Decimal
    created_at: datetime
    filled_at: Optional[datetime]
    tv_alert_message: Optional[str]


# =============================================================================
# Condition TypedDicts
# =============================================================================


class ConditionRow(TypedDict, total=False):
    """Raw database row from conditions table."""

    id: UUID
    ticker: str
    created_at: datetime
    opinion_score: Decimal
    overextension: Optional[Decimal]
    momentum_state: Optional[str]  # "BullAccel", "BullDecel", "BearAccel", "BearDecel"
    volatility_percentile: Optional[int]
    price_deviation: Optional[Decimal]
    volume_surge: bool
    price_structure: Optional[str]
    time_multiplier: Optional[Decimal]
    session_progress: Optional[int]
    source: Optional[str]
    tv_alert_message: Optional[str]
    adx: Optional[Decimal]
    adx_exhausted: Optional[bool]
    choppiness: Optional[Decimal]
    bull_conviction_fading: Optional[bool]
    bear_conviction_fading: Optional[bool]


class ConditionSummaryRow(TypedDict, total=False):
    """Condition row for API queries (from get_conditions)."""

    id: UUID
    ticker: str
    timestamp: datetime  # Aliased from created_at
    opinion_score: Decimal
    overextension: Optional[Decimal]
    momentum_state: Optional[str]
    volatility_percentile: Optional[int]
    price_deviation: Optional[Decimal]
    volume_surge: bool
    price_structure: Optional[str]
    time_multiplier: Optional[Decimal]
    session_progress: Optional[int]
    source: Optional[str]
    adx: Optional[Decimal]
    adx_exhausted: Optional[bool]
    choppiness: Optional[Decimal]
    bull_conviction_fading: Optional[bool]
    bear_conviction_fading: Optional[bool]


class ConditionAtTimeRow(TypedDict, total=False):
    """Condition snapshot at a specific time (from get_at_time/get_latest)."""

    ticker: str
    opinion_score: Decimal
    overextension: Optional[Decimal]
    momentum_state: Optional[str]
    volatility_percentile: Optional[int]
    price_deviation: Optional[Decimal]
    volume_surge: bool
    price_structure: Optional[str]
    time_multiplier: Optional[Decimal]
    session_progress: Optional[int]
    created_at: datetime
    adx: Optional[Decimal]
    adx_exhausted: Optional[bool]
    choppiness: Optional[Decimal]
    bull_conviction_fading: Optional[bool]
    bear_conviction_fading: Optional[bool]


# =============================================================================
# Trade Log TypedDicts
# =============================================================================


class TradeLogRow(TypedDict, total=False):
    """Raw database row from trade_logs table."""

    id: UUID
    trade_id: UUID
    log: str
    context_time_at: datetime
    created_at: Optional[datetime]


class TradeExecutionIBKRRow(TypedDict, total=False):
    """Raw database row from trade_executions_ibkr table."""

    id: UUID
    trade_id: Optional[UUID]
    exec_id: str
    order_id: int
    perm_id: int
    acct_number: str
    ticker: str
    side: str
    quantity: Decimal
    price: Decimal
    avg_price: Decimal
    cum_qty: Decimal
    exchange: str
    order_ref: Optional[str]
    commission: Optional[Decimal]
    commission_currency: Optional[str]
    realized_pnl: Optional[Decimal]
    executed_at: datetime
    created_at: Optional[datetime]


class PositionMismatchDict(TypedDict):
    """A mismatch between IBKR and Keryx position for a ticker."""

    ticker: str
    ibkr_quantity: int  # signed net position from IBKR
    keryx_quantity: int  # signed aggregate from Keryx
    difference: int  # ibkr - keryx


class TradeExecutionIBKRInput(TypedDict, total=False):
    """Input data for upserting an IBKR execution record.

    Required fields use total=False because TypedDict doesn't support
    mixing required/optional — callers must provide all non-Optional fields.
    """

    trade_id: Optional[UUID]
    exec_id: str
    order_id: int
    perm_id: int
    acct_number: str
    ticker: str
    side: str
    quantity: float
    price: float
    avg_price: float
    cum_qty: float
    exchange: str
    order_ref: Optional[str]
    commission: Optional[float]
    commission_currency: Optional[str]
    realized_pnl: Optional[float]
    executed_at: datetime


# =============================================================================
# Price TypedDicts
# =============================================================================


class PriceRow(TypedDict):
    """Raw database row from prices table."""

    id: int
    created_at: datetime
    ticker: str
    price: Decimal
    source: str  # "TV" or "IBKR"


class PriceDict(TypedDict):
    """Price data for internal use."""

    ticker: str
    price: float
    timestamp: datetime
    source: str


class RecentPriceRow(TypedDict):
    """Partial price row for recent price queries."""

    price: float
    created_at: datetime


class PriceTimestampRow(TypedDict):
    """Partial price row for date-based queries."""

    timestamp: datetime
    price: float
    volume: NotRequired[Optional[int]]


class ReferencePriceRow(TypedDict):
    """Partial price row for reference price queries."""

    price: float
    created_at: datetime
    source: str


# =============================================================================
# Trading Profile TypedDicts
# =============================================================================


class TradingProfileRow(TypedDict, total=False):
    """Raw database row from trading_profiles table."""

    name: str
    settings: JsonValue  # JSONB config (qualification + management settings)
    is_active: bool
    is_system: bool
    description: Optional[str]
    created_at: datetime
    updated_at: datetime


# =============================================================================
# Backtest TypedDicts
# =============================================================================


class BacktestRunRow(TypedDict, total=False):
    """Raw database row from backtest_runs table."""

    id: UUID
    name: Optional[str]
    profile_name: Optional[str]
    config_snapshot: JsonValue
    date_range_start: date
    date_range_end: date
    ticker: str
    quantity: int
    status: str  # "running", "completed", "failed", "cancelled"
    started_at: datetime
    completed_at: Optional[datetime]
    error_message: Optional[str]
    data_availability: Optional[JsonValue]
    equity_metrics: Optional[JsonValue]
    summary: Optional[JsonValue]
    group_id: Optional[UUID]


# =============================================================================
# Event/Error TypedDicts
# =============================================================================


class EventRow(TypedDict, total=False):
    """Raw database row from events table."""

    id: UUID
    event_type: str
    payload: JsonValue
    created_at: datetime


# =============================================================================
# Configuration TypedDicts
# =============================================================================


class SystemConfigDict(TypedDict, total=False):
    """System configuration dict used in two contexts:

    1. Top-level YAML config (load_config): has trading, logging keys
    2. Flattened trading config (ProfileConfigService): has timezone, allowed_tickers, etc.
       Built in main.py via SystemConfig.model_dump() + trade_alert_qualification.
    """

    # Top-level YAML keys (used by load_config in utils/config.py)
    trading: JsonValue  # Nested trading config block
    logging: JsonValue  # Logging configuration

    # Flattened trading config fields (from SystemConfig.model_dump())
    timezone: str
    market_open: str
    market_close: str
    accounts: list[JsonValue]  # list of AccountConfig dicts
    active_account: str
    allowed_tickers: list[str]

    # Added from YAML config
    trade_alert_qualification: JsonValue


class BacktestPositionConfigDict(TypedDict):
    """Position config nested in BacktestParamsDict."""

    ticker: str
    quantity: int


class BacktestParamsDict(TypedDict, total=False):
    """Legacy params dict for backtest execution.

    Built by _config_to_params() from BacktestRunConfig.
    TODO: Refactor _run_single_day_impl to use BacktestRunConfig directly,
    then delete this TypedDict.
    """

    # Required fields
    date: str  # ISO format date string
    ticker: str
    quantity: int
    profile_name: str
    position_config: BacktestPositionConfigDict

    # Qualification config
    trade_alert_qualification: JsonValue

    # Management config
    max_open_trades: int
    exit_on_loss_of_ema: JsonValue
    # Management settings
    allow_opening_trades_during_extended_hours: bool
    close_trades_at_end_of_rth: bool

    # Optional - added conditionally
    backtest_run_id: str
    skip_qualification: bool


# =============================================================================
# Qualification Config TypedDicts
# =============================================================================
# These capture the exact shape of config passed to TradeAlertQualifier.
# Each nested TypedDict has total=False because all fields have defaults,
# but the structure itself documents what fields are expected.


class OpposingZoneWallGateConfigDict(TypedDict, total=False):
    """Opposing zone wall gate configuration."""

    enabled: bool  # Default: False
    min_health: float  # Default: 0.7 - minimum zone health (0-1) to block
    max_distance: float  # Default: 30.0 - max distance in points to consider
    stop_loss_points: float  # Injected at runtime from exit settings (caps effective distance)


class LevelCongestionGateConfigDict(TypedDict, total=False):
    """Level congestion gate configuration (tier-aware)."""

    enabled: bool  # Default: False


class ConvictionFadingGateConfigDict(TypedDict, total=False):
    """Conviction fading gate configuration."""

    enabled: bool  # Default: False


class DuplicateRevDirectionGateConfigDict(TypedDict, total=False):
    """Duplicate REV direction gate configuration."""

    enabled: bool  # Default: False


class RevCounterFvgrevGateConfigDict(TypedDict, total=False):
    """REV counter-FVGREV gate configuration."""

    enabled: bool  # Default: False
    max_distance: float  # Default: 20.0


class TradeGatesConfigDict(TypedDict, total=False):
    """Collection of all trade gate configurations."""

    opposing_zone_wall: OpposingZoneWallGateConfigDict
    level_congestion: LevelCongestionGateConfigDict
    conviction_fading: ConvictionFadingGateConfigDict
    duplicate_rev_direction: DuplicateRevDirectionGateConfigDict
    rev_counter_fvgrev: RevCounterFvgrevGateConfigDict


class QualificationConfigDict(TypedDict, total=False):
    """
    Complete qualification configuration passed to TradeAlertQualifier.

    This is the canonical type for qualification config. It captures ALL fields
    that the qualifier accesses, with proper nested structure.

    All fields are optional with sensible defaults in the qualifier.
    Gates are disabled by default.
    """

    # === Trade Gates (optional, all disabled by default) ===
    gates: TradeGatesConfigDict


class KeyLevelSettingsDict(TypedDict, total=False):
    """Key level sub-settings within TakeProfitSettingsDict."""

    enabled: bool
    quantity: int


class RemainderSettingsDict(TypedDict, total=False):
    """Remainder take profit settings."""

    enabled: bool
    points: float


class TighterStopSettingsDict(TypedDict, total=False):
    """Tighter stop settings."""

    enabled: bool
    stop_points: float
    trigger_points: float


class ResolvedKeyLevelTargetDict(TypedDict, total=False):
    """Resolved target stored in trade's exit_settings JSONB under take_profit.key_level.

    At trade creation, profile config (KeyLevelSettingsDict) is resolved into this
    concrete target with level name, price, and quantity.
    """

    level_name: str  # e.g. "prior_rth_high"
    level_price: float  # e.g. 6045.50 (raw boundary price)
    target_price: float  # e.g. 6045.50 (after health adjustment, no offset)
    target_points: float  # e.g. 18.5 (from entry to target)
    quantity: int  # Exact contracts to close
    tier: int  # 1, 2, or 3
    zone_health: float  # 0.0-1.0, present when FVG target was health-adjusted


class TakeProfitSettingsDict(TypedDict, total=False):
    """Unified take profit configuration.

    In profile config, key_level is KeyLevelSettingsDict (enabled + quantity).
    In trade exit_settings (resolved), key_level is ResolvedKeyLevelTargetDict.
    """

    min_level_distance_points: float
    key_level: Optional[KeyLevelSettingsDict | ResolvedKeyLevelTargetDict]
    remainder: Optional[RemainderSettingsDict]
    tighter_stop: Optional[TighterStopSettingsDict]


class EMAExitSettingsDict(TypedDict, total=False):
    """EMA-based exit configuration."""

    enabled: bool
    timeframe: str  # e.g., "5m"
    period: int  # e.g., 8


class ScaleOutTargetDict(TypedDict):
    """Single exit target in a scale-out sequence (HLS strategy)."""

    points: float  # Target in points from entry
    quantity: int  # Contracts to close at this target


class ScaleOutSettingsDict(TypedDict, total=False):
    """Scale-out exit configuration (HLS strategy only)."""

    enabled: bool
    targets: list[ScaleOutTargetDict]
    tighter_stop_trigger: Optional[float]
    tighter_stop_points: float


class ExitSettingsDict(TypedDict, total=False):
    """
    Exit settings from profile or trade config.

    Matches schemas.trading_profiles.ExitSettings structure.
    """

    # Stop loss in points against the trade (always positive)
    stop_loss_points: Optional[float]

    # Unified take profit (key level + remainder + tighter stop)
    take_profit: Optional[TakeProfitSettingsDict]

    # EMA-based exit
    ema_exit: Optional[EMAExitSettingsDict]

    # Alert-based stop loss (REV opt-in, FVGREV always on)
    use_alert_stop: Optional[bool]

    # HLS-internal: scale-out for HLS strategy only
    scale_out: Optional[ScaleOutSettingsDict]


# =============================================================================
# Qualification Result Types
# =============================================================================


class NearestLevelDict(TypedDict):
    """Nearest support/resistance level from qualification."""

    name: str
    price: float
    distance: float
    side: str  # "above" or "below" - where price is relative to level


# =============================================================================
# Trade Stats Types
# =============================================================================


class TagAnalysisDict(TypedDict):
    """Performance stats for a single tag."""

    count: int
    wins: int
    total_pnl: float


class TimeOfDayAnalysisDict(TypedDict):
    """Performance stats for a time-of-day bucket."""

    count: int
    wins: int
    win_rate: float
    total_pnl: float
    avg_pnl: float
    total_points: float
    avg_points: float
    by_source: dict[str, int]


class SourcePerformanceDict(TypedDict):
    """Performance stats for a single alert source (REV, MAC, etc.)."""

    count: int
    wins: int
    losses: int
    win_rate: float
    total_pnl: float
    avg_pnl: float
    total_points: float
    avg_points: float


class QualificationExportRow(TypedDict):
    """Row from qualification export query (JOIN trade_alert_qualifications + trade_alerts)."""

    id: UUID
    source: str
    ticker: str
    direction: str
    price: Decimal
    alert_timestamp: datetime
    qualification_details: str | dict[str, object] | None
    trade_skip_reason: str | None
    qual_created_at: datetime


class DisqualBreakdownDict(TypedDict):
    """Breakdown of disqualified trade alerts by source and reason."""

    total_disqualified: int
    by_source: dict[str, int]
    by_reason: dict[str, int]
    by_source_and_reason: dict[str, dict[str, int]]
    per_day: dict[str, int]


class TradeStatsDict(TypedDict, total=False):
    """Comprehensive trade statistics returned by compute_full_trade_stats."""

    total_trades: int
    wins: int
    losses: int
    win_rate: float
    total_pnl_dollars: float
    total_points: float
    avg_win_dollars: float
    avg_loss_dollars: float
    profit_factor: float
    exit_breakdown: dict[str, int]
    source_breakdown: dict[str, int]
    source_performance: dict[str, SourcePerformanceDict]
    tag_analysis: dict[str, TagAnalysisDict]
    time_of_day_analysis: dict[str, TimeOfDayAnalysisDict]
    equity_curve: list[list[float]]
    max_profit: float
    max_profit_ts: float | None
    max_drawdown: float
    max_drawdown_ts: float | None


# =============================================================================
# Alert Service Types
# =============================================================================


class ProximityAlertResultDict(TypedDict):
    """Result of storing a proximity alert."""

    action: str
    reason: str
    alert_id: str


class FVGZoneDict(TypedDict, total=False):
    """Fair Value Gap zone for qualification.

    Note: Zones come from different sources with different field names:
    - Parser output uses: direction, top, bottom
    - DB/repository uses: direction, top_price, bottom_price, filled, created_at
    The qualifier handles both formats via .get() with fallbacks.
    """

    # Common fields
    direction: str  # "demand", "supply", "bullish", "bearish"
    ticker: str
    age_minutes: int

    # Parser format
    top: float
    bottom: float

    # DB/repository format (alternatives)
    name: str  # Alternative to direction
    top_price: float
    bottom_price: float
    filled: bool
    timestamp: datetime  # Alternative to created_at
    created_at: datetime


class GapMetadataDict(TypedDict, total=False):
    """Gap metadata from KDL alerts."""

    distance: float
    direction: str  # "up" or "down"
    fill_price: float


class ConditionsInputDict(TypedDict, total=False):
    """Input dict for storing market conditions (COND alerts)."""

    opinion_score: int
    overextension: str
    momentum_state: str
    volatility_percentile: int
    price_deviation: float
    volume_surge: Optional[bool]
    price_structure: Optional[str]
    time_multiplier: Optional[float]
    session_progress: Optional[int]
    adx: Optional[float]
    adx_exhausted: Optional[bool]
    choppiness: Optional[float]
    bull_conviction_fading: Optional[bool]
    bear_conviction_fading: Optional[bool]


class MarketConditionsDict(TypedDict, total=False):
    """Market conditions from COND indicator for qualification.

    Note: Fields come from both the conditions table (created_at, ticker, etc.)
    and computed values (opinion_score, momentum_state, etc.).
    """

    # Database fields
    ticker: str
    created_at: datetime  # When the conditions were recorded

    # Computed/transformed fields used by qualifier
    volatility_percentile: int
    momentum_state: str  # "BullAccel", "BullDecel", "BearAccel", "BearDecel", etc.
    opinion_score: float  # Numeric score (e.g., 6.5)
    opinion: Optional[str]  # Categorical: "prime", "developing", "weak", or None
    overextension: Optional[float]  # Numeric (sigma), e.g., 2.0 for extreme, 1.5 for high
    freight_train: bool
    deceleration: bool
    direction: Optional[str]  # "bullish", "bearish", or None
    price_structure: Optional[str]  # "TrendingUp", "TrendingDown", "Ranging", etc.
    last_condition: str  # For display
    # New condition metrics (for qualification gates)
    adx: Optional[float]
    adx_exhausted: Optional[bool]
    choppiness: Optional[float]
    bull_conviction_fading: Optional[bool]
    bear_conviction_fading: Optional[bool]


# =============================================================================
# Qualifier Internal Types (return types for _qualification.py methods)
# =============================================================================


class LevelEntryDict(TypedDict, total=False):
    """Level entry in levels dict - can be simple price or rich data."""

    price: float
    display_name: str
    ticker: str
    created_at: datetime


# Level value: covers all forms of level dict entries
LevelValue = Union[float, LevelEntryDict, LevelLookupDict, EnrichedLevelDict]

# Levels dict: maps level names to typed level values.
# Used by level tier functions, qualification, and key level TP.
LevelsDict = Mapping[str, LevelValue]


class DataCompletenessDict(TypedDict):
    """Return type of _assess_data_completeness()."""

    missing: list[str]


# =============================================================================
# Qualification Trace Types
# =============================================================================


class QualificationStepDict(TypedDict, total=False):
    """A single step in the qualification trace."""

    check: str
    effect: str
    against: Optional[str]
    reported_at: Optional[str]  # ISO format string


class QualificationAlertInfoDict(TypedDict):
    """Alert info at start of qualification."""

    direction: str


class QualificationResultInfoDict(TypedDict):
    """Result info at end of qualification."""

    action: str


class QualificationTraceDict(TypedDict):
    """Complete qualification trace structure."""

    alert: QualificationAlertInfoDict
    steps: list[QualificationStepDict]
    result: QualificationResultInfoDict


class QualificationHandlerResultDict(TypedDict, total=False):
    """Return type for AlertQualifierSubscriber.handle().

    Contains the synchronous qualification outcome used by backtester.
    Event bus ignores return value.
    """

    action: str  # "qualified", "disqualified", "error"
    reason: str  # Error/disqualification reason
    qualification_tags: list[str]
    trade_alert_qualification_id: Optional[str]


class TradeOpeningHandlerResultDict(TypedDict, total=False):
    """Return type for TradeOpeningSubscriber.handle().

    Contains the synchronous trade opening outcome used by backtester.
    Event bus ignores return value.
    """

    action: str  # "opened", "skip", "error", "approval_required"
    reason: Optional[str]
    trade: Optional[TradeRow]


# =============================================================================
# Service Operation Results
# =============================================================================


class ContextAlertResult(TypedDict, total=False):
    """Result from context alert storage operations.

    Used by ContextAlertService for levels, zones, conditions, and gap operations.
    All operations return status and type; other fields vary by operation type.
    """

    # Common fields (always present)
    status: str  # "ok" or "error"
    type: str  # "level", "levels", "zone", "zone_new", "zone_fill", "market_conditions"

    # Single item operations
    name: str  # level name (store_level)
    price: float  # level price (store_level)
    zone_type: str  # zone type (store_zone, invalidate_zone)

    # Batch operations
    count: int  # number of items stored (store_levels_batch)

    # Market conditions
    ticker: str  # ticker symbol
    opinion: int  # opinion score

    # Error/edge case fields
    message: str  # error message
    error: str  # parse error description
    storage: str  # storage status (e.g., "disabled")


# =============================================================================
# CSV Backfill TypedDicts
# =============================================================================
# Parsed rows from TradingView CSV exports for historical data backfill.
# Each type represents the output of parse_row_by_type() in alerts_backfill.py.


class BackfillTradeAlertRow(TypedDict):
    """Parsed trade alert from CSV backfill."""

    created_at: datetime
    ticker: str
    direction: Literal["bullish", "bearish"]
    price: Decimal
    source: str
    tv_alert_message: str


class BackfillLevelRow(TypedDict):
    """Parsed level from CSV backfill."""

    created_at: datetime
    ticker: str
    name: str
    price: Decimal
    display_name: str
    source: str
    tv_alert_message: str


class BackfillZoneRow(TypedDict):
    """Parsed zone from CSV backfill."""

    created_at: datetime
    ticker: str
    name: str
    top_price: Decimal
    bottom_price: Decimal
    source: str
    tv_alert_message: str


class BackfillConditionRow(TypedDict):
    """Parsed condition from CSV backfill."""

    created_at: datetime
    ticker: str
    opinion_score: Optional[float]
    overextension: Optional[float]
    momentum_state: Optional[str]
    volatility_percentile: Optional[int]
    price_deviation: Optional[float]
    volume_surge: bool
    price_structure: Optional[str]
    time_multiplier: Optional[float]
    session_progress: Optional[int]
    source: str
    tv_alert_message: str
    adx: Optional[float]
    adx_exhausted: Optional[bool]
    choppiness: Optional[float]
    bull_conviction_fading: Optional[bool]
    bear_conviction_fading: Optional[bool]


class BackfillLevelAlertRow(TypedDict):
    """Parsed level alert (proximity alert) from CSV backfill."""

    created_at: datetime
    ticker: str
    source: str
    level_name: str
    level_price: Decimal
    current_price: Decimal
    distance: Decimal
    proximity_type: str
    tv_alert_message: str


# =============================================================================
# Trade Service TypedDicts
# =============================================================================


class PartialCloseResultDict(TypedDict):
    """Result of a partial close (scale-out) operation."""

    exit_record: "TradeExitRow"
    remaining_quantity: int
    pnl_points: float
    pnl_dollars: float
    trade_closed: bool


class TickerPriceInfoDict(TypedDict):
    """Price info for a single ticker in _build_ticker_prices."""

    current: Optional[float]
    reference: Optional[float]
    reference_type: str


class PositionPnlUpdateEntryDict(TypedDict):
    """Single position P&L update entry for WebSocket broadcast."""

    id: str
    current_price: float
    points: float
    pnl_pct: float
    pnl_dollars: float
    peak_pnl_pts: float
    peak_pnl_dollars: float
    max_drawdown_pts: float
    max_drawdown_dollars: float
    price_updated_at: str


class PnlSummaryDict(TypedDict):
    """Summary of P&L totals for WebSocket broadcast."""

    open_count: int
    closed_count: int
    pending_count: int
    total_pnl_dollars: float
    total_points: float


class PositionsPnlUpdateDict(TypedDict):
    """Result of get_positions_pnl_update for WebSocket broadcast."""

    open_positions: list[PositionPnlUpdateEntryDict]
    closed_count: int
    pending_count: int
    summary: PnlSummaryDict
    ticker_prices: dict[str, TickerPriceInfoDict]


class ScaleOutExitTargetDict(TypedDict):
    """A single scale-out target (points + quantity)."""

    points: float
    quantity: int


class HLSExitSettingsDict(TypedDict, total=False):
    """Exit settings built for HLS (Prior RTH High/Low Scalp) trades."""

    scale_out: ScaleOutSettingsDict
    stop_loss_points: float
    tighter_stop_trigger: float
    tighter_stop_points: float


# =============================================================================
# TimeContext TypedDicts (pre-loaded data in context/time.py)
# =============================================================================


class TimeContextLevelDict(TypedDict):
    """Level data pre-loaded in TimeContext for backtesting."""

    name: str
    price: float
    timestamp: datetime
    display_name: Optional[str]


class TimeContextZoneDict(TypedDict):
    """Zone data pre-loaded in TimeContext for backtesting."""

    direction: str
    top: float
    bottom: float
    created_at: datetime
    invalidated_at: Optional[datetime]


class ActiveZoneDict(TypedDict):
    """Active zone returned by TimeContext.get_active_zones()."""

    direction: str
    top: float
    bottom: float
    created_at: datetime


class ZoneLikeDict(TypedDict, total=False):
    """Polymorphic zone dict covering ActiveZoneDict, FVGZoneDict, and DB rows.

    Used by level tier functions that accept zones from multiple sources
    with different field names (top vs top_price, created_at vs timestamp).
    All fields optional so any zone format is structurally compatible.
    """

    direction: str
    name: str
    top: float
    bottom: float
    top_price: float
    bottom_price: float
    created_at: datetime
    timestamp: datetime
    ticker: str
    health: float


class TimeContextConditionDict(TypedDict):
    """Market condition data pre-loaded in TimeContext for backtesting."""

    timestamp: datetime
    ticker: str
    volatility_percentile: Optional[int]
    opinion_score: Optional[float]
    overextension: Optional[float]
    momentum_state: Optional[str]
    price_structure: Optional[str]
    adx: Optional[float]
    adx_exhausted: Optional[bool]
    choppiness: Optional[float]
    bull_conviction_fading: Optional[bool]
    bear_conviction_fading: Optional[bool]


class CacheStatsDict(TypedDict):
    """Cache statistics from TimeContext cache."""

    entries: int
    tickers: list[str]
    dates: list[date]


# Union type for all backfill row types
BackfillRow = Union[
    BackfillTradeAlertRow,
    BackfillLevelRow,
    BackfillZoneRow,
    BackfillConditionRow,
    BackfillLevelAlertRow,
]
