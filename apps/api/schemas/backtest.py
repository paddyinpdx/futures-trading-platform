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
    """Request to run a backtest."""

    # Date selection
    date: Optional[DateType] = Field(
        default=None,
        description="Single date to backtest (YYYY-MM-DD). Defaults to today if not provided.",
    )
    date_range: Optional[DateRange] = Field(
        default=None,
        description="Date range for multi-day backtest. Mutually exclusive with 'date'.",
    )

    # Profile selection (new)
    profile_name: Optional[str] = Field(
        default=None,
        description="Name of trading profile to use. Uses active profile if not specified.",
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

    # Trade parameters
    ticker: str = Field(default="SPX", description="Ticker symbol for backtest.")
    instrument_type: str = Field(
        default="option", description="Instrument type (option, stock, future)."
    )
    quantity: int = Field(default=1, ge=1, le=100, description="Contracts/shares per trade.")

    # Run options
    save_run: bool = Field(default=True, description="Whether to persist run to history.")
    run_name: Optional[str] = Field(
        default=None, max_length=200, description="Optional name for this run."
    )

    @model_validator(mode="after")
    def validate_date_params(self):
        """Ensure date and date_range are mutually exclusive."""
        if self.date and self.date_range:
            raise ValueError("Cannot specify both 'date' and 'date_range'")
        return self


# === Response Models ===


class BacktestRunResponse(BaseModel):
    """Response model for a backtest run."""

    id: UUID
    name: Optional[str]
    profile_name: Optional[str]
    config_snapshot: dict[str, Any]
    date_range_start: DateType
    date_range_end: DateType
    ticker: str
    instrument_type: str
    quantity: int
    status: str
    started_at: datetime
    completed_at: Optional[datetime]
    error_message: Optional[str]
    results: Optional[dict[str, Any]]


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
    signal_count: int = Field(description="Number of trade alerts on this date")
    price_snapshots: int = Field(description="Number of price snapshots on this date")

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
    alerts_skipped: int = Field(default=0, description="Number of alerts skipped")
    daily_results: list[BacktestDailyResult] = Field(
        default=[], description="Results broken down by day"
    )
    run_id: Optional[str] = Field(default=None, description="ID of saved run (if save_run=True)")
    error: Optional[str] = Field(default=None, description="Error message if backtest failed")

    class Config:
        extra = "allow"


class BacktestTradeItem(BaseModel):
    """A trade from a backtest run."""

    id: UUID = Field(description="Trade UUID")
    ticker: str = Field(description="Ticker symbol")
    direction: str = Field(description="Trade direction (bullish/bearish)")
    entry_price: float = Field(description="Entry underlying price")
    exit_price: Optional[float] = Field(default=None, description="Exit underlying price")
    pnl_dollars: Optional[float] = Field(default=None, description="P&L in dollars")
    pnl_pct: Optional[float] = Field(default=None, description="P&L percentage")
    exit_reason: Optional[str] = Field(default=None, description="Reason for exit")
    created_at: datetime = Field(description="Trade creation timestamp")

    class Config:
        extra = "allow"


class BacktestRunTradesResponse(BaseModel):
    """Response from GET /backtest/runs/{run_id}/trades."""

    trades: list[BacktestTradeItem] = Field(description="Trades from this run")
    total: int = Field(description="Total number of trades")


class BacktestCompareItem(BaseModel):
    """Comparison data for a single backtest run."""

    id: str = Field(description="Run UUID")
    name: str = Field(description="Run name or date range")
    profile_name: Optional[str] = Field(default=None, description="Profile used")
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


class DataGapSummary(BaseModel):
    """Summary of data gaps by severity."""

    total_gaps: int = Field(default=0, description="Total number of gaps found")
    critical: int = Field(default=0, description="Number of critical gaps")
    warning: int = Field(default=0, description="Number of warning gaps")
    info: int = Field(default=0, description="Number of info gaps")

    class Config:
        extra = "allow"


class DataGapsByType(BaseModel):
    """Data gaps grouped by type."""

    alerts: list[dict[str, Any]] = Field(default=[], description="Alert data gaps")
    option_quotes: list[dict[str, Any]] = Field(default=[], description="Option quote gaps")
    price_snapshots: list[dict[str, Any]] = Field(default=[], description="Price snapshot gaps")
    levels: list[dict[str, Any]] = Field(default=[], description="Level data gaps")

    class Config:
        extra = "allow"


class CheckMissingDataResponse(BaseModel):
    """Response from GET /backtest/check-missing-data."""

    status: str = Field(description="Overall status (ok, warning, blocked)")
    message: str = Field(description="Human-readable status message")
    summary: dict[str, Any] = Field(description="Gap counts by severity")
    gaps: dict[str, Any] = Field(description="Gaps grouped by data type")


# === Preflight Data Check ===


class PreflightCountsByType(BaseModel):
    """Counts broken down by type/source."""

    total: int = Field(description="Total count")
    by_type: dict[str, int] = Field(description="Counts by type")


class PreflightResponse(BaseModel):
    """Response from GET /backtest/preflight - data availability check for a date."""

    date: str = Field(description="Date checked (YYYY-MM-DD)")
    ticker: Optional[str] = Field(default=None, description="Ticker filter (null = all)")
    trade_alerts: PreflightCountsByType = Field(description="Trade alert counts by source")
    market_conditions: PreflightCountsByType = Field(
        description="Market condition counts by momentum state"
    )
    levels: PreflightCountsByType = Field(description="Level counts by source|name")
    zones: PreflightCountsByType = Field(description="Zone counts by name")
