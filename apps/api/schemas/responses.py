"""
Pydantic models for API responses.

These provide OpenAPI documentation and type safety for response data.
"""

from typing import Any, Generic, Literal, Optional, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


# --- Health/System Responses ---


class IBKRHealth(BaseModel):
    """IBKR Gateway health details."""

    connected: bool = Field(description="TCP connection to IB Gateway is alive")
    tickers: dict[str, Optional[float]] = Field(
        description="Subscribed tickers and their latest price (None if no data)"
    )


class WebhookHealth(BaseModel):
    """Webhook service health details (checked via external public URL)."""

    reachable: bool = Field(description="Whether the webhook service responded to health check")
    redis_connected: bool = Field(
        default=False, description="Whether the webhook's Redis connection is active"
    )


class HealthResponse(BaseModel):
    """System health and status information."""

    status: str = Field(description="Service status (running)")
    tts_available: bool = Field(description="Text-to-speech engine loaded")
    database_connected: bool = Field(description="Database connection active")
    trading_enabled: bool = Field(description="Trading is enabled")
    connected_clients: int = Field(description="WebSocket clients connected")
    ibkr_connected: Optional[bool] = Field(
        default=None, description="IBKR Gateway connection status"
    )
    ibkr: Optional[IBKRHealth] = Field(default=None, description="IBKR Gateway health details")
    webhook: Optional[WebhookHealth] = Field(
        default=None, description="Webhook service health (checked via external URL)"
    )
    is_market_open: bool = Field(default=False, description="Whether the market is open right now")
    is_trading_day: bool = Field(
        default=False, description="Whether today is a trading day (not weekend/holiday)"
    )
    is_fomc_day: bool = Field(default=False, description="Whether today is an FOMC meeting day")


# --- Market Status ---


class MarketStatusResponse(BaseModel):
    """Current market status for trading decisions and UI display.

    This is the SINGLE SOURCE OF TRUTH for market open/closed status.
    Uses pandas_market_calendars for accurate holiday detection.
    """

    is_open: bool = Field(description="Whether the market is open RIGHT NOW")
    is_trading_day: bool = Field(description="Whether today is a trading day (not weekend/holiday)")
    market_open: Optional[str] = Field(
        default=None, description="ISO datetime when market opens/opened today"
    )
    market_close: Optional[str] = Field(
        default=None, description="ISO datetime when market closes/closed today"
    )
    reason: Optional[str] = Field(
        default=None,
        description="Reason for closure if closed (e.g., 'Weekend (Saturday)', 'Martin Luther King Jr. Day')",
    )
    is_fomc_day: bool = Field(default=False, description="Whether today is an FOMC meeting day")

    class Config:
        json_schema_extra = {
            "example": {
                "is_open": True,
                "is_trading_day": True,
                "market_open": "2026-01-26T14:30:00+00:00",
                "market_close": "2026-01-26T21:00:00+00:00",
                "reason": None,
                "is_fomc_day": False,
            }
        }


class MarketDateCheckResponse(BaseModel):
    """Market status for a specific date.

    Used to check if a historical or future date is a trading day.
    """

    is_closed: bool = Field(description="Whether the market is closed on this date")
    is_trading_day: bool = Field(description="Whether this date is a trading day")
    reason: Optional[str] = Field(
        default=None,
        description="Reason for closure if closed (e.g., 'Weekend', 'Martin Luther King Jr. Day')",
    )

    class Config:
        json_schema_extra = {
            "example": {
                "is_closed": True,
                "is_trading_day": False,
                "reason": "Martin Luther King Jr. Day",
            }
        }


# --- Alerts Health ---


class DataHealthResponse(BaseModel):
    """Health status for a single data category."""

    status: str = Field(description="Status: 'ok', 'warning', or 'error'")
    count: Optional[int] = Field(default=None, description="Number of items found")
    total: Optional[int] = Field(
        default=None, description="Total items before filtering (for zones)"
    )
    expected: Optional[list[str]] = Field(default=None, description="Expected items")
    missing: Optional[list[str]] = Field(default=None, description="Missing items")
    auto_calculated: Optional[list[str]] = Field(
        default=None, description="Levels auto-calculated from price data (not DB-sourced)"
    )
    threshold: Optional[int] = Field(
        default=None, description="Distance threshold in points (for zones)"
    )
    last_updated: Optional[str] = Field(default=None, description="ISO timestamp of last update")
    stale_minutes: Optional[int] = Field(
        default=None, description="Minutes since last update (if stale)"
    )
    reason: Optional[str] = Field(default=None, description="Explanation of status")


class AlertsHealthResponse(BaseModel):
    """Response for GET /alerts/check-qual-data endpoint.

    Checks data availability for trade alert qualification:
    - Levels by source (KDL, POC, MA)
    - Market conditions (volatility, momentum)
    - FVG zones
    """

    position_ticker: str = Field(description="Position ticker being checked (MES/MNQ)")
    profile: str = Field(description="Active trading profile name")
    overall_status: str = Field(
        description="Overall status: 'ok', 'warning', 'degraded', or 'error'"
    )
    levels: dict[str, DataHealthResponse] = Field(
        description="Level availability by source (KDL, POC, MA, RVW, 2DVW)"
    )
    conditions: DataHealthResponse = Field(description="Market conditions status")
    zones: DataHealthResponse = Field(description="FVG zones status")
    warnings: list[str] = Field(description="List of warning messages")

    class Config:
        json_schema_extra = {
            "example": {
                "position_ticker": "MES",
                "profile": "aggressive-momentum",
                "overall_status": "ok",
                "levels": {
                    "KDL": {"status": "ok", "count": 6},
                    "POC": {"status": "ok", "count": 1},
                    "MA": {"status": "ok", "count": 6},
                    "RVW": {"status": "ok", "count": 6},
                    "2DVW": {"status": "ok", "count": 1},
                },
                "conditions": {"status": "ok", "stale_minutes": 2},
                "zones": {"status": "ok", "count": 11, "total": 30, "threshold": 300},
                "warnings": [],
            }
        }


# --- Common Responses ---


class StatusResponse(BaseModel):
    """Generic status response."""

    status: str
    message: Optional[str] = None


class ErrorResponse(BaseModel):
    """Error response body."""

    error: str
    message: Optional[str] = None
    details: Optional[dict[str, Any]] = None


# --- List/Collection Responses ---


class ListResponse(BaseModel, Generic[T]):
    """Generic paginated list response."""

    items: list[Any] = Field(description="List of items")
    count: int = Field(description="Number of items in this response")
    total: Optional[int] = Field(default=None, description="Total items available (for pagination)")
    limit: Optional[int] = Field(default=None, description="Limit used for this request")
    offset: Optional[int] = Field(default=None, description="Offset used for this request")


