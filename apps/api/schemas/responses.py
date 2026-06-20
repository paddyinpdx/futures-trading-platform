"""
Pydantic models for API responses.

These provide OpenAPI documentation and type safety for response data.
"""

from datetime import datetime
from typing import Any, Literal, Optional

TradeDirection = Literal["long", "short"]

from pydantic import BaseModel, Field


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
    active_rollovers: list[dict[str, Any]] = Field(
        default_factory=list,
        description="Active contract rollovers (detected within 3 days, not dismissed)",
    )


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
    stale: Optional[list[str]] = Field(
        default=None, description="Stale items (present but outdated)"
    )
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
                    "VPL": {"status": "ok", "count": 3},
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


# --- TTS Responses ---


class TTSSettingsResponse(BaseModel):
    """TTS settings: boolean toggles per announcement category."""

    toggles: dict[str, bool]


class TTSUpdateRequest(BaseModel):
    """Update request for TTS preferences."""

    toggles: Optional[dict[str, bool]] = None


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
    """Response when a trade is closed or partially closed."""

    status: str
    trade_id: str
    exit_reason: str
    exit_price: float = 0
    pnl_pct: float = 0
    pnl_dollars: float = 0
    quantity_closed: Optional[int] = Field(
        None, description="Contracts closed (partial close only)"
    )
    remaining_quantity: Optional[int] = Field(
        None, description="Contracts remaining (partial close only)"
    )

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


# --- Partial Exit Models ---


class PartialExitItem(BaseModel):
    """A single partial exit in a partial exit sequence."""

    sequence: int = Field(description="Exit sequence number (1, 2, 3...)")
    quantity: int = Field(description="Contracts closed in this exit")
    exit_price: float = Field(description="Exit price")
    exit_reason: str = Field(description="Exit reason (target_1, target_2, stop_loss, etc)")
    points: float = Field(description="Points P&L for this exit")
    pnl_dollars: float = Field(description="Dollar P&L for this exit")
    closed_at: str = Field(description="ISO timestamp when exit occurred")
    level_tvid: Optional[str] = Field(default=None, description="Zone TVID for FVG boundary exits")
    closed_by_ref: Optional[str] = Field(
        default=None,
        description="Reference to the trade/event that triggered this exit (e.g. direction-change)",
    )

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


class TradeAlertInfo(BaseModel):
    """Trade alert metadata from TradingView."""

    source: Optional[str] = Field(default=None, description="Alert source (REV, REVM, FVGREV)")
    tvid: str = Field(default="000000", description="TradingView alert ID for chart correlation")
    zone_tvid: Optional[str] = Field(default=None, description="Referenced zone TVID (FVGREV only)")
    tv_alert_message: Optional[str] = Field(
        default=None, description="Raw TradingView alert message"
    )


class StopInfo(BaseModel):
    """Stop loss information."""

    price: Optional[float] = Field(default=None, description="Stop loss price")
    level: Optional[str] = Field(default=None, description="Stop level/zone name")
    tvid: Optional[str] = Field(default=None, description="Zone TVID for FVG boundary stops")
    updated_at: Optional[str] = Field(
        default=None, description="When stop level price was last updated by dynamic VWAP"
    )
    from_ibkr: bool = Field(
        default=False,
        description="True when the broker mirror's aux_price diverges from keryx intent — "
        "the signature of an external (IBKR mobile / TWS) edit.",
    )


class TargetLevel(BaseModel):
    """Structural level metadata for a take profit target."""

    name: str = Field(default="custom", description="Level identifier (e.g. fvg_demand_top)")
    tvid: Optional[str] = Field(default=None, description="Zone TVID for FVG boundary targets")
    updated_at: Optional[str] = Field(
        default=None, description="When level price was last updated by dynamic VWAP"
    )


class TargetItem(BaseModel):
    """A unified take profit target."""

    points: float = Field(description="Points offset from entry")
    quantity: int = Field(description="Contracts to exit at this target (0 = all remaining)")
    price: float = Field(description="Computed target price")
    level: TargetLevel = Field(default_factory=TargetLevel, description="Structural level metadata")
    origin: str = Field(default="auto", description="'auto' or 'manual'")
    status: str = Field(default="pending", description="'pending' or 'filled'")
    from_ibkr: bool = Field(
        default=False,
        description="True when the broker mirror's limit_price diverges from keryx intent — "
        "the signature of an external (IBKR mobile / TWS) edit.",
    )

    class Config:
        json_schema_extra = {
            "example": {
                "points": 39.2,
                "quantity": 3,
                "price": 6039.20,
                "level": {"name": "rvw_w"},
                "origin": "auto",
                "status": "pending",
            }
        }


