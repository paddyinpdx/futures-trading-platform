"""
Pydantic models for API responses.

These provide OpenAPI documentation and type safety for response data.
"""

from typing import Any, Generic, Optional, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


# --- Health/System Responses ---


class GapInfo(BaseModel):
    """Active price gap information."""

    ticker: str
    distance: float
    direction: str
    fill_price: float
    created_at: str


class TunnelHealth(BaseModel):
    """Cloudflare tunnel health status."""

    healthy: bool
    configured: bool
    error: Optional[str] = None


class HealthResponse(BaseModel):
    """System health and status information."""

    status: str = Field(description="Service status (running)")
    tts_available: bool = Field(description="Text-to-speech engine loaded")
    database_connected: bool = Field(description="Database connection active")
    trading_enabled: bool = Field(description="Trading is enabled")
    connected_clients: int = Field(description="WebSocket clients connected")
    mock_time_enabled: bool = Field(description="Mock time mode active")
    mock_time: Optional[str] = Field(default=None, description="Current mock time (HH:MM PST)")
    gaps: list[GapInfo] = Field(description="Active price gaps")
    tunnel: Optional[TunnelHealth] = Field(default=None, description="Cloudflare tunnel status")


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
    new_value: float
    target_mode: Optional[str] = None


class TradeOpenedResponse(BaseModel):
    """Response when a trade is opened."""

    status: str
    trade_id: str
    direction: str
    strike: float
    entry_option_price: float
    ticker: Optional[str] = None
    target_mode: Optional[str] = None
    spx_profit_target: Optional[float] = None
    spx_stop_loss: Optional[float] = None
    breakeven_mode: Optional[str] = None
    spx_breakeven_price: Optional[float] = None


class PendingTradeResponse(BaseModel):
    """Response when a pending limit order is created."""

    status: str
    trade_id: str
    direction: str
    limit_price: float
    current_price: Optional[float] = None
    ticker: str
    message: Optional[str] = None


class TradeClosedResponse(BaseModel):
    """Response when a trade is closed."""

    status: str
    trade_id: str
    exit_reason: str
    exit_price: float
    exit_option_price: float
    pnl_pct: float
    pnl_dollars: float


class CloseAllResponse(BaseModel):
    """Response from closing all trades."""

    status: str
    count: int
    total_pnl_dollars: float
    trades: list[dict[str, Any]]


class TradeModeResponse(BaseModel):
    """Response from mode update."""

    status: str
    trade_id: str
    previous_mode: Optional[str] = None
    new_mode: str


class ConfirmTradeResponse(BaseModel):
    """Response from trade confirmation."""

    status: str
    trade_id: Optional[str] = None
    alert_id: str


# --- Trade List Responses ---


class TradeItem(BaseModel):
    """Trade item in a list."""

    id: str
    ticker: str
    direction: str
    status: str
    strike: Optional[float] = None
    option_type: Optional[str] = None
    entry_price: float
    entry_option_price: Optional[float] = None
    exit_price: Optional[float] = None
    exit_option_price: Optional[float] = None
    option_pnl_pct: Optional[float] = None
    option_pnl_dollars: Optional[float] = None
    spx_profit_target: Optional[float] = None
    spx_stop_loss: Optional[float] = None
    created_at: str

    class Config:
        extra = "allow"  # Allow additional fields from database


class OpenTradesResponse(BaseModel):
    """Response from GET /trades."""

    open_trades: list[dict[str, Any]]
    count: int


class PendingTradesResponse(BaseModel):
    """Response from GET /trades/pending."""

    pending_trades: list[dict[str, Any]]
    count: int


class CancelTradeResponse(BaseModel):
    """Response from cancelling a pending trade."""

    status: str
    message: str


# --- Position Responses ---


class TickerPrice(BaseModel):
    """Price info for a ticker."""

    current: Optional[float] = None
    reference: Optional[float] = None
    reference_type: str


class OpenPositionsResponse(BaseModel):
    """Response from GET /positions/open."""

    current_price: float = Field(description="Current SPX price")
    open_price: Optional[float] = Field(description="Today's opening price")
    open_price_timestamp: Optional[str] = None
    price_time: str = Field(description="When the price was fetched")
    open_positions: int = Field(description="Number of open positions")
    positions: list[dict[str, Any]] = Field(description="List of open positions")
    total_pnl_pct: float = Field(description="Total P&L percentage")
    total_pnl_dollars: float = Field(description="Total P&L in dollars")
    ticker_prices: dict[str, TickerPrice] = Field(
        description="Current and reference prices per ticker"
    )


class ClosedPositionsResponse(BaseModel):
    """Response from GET /positions/closed."""

    positions: list[dict[str, Any]] = Field(description="List of closed positions")
    count: int = Field(description="Number of closed positions")


class PositionHistoryResponse(BaseModel):
    """Response from GET /positions/history."""

    positions: list[dict[str, Any]] = Field(description="List of historical positions")
    count: int = Field(description="Number of positions")


class PositionsSummaryResponse(BaseModel):
    """Response from GET /positions/summary."""

    open_count: int = Field(description="Number of open positions")
    closed_count: int = Field(description="Number of closed positions today")
    breakeven_count: int = Field(description="Number of positions at breakeven")
    total_pnl_dollars: float = Field(description="Total P&L in dollars")