# --- Trade Responses ---


class TradeUpdateResponse(BaseModel):
    """Response from trade parameter update."""

    status: str
    trade_id: str
    previous: Optional[float] = None
    new_value: Optional[float] = None

    class Config:
        json_schema_extra = {
            "example": {
                "status": "updated",
                "trade_id": "550e8400-e29b-41d4-a716-446655440000",
                "previous": 6100.00,
                "new_value": 6110.00,
            }
        }


class TradeOpenedResponse(BaseModel):
    """Response when a trade is opened."""

    status: str
    trade_id: str
    direction: str
    entry_price: float
    ticker: Optional[str] = None
    price_profit_target: Optional[float] = None
    price_stop_loss: Optional[float] = None


class PendingTradeResponse(BaseModel):
    """Response when a pending limit order is created."""

    status: str
    trade_id: str
    direction: str
    limit_price: float
    current_price: Optional[float] = None
    ticker: str
    message: Optional[str] = None

    class Config:
        json_schema_extra = {
            "example": {
                "status": "pending",
                "trade_id": "550e8400-e29b-41d4-a716-446655440000",
                "direction": "long",
                "limit_price": 6050.00,
                "current_price": 6055.00,
                "ticker": "MES",
                "message": "Limit order created, waiting for fill",
            }
        }


class ManualTradeOpenedResponse(BaseModel):
    """Response when a manual trade is opened (market order)."""

    status: str
    trade_id: str
    direction: str
    entry_price: float
    ticker: str
    price_profit_target: Optional[float] = None
    price_stop_loss: Optional[float] = None

    class Config:
        json_schema_extra = {
            "example": {
                "status": "opened",
                "trade_id": "550e8400-e29b-41d4-a716-446655440000",
                "direction": "long",
                "entry_price": 6050.00,
                "ticker": "MES",
                "price_profit_target": 6070.00,
                "price_stop_loss": 6040.00,
            }
        }


class TradeClosedResponse(BaseModel):
    """Response when a trade is closed."""

    status: str
    trade_id: str
    exit_reason: str
    exit_price: float
    pnl_pct: float
    pnl_dollars: float

    class Config:
        json_schema_extra = {
            "example": {
                "status": "closed",
                "trade_id": "550e8400-e29b-41d4-a716-446655440000",
                "exit_reason": "target",
                "exit_price": 6070.00,
                "pnl_pct": 0.33,
                "pnl_dollars": 100.00,
            }
        }


class ClosedTradeInfo(BaseModel):
    """Summary of a closed trade in close-all response."""

    trade_id: str = Field(description="Trade UUID")
    exit_reason: str = Field(default="manual", description="Reason for exit")
    pnl_pct: float = Field(description="P&L percentage")
    pnl_dollars: float = Field(description="P&L in dollars")

    class Config:
        extra = "forbid"


class CloseAllResponse(BaseModel):
    """Response from closing all trades."""

    status: str
    count: int
    total_pnl_dollars: float
    trades: list[ClosedTradeInfo] = Field(description="Closed trades")

    class Config:
        json_schema_extra = {
            "example": {
                "status": "closed",
                "count": 2,
                "total_pnl_dollars": 150.00,
                "trades": [
                    {
                        "trade_id": "550e8400-e29b-41d4-a716-446655440001",
                        "exit_reason": "manual",
                        "pnl_pct": 0.25,
                        "pnl_dollars": 75.00,
                    },
                    {
                        "trade_id": "550e8400-e29b-41d4-a716-446655440002",
                        "exit_reason": "manual",
                        "pnl_pct": 0.25,
                        "pnl_dollars": 75.00,
                    },
                ],
            }
        }


class TradeModeResponse(BaseModel):
    """Response from mode update."""

    status: str
    trade_id: str
    previous_mode: Optional[str] = None
    new_mode: str


# --- Scale-Out Models ---


class PartialExitItem(BaseModel):
    """A single partial exit in a scale-out sequence."""

    sequence: int = Field(description="Exit sequence number (1, 2, 3...)")
    quantity: int = Field(description="Contracts closed in this exit")
    exit_price: float = Field(description="Exit price")
    exit_reason: str = Field(description="Exit reason (target_1, target_2, stop_loss, etc)")
    points: float = Field(description="Points P&L for this exit")
    pnl_dollars: float = Field(description="Dollar P&L for this exit")
    closed_at: str = Field(description="ISO timestamp when exit occurred")

    class Config:
        extra = "forbid"
        json_schema_extra = {
            "example": {
                "sequence": 1,
                "quantity": 5,
                "exit_price": 6010.25,
                "exit_reason": "target_1",
                "points": 10.25,
                "pnl_dollars": 256.25,
                "closed_at": "2026-01-29T10:15:00Z",
            }
        }


class ScaleOutTargetItem(BaseModel):
    """A tiered take profit target for scale-out trades."""

    points: float = Field(description="Points offset from entry")
    quantity: int = Field(description="Contracts to exit at this target")
    price: float = Field(description="Computed target price")
    level_name: Optional[str] = Field(
        default=None, description="Level name for key level TP targets"
    )
    manual: Optional[bool] = Field(default=None, description="Whether this target was manually set")

    class Config:
        extra = "forbid"
        json_schema_extra = {
            "example": {
                "points": 5.0,
                "quantity": 3,
                "price": 6055.00,
                "level_name": "D50EMA",
            }
        }


# --- Trade List Responses ---