class BracketItem(BaseModel):
    """One IBKR native bracket (parent + SL + TP) backing a slot of a Keryx trade.

    A trade has one row per take-profit slot. Frontend joins ``tp_rank``
    back to the trade's ``targets[]`` for the TP price and reads
    ``stop.price`` for the SL price; the IBKR order IDs describe the live
    broker side. Per-leg / per-bracket status is no longer stored — the
    backend derives bracket lifecycle from keryx_orders + ibkr_orders
    via BracketStateDerivation and surfaces the result in ``derived_state``.
    """

    id: str = Field(description="Bracket UUID")
    tp_rank: int = Field(description="Which TP slot this bracket serves (1 or 2, 1-based)")
    quantity: int = Field(description="Contracts on this bracket's parent leg")
    ibkr_entry_order_id: Optional[int] = Field(
        default=None, description="IBKR parent (entry) order id (bigint)"
    )
    ibkr_stop_order_id: Optional[int] = Field(
        default=None, description="IBKR stop child order id (bigint)"
    )
    ibkr_tp_order_id: Optional[int] = Field(
        default=None, description="IBKR TP child order id (bigint)"
    )
    derived_state: Optional[str] = Field(
        default=None,
        description=(
            "Derived lifecycle state from keryx_orders + ibkr_orders: "
            "pending, awaiting_entry, open, modifying, closing, closed, cancelled. "
            "Not stored — computed at read time."
        ),
    )

    class Config:
        extra = "forbid"


# --- Trade List Responses ---


class TradeItem(BaseModel):
    """Trade item in a list (open trades from GET /trades).

    Quantity is surfaced as initial_quantity; limit_price for pending trades
    is sourced from keryx_orders (entry leg).
    """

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
    initial_quantity: int = Field(default=1, description="Original contract count")
    remaining_quantity: Optional[int] = Field(
        default=None, description="Contracts still open (None if closed)"
    )

    # Instrument fields (derived from ticker)
    instrument_type: Optional[str] = Field(
        default="future", description="Instrument type (derived from ticker)"
    )
    contract_multiplier: Optional[int] = Field(
        default=1, description="Contract multiplier (derived from ticker)"
    )

    # Entry data
    entry_price: Optional[float] = Field(default=None, description="Entry price")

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
    stop_level: Optional[str] = Field(default=None, description="Stop loss level/zone name")
    stop_tvid: Optional[str] = Field(default=None, description="Zone TVID for FVG boundary stops")
    tighter_stop_triggered: Optional[bool] = Field(
        default=None, description="Whether tighter stop was triggered"
    )

    # Management
    exit_settings: Optional[dict[str, Any]] = Field(
        default=None,
        description="Resolved exit CONFIG (stop_loss, take_profit). Live SL/TP prices live on keryx_orders.",
    )
    manual: Optional[bool] = Field(default=None, description="Was trade manually created")

    # Qualification data
    qualification_details: Optional[dict[str, Any]] = Field(
        default=None, description="Qualification decision details"
    )
    alert_source: Optional[str] = Field(
        default=None, description="Trade alert source (REV, REVM, FVGREV)"
    )
    tvid: Optional[str] = Field(
        default=None, description="TradingView alert ID for chart correlation"
    )

    # Timestamps
    opened_at: Optional[Any] = Field(default=None, description="Trade open timestamp")
    closed_at: Optional[Any] = Field(default=None, description="Trade close timestamp")

    # Backtest
    backtest_run_id: Optional[Any] = Field(
        default=None, description="Backtest run ID if from backtest"
    )

    class Config:
        extra = "forbid"


