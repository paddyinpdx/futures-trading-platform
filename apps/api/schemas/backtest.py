"""
Pydantic models for backtest endpoints.
"""

from datetime import date as DateType, datetime
from typing import Any, Optional
from uuid import UUID

from pydantic import BaseModel, Field, model_validator


class DateRange(BaseModel):
    """Date range for multi-day backtests."""

    start: DateType
    end: DateType

    @model_validator(mode="after")
    def validate_range(self):
        """Ensure start is before or equal to end."""
        if self.start > self.end:
            raise ValueError("start date must be before or equal to end date")
        return self


class BacktestRequest(BaseModel):
    """Request to run a backtest.

    Requires either 'date' or 'date_range', and a valid trading profile
    (either specified by name or the active profile).
    """

    # Date selection - one is required
    date: Optional[DateType] = Field(
        default=None,
        description="Single date to backtest (YYYY-MM-DD). Required if date_range not provided.",
    )
    date_range: Optional[DateRange] = Field(
        default=None,
        description="Date range for multi-day backtest. Required if date not provided.",
    )

    # Profile selection - profile must exist and have position.ticker configured
    profile_name: Optional[str] = Field(
        default=None,
        description="Name of trading profile to use. Falls back to active profile if not specified.",
    )
    settings_override: Optional[dict] = Field(
        default=None,
        description="Custom settings to override profile settings.",
    )

    # Legacy parameter (for backward compatibility)
    trade_alert_qualification: Optional[dict] = Field(
        default=None,
        description="Override trade alert qualification config (legacy - prefer settings_override).",
    )

    # Deprecated trade parameters - values come from profile.position
    ticker: Optional[str] = Field(
        default=None,
        description="DEPRECATED: Ignored. Ticker comes from profile.position.ticker.",
    )
    quantity: Optional[int] = Field(
        default=None,
        ge=1,
        le=100,
        description="DEPRECATED: Ignored. Quantity comes from profile.position.quantity.",
    )

    # Run options
    save_run: bool = Field(default=True, description="Whether to persist run to history.")
    skip_data_check: bool = Field(
        default=False,
        description="Skip data availability check. Use if you know data exists.",
    )
    data_availability: Optional[dict] = Field(
        default=None,
        description="DA check results from frontend preflight. Stored with run for rehydration.",
    )

    @model_validator(mode="after")
    def validate_date_params(self):
        """Ensure date and date_range are mutually exclusive."""
        if self.date and self.date_range:
            raise ValueError("Cannot specify both 'date' and 'date_range'")
        return self


# === Internal Models (used by backtester, not exposed via API) ===


class PositionConfig(BaseModel):
    """Position configuration from trading profile."""

    ticker: str = Field(description="Ticker to trade (e.g., MES1)")
    quantity: int = Field(default=1, ge=1, description="Contracts per trade")


class ManagementConfig(BaseModel):
    """Trade management configuration from trading profile."""

    profit_target_pct: Optional[float] = Field(default=50, description="Profit target %")
    stop_loss_pct: float = Field(default=30, description="Stop loss %")
    max_open_trades: int = Field(default=10, description="Max concurrent trades")
    breakeven: dict = Field(default_factory=dict, description="Breakeven trigger config")
    trailing: dict = Field(default_factory=dict, description="Trailing stop config")
    exit_on_loss_of_ema: dict = Field(default_factory=dict, description="EMA exit config")
    eod_risk_close: dict = Field(default_factory=dict, description="EOD risk close config")


class BacktestRunConfig(BaseModel):
    """Validated configuration for running a backtest.

    This is the internal model passed to the backtester after all validation
    and profile resolution has been completed by the router. No fallbacks
    are needed in the backtester - all required values are present.
    """

    # Date range (always present - validated by router)
    date_start: DateType
    date_end: DateType

    # Profile info
    profile_name: str

    # Position config (from profile.position)
    # Trade alerts must come from this same ticker
    position: PositionConfig

    # Qualification rules (from profile.qualification)
    qualification: dict = Field(default_factory=dict)

    # Management config (from profile.management)
    management: ManagementConfig = Field(default_factory=ManagementConfig)

    # Run tracking
    backtest_run_id: Optional[UUID] = None