class TradeItem(BaseModel):
    """Trade item in a list (open trades from GET /trades)."""

    # Core identification
    id: Any = Field(description="Trade UUID")
    ticker: str = Field(description="Ticker symbol")
    direction: str = Field(description="Trade direction (long/short)")
    status: str = Field(description="Trade status")
    trading_account: Optional[str] = Field(default=None, description="Trading account name")
    trade_alert_qualification_id: Optional[Any] = Field(
        default=None, description="Linked confidence record UUID"
    )

    # Position config
    quantity: int = Field(default=1, description="Number of contracts/shares")

    # Instrument fields (derived from ticker)
    instrument_type: Optional[str] = Field(
        default="future", description="Instrument type (derived from ticker)"
    )
    contract_multiplier: Optional[int] = Field(
        default=1, description="Contract multiplier (derived from ticker)"
    )

    # Entry data
    entry_price: Optional[float] = Field(default=None, description="Entry price")
    limit_price: Optional[float] = Field(default=None, description="Limit price for pending orders")

    # Exit data
    exit_price: Optional[float] = Field(default=None, description="Exit price")
    exit_reason: Optional[str] = Field(default=None, description="Reason for exit")

    # P&L
    pnl_pct: Optional[float] = Field(default=None, description="P&L percentage")
    pnl_dollars: Optional[float] = Field(default=None, description="P&L in dollars")
    peak_pnl_pts: Optional[float] = Field(default=None, description="Peak P&L in points")
    max_drawdown_pts: Optional[float] = Field(default=None, description="Max drawdown in points")

    # Target/stop fields
    price_profit_target: Optional[float] = Field(default=None, description="Profit target price")
    price_stop_loss: Optional[float] = Field(default=None, description="Stop loss price")
    tighter_stop_triggered: Optional[bool] = Field(
        default=None, description="Whether tighter stop was triggered"
    )

    # EMA tracking
    ema_reclaimed: Optional[bool] = Field(default=None, description="EMA reclaimed status")
    ema_reclaim_start: Optional[Any] = Field(default=None, description="EMA reclaim start time")

    # Management
    config_snapshot: Optional[dict[str, Any]] = Field(
        default=None, description="Config snapshot at entry"
    )
    exit_settings: Optional[dict[str, Any]] = Field(
        default=None,
        description="Resolved exit settings (stop_loss_points, take_profit, ema_exit)",
    )
    price_source: Optional[str] = Field(default=None, description="Price source")
    manual: Optional[bool] = Field(default=None, description="Was trade manually created")

    # Qualification data
    qualification_details: Optional[dict[str, Any]] = Field(
        default=None, description="Qualification decision details"
    )
    alert_source: Optional[str] = Field(
        default=None, description="Trade alert source (REV, REVM, FVGREV)"
    )
    approval_required: Optional[bool] = Field(
        default=None, description="Whether pending trade requires approval"
    )

    # Timestamps
    created_at: Any = Field(default=None, description="Trade creation timestamp")
    opened_at: Optional[Any] = Field(default=None, description="Trade open timestamp")
    closed_at: Optional[Any] = Field(default=None, description="Trade close timestamp")

    # Backtest
    backtest_run_id: Optional[Any] = Field(
        default=None, description="Backtest run ID if from backtest"
    )

    # Additional fields
    tags: Optional[str] = Field(default=None, description="Trade tags")
    entry_order_id: Optional[str] = Field(default=None, description="Entry order ID")
    live: Optional[bool] = Field(default=None, description="Is live trade")

    class Config:
        extra = "forbid"


class PendingTradeItem(BaseModel):
    """A pending trade/limit order (active or cancelled)."""

    id: Any = Field(description="Trade UUID")
    ticker: str = Field(description="Ticker symbol")
    direction: str = Field(description="Trade direction (long/short)")
    status: str = Field(description="Trade status (pending, cancelled, expired, invalidated)")
    quantity: int = Field(default=1, description="Number of contracts/shares")
    initial_quantity: Optional[int] = Field(default=None, description="Original position size")
    limit_price: Optional[float] = Field(default=None, description="Limit entry price")
    price_profit_target: Optional[float] = Field(default=None, description="Profit target price")
    price_stop_loss: Optional[float] = Field(default=None, description="Stop loss price")
    opened_at: Any = Field(description="When order was created")
    exit_reason: Optional[str] = Field(
        default=None,
        description="Why pending order was cancelled: 'cancelled' (manual), "
        "'expired' (market closed), 'invalidated' (setup invalidated). "
        "Derived from status field.",
    )
    exit_settings: Optional[dict[str, Any]] = Field(
        default=None,
        description="Exit settings including scale_out targets",
    )

    class Config:
        extra = "forbid"


class PendingTradesResponse(BaseModel):
    """Response from GET /trades/pending."""

    pending_trades: list[PendingTradeItem] = Field(description="List of pending trades")
    count: int

    class Config:
        json_schema_extra = {
            "example": {
                "pending_trades": [
                    {
                        "id": "550e8400-e29b-41d4-a716-446655440000",
                        "ticker": "MES",
                        "direction": "long",
                        "status": "pending",
                        "quantity": 10,
                        "initial_quantity": 10,
                        "limit_price": 6050.00,
                        "price_profit_target": 6070.00,
                        "price_stop_loss": 6040.00,
                        "opened_at": "2026-01-24T09:30:00Z",
                    }
                ],
                "count": 1,
            }
        }


class CancelTradeResponse(BaseModel):
    """Response from cancelling a pending trade."""

    status: str
    message: str

    class Config:
        json_schema_extra = {
            "example": {
                "status": "cancelled",
                "message": "Pending order cancelled",
            }
        }


class TradeLogItem(BaseModel):
    """A single trade log entry."""

    id: str = Field(description="Log entry UUID")
    log: str = Field(description="Log message describing the event")
    context_time_at: str = Field(description="Time context for the log (ISO format)")
    created_at: str = Field(description="When log was created (ISO format)")


class TradeLogsResponse(BaseModel):
    """Response from GET /trades/{trade_id}/logs."""

    trade_id: str = Field(description="Trade UUID")
    backtest_run_id: Optional[str] = Field(
        default=None, description="Backtest run UUID if this is a backtest trade"
    )
    logs: list[TradeLogItem] = Field(description="Chronological log entries")

    class Config:
        json_schema_extra = {
            "example": {
                "trade_id": "550e8400-e29b-41d4-a716-446655440000",
                "backtest_run_id": None,
                "logs": [
                    {
                        "id": "660e8400-e29b-41d4-a716-446655440001",
                        "log": "Trade OPENED: long MES @ 6050.00 | Target: 6070.00 | Stop: 6040.00",
                        "context_time_at": "2026-01-26T09:35:00Z",
                        "created_at": "2026-01-26T09:35:00Z",
                    },
                    {
                        "id": "660e8400-e29b-41d4-a716-446655440002",
                        "log": "Exit check: price=6055.00 | P&L: +0.08% | Peak: +0.12%",
                        "context_time_at": "2026-01-26T09:40:00Z",
                        "created_at": "2026-01-26T09:40:00Z",
                    },
                    {
                        "id": "660e8400-e29b-41d4-a716-446655440003",
                        "log": "Trade CLOSED: target hit @ 6070.00 | P&L: +$100.00 (+0.33%)",
                        "context_time_at": "2026-01-26T10:15:00Z",
                        "created_at": "2026-01-26T10:15:00Z",
                    },
                ],
            }
        }


# --- IBKR Execution Responses ---


