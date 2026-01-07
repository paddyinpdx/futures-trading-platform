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

    # Legacy parameters (for backward compatibility)
    trade_alert_qualification: Optional[dict] = Field(
        default=None,
        description="Override trade alert qualification config (legacy - prefer settings_override).",
    )
    mode: Optional[str] = Field(
        default=None,
        description="Trading mode (legacy - prefer profile_name).",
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