# === Response Models ===


class BacktestRunResponse(BaseModel):
    """Response model for a backtest run."""

    id: UUID
    profile_name: Optional[str] = None
    config_snapshot: dict[str, Any]
    date_range_start: DateType
    date_range_end: DateType
    ticker: str
    quantity: int
    status: str
    started_at: datetime
    completed_at: Optional[datetime]
    error_message: Optional[str]
    results: Optional[dict[str, Any]]
    data_availability: Optional[dict[str, Any]] = None


class BacktestRunListResponse(BaseModel):
    """List of backtest runs."""

    runs: list[BacktestRunResponse]
    total: int


class BacktestCompareRequest(BaseModel):
    """Request to compare multiple runs."""

    run_ids: list[UUID] = Field(..., min_length=2, max_length=10, description="Run IDs to compare.")


class BacktestAvailableDateItem(BaseModel):
    """A date available for backtesting."""

    date: str = Field(description="Date (YYYY-MM-DD)")
    price_snapshots: int | None = Field(
        default=None, description="Number of price snapshots (None if not checked)"
    )

    class Config:
        extra = "allow"


class BacktestAvailableDatesResponse(BaseModel):
    """Response from GET /backtest/available-dates."""

    available_dates: list[BacktestAvailableDateItem] = Field(
        description="Dates available for backtesting"
    )


class BacktestDailyResult(BaseModel):
    """Results for a single day in a backtest."""

    date: str = Field(description="Date (YYYY-MM-DD)")
    trades: int = Field(description="Number of trades")
    wins: int = Field(description="Number of winning trades")
    losses: int = Field(description="Number of losing trades")
    pnl_dollars: float = Field(description="P&L in dollars")

    class Config:
        extra = "allow"


class DataAvailabilityInfo(BaseModel):
    """Summary of data availability for a backtest."""

    can_proceed: bool = Field(description="Whether enough data exists to run")
    has_gaps: bool = Field(default=False, description="Whether there are data gaps")
    coverage_pct: float = Field(default=0, description="Overall price data coverage percentage")
    summary: str = Field(default="", description="Human-readable summary")


class BacktestResultResponse(BaseModel):
    """Response from POST /backtest."""

    trades: int = Field(default=0, description="Total number of trades")
    wins: int = Field(default=0, description="Number of winning trades")
    losses: int = Field(default=0, description="Number of losing trades")
    win_rate: float = Field(default=0, description="Win rate percentage")
    total_pnl_dollars: float = Field(default=0, description="Total P&L in dollars")
    profit_factor: float = Field(default=0, description="Profit factor (gross profit / gross loss)")
    max_drawdown_pct: float = Field(default=0, description="Maximum drawdown percentage")
    alerts_found: int = Field(default=0, description="Number of alerts processed")
    alerts_by_source: dict[str, int] = Field(default={}, description="Alert counts by source type")
    alerts_skipped: int = Field(default=0, description="Number of alerts skipped")
    daily_results: list[BacktestDailyResult] = Field(
        default=[], description="Results broken down by day"
    )
    run_id: Optional[str] = Field(default=None, description="ID of saved run (if save_run=True)")
    error: Optional[str] = Field(default=None, description="Error message if backtest failed")
    data_availability: Optional[DataAvailabilityInfo] = Field(
        default=None, description="Data availability check result (if check was run)"
    )

    class Config:
        extra = "allow"