class TradeExecutionItem(BaseModel):
    """Single IBKR execution/fill record."""

    id: str = Field(description="Execution record UUID")
    exec_id: str = Field(description="IBKR execution ID")
    order_id: int = Field(description="IBKR order ID")
    trade_id: Optional[str] = Field(default=None, description="Linked Keryx trade UUID")
    ticker: str = Field(description="Keryx ticker (MES, MNQ)")
    side: str = Field(description="BUY or SELL")
    quantity: float = Field(description="Contracts filled")
    price: float = Field(description="Fill price")
    avg_price: float = Field(description="Average fill price")
    exchange: str = Field(description="Exchange where filled")
    commission: Optional[float] = Field(default=None, description="Commission charged")
    realized_pnl: Optional[float] = Field(default=None, description="Realized P&L")
    executed_at: str = Field(description="Fill timestamp (ISO 8601)")


class TradeExecutionsResponse(BaseModel):
    """Response from GET /trades/{trade_id}/executions."""

    trade_id: str = Field(description="Trade UUID")
    executions: list[TradeExecutionItem] = Field(description="IBKR fills for this trade")


class BrokerExecutionsResponse(BaseModel):
    """Response from GET /broker/executions."""

    date: str = Field(description="Date (YYYY-MM-DD)")
    ticker: str = Field(description="Ticker filter")
    executions: list[TradeExecutionItem] = Field(description="All IBKR fills for the day")
    count: int = Field(description="Number of executions")


class BrokerSyncResponse(BaseModel):
    """Response from POST /broker/executions/sync."""

    synced: int = Field(description="Number of executions synced from IBKR")
    error: Optional[str] = Field(default=None, description="Error message if sync failed")


class BrokerDailyPnlResponse(BaseModel):
    """Response from GET /broker/daily-pnl."""

    date: str = Field(description="Date (YYYY-MM-DD)")
    ticker: str = Field(description="Ticker filter")
    realized_pnl: float = Field(description="Total realized P&L from IBKR fills")
    commission: float = Field(description="Total commission paid")
    net_pnl: float = Field(description="Realized P&L minus commission")
    points: float = Field(description="Net P&L expressed in points (net_pnl / contract_multiplier)")
    unlinked_fill_count: int = Field(
        default=0, description="Number of fills with no matching Keryx trade"
    )


class BrokerPositionItem(BaseModel):
    """Single IBKR portfolio position."""

    ticker: str = Field(description="Keryx ticker (e.g., MES)")
    quantity: int = Field(description="Net position (positive=long, negative=short)")
    avg_cost: float = Field(
        description="Average entry price (IBKR averageCost / contract multiplier)"
    )
    unrealized_pnl: float = Field(description="Unrealized P&L from IBKR")


class BrokerPositionsResponse(BaseModel):
    """Current IBKR portfolio positions."""

    positions: list[BrokerPositionItem] = Field(description="List of portfolio positions")
    connected: bool = Field(description="Whether IBKR Gateway is connected")


class PositionMismatchItem(BaseModel):
    """A mismatch between IBKR and Keryx position for a ticker."""

    ticker: str = Field(description="Ticker symbol")
    ibkr_quantity: int = Field(description="Net position at IBKR (signed)")
    keryx_quantity: int = Field(description="Net position in Keryx (signed)")
    difference: int = Field(description="IBKR minus Keryx")


class PositionReconciliationResponse(BaseModel):
    """Position reconciliation result comparing IBKR vs Keryx."""

    mismatches: list[PositionMismatchItem] = Field(
        description="Tickers where IBKR and Keryx positions disagree"
    )
    connected: bool = Field(description="Whether IBKR Gateway is connected")


# --- Position Responses ---


class TickerPriceItem(BaseModel):
    """Price info for a ticker."""

    current: Optional[float] = None
    reference: Optional[float] = None
    reference_type: str


class OpenPositionsResponse(BaseModel):
    """Response from GET /positions/open. DEPRECATED - use OpenTradesResponse."""

    current_price: float = Field(description="Current SPX price")
    open_price: Optional[float] = Field(description="Today's opening price")
    open_price_timestamp: Optional[str] = None
    price_time: str = Field(description="When the price was fetched")
    open_positions: int = Field(description="Number of open positions")
    positions: list["OpenPosition"] = Field(description="List of open positions")
    total_pnl_pct: float = Field(description="Total P&L percentage")
    total_pnl_dollars: float = Field(description="Total P&L in dollars")
    ticker_prices: dict[str, TickerPriceItem] = Field(
        description="Current and reference prices per ticker"
    )


class OpenTradesResponse(BaseModel):
    """
    Response from GET /trades/open.

    Returns open trades with current P&L. Prices are delivered via WebSocket,
    not bundled in this response.
    """

    trades: list["OpenPosition"] = Field(description="List of open trades")
    count: int = Field(description="Number of open trades")
    total_pnl_pct: float = Field(description="Total unrealized P&L percentage")
    total_pnl_dollars: float = Field(description="Total unrealized P&L in dollars")

    class Config:
        json_schema_extra = {
            "example": {
                "trades": [
                    {
                        "id": "550e8400-e29b-41d4-a716-446655440000",
                        "ticker": "MES",
                        "direction": "long",
                        "entry_price": 6000.00,
                        "current_price": 6015.25,
                        "quantity": 10,
                        "initial_quantity": 10,
                        "remaining_quantity": 5,
                        "tighter_stop_triggered": True,
                        "partial_exits": [
                            {
                                "sequence": 1,
                                "quantity": 5,
                                "exit_price": 6010.25,
                                "exit_reason": "target_1",
                                "points": 10.25,
                                "pnl_dollars": 256.25,
                                "closed_at": "2026-01-29T10:15:00Z",
                            }
                        ],
                        "realized_pnl_dollars": 256.25,
                        "pnl_dollars": 381.25,
                        "pnl_pct": 0.25,
                        "opened_at": "2026-01-29T09:35:00Z",
                    }
                ],
                "count": 1,
                "total_pnl_pct": 0.25,
                "total_pnl_dollars": 637.50,
            }
        }


class ClosedPositionsResponse(BaseModel):
    """Response from GET /positions/closed. DEPRECATED - use ClosedTradesResponse."""

    positions: list["ClosedPosition"] = Field(description="List of closed positions")
    count: int = Field(description="Number of closed positions")


