"""
Pydantic models for alert processing.
"""

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field


class TradeAlertInput(BaseModel):
    """
    Input model for storing a trade alert.

    Used by handlers and alert_service to ensure type safety
    when processing incoming trade alerts from webhooks or backfills.
    """

    ticker: str = Field(description="Ticker symbol (e.g., SPX, MES1)")
    source: str = Field(description="Alert source indicator (e.g., REV, MAC)")
    direction: str = Field(description="Trade direction: bullish or bearish")
    raw_score: int = Field(description="Raw score from indicator (0-100)")
    price: float = Field(description="Price at alert time")
    message: str = Field(description="Original TradingView alert message")
    icons: str = Field(default="", description="Icon indicators for UI display")
    timestamp: Optional[datetime] = Field(
        default=None, description="Alert timestamp (defaults to now if not provided)"
    )
