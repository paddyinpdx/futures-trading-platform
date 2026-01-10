"""
Pydantic models for API responses.

These provide OpenAPI documentation and type safety for response data.
"""

from datetime import datetime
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


class ClosedTradeInfo(BaseModel):
    """Summary of a closed trade in close-all response."""

    trade_id: str = Field(description="Trade UUID")
    exit_reason: str = Field(description="Reason for exit")
    pnl_pct: float = Field(description="P&L percentage")
    pnl_dollars: float = Field(description="P&L in dollars")

    class Config:
        extra = "ignore"


class CloseAllResponse(BaseModel):
    """Response from closing all trades."""

    status: str
    count: int
    total_pnl_dollars: float
    trades: list[ClosedTradeInfo] = Field(description="Closed trades")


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

    id: Any = Field(description="Trade UUID")
    ticker: str = Field(description="Ticker symbol")
    direction: str = Field(description="Trade direction")
    status: str = Field(description="Trade status")
    strike: Optional[float] = Field(default=None, description="Option strike price")
    option_type: Optional[str] = Field(default=None, description="Option type (call/put)")
    entry_price: Optional[float] = Field(default=None, description="Entry underlying price")
    entry_option_price: Optional[float] = Field(default=None, description="Entry option price")
    exit_price: Optional[float] = Field(default=None, description="Exit underlying price")
    exit_option_price: Optional[float] = Field(default=None, description="Exit option price")
    option_pnl_pct: Optional[float] = Field(default=None, description="Option P&L percentage")
    option_pnl_dollars: Optional[float] = Field(default=None, description="Option P&L in dollars")
    spx_profit_target: Optional[float] = Field(default=None, description="SPX profit target")
    spx_stop_loss: Optional[float] = Field(default=None, description="SPX stop loss")
    created_at: Any = Field(default=None, description="Trade creation timestamp")

    class Config:
        extra = "ignore"  # Allow additional fields from database


class PendingTradeItem(BaseModel):
    """A pending trade/limit order."""

    id: Any = Field(description="Trade UUID")
    ticker: str = Field(description="Ticker symbol")
    direction: str = Field(description="Trade direction (bullish/bearish)")
    status: str = Field(description="Trade status (pending)")
    limit_price: Optional[float] = Field(default=None, description="Limit entry price")
    strike: Optional[float] = Field(default=None, description="Option strike price")
    option_type: Optional[str] = Field(default=None, description="Option type (call/put)")
    spx_profit_target: Optional[float] = Field(default=None, description="SPX profit target")
    spx_stop_loss: Optional[float] = Field(default=None, description="SPX stop loss")
    created_at: Any = Field(description="When order was created")

    class Config:
        extra = "ignore"


class OpenTradesResponse(BaseModel):
    """Response from GET /trades."""

    open_trades: list[TradeItem] = Field(description="List of open trades")
    count: int


class PendingTradesResponse(BaseModel):
    """Response from GET /trades/pending."""

    pending_trades: list[PendingTradeItem] = Field(description="List of pending trades")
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
    positions: list["OpenPosition"] = Field(description="List of open positions")
    total_pnl_pct: float = Field(description="Total P&L percentage")
    total_pnl_dollars: float = Field(description="Total P&L in dollars")
    ticker_prices: dict[str, TickerPrice] = Field(
        description="Current and reference prices per ticker"
    )


class ClosedPositionsResponse(BaseModel):
    """Response from GET /positions/closed."""

    positions: list["ClosedPosition"] = Field(description="List of closed positions")
    count: int = Field(description="Number of closed positions")


class PositionHistoryResponse(BaseModel):
    """Response from GET /positions/history."""

    positions: list["ClosedPosition"] = Field(description="List of historical positions")
    count: int = Field(description="Number of positions")