class ClosedTradesResponse(BaseModel):
    """Response from GET /trades/closed."""

    trades: list["ClosedPosition"] = Field(description="List of closed trades")
    count: int = Field(description="Number of closed trades")
    carried_over: list["ClosedPosition"] = Field(
        default_factory=list,
        description="Trades opened on this date but closed on a later date",
    )
    open_positions: list["OpenPosition"] = Field(
        default_factory=list,
        description="Trades that were open during this date (includes carried-in from prior days)",
    )

    class Config:
        json_schema_extra = {
            "example": {
                "trades": [
                    {
                        "id": "550e8400-e29b-41d4-a716-446655440001",
                        "ticker": "MES",
                        "direction": "long",
                        "entry_price": 6000.00,
                        "exit_price": 6020.50,
                        "quantity": 10,
                        "initial_quantity": 10,
                        "pnl_dollars": 637.50,
                        "exit_reason": "scale_out",
                        "exits": [
                            {
                                "sequence": 1,
                                "quantity": 5,
                                "exit_price": 6010.25,
                                "exit_reason": "target_1",
                                "points": 10.25,
                                "pnl_dollars": 256.25,
                                "closed_at": "2026-01-29T10:15:00Z",
                            },
                            {
                                "sequence": 2,
                                "quantity": 5,
                                "exit_price": 6020.50,
                                "exit_reason": "target_2",
                                "points": 20.50,
                                "pnl_dollars": 381.25,
                                "closed_at": "2026-01-29T10:45:00Z",
                            },
                        ],
                        "opened_at": "2026-01-29T09:30:00Z",
                    }
                ],
                "count": 1,
            }
        }


class PositionHistoryResponse(BaseModel):
    """Response from GET /positions/history."""

    positions: list["ClosedPosition"] = Field(description="List of historical positions")
    count: int = Field(description="Number of positions")


class PositionsSummaryResponse(BaseModel):
    """Response from GET /positions/summary. DEPRECATED - use TradeStatsResponse."""

    open_count: int = Field(description="Number of open positions")
    closed_count: int = Field(description="Number of closed positions today")
    total_pnl_dollars: float = Field(description="Total P&L in dollars")
    exit_breakdown: dict[str, int] = Field(
        default_factory=dict,
        description="Count of trades by exit reason (e.g., {'target': 5, 'stop_loss': 2})",
    )


class TagAnalysisItem(BaseModel):
    """Performance stats for a single tag."""

    count: int = Field(description="Number of trades with this tag")
    wins: int = Field(description="Number of winning trades")
    total_pnl: float = Field(description="Total P&L in dollars")


class TimeOfDayAnalysisItem(BaseModel):
    """Performance stats for a single hour."""

    count: int = Field(description="Number of trades opened this hour")
    wins: int = Field(description="Number of winning trades")
    win_rate: float = Field(description="Win rate percentage")
    total_pnl: float = Field(description="Total P&L in dollars")
    avg_pnl: float = Field(description="Average P&L per trade")
    total_points: float = Field(default=0.0, description="Total points gained/lost")
    avg_points: float = Field(default=0.0, description="Average points per trade")
    by_source: dict[str, int] = Field(default_factory=dict, description="Trade count by source")


class SourcePerformanceItem(BaseModel):
    """Performance stats for a single alert source."""

    count: int = Field(description="Number of trades from this source")
    wins: int = Field(description="Number of winning trades")
    losses: int = Field(description="Number of losing trades")
    win_rate: float = Field(description="Win rate percentage")
    total_pnl: float = Field(description="Total P&L in dollars")
    avg_pnl: float = Field(description="Average P&L per trade")
    total_points: float = Field(description="Total points gained/lost")
    avg_points: float = Field(description="Average points per trade")


class TradeSummaryItem(BaseModel):
    """Minimal per-trade data for client-side cross-filtering (e.g. source x time-of-day)."""

    alert_source: str = Field(description="Alert source (REV, REVM, FVGREV) or 'Manual'")
    opened_at: str = Field(description="ISO timestamp when trade opened")
    pnl_dollars: float = Field(description="Realized P&L in dollars")
    pnl_points: float = Field(description="Realized P&L in points")


class TradeStatsResponse(BaseModel):
    """
    Comprehensive trade statistics for a date.

    Response from GET /trades/stats. This is the SINGLE SOURCE OF TRUTH
    for trade statistics, used by both Dashboard and Backtester.
    """

    date: str = Field(description="Date these stats are for (YYYY-MM-DD)")

    # Trade counts
    total_trades: int = Field(description="Total number of closed trades")
    wins: int = Field(description="Number of winning trades (pnl > 0)")
    losses: int = Field(description="Number of losing trades (pnl < 0)")
    open_count: int = Field(default=0, description="Number of currently open trades (today only)")
    carried_over_count: int = Field(
        default=0, description="Trades opened on this date but closed on a later date"
    )

    # Backtest context
    backtest_run_id: Optional[str] = Field(
        default=None, description="Backtest run ID when stats include backtest data"
    )

    # Alert counts (trade alerts received and processed)
    alerts_total: int = Field(default=0, description="Total trade alerts received")
    alerts_traded: int = Field(default=0, description="Alerts that resulted in trades")
    alerts_skipped: int = Field(default=0, description="Alerts skipped (blocked by rules)")

    # Performance
    win_rate: float = Field(description="Win rate percentage")
    total_pnl_dollars: float = Field(description="Total realized P&L in dollars")
    total_points: float = Field(description="Total realized points gained/lost")
    unrealized_pnl_dollars: float = Field(
        default=0.0, description="Unrealized P&L from still-open trades (using EOD price)"
    )
    unrealized_points: float = Field(
        default=0.0, description="Unrealized points from still-open trades (using EOD price)"
    )
    avg_win_dollars: float = Field(default=0, description="Average winning trade P&L")
    avg_loss_dollars: float = Field(default=0, description="Average losing trade P&L")
    profit_factor: float = Field(default=0, description="Gross wins / gross losses")

    # Breakdown analysis
    exit_breakdown: dict[str, int] = Field(
        default_factory=dict,
        description="Count by exit reason (e.g., {'target': 5, 'stop_loss': 2})",
    )
    source_breakdown: dict[str, int] = Field(
        default_factory=dict,
        description="Trade count by alert source (e.g., {'REV': 3, 'FVGREV': 2})",
    )
    source_performance: dict[str, SourcePerformanceItem] = Field(
        default_factory=dict,
        description="Performance breakdown by alert source (e.g., {'REV': {...}, 'FVGREV': {...}})",
    )
    tag_analysis: dict[str, TagAnalysisItem] = Field(
        default_factory=dict,
        description="Performance breakdown by trade tag",
    )
    time_of_day_analysis: dict[str, TimeOfDayAnalysisItem] = Field(
        default_factory=dict,
        description="Performance breakdown by hour (e.g., {'09:00': {...}})",
    )

    # Per-trade summaries for client-side cross-filtering
    trade_summaries: list[TradeSummaryItem] = Field(
        default_factory=list,
        description="Minimal per-trade data for client-side cross-filtering (e.g. source x time-of-day)",
    )

    # Equity curve and peak/drawdown metrics
    equity_curve: list[list[float]] = Field(
        default_factory=list,
        description="Equity curve as [[timestamp_ms, cumulative_pnl], ...]",
    )
    max_profit: float = Field(default=0.0, description="Peak P&L in dollars")
    max_profit_ts: Optional[float] = Field(default=None, description="Timestamp (ms) of peak P&L")
    max_profit_points: Optional[float] = Field(
        default=None, description="Peak P&L in points (dollars / multiplier / quantity)"
    )
    max_drawdown: float = Field(default=0.0, description="Max drawdown in dollars (negative)")
    max_drawdown_ts: Optional[float] = Field(
        default=None, description="Timestamp (ms) of max drawdown"
    )
    max_drawdown_points: Optional[float] = Field(
        default=None, description="Max drawdown in points (dollars / multiplier / quantity)"
    )

    class Config:
        json_schema_extra = {
            "example": {
                "date": "2026-01-22",
                "total_trades": 8,
                "wins": 5,
                "losses": 3,
                "open_count": 0,
                "win_rate": 62.5,
                "total_pnl_dollars": 533.60,
                "total_points": 12.5,
                "avg_win_dollars": 150.00,
                "avg_loss_dollars": 75.50,
                "profit_factor": 1.98,
                "exit_breakdown": {"target": 5, "stop_loss": 2, "ema_exit": 1},
                "source_breakdown": {"REV": 5, "FVGREV": 2},
                "tag_analysis": {
                    "reversal": {"count": 4, "wins": 3, "total_pnl": 320.00},
                    "breakout": {"count": 2, "wins": 1, "total_pnl": 100.00},
                },
                "time_of_day_analysis": {
                    "09:00": {
                        "count": 3,
                        "wins": 2,
                        "win_rate": 66.7,
                        "total_pnl": 200.00,
                        "avg_pnl": 66.67,
                    },
                    "10:00": {
                        "count": 2,
                        "wins": 1,
                        "win_rate": 50.0,
                        "total_pnl": 50.00,
                        "avg_pnl": 25.00,
                    },
                },
            }
        }


