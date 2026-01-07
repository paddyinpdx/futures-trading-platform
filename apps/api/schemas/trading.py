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


class SpxProfitTargetUpdate(BaseModel):
    """Update SPX price profit target."""

    spx_profit_target: Decimal


class SpxStopLossUpdate(BaseModel):
    """Update SPX price stop loss."""

    spx_stop_loss: Decimal


class OptionPriceStopUpdate(BaseModel):
    """Update option price stop."""

    option_price_stop: Decimal = Field(ge=Decimal("0.01"))


class OptionPriceTargetUpdate(BaseModel):
    """Update option price target."""

    option_price_target: Decimal = Field(ge=Decimal("0.01"))


class PendingTradeUpdate(BaseModel):
    """Update a pending limit order."""

    direction: Optional[Literal["bullish", "bearish"]] = None
    limit_price: Optional[Decimal] = None
    spx_stop_loss: Optional[Decimal] = None
    spx_profit_target: Optional[Decimal] = None
    spx_breakeven_price: Optional[Decimal] = None


class ManualTradeRequest(BaseModel):
    """Request to open a manual trade."""

    ticker: str = "SPX"
    account: Optional[str] = None
    direction: Literal["bullish", "bearish"]
    price: float
    entry_price_mode: Literal["option", "spx"] = "option"
    target_mode: Literal["spx_price", "option_pct"] = "option_pct"
    spx_profit_target: Optional[float] = None
    spx_stop_loss: Optional[float] = None
    breakeven_mode: Literal["option_pct", "spx_price"] = "option_pct"
    spx_breakeven_price: Optional[float] = None

    @field_validator("ticker")
    @classmethod
    def validate_ticker(cls, v: str) -> str:
        """Validate ticker is supported (SPX, SPY, MES1, MNQ1)."""
        valid_tickers = get_valid_tickers()
        if v not in valid_tickers:
            raise ValueError(f"Invalid ticker '{v}'. Must be one of: {', '.join(valid_tickers)}")
        return v

    @model_validator(mode="after")
    def validate_spx_levels(self):
        """Validate SPX stop/profit levels based on direction."""
        if self.target_mode != "spx_price":
            return self

        if not self.spx_stop_loss:
            raise ValueError("spx_stop_loss required when target_mode = 'spx_price'")

        if self.direction == "bullish":
            if self.spx_stop_loss >= self.price:
                raise ValueError("For bullish, stop_loss must be below current price")
            if self.spx_profit_target and self.spx_profit_target <= self.price:
                raise ValueError("For bullish, profit_target must be above current price")
        else:
            if self.spx_stop_loss <= self.price:
                raise ValueError("For bearish, stop_loss must be above current price")
            if self.spx_profit_target and self.spx_profit_target >= self.price:
                raise ValueError("For bearish, profit_target must be below current price")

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