class PendingTradeItem(BaseModel):
    """A pending trade/limit order — same shape as Position with pending-specific fields.

    Uses the same base fields as open/closed trade responses (from
    transform_base_trade_fields + transform_target_fields), plus pending-specific
    fields: limit_price (from keryx_orders entry leg), exit_reason.
    """

    id: Any = Field(description="Trade UUID")
    ticker: str = Field(description="Ticker symbol")
    direction: str = Field(description="Trade direction (long/short)")
    status: str = Field(description="Trade status (pending_approval, pending, cancelled)")
    initial_quantity: int = Field(default=1, description="Original contract count")
    entry_price: float = Field(
        default=0, description="Entry price (same as limit price for pending)"
    )
    opened_at: Any = Field(description="When order was created")
    # Pending-specific fields
    limit_price: Optional[float] = Field(
        default=None,
        description="Limit entry price (COALESCE(broker mirror, keryx intent)).",
    )
    limit_price_from_ibkr: bool = Field(
        default=False,
        description="True when the broker mirror's limit_price diverges from keryx intent — "
        "the signature of an external (IBKR mobile / TWS) edit.",
    )
    exit_reason: Optional[str] = Field(
        default=None,
        description="Why pending order was cancelled (only set when status='cancelled').",
    )
    # Exit settings (from transform_target_fields)
    price_profit_target: Optional[float] = Field(default=None, description="Profit target price")
    stop: Optional[StopInfo] = Field(default=None, description="Stop loss info")
    targets: Optional[list["TargetItem"]] = Field(default=None, description="Tiered TP targets")
    brackets: Optional[list[BracketItem]] = Field(
        default=None,
        description="Per-slot IBKR native brackets (parent + SL + TP). One row per tp_rank.",
    )

    class Config:
        extra = "allow"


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
                        "initial_quantity": 10,
                        "limit_price": 6050.00,
                        "price_profit_target": 6070.00,
                        "stop": {"price": 6040.00},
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


class ApproveTradeRequest(BaseModel):
    """Body for POST /trades/{id}/approve.

    `limit_price` is optional — if provided, it overrides the trade's
    proposed limit price (stored on entry_price for pending_approval rows)
    before the LMT bracket is submitted to IBKR.
    """

    limit_price: Optional[float] = None