class BacktestTradeItem(BaseModel):
    """A trade from a backtest run."""

    id: UUID = Field(description="Trade UUID")
    ticker: str = Field(description="Ticker symbol")
    direction: str = Field(description="Trade direction (long/short)")
    entry_price: float = Field(description="Entry underlying price")
    exit_price: Optional[float] = Field(default=None, description="Exit underlying price")
    pnl_dollars: Optional[float] = Field(default=None, description="P&L in dollars")
    pnl_pct: Optional[float] = Field(default=None, description="P&L percentage")
    exit_reason: Optional[str] = Field(default=None, description="Reason for exit")
    opened_at: datetime = Field(description="Trade open timestamp")
    closed_at: Optional[datetime] = Field(default=None, description="Trade close timestamp")

    # Position sizing
    quantity: Optional[int] = Field(default=None, description="Number of contracts/shares")

    # Trade parameters
    stop_loss_pct: Optional[float] = Field(default=None, description="Stop loss percentage")
    tags: Optional[str] = Field(default=None, description="Trade tags")
    trading_account: Optional[str] = Field(default=None, description="Trading account")

    class Config:
        extra = "allow"


class BacktestRunTradesResponse(BaseModel):
    """Response from GET /backtest/runs/{run_id}/trades."""

    trades: list[BacktestTradeItem] = Field(description="Trades from this run")
    total: int = Field(description="Total number of trades")


class BacktestCompareItem(BaseModel):
    """Comparison data for a single backtest run."""

    id: str = Field(description="Run UUID")
    date_range: str = Field(description="Date range string")
    total_trades: int = Field(description="Total trades")
    wins: int = Field(description="Winning trades")
    losses: int = Field(description="Losing trades")
    win_rate: float = Field(description="Win rate percentage")
    total_pnl_dollars: float = Field(description="Total P&L in dollars")
    profit_factor: float = Field(description="Profit factor")
    max_drawdown_pct: float = Field(description="Maximum drawdown percentage")


class BacktestCompareResponse(BaseModel):
    """Response from POST /backtest/compare."""

    runs: list[BacktestCompareItem] = Field(description="Comparison data for each run")


class DataGapItem(BaseModel):
    """A data gap detected during gap analysis."""

    type: Optional[str] = Field(default=None, description="Gap type (alerts, prices, levels, etc.)")
    severity: Optional[str] = Field(
        default=None, description="Severity level (critical, warning, info)"
    )
    date: Optional[str] = Field(default=None, description="Affected date")
    message: Optional[str] = Field(default=None, description="Gap description")

    class Config:
        extra = "allow"


# === Preflight Data Check ===


class PreflightCountsByType(BaseModel):
    """Counts broken down by type/source."""

    total: int = Field(description="Total count")
    by_type: dict[str, int] = Field(description="Counts by type")


class PreflightDateData(BaseModel):
    """Data counts for a single date."""

    trade_alerts: PreflightCountsByType = Field(description="Trade alert counts by source")
    market_conditions: PreflightCountsByType = Field(
        description="Market condition counts by momentum state"
    )
    levels: PreflightCountsByType = Field(description="Level counts by source|name")
    zones: PreflightCountsByType = Field(description="Zone counts by name")
    prices: PreflightCountsByType = Field(description="Price snapshot counts by ticker")


class PreflightResponse(BaseModel):
    """Response from GET /backtest/preflight - data availability check for a date or date range."""

    date: str = Field(description="Start date checked (YYYY-MM-DD)")
    end_date: Optional[str] = Field(default=None, description="End date if range (YYYY-MM-DD)")
    ticker: Optional[str] = Field(default=None, description="Ticker filter (null = all)")
    # Start date data (same fields as before for backward compatibility)
    trade_alerts: PreflightCountsByType = Field(description="Trade alert counts by source")
    market_conditions: PreflightCountsByType = Field(
        description="Market condition counts by momentum state"
    )
    levels: PreflightCountsByType = Field(description="Level counts by source|name")
    zones: PreflightCountsByType = Field(description="Zone counts by name")
    prices: PreflightCountsByType = Field(description="Price snapshot counts by ticker")
    # End date data (only present if end_date provided)
    end_date_data: Optional[PreflightDateData] = Field(
        default=None, description="Data for end date (only if range)"
    )