# --- Position Item Models (embedded objects) ---


class OpenPosition(BaseModel):
    """An open position with current P&L."""

    # Core identification
    id: Any = Field(description="Trade UUID")
    ticker: str = Field(description="Ticker symbol")
    trading_account: Optional[str] = Field(default=None, description="Trading account name")
    direction: str = Field(description="Trade direction (long/short)")

    # Position config
    quantity: int = Field(default=1, description="Number of contracts/shares")

    # Scale-out fields
    initial_quantity: Optional[int] = Field(default=None, description="Original position size")
    remaining_quantity: Optional[int] = Field(default=None, description="Contracts still open")
    partial_exits: Optional[list["PartialExitItem"]] = Field(
        default=None, description="Partial exits taken (scale-out)"
    )
    realized_pnl_dollars: Optional[float] = Field(
        default=None, description="Realized P&L from partial exits"
    )

    # Entry data
    entry_price: Optional[float] = Field(default=None, description="Entry price")

    # Current price data (live positions)
    current_price: Optional[float] = Field(default=None, description="Current price")
    price_updated_at: Optional[str] = Field(default=None, description="When price was last updated")

    # P&L (unrealized for remaining contracts)
    points: Optional[float] = Field(
        default=None, description="Points change from entry (direction-aware: positive = profit)"
    )
    pnl_pct: Optional[float] = Field(default=None, description="Unrealized P&L percentage")
    pnl_dollars: Optional[float] = Field(default=None, description="Unrealized P&L in dollars")
    peak_pnl_pts: Optional[float] = Field(default=None, description="Peak P&L in points")
    peak_pnl_dollars: Optional[float] = Field(default=None, description="Peak P&L in dollars")
    max_drawdown_pts: Optional[float] = Field(default=None, description="Max drawdown in points")
    max_drawdown_dollars: Optional[float] = Field(
        default=None, description="Max drawdown in dollars"
    )

    # Timestamps
    opened_at: Any = Field(description="Trade open timestamp")

    # Target/stop fields
    profit_target: Optional[float] = Field(default=None, description="Profit target percentage")
    stop_loss: Optional[float] = Field(default=None, description="Stop loss percentage")
    price_profit_target: Optional[float] = Field(default=None, description="Profit target price")
    price_stop_loss: Optional[float] = Field(default=None, description="Stop loss price")
    scale_out_targets: Optional[list["ScaleOutTargetItem"]] = Field(
        default=None, description="Tiered take profit targets"
    )

    # Trade metadata
    tighter_stop_triggered: Optional[bool] = Field(
        default=False, description="Whether tighter stop was triggered"
    )
    is_live: Optional[bool] = Field(default=False, description="Whether trade is live")
    tags: Optional[str] = Field(default=None, description="Trade tags (comma-separated)")
    manual: Optional[bool] = Field(default=False, description="Whether manually entered")
    price_source: Optional[str] = Field(default=None, description="Price data source")

    # Qualification
    qualification_details: Optional[dict[str, Any]] = Field(
        default=None, description="Qualification decision details"
    )
    alert_source: Optional[str] = Field(
        default=None, description="Trade alert source (REV, REVM, FVGREV)"
    )

    # Instrument info (derived from ticker)
    instrument_type: Optional[str] = Field(
        default="future", description="Instrument type (derived from ticker)"
    )
    contract_multiplier: Optional[int] = Field(
        default=1, description="Contract multiplier (derived from ticker)"
    )

    # EMA exit info
    ema_level: Optional[float] = Field(default=None, description="Current 5m 8 EMA price level")
    ema_exit_enabled: Optional[bool] = Field(
        default=False, description="Whether EMA exit condition is active"
    )

    # Backtest tracking
    backtest_run_id: Optional[str] = Field(
        default=None, description="Backtest run ID if trade was generated by a backtest"
    )

    # Trade mode (server-computed from is_live + backtest_run_id)
    trade_mode: Optional[Literal["live", "paper", "sim"]] = Field(
        default=None, description="Trade mode: live, paper, or sim"
    )

    class Config:
        extra = "forbid"