class PositionsSummaryResponse(BaseModel):
    """Response from GET /positions/summary."""

    open_count: int = Field(description="Number of open positions")
    closed_count: int = Field(description="Number of closed positions today")
    breakeven_count: int = Field(description="Number of positions at breakeven")
    total_pnl_dollars: float = Field(description="Total P&L in dollars")


# --- Position Item Models (embedded objects) ---


class OpenPosition(BaseModel):
    """An open position with current P&L."""

    id: Any = Field(description="Trade UUID")
    ticker: str = Field(description="Ticker symbol")
    direction: str = Field(description="Trade direction (bullish/bearish)")
    option_type: Optional[str] = Field(default=None, description="Option type (call/put)")
    strike: Optional[float] = Field(default=None, description="Strike price")
    entry_price: Optional[float] = Field(default=None, description="Entry underlying price")
    entry_option_price: Optional[float] = Field(default=None, description="Entry option price")
    current_option_price: Optional[float] = Field(default=None, description="Current option price")
    pnl_pct: Optional[float] = Field(default=None, description="P&L percentage")
    pnl_dollars: Optional[float] = Field(default=None, description="P&L in dollars")
    opened_at: Any = Field(description="Trade open timestamp")
    breakeven_triggered: Optional[bool] = Field(
        default=False, description="Whether breakeven was triggered"
    )
    spx_profit_target: Optional[float] = Field(default=None, description="SPX profit target price")
    spx_stop_loss: Optional[float] = Field(default=None, description="SPX stop loss price")
    management_mode: Optional[str] = Field(default=None, description="Trade management mode")
    instrument_type: Optional[str] = Field(default="option", description="Instrument type")

    class Config:
        extra = "ignore"


class ClosedPosition(BaseModel):
    """A closed position with final P&L."""

    id: Any = Field(description="Trade UUID")
    ticker: str = Field(description="Ticker symbol")
    direction: str = Field(description="Trade direction")
    option_type: Optional[str] = Field(default=None, description="Option type")
    strike: Optional[float] = Field(default=None, description="Strike price")
    entry_price: Optional[float] = Field(default=None, description="Entry underlying price")
    entry_option_price: Optional[float] = Field(default=None, description="Entry option price")
    exit_price: Optional[float] = Field(default=None, description="Exit underlying price")
    exit_option_price: Optional[float] = Field(default=None, description="Exit option price")
    exit_reason: Optional[str] = Field(default=None, description="Reason for exit")
    pnl_pct: Optional[float] = Field(default=None, description="P&L percentage")
    pnl_dollars: Optional[float] = Field(default=None, description="P&L in dollars")
    opened_at: Any = Field(description="Trade open timestamp")
    closed_at: Any = Field(default=None, description="Trade close timestamp")

    class Config:
        extra = "ignore"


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
    gap_open: Optional[float] = Field(default=None, description="Gap open price")
    gap_direction: Optional[str] = Field(default=None, description="Gap direction (up/down)")
    fill_price: Optional[float] = Field(default=None, description="Price where gap would fill")
    filled: Optional[bool] = Field(default=False, description="Whether gap has been filled")
    filled_at: Any = Field(default=None, description="When gap was filled")
    created_at: Any = Field(description="When gap was recorded")

    class Config:
        extra = "ignore"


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
        extra = "ignore"


class LevelsResponse(BaseModel):
    """Response from GET /levels/current."""

    items: list[LevelItem] = Field(description="List of price levels")
    count: int = Field(description="Number of levels")


# --- Zone Responses ---


