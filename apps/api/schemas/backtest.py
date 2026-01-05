"""
Pydantic models for backtest endpoints.
"""

from datetime import date as DateType
from typing import Literal, Optional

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

    date: Optional[DateType] = Field(
        default=None,
        description="Single date to backtest (YYYY-MM-DD). Defaults to today if not provided.",
    )
    date_range: Optional[DateRange] = Field(
        default=None,
        description="Date range for multi-day backtest. Mutually exclusive with 'date'.",
    )
    persist: Literal["none", "confidences", "trades", "all"] = Field(
        default="none",
        description="What to save to database after backtest.",
    )
    trade_alert_qualification: Optional[dict] = Field(
        default=None,
        description="Override trade alert qualification config for this backtest.",
    )
    mode: Optional[str] = Field(
        default=None,
        description="Trading mode to use (e.g., scalper, runner, trailing, aggressive).",
    )

    @model_validator(mode="after")
    def validate_date_params(self):
        """Ensure date and date_range are mutually exclusive."""
        if self.date and self.date_range:
            raise ValueError("Cannot specify both 'date' and 'date_range'")
        return self
