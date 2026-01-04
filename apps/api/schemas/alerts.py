"""
Pydantic models for parsed alerts.

These models represent the structure of parsed alerts from TradingView.
Currently used for documentation and future type safety improvements.
"""

from typing import Literal, Optional

from pydantic import BaseModel, Field


class ParsedTradeAlert(BaseModel):
    """Structure of a parsed trade alert from TradingView."""

    ticker: str
    direction: Literal["bullish", "bearish"]
    pattern_type: str
    confidence: int = Field(ge=0, le=100)
    price: float
    timeframe: Optional[str] = None
    source: Optional[str] = None


class ParsedLevelAlert(BaseModel):
    """Structure of a parsed level alert (key levels, MAs, etc)."""

    level_type: Literal["KDL", "MA", "VWAP", "SR", "ZONE"]
    ticker: str
    level_name: str
    price: float
    is_dynamic: bool = False


class ParsedPriceAlert(BaseModel):
    """Structure of a parsed price update alert."""

    ticker: str
    price: float
    source: Optional[str] = None