class ZoneItem(BaseModel):
    """A price zone (FVG) record."""

    id: Any = Field(description="Zone UUID")
    ticker: str = Field(description="Ticker symbol")
    zone_type: Optional[str] = Field(default=None, description="Zone type")
    high: Optional[float] = Field(default=None, description="Zone high price")
    low: Optional[float] = Field(default=None, description="Zone low price")
    invalidated: Optional[bool] = Field(default=False, description="Whether zone is invalidated")
    created_at: Any = Field(description="When zone was recorded")

    class Config:
        extra = "ignore"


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
    confidence: Optional[int] = Field(default=None, description="Raw confidence score")
    price: Optional[float] = Field(default=None, description="Price at alert time")
    source: Optional[str] = Field(default=None, description="Alert source")
    has_trade: Optional[bool] = Field(default=False, description="Whether alert resulted in trade")
    message: Optional[str] = Field(default=None, description="Alert message")
    alert_type: Optional[str] = Field(default=None, description="Alert type (trade/level)")
    timestamp: Optional[Any] = Field(default=None, description="Alert timestamp")

    class Config:
        extra = "ignore"


class AlertsResponse(BaseModel):
    """Response from GET /alerts."""

    items: list[TradeAlertItem] = Field(description="List of alerts")
    count: int = Field(description="Number of alerts in response")
    limit: int = Field(description="Limit used for query")
    offset: int = Field(description="Offset used for query")


class IndicatorVersionItem(BaseModel):
    """Indicator version count."""

    source: str = Field(description="Alert source identifier")
    count: int = Field(description="Number of alerts from this source")


class IndicatorVersionsResponse(BaseModel):
    """Response from GET /alerts/indicator-versions."""

    items: list[IndicatorVersionItem] = Field(description="List of indicator versions")
    count: int = Field(description="Number of versions")


class SkippedAlertItem(BaseModel):
    """A skipped trade alert with qualification details."""

    id: str = Field(description="Alert UUID")
    timestamp: datetime = Field(description="When the alert was received")
    ticker: str = Field(description="Ticker symbol (e.g., SPX, MES1!)")
    source: str = Field(description="Alert source identifier")
    tv_alert_message: Optional[str] = Field(None, description="Original TradingView alert message")
    direction: Optional[str] = Field(None, description="Trade direction (bullish/bearish)")
    price: Optional[float] = Field(None, description="Price at alert time")
    trade_alert_confidence_id: str = Field(description="Confidence record UUID")
    raw_score: int = Field(description="Original confidence score from indicator")
    qualified_score: Optional[int] = Field(None, description="Score after qualification")
    qualification_details: Optional[dict[str, Any]] = Field(
        None, description="Full qualification trace and skip reason"
    )
    qualification_timestamp: datetime = Field(description="When qualification occurred")


class SkippedAlertsResponse(BaseModel):
    """Response from GET /alerts/skipped."""

    skipped_alerts: list[SkippedAlertItem] = Field(description="List of skipped alerts")
    count: int = Field(description="Number of skipped alerts")


# --- Condition Responses ---


class ConditionItem(BaseModel):
    """A market condition record."""

    ticker: str = Field(description="Ticker symbol")
    name: str = Field(description="Condition name")
    value: Any = Field(description="Condition value")
    created_at: Any = Field(description="When condition was recorded")

    class Config:
        extra = "ignore"


class ConditionsResponse(BaseModel):
    """Response from GET /conditions/current."""

    items: list[ConditionItem] = Field(description="List of conditions")
    count: int = Field(description="Number of conditions")
    limit: int = Field(description="Limit used for query")


class ConditionsCriteriaResponse(BaseModel):
    """Response from GET /conditions/criteria."""

    volatility: dict[str, Any] = Field(description="Volatility thresholds")
    overextension: dict[str, Any] = Field(description="Overextension thresholds")
    opinion_score: dict[str, Any] = Field(description="Opinion score thresholds")
    price_deviation: dict[str, Any] = Field(description="Price deviation thresholds")


# --- Report Responses ---


class ReportItem(BaseModel):
    """A report date record."""

    report_date: Any = Field(description="Report date")
    total_trades: Optional[int] = Field(default=0, description="Number of trades")
    win_rate: Optional[float] = Field(default=None, description="Win rate percentage")
    total_pnl_dollars: Optional[float] = Field(default=None, description="Total P&L in dollars")

    class Config:
        extra = "ignore"


