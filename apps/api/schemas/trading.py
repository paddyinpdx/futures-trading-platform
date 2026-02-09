"""
Pydantic models for trading endpoints.
"""

from decimal import Decimal
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from utils.instruments import get_valid_tickers


class ScaleOutTargetInput(BaseModel):
    """A single tiered take profit target."""

    points: float = Field(description="Points offset from entry price")
    quantity: int = Field(description="Number of contracts to exit at this target")


class PriceProfitTargetUpdate(BaseModel):
    """Update take profit settings.

    Provide EITHER:
    - price_profit_target: Set a single static price target (disables tiered exits)
    - scale_out_targets: Set tiered take profit targets (points-based)
    """

    price_profit_target: Optional[Decimal] = Field(
        default=None, description="Static price target (mutually exclusive with scale_out_targets)"
    )
    scale_out_targets: Optional[list[ScaleOutTargetInput]] = Field(
        default=None, description="Tiered targets with points and quantity"
    )

    @model_validator(mode="after")
    def validate_mutual_exclusivity(self) -> "PriceProfitTargetUpdate":
        """Ensure only one type of target is provided."""
        if self.price_profit_target is not None and self.scale_out_targets is not None:
            raise ValueError("Cannot set both price_profit_target and scale_out_targets")
        if self.price_profit_target is None and self.scale_out_targets is None:
            raise ValueError("Must provide either price_profit_target or scale_out_targets")
        return self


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

    ticker: str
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
    def validate_price_levels(self) -> "ManualTradeRequest":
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
    alert: Optional[dict[str, Any]] = None
    trade_alert_qualification_id: Optional[str] = None
    qualification_tags: list[str] = Field(default_factory=list)


class ExitConditionsUpdate(BaseModel):
    """Update exit conditions on an open trade.

    Send the list of exit condition identifiers that should be enabled.
    Conditions NOT in the list that were previously enabled will be disabled.
    Valid identifiers: ema_exit, trailing, breakeven
    """

    conditions: list[str]


class TradeModeUpdate(BaseModel):
    """Update trade management mode."""

    mode: str