class ApproveTradeResponse(BaseModel):
    """Response from approving a pending_approval trade."""

    status: str
    trade_id: str
    limit_price: float

    class Config:
        json_schema_extra = {
            "example": {
                "status": "ok",
                "trade_id": "abc...uuid",
                "limit_price": 6050.00,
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
    ibkr_exec_id: str = Field(description="IBKR execution ID")
    ibkr_order_id: int = Field(description="IBKR order ID")
    keryx_trade_id: Optional[str] = Field(default=None, description="Linked Keryx trade UUID")
    ticker: str = Field(description="Keryx ticker (MES, MNQ)")
    contract_ticker: Optional[str] = Field(
        default=None, description="IBKR contract ticker (e.g., MNQM6)"
    )
    side: str = Field(description="BUY or SELL")
    quantity: float = Field(description="Contracts filled")
    price: float = Field(description="Fill price")
    avg_price: float = Field(description="Average fill price")
    exchange: str = Field(description="Exchange where filled")
    commission: Optional[float] = Field(default=None, description="Commission charged")
    realized_pnl: Optional[float] = Field(default=None, description="Realized P&L")
    client_id: Optional[int] = Field(
        default=None,
        description="IBKR API client that placed the order (Keryx=1, manual TWS/Mobile=0)",
    )
    executed_at: str = Field(description="Fill timestamp (ISO 8601)")
    trade_direction: Optional[TradeDirection] = Field(
        default=None, description="Linked trade direction (long/short), null if unlinked"
    )


class TradeExecutionsResponse(BaseModel):
    """Response from GET /trades/{trade_id}/executions."""

    trade_id: str = Field(description="Trade UUID")
    executions: list[TradeExecutionItem] = Field(description="IBKR fills for this trade")


class BrokerExecutionsResponse(BaseModel):
    """Response from GET /broker/executions."""

    date: str = Field(description="Date (YYYY-MM-DD)")
    executions: list[TradeExecutionItem] = Field(description="All IBKR fills for the day")
    count: int = Field(description="Number of executions")


class BrokerSyncResponse(BaseModel):
    """Response from POST /broker/executions/sync."""

    synced: int = Field(description="Number of executions synced from IBKR")
    error: Optional[str] = Field(default=None, description="Error message if sync failed")


class BrokerOrderItem(BaseModel):
    """One row from ibkr_orders (full lifecycle of a single IBKR order).

    IBKR identifiers carry the `ibkr_` prefix; the Keryx-side linkage is
    `keryx_trade_id`.
    """

    id: str = Field(description="Keryx row UUID")
    ibkr_perm_id: int = Field(description="IBKR permanent order ID (stable across sessions)")
    ibkr_order_id: int = Field(description="IBKR session-scoped order ID")
    keryx_trade_id: Optional[str] = Field(default=None, description="Linked Keryx trade UUID")
    ticker: str = Field(description="Keryx ticker (e.g., MES, MNQ)")
    contract_ticker: Optional[str] = Field(default=None, description="IBKR contract symbol")
    action: str = Field(description="BUY or SELL")
    order_type: str = Field(description="MKT / LMT / STP / STP_LMT")
    quantity: float = Field(description="Order quantity")
    limit_price: Optional[float] = Field(default=None)
    aux_price: Optional[float] = Field(default=None, description="Stop trigger price")
    tif: Optional[str] = Field(default=None, description="DAY / GTC / GTD")
    ibkr_parent_order_id: Optional[int] = Field(default=None)
    transmit: Optional[bool] = Field(default=None)
    outside_rth: Optional[bool] = Field(default=None)
    client_id: Optional[int] = Field(
        default=None,
        description="IBKR API client that placed the order (Keryx=1, manual TWS/Mobile=0)",
    )
    status: str = Field(description="Latest IBKR status")
    filled_qty: float = Field(description="Quantity filled so far")
    remaining_qty: float = Field(description="Quantity still working")
    avg_fill_price: Optional[float] = Field(default=None)
    submitted_at: str = Field(description="ISO timestamp of first sighting")
    last_status_at: str = Field(description="ISO timestamp of most recent status change")


class BrokerOrdersResponse(BaseModel):
    """Response from GET /broker/orders."""

    date: str = Field(description="Date (YYYY-MM-DD)")
    orders: list[BrokerOrderItem] = Field(description="All IBKR orders submitted on the day")
    count: int = Field(description="Number of orders")


class BrokerOrdersByTradeResponse(BaseModel):
    """Response from GET /broker/orders/by-trade/{trade_id}."""

    trade_id: str = Field(description="Trade UUID")
    orders: list[BrokerOrderItem] = Field(description="All IBKR orders linked to this trade")
    count: int = Field(description="Number of orders")


class BrokerDailyPnlResponse(BaseModel):
    """Response from GET /broker/daily-pnl."""

    date: str = Field(description="Date (YYYY-MM-DD)")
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


class OpenPositionFillItem(BaseModel):
    """A fill linked to an open/closing Keryx trade."""

    id: str = Field(description="Execution record UUID")
    ibkr_exec_id: str = Field(description="IBKR execution ID")
    ibkr_order_id: int = Field(description="IBKR order ID")
    keryx_trade_id: Optional[str] = Field(default=None, description="Linked Keryx trade UUID")
    ticker: str
    side: str = Field(description="BOT or SLD")
    quantity: float = Field(description="Contracts filled")
    price: float = Field(description="Fill price")
    executed_at: str = Field(description="Fill timestamp (ISO 8601)")
    # Linked Keryx trade context
    trade_direction: Optional[str] = Field(default=None, description="Keryx trade direction")
    trade_entry_price: Optional[float] = Field(default=None, description="Keryx trade entry price")
    trade_status: Optional[str] = Field(default=None, description="Keryx trade status")


class OpenPositionSummaryItem(BaseModel):
    """Per-ticker IBKR position summary with mismatch detection."""

    ticker: str
    ibkr_quantity: int = Field(description="Net IBKR position (positive=long, negative=short)")
    ibkr_avg_cost: float = Field(description="IBKR average cost per contract")
    ibkr_unrealized_pnl: float = Field(description="IBKR unrealized P&L")
    keryx_quantity: int = Field(description="Net quantity from open Keryx trade fills")
    mismatch: bool = Field(description="True when IBKR and Keryx quantities disagree")


class OpenPositionFillsResponse(BaseModel):
    """All IBKR open positions with fills from open Keryx trades."""

    positions: list[OpenPositionSummaryItem] = Field(
        description="Per-ticker IBKR position summaries"
    )
    fills: list[OpenPositionFillItem]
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
    stuck_closing: list["OpenPosition"] = Field(
        default_factory=list,
        description="Trades stuck in 'closing' status for >1 minute (likely failed finalization)",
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
                        "initial_quantity": 10,
                        "pnl_dollars": 637.50,
                        "exit_reason": "tp:remainder",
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

    alert_source: str = Field(
        description="Alert source (REV, REVM, FVGREV), 'Manual', or 'Unknown'"
    )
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

    # Max drawdown (worst intraday cumulative P&L)
    max_drawdown: float = Field(default=0.0, description="Max drawdown in dollars (negative)")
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
                "exit_breakdown": {"target": 5, "stop_loss": 2},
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

    # Partial exit fields
    initial_quantity: Optional[int] = Field(default=None, description="Original position size")
    remaining_quantity: Optional[int] = Field(default=None, description="Contracts still open")
    partial_exits: Optional[list["PartialExitItem"]] = Field(
        default=None, description="Partial exits taken"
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
    price_profit_target: Optional[float] = Field(default=None, description="Profit target price")
    stop: Optional[StopInfo] = Field(default=None, description="Stop loss info")
    targets: Optional[list["TargetItem"]] = Field(
        default=None, description="Tiered take profit targets"
    )

    # Trade metadata
    tighter_stop_triggered: Optional[bool] = Field(
        default=False, description="Whether tighter stop was triggered"
    )
    manual: Optional[bool] = Field(default=False, description="Whether manually entered")

    # Qualification
    qualification_details: Optional[dict[str, Any]] = Field(
        default=None, description="Qualification decision details"
    )
    trade_alert: Optional[TradeAlertInfo] = Field(
        default=None, description="Trade alert metadata from TradingView"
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

    # Trade mode (server-computed from trading_account + backtest_run_id)
    trade_mode: Optional[Literal["live", "paper", "sim"]] = Field(
        default=None, description="Trade mode: live, paper, or sim"
    )

    # IBKR contract ticker
    contract_ticker: Optional[str] = Field(
        default=None, description="IBKR resolved contract ticker (e.g., MNQM6)"
    )

    # Native brackets (Chunk 7): one row per TP slot
    brackets: Optional[list[BracketItem]] = Field(
        default=None,
        description="Per-slot IBKR native brackets (parent + SL + TP). One row per tp_rank.",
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
    initial_quantity: int = Field(default=1, description="Original contract count")

    # Partial exit fields
    exits: Optional[list["PartialExitItem"]] = Field(
        default=None, description="All exits for trades with partial exits"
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
    price_profit_target: Optional[float] = Field(default=None, description="Profit target price")
    stop: Optional[StopInfo] = Field(default=None, description="Stop loss info")
    targets: Optional[list["TargetItem"]] = Field(
        default=None, description="Tiered take profit targets"
    )

    # Trade metadata
    tighter_stop_triggered: Optional[bool] = Field(
        default=False, description="Whether tighter stop was triggered"
    )
    manual: Optional[bool] = Field(default=False, description="Whether manually entered")

    # Qualification
    qualification_details: Optional[dict[str, Any]] = Field(
        default=None, description="Qualification decision details"
    )
    trade_alert: Optional[TradeAlertInfo] = Field(
        default=None, description="Trade alert metadata from TradingView"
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

    # Trade mode (server-computed from trading_account + backtest_run_id)
    trade_mode: Optional[Literal["live", "paper", "sim"]] = Field(
        default=None, description="Trade mode: live, paper, or sim"
    )

    # Carry-over flag (server-computed: trade opened before the viewed day's start)
    is_carried_over: Optional[bool] = Field(
        default=None,
        description="True if trade was opened on a prior trading day but closed on the viewed day",
    )

    # IBKR contract ticker
    contract_ticker: Optional[str] = Field(
        default=None, description="IBKR resolved contract ticker (e.g., MNQM6)"
    )

    # Native brackets (Chunk 7): one row per TP slot
    brackets: Optional[list[BracketItem]] = Field(
        default=None,
        description="Per-slot IBKR native brackets (parent + SL + TP). One row per tp_rank.",
    )

    class Config:
        extra = "forbid"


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
    health: float = Field(default=1.0, description="Zone health ratio 0.0-1.0")
    tvid: Optional[str] = Field(default=None, description="Zone TVID for chart correlation")
    tv_alert_message: Optional[str] = Field(
        default=None, description="Raw TradingView alert message (contains TVID)"
    )
    invalidated_at: Optional[Any] = Field(
        default=None, description="When the zone was invalidated (null if still active)"
    )


class ZonesResponse(BaseModel):
    """Response from GET /zones/current."""

    items: list[ZoneItem] = Field(description="List of zones")
    count: int = Field(description="Number of zones")


# --- Alert Responses ---


class TradeAlertItem(BaseModel):
    """A trade alert record.

    The directional field is `bias` ("bullish" / "bearish"), mirroring the
    Pine indicator vocabulary. Trades use `direction` ("long" / "short");
    alerts use `bias`.
    """

    id: Any = Field(description="Alert UUID")
    ticker: str = Field(description="Ticker symbol")
    bias: Optional[str] = Field(default=None, description="Alert bias (bullish/bearish)")
    price: Optional[float] = Field(default=None, description="Price at alert time")
    source: Optional[str] = Field(default=None, description="Alert source")
    icons: Optional[str] = Field(default=None, description="Display icons from indicator")
    alert_tvid: Optional[str] = Field(
        default=None, description="6-digit TradingView alert ID (null for backfilled/legacy alerts)"
    )
    has_trade: Optional[bool] = Field(default=False, description="Whether alert resulted in trade")
    pending_approval: Optional[bool] = Field(
        default=False,
        description=(
            "True when the alert produced a trade that is currently in "
            "pending_approval status (alert fired inside the active profile's "
            "approval window and the operator has not yet approved)."
        ),
    )
    pending_entry: Optional[bool] = Field(
        default=False,
        description=(
            "True when the alert produced a trade that is currently in "
            "'pending' status (operator approved, or a LMT entry was placed, "
            "and the entry order is resting at IBKR awaiting fill)."
        ),
    )
    cancelled: Optional[bool] = Field(
        default=False,
        description=(
            "True when the alert produced a trade that was cancelled before it "
            "filled (e.g. a pending_approval trade the operator did not approve, "
            "or a cancelled LMT entry). No position was ever held."
        ),
    )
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
    trade_skip_reason: Optional[str] = Field(
        default=None, description="If qualified but blocked from trading, stores the reason"
    )
    backtest_run_id: Optional[Any] = Field(
        default=None, description="Backtest run UUID if this qualification is from a backtest"
    )
    zone_id: Optional[int] = Field(
        default=None, description="Keryx zone DB id (FVGREV only, null if zone never confirmed)"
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


# --- TP Preview Responses ---


class ResolvedTargetPreview(BaseModel):
    """A single resolved take profit target from the key level resolver."""

    level_name: str = Field(description="Level key, e.g. 'prior_rth_high' or 'fvg_demand'")
    level_price: float = Field(description="Structural level price")
    target_price: float = Field(description="After zone health adjustment")
    target_points: float = Field(description="Distance from entry in points")
    tier: int = Field(description="Level tier (1=strongest, 4=weakest)")
    quantity: int = Field(description="Contracts allocated to this target")
    zone_health: Optional[float] = Field(None, description="Zone health if FVG boundary")


class TPPreviewResponse(BaseModel):
    """Preview of resolved take profit targets for a profile + direction."""

    targets: list[ResolvedTargetPreview] = Field(
        description="Resolved KL TP targets with quantities"
    )
    remainder: Optional[dict[str, object]] = Field(
        None, description="Remainder target config if enabled"
    )
    entry_price: float
    direction: str
    ticker: str
    distribution: list[int] = Field(description="Profile distribution percentages used")
    initial_quantity: int = Field(description="Position quantity from profile")


# --- Candle Responses ---


class CandleItem(BaseModel):
    """A single OHLC candle."""

    time: datetime = Field(description="Candle timestamp in US/Eastern timezone")
    open: float = Field(description="Opening price")
    high: float = Field(description="Highest price")
    low: float = Field(description="Lowest price")
    close: float = Field(description="Closing price")
    volume: int = Field(description="Tick count in this candle")


class CandlesResponse(BaseModel):
    """OHLC candle data for a ticker on a given date."""

    items: list[CandleItem] = Field(description="List of candles")
    count: int = Field(description="Number of candles returned")


# Rebuild models with forward references
MarketStatusResponse.model_rebuild()
PendingTradeItem.model_rebuild()
OpenPosition.model_rebuild()
ClosedPosition.model_rebuild()
OpenPositionsResponse.model_rebuild()
OpenTradesResponse.model_rebuild()
ClosedPositionsResponse.model_rebuild()
ClosedTradesResponse.model_rebuild()
PositionHistoryResponse.model_rebuild()
