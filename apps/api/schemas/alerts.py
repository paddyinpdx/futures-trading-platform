"""
Pydantic models for alert processing.
"""

from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


class ManualAlertRequest(BaseModel):
    """Request body for manual alert submission."""

    message: str = Field(..., description="Alert message in TradingView format")
    timestamp: Optional[str] = Field(
        None, description="Optional ISO timestamp for historical alerts"
    )


class AlertNotifyRequest(BaseModel):
    """Set one (alert, ticker) coverage-notify flag. `notify=False` mutes staleness paging
    for that alert on that ticker; the coverage tab greys its dot to neutral, the real status
    surviving only in the hover tooltip."""

    alert: str = Field(..., description="Registry alert name (e.g. 'FVGREV', 'KDL')")
    ticker: str = Field(..., description="Ticker the alert covers (e.g. 'MNQ', 'MES', 'SPX')")
    notify: bool = Field(
        ..., description="False = don't page when this alert is stale on this ticker"
    )


class TradeAlertRequest(BaseModel):
    """
    Input model for storing a trade alert.

    Used by handlers and alert_service to ensure type safety
    when processing incoming trade alerts from webhooks or backfills.

    Note: Trade alerts use bullish/bearish (market sentiment).
    Trades/positions use long/short (position direction).
    """

    ticker: str = Field(description="Ticker symbol (e.g., SPX, MES)")
    source: str = Field(description="Alert source indicator (e.g., REV, MAC)")
    direction: Literal["bullish", "bearish"] = Field(
        description="Alert direction: bullish or bearish (NOT long/short)"
    )
    price: float = Field(description="Price at alert time")
    message: str = Field(description="Original TradingView alert message")
    icons: str = Field(default="", description="Icon indicators for UI display")
    timestamp: Optional[datetime] = Field(
        default=None, description="Alert timestamp (defaults to now if not provided)"
    )
    metadata: Optional[dict[str, Any]] = Field(
        default=None,
        description="Alert-specific metadata (e.g., REV alert candle OHLC, FVGREV zone data)",
    )
    alert_tvid: Optional[str] = Field(default=None, description="6-digit TradingView alert ID")
    zone_tvid: Optional[str] = Field(default=None, description="6-digit zone TVID (FVGREV only)")
