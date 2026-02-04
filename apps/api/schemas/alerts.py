"""
Pydantic models for alert processing.
"""

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field


class ManualAlertRequest(BaseModel):
    """Request body for manual alert submission."""

    message: str = Field(..., description="Alert message in TradingView format")
    timestamp: Optional[str] = Field(
        None, description="Optional ISO timestamp for historical alerts"
    )


class TradeAlertInput(BaseModel):
    """
    Input model for storing a trade alert.

    Used by handlers and alert_service to ensure type safety
    when processing incoming trade alerts from webhooks or backfills.

    Note: Trade alerts use bullish/bearish (market sentiment).
    Trades/positions use long/short (position direction).
    """

    ticker: str = Field(description="Ticker symbol (e.g., SPX, MES1)")
    source: str = Field(description="Alert source indicator (e.g., REV, MAC)")
    direction: Literal["bullish", "bearish"] = Field(
        description="Alert direction: bullish or bearish (NOT long/short)"
    )
    raw_score: int = Field(description="Raw score from indicator (0-100)")
    price: float = Field(description="Price at alert time")
    message: str = Field(description="Original TradingView alert message")
    icons: str = Field(default="", description="Icon indicators for UI display")
    timestamp: Optional[datetime] = Field(
        default=None, description="Alert timestamp (defaults to now if not provided)"
    )