class ClosedPosition(BaseModel):
    """A closed position with final P&L."""

    # Core identification
    id: Any = Field(description="Trade UUID")
    ticker: str = Field(description="Ticker symbol")
    trading_account: Optional[str] = Field(default=None, description="Trading account name")
    direction: str = Field(description="Trade direction (long/short)")

    # Position config
    quantity: int = Field(default=1, description="Number of contracts/shares")

    # Scale-out fields
    initial_quantity: Optional[int] = Field(default=None, description="Original position size")
    exits: Optional[list["PartialExitItem"]] = Field(
        default=None, description="All exits for scale-out trades"
    )

    # Entry data
    entry_price: Optional[float] = Field(default=None, description="Entry price")

    # Exit data
    exit_price: Optional[float] = Field(default=None, description="Exit price")
    exit_reason: Optional[str] = Field(default=None, description="Reason for exit")

    # P&L
    points: Optional[float] = Field(
        default=None, description="Points change from entry (direction-aware: positive = profit)"
    )
    pnl_pct: Optional[float] = Field(default=None, description="P&L percentage")
    pnl_dollars: Optional[float] = Field(default=None, description="P&L in dollars")
    peak_pnl_pts: Optional[float] = Field(
        default=None, description="Peak P&L in points during trade"
    )
    max_drawdown_pts: Optional[float] = Field(default=None, description="Max drawdown in points")
    peak_pnl_dollars: Optional[float] = Field(
        default=None, description="Peak P&L in dollars during trade"
    )
    max_drawdown_dollars: Optional[float] = Field(
        default=None, description="Max drawdown in dollars"
    )

    # Timestamps
    opened_at: Any = Field(description="Trade open timestamp")
    closed_at: Any = Field(default=None, description="Trade close timestamp")

    # Target/stop fields
    profit_target: Optional[float] = Field(default=None, description="Profit target percentage")
    stop_loss: Optional[float] = Field(default=None, description="Stop loss percentage")
    price_profit_target: Optional[float] = Field(default=None, description="Profit target price")
    price_stop_loss: Optional[float] = Field(default=None, description="Stop loss price")
    scale_out_targets: Optional[list["ScaleOutTargetItem"]] = Field(
        default=None, description="Tiered take profit targets"
    )

    # Trade metadata
    tighter_stop_triggered: Optional[bool] = Field(
        default=False, description="Whether tighter stop was triggered"
    )
    is_live: Optional[bool] = Field(default=False, description="Whether trade was live")
    tags: Optional[str] = Field(default=None, description="Trade tags (comma-separated)")
    manual: Optional[bool] = Field(default=False, description="Whether manually entered")
    price_source: Optional[str] = Field(default=None, description="Price data source")

    # Qualification
    qualification_details: Optional[dict[str, Any]] = Field(
        default=None, description="Qualification decision details"
    )
    alert_source: Optional[str] = Field(
        default=None, description="Trade alert source (REV, REVM, FVGREV)"
    )

    # Instrument info (derived from ticker)
    instrument_type: Optional[str] = Field(
        default="future", description="Instrument type (derived from ticker)"
    )
    contract_multiplier: Optional[int] = Field(
        default=1, description="Contract multiplier (derived from ticker)"
    )

    # Backtest tracking
    backtest_run_id: Optional[str] = Field(
        default=None, description="Backtest run ID if trade was generated by a backtest"
    )

    # Trade mode (server-computed from is_live + backtest_run_id)
    trade_mode: Optional[Literal["live", "paper", "sim"]] = Field(
        default=None, description="Trade mode: live, paper, or sim"
    )

    class Config:
        extra = "forbid"


# --- Account Responses ---


class AccountInfo(BaseModel):
    """Trading account information."""

    name: str = Field(description="Account name")
    type: str = Field(description="Account type (brokerage, paper)")
    default_ticker: str = Field(description="Default ticker for this account")
    enabled: bool = Field(description="Whether account is enabled")
    is_demo: bool = Field(description="Whether this is a demo account")
    can_place_orders: bool = Field(description="Whether orders can be placed")


class AccountsResponse(BaseModel):
    """Response from GET /accounts."""

    accounts: list[AccountInfo] = Field(description="List of trading accounts")
    active_account: Optional[str] = Field(description="Currently active account name")


# --- Gap Responses ---


class GapItem(BaseModel):
    """A price gap record."""

    id: Any = Field(default=None, description="Gap UUID")
    ticker: str = Field(description="Ticker symbol")
    distance: Optional[float] = Field(default=None, description="Gap distance in points")
    direction: Optional[str] = Field(default=None, description="Gap direction (up/down)")
    fill_price: Optional[float] = Field(default=None, description="Price where gap would fill")
    filled_at: Any = Field(default=None, description="When gap was filled (null if unfilled)")
    created_at: Any = Field(description="When gap was recorded")

    class Config:
        extra = "forbid"


class CurrentGapResponse(BaseModel):
    """Response from GET /gaps/current - single gap or null."""

    # Returns the gap dict directly or null if no current gap


class GapHistoryResponse(BaseModel):
    """Response from GET /gaps/history."""

    items: list[GapItem] = Field(description="List of gap records")
    count: int = Field(description="Number of gaps returned")
    limit: int = Field(description="Limit used for query")


# --- Level Responses ---


class LevelItem(BaseModel):
    """A price level record."""

    name: str = Field(description="Level name")
    price: Optional[float] = Field(default=None, description="Level price value")
    source: Optional[str] = Field(default=None, description="Level source (MA, KDL, etc)")
    ticker: Optional[str] = Field(default=None, description="Ticker symbol")
    icons: Optional[str] = Field(default=None, description="Display icons")
    timestamp: Optional[Any] = Field(default=None, description="When level was recorded")
    display_name: Optional[str] = Field(default=None, description="Display name")

    class Config:
        extra = "forbid"


class LevelsResponse(BaseModel):
    """Response from GET /levels/current."""

    items: list[LevelItem] = Field(description="List of price levels")
    count: int = Field(description="Number of levels")


# --- Zone Responses ---


class ZoneItem(BaseModel):
    """A price zone (FVG) record."""

    zone_type: str = Field(description="Zone type (e.g., FVG)")
    direction: str = Field(description="Zone direction")
    top: float = Field(description="Zone top price")
    bottom: float = Field(description="Zone bottom price")
    timestamp: Any = Field(description="When zone was recorded")
    source: str = Field(description="Source of the zone data")
    ticker: Optional[str] = Field(default=None, description="Ticker symbol")


class ZonesResponse(BaseModel):
    """Response from GET /zones/current."""

    items: list[ZoneItem] = Field(description="List of zones")
    count: int = Field(description="Number of zones")


# --- Alert Responses ---


class TradeAlertItem(BaseModel):
    """A trade alert record."""

    id: Any = Field(description="Alert UUID")
    ticker: str = Field(description="Ticker symbol")
    direction: Optional[str] = Field(default=None, description="Trade direction")
    price: Optional[float] = Field(default=None, description="Price at alert time")
    source: Optional[str] = Field(default=None, description="Alert source")
    icons: Optional[str] = Field(default=None, description="Display icons from indicator")
    has_trade: Optional[bool] = Field(default=False, description="Whether alert resulted in trade")
    message: Optional[str] = Field(default=None, description="Alert message")
    alert_type: Optional[str] = Field(default=None, description="Alert type (trade/level)")
    timestamp: Optional[Any] = Field(default=None, description="Alert timestamp")
    # Qualification data from trade_alert_qualifications table
    trade_alert_qualification_id: Optional[Any] = Field(
        default=None, description="UUID of confidence record"
    )
    qualification_details: Optional[dict[str, Any]] = Field(
        default=None, description="Qualification decision details"
    )
    trade_approval_required: Optional[bool] = Field(
        default=None, description="Whether pending trade requires manual approval"
    )
    trade_skip_reason: Optional[str] = Field(
        default=None, description="If qualified but blocked from trading, stores the reason"
    )
    backtest_run_id: Optional[Any] = Field(
        default=None, description="Backtest run UUID if this qualification is from a backtest"
    )

    class Config:
        extra = "forbid"


