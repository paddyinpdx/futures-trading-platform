"""
Pydantic models for API responses.

These provide OpenAPI documentation and type safety for response data.
"""

from typing import Any, Generic, Optional, TypeVar

from pydantic import BaseModel, Field

T = TypeVar("T")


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
