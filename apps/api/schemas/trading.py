"""
Pydantic models for trading endpoints.
"""

from decimal import Decimal
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from utils.instruments import get_valid_tickers


class TargetInput(BaseModel):
    """A single tiered take profit target."""

    points: float = Field(description="Points offset from entry price")
    quantity: int = Field(
        ge=0, description="Number of contracts to exit at this target (0 is dropped server-side)"
    )
    level: str = Field(default="custom", description="Level identifier (e.g. 'rvw_w', 'custom')")


class PriceProfitTargetUpdate(BaseModel):
    """Update take profit settings.

    Provide EITHER:
    - price_profit_target: Set a single static price target (disables tiered exits)
    - targets: Set tiered take profit targets (points-based)
    """

    price_profit_target: Optional[Decimal] = Field(
        default=None, description="Static price target (mutually exclusive with targets)"
    )
    targets: Optional[list[TargetInput]] = Field(
        default=None, description="Tiered targets with points and quantity"
    )

    @model_validator(mode="after")
    def validate_mutual_exclusivity(self) -> "PriceProfitTargetUpdate":
        """Ensure only one type of target is provided."""
        if self.price_profit_target is not None and self.targets is not None:
            raise ValueError("Cannot set both price_profit_target and targets")
        if self.price_profit_target is None and self.targets is None:
            raise ValueError("Must provide either price_profit_target or targets")
        return self


class PriceStopLossUpdate(BaseModel):
    """Update price-based stop loss."""

    price_stop_loss: Decimal
    stop_level: Optional[str] = Field(
        default=None, description="Level/zone name for the stop loss (e.g., 'D21EMA')"
    )


class PendingTradeUpdate(BaseModel):
    """Update a pending limit order."""

    direction: Optional[Literal["long", "short"]] = None
    limit_price: Optional[Decimal] = None
    price_stop_loss: Optional[Decimal] = None
    price_profit_target: Optional[Decimal] = None
    quantity: Optional[int] = Field(default=None, ge=1)
    targets: Optional[list[TargetInput]] = Field(
        default=None, description="Tiered take profit targets [{points, quantity, level}]"
    )


class ManualTradeRequest(BaseModel):
    """Request to open a manual trade.

    Direction uses long/short terminology matching trade storage.
    Exit settings use the same targets format as the update endpoint.
    """

    ticker: str
    direction: Literal["long", "short"]
    price: float
    order_type: Literal["market", "limit"] = Field(
        default="limit",
        description="Order type: 'market' opens immediately, 'limit' creates a pending order",
    )
    quantity: Optional[int] = Field(
        default=None, ge=1, description="Number of contracts (defaults to profile quantity)"
    )
    targets: Optional[list[TargetInput]] = Field(
        default=None, description="Tiered take profit targets [{points, quantity}]"
    )
    price_stop_loss: Optional[float] = None
    stop_level: Optional[str] = Field(
        default=None, description="Level/zone name for the stop loss (e.g., 'D21EMA')"
    )

    @field_validator("ticker")
    @classmethod
    def validate_ticker(cls, v: str) -> str:
        """Validate ticker is supported (SPY, QQQ, MES, MNQ)."""
        valid_tickers = get_valid_tickers()
        if v not in valid_tickers:
            raise ValueError(f"Invalid ticker '{v}'. Must be one of: {', '.join(valid_tickers)}")
        return v

    @model_validator(mode="after")
    def validate_price_levels(self) -> "ManualTradeRequest":
        """Validate price stop/profit levels based on direction."""
        if self.price_stop_loss:
            if self.direction == "long":
                if self.price_stop_loss >= self.price:
                    raise ValueError("For long, stop_loss must be below current price")
            else:
                if self.price_stop_loss <= self.price:
                    raise ValueError("For short, stop_loss must be above current price")

        # Bracket invariant: if the caller specifies any custom exit settings
        # (TP targets), they must also specify a stop. The "nothing specified"
        # case falls through to the active profile, which supplies both.
        # Partial overrides (targets only, no stop) would silently inherit no
        # stop — forbidden, since every trade requires a stop.
        if self.targets and not self.price_stop_loss:
            raise ValueError(
                "price_stop_loss is required when custom targets are provided. "
                "Every trade must have a stop loss."
            )
        return self