class AvailableReportsResponse(BaseModel):
    """Response from GET /reports."""

    items: list[ReportItem] = Field(description="List of available report dates")
    count: int = Field(description="Number of reports")
    limit: int = Field(description="Limit used for query")
    offset: int = Field(description="Offset used for query")


class ReportTradeItem(BaseModel):
    """A trade in a daily report."""

    id: str = Field(description="Trade UUID")
    ticker: str = Field(description="Ticker symbol")
    direction: str = Field(description="Trade direction")
    entry_price: float = Field(description="Entry price")
    exit_price: Optional[float] = Field(default=None, description="Exit price")
    pnl_pct: Optional[float] = Field(default=None, description="P&L percentage")
    pnl_dollars: Optional[float] = Field(default=None, description="P&L in dollars")
    exit_reason: Optional[str] = Field(default=None, description="Exit reason")

    class Config:
        extra = "ignore"


class ReportSummary(BaseModel):
    """Summary statistics for a daily report."""

    total_trades: int = Field(description="Total number of trades")
    wins: int = Field(description="Number of winning trades")
    losses: int = Field(description="Number of losing trades")
    win_rate: float = Field(description="Win rate percentage")
    total_pnl_dollars: float = Field(description="Total P&L in dollars")

    class Config:
        extra = "ignore"


class DailyReportResponse(BaseModel):
    """Response from GET /reports/daily."""

    date: str = Field(description="Report date")
    trades: list[ReportTradeItem] = Field(description="List of trades")
    summary: ReportSummary = Field(description="Summary statistics")

    class Config:
        extra = "ignore"


class EODTriggerResponse(BaseModel):
    """Response from POST /reports/eod."""

    closed: int = Field(description="Number of trades closed")
    report: dict[str, Any] = Field(description="Generated daily report")


# --- Options Responses ---


class OptionStrike(BaseModel):
    """Option strike with quote data."""

    strike: float = Field(description="Strike price")
    bid: Optional[float] = Field(default=None, description="Bid price")
    ask: Optional[float] = Field(default=None, description="Ask price")
    mid: Optional[float] = Field(default=None, description="Mid price")
    delta: Optional[float] = Field(default=None, description="Option delta")
    volume: Optional[int] = Field(default=None, description="Volume")
    open_interest: Optional[int] = Field(default=None, description="Open interest")

    class Config:
        extra = "ignore"


class OptionCacheStatusResponse(BaseModel):
    """Response from GET /options/cache-status."""

    status: dict[str, Any] = Field(description="Cache status info")
    spx_bullish_strikes: int = Field(description="Number of bullish strikes cached")
    spx_bearish_strikes: int = Field(description="Number of bearish strikes cached")
    spx_bullish_last_update: Optional[str] = Field(default=None, description="Last bullish update")
    spx_bearish_last_update: Optional[str] = Field(default=None, description="Last bearish update")


class OptionQuotesResponse(BaseModel):
    """Response from GET /options/quotes."""

    ticker: str = Field(description="Ticker symbol")
    underlying_price: Optional[float] = Field(default=None, description="Current underlying price")
    direction: str = Field(description="Trade direction")
    contract_type: str = Field(description="Contract type (CALL/PUT)")
    atm_strike: Optional[float] = Field(default=None, description="ATM strike price")
    strikes: list[OptionStrike] = Field(description="List of strike quotes")
    last_update: Optional[str] = Field(default=None, description="Last update timestamp")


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
        extra = "ignore"


# --- Settings Responses ---


class RequireApprovalResponse(BaseModel):
    """Response from GET/PATCH /settings/require-approval."""

    require_approval: bool = Field(description="Whether trade approval is required")


# Rebuild models with forward references
OpenPositionsResponse.model_rebuild()
ClosedPositionsResponse.model_rebuild()
PositionHistoryResponse.model_rebuild()