class LevelAlertItem(BaseModel):
    """A level alert record (proximity to key levels)."""

    id: Any = Field(description="Alert UUID")
    ticker: str = Field(description="Ticker symbol")
    source: Optional[str] = Field(default=None, description="Alert source")
    level_name: Optional[str] = Field(default=None, description="Name of the level")
    level_price: Optional[float] = Field(default=None, description="Price of the level")
    current_price: Optional[float] = Field(default=None, description="Current price at alert time")
    distance: Optional[float] = Field(default=None, description="Distance from level")
    proximity_type: Optional[str] = Field(default=None, description="Type of proximity (at/near)")
    message: Optional[str] = Field(default=None, description="Alert message")
    icons: Optional[str] = Field(default=None, description="Display icons")
    alert_type: Optional[str] = Field(default="level", description="Alert type (trade/level)")
    timestamp: Optional[Any] = Field(default=None, description="Alert timestamp (created_at)")

    class Config:
        extra = "forbid"


class SourceFilterInfo(BaseModel):
    """Metadata about which profile is driving the source filter."""

    profile_name: str = Field(description="Name of the profile used for filtering")
    from_backtest: bool = Field(
        description="Whether the filter comes from a backtest config snapshot"
    )


class AlertsResponse(BaseModel):
    """Response from GET /alerts."""

    items: list[TradeAlertItem | LevelAlertItem] = Field(description="List of alerts")
    count: int = Field(description="Number of alerts in response")
    limit: int = Field(description="Limit used for query")
    offset: int = Field(description="Offset used for query")
    source_filter: Optional[SourceFilterInfo] = Field(
        default=None,
        description="Info about the profile driving source filtering, if any",
    )


# --- Condition Responses ---


class MarketConditionItem(BaseModel):
    """A market condition record with typed fields matching DB columns."""

    id: Any = Field(description="Condition record UUID")
    ticker: str = Field(description="Ticker symbol")
    timestamp: Any = Field(description="When condition was recorded")
    opinion_score: Optional[float] = Field(default=None, description="Market opinion score (0-10)")
    overextension: Optional[float] = Field(default=None, description="Price overextension value")
    momentum_state: Optional[str] = Field(
        default=None, description="Momentum state (bullish/bearish/neutral)"
    )
    volatility_percentile: Optional[float] = Field(
        default=None, description="Volatility percentile (0-100)"
    )
    price_deviation: Optional[float] = Field(default=None, description="Price deviation from mean")
    volume_surge: Optional[float] = Field(default=None, description="Volume surge multiplier")
    price_structure: Optional[str] = Field(
        default=None, description="Price structure (trend/range)"
    )
    time_multiplier: Optional[float] = Field(default=None, description="Time-based multiplier")
    session_progress: Optional[int] = Field(
        default=None, description="Session progress percentage (0-100)"
    )
    source: Optional[str] = Field(default=None, description="Data source identifier")
    adx: Optional[float] = Field(default=None, description="ADX trend strength value")
    adx_exhausted: Optional[bool] = Field(
        default=None, description="Whether ADX indicates trend exhaustion"
    )
    choppiness: Optional[float] = Field(default=None, description="Choppiness index value (0-100)")
    bull_conviction_fading: Optional[bool] = Field(
        default=None, description="Whether bullish conviction is fading"
    )
    bear_conviction_fading: Optional[bool] = Field(
        default=None, description="Whether bearish conviction is fading"
    )

    class Config:
        extra = "forbid"


class ConditionsResponse(BaseModel):
    """Response from GET /conditions/current."""

    items: list[MarketConditionItem] = Field(description="List of market conditions")
    count: int = Field(description="Number of conditions")
    limit: int = Field(description="Limit used for query")


class ConditionsCriteriaResponse(BaseModel):
    """Response from GET /conditions/thresholds.

    Returns threshold values used to classify market conditions
    as favorable or unfavorable for trading.
    """

    volatility: dict[str, Any] = Field(description="Volatility thresholds")
    overextension: dict[str, Any] = Field(description="Overextension thresholds")
    opinion_score: dict[str, Any] = Field(description="Opinion score thresholds")
    price_deviation: dict[str, Any] = Field(description="Price deviation thresholds")

    class Config:
        json_schema_extra = {
            "example": {
                "volatility": {
                    "excellent_threshold": 60,
                },
                "overextension": {
                    "high_threshold": 1.5,
                    "extreme_threshold": 2.0,
                },
                "opinion_score": {
                    "prime_threshold": 8.0,
                    "developing_threshold": 6.0,
                    "weak_threshold": 4.0,
                },
                "price_deviation": {
                    "significant_threshold": 1.5,
                },
            }
        }


# --- Simulation Responses ---


class SimulationStartResponse(BaseModel):
    """Response from POST /simulation/start."""

    status: str = Field(description="Start status")
    session_id: str = Field(description="Session UUID")
    start_time: str = Field(description="Replay start time")
    end_time: str = Field(description="Replay end time")
    speed: float = Field(description="Playback speed multiplier")


class SimulationStatusResponse(BaseModel):
    """Response from PATCH /simulation/* and GET /simulation/status."""

    status: Optional[str] = Field(default=None, description="Current status")
    active: Optional[bool] = Field(default=None, description="Whether session is active")
    replay_mode: Optional[bool] = Field(default=None, description="Whether in replay mode")
    speed: Optional[float] = Field(default=None, description="Current speed")
    current_time: Optional[str] = Field(default=None, description="Current replay time")
    paused: Optional[bool] = Field(default=None, description="Whether paused")

    class Config:
        extra = "forbid"


# --- Settings Responses ---


class ProfileValidationResult(BaseModel):
    """Result of profile validation."""

    valid: bool = Field(description="Whether the profile settings are valid")
    errors: list[str] = Field(default_factory=list, description="Validation error messages")


# Rebuild models with forward references
OpenPosition.model_rebuild()
ClosedPosition.model_rebuild()
OpenPositionsResponse.model_rebuild()
ClosedPositionsResponse.model_rebuild()
PositionHistoryResponse.model_rebuild()
