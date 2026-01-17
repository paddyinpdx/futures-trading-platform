"""
Pydantic models for trading endpoints.
"""

from decimal import Decimal
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from utils.instruments import get_valid_tickers


class StopLossUpdate(BaseModel):
    """Update stop loss percentage."""

    stop_loss_pct: float = Field(ge=5, le=100)


class ProfitTargetUpdate(BaseModel):
    """Update profit target percentage."""

    profit_target_pct: float = Field(ge=10, le=500)


class PriceProfitTargetUpdate(BaseModel):
    """Update price-based profit target."""

    price_profit_target: Decimal


class PriceStopLossUpdate(BaseModel):
    """Update price-based stop loss."""

    price_stop_loss: Decimal


class PendingTradeUpdate(BaseModel):
    """Update a pending limit order."""

    direction: Optional[Literal["long", "short"]] = None
    limit_price: Optional[Decimal] = None
    price_stop_loss: Optional[Decimal] = None
    price_profit_target: Optional[Decimal] = None
    price_breakeven: Optional[Decimal] = None


class ManualTradeRequest(BaseModel):
    """Request to open a manual trade.

    Direction uses long/short terminology matching trade storage.
    Price targets are always resolved at entry time.
    """

    ticker: str = "MES1"
    account: Optional[str] = None
    direction: Literal["long", "short"]
    price: float
    price_profit_target: Optional[float] = None
    price_stop_loss: Optional[float] = None
    breakeven_mode: Literal["price_pct", "price_level"] = "price_pct"
    price_breakeven: Optional[float] = None

    @field_validator("ticker")
    @classmethod
    def validate_ticker(cls, v: str) -> str:
        """Validate ticker is supported (SPY, QQQ, MES1, MNQ1)."""
        valid_tickers = get_valid_tickers()
        if v not in valid_tickers:
            raise ValueError(f"Invalid ticker '{v}'. Must be one of: {', '.join(valid_tickers)}")
        return v

    @model_validator(mode="after")
    def validate_price_levels(self):
        """Validate price stop/profit levels based on direction."""
        # Validate stop loss position relative to price
        if self.price_stop_loss:
            if self.direction == "long":
                if self.price_stop_loss >= self.price:
                    raise ValueError("For long, stop_loss must be below current price")
            else:
                if self.price_stop_loss <= self.price:
                    raise ValueError("For short, stop_loss must be above current price")

        # Validate profit target position relative to price
        if self.price_profit_target:
            if self.direction == "long":
                if self.price_profit_target <= self.price:
                    raise ValueError("For long, profit_target must be above current price")
            else:
                if self.price_profit_target >= self.price:
                    raise ValueError("For short, profit_target must be below current price")

        return self


class ConfirmTradeRequest(BaseModel):
    """Request to confirm or decline a trade."""

    alert_id: str
    action: Literal["confirm", "decline"]
    alert: Optional[dict] = None
    confidence_id: Optional[str] = None
    qualification_tags: list[str] = Field(default_factory=list)


class TradeModeUpdate(BaseModel):
    """Update trade management mode."""

    mode: str
