"""
Pydantic models for trading profile endpoints.
"""

from datetime import datetime
from typing import Any, Literal, Optional, Union

from pydantic import BaseModel, Field


# === Nested Settings Models ===


class AlertTypesSettings(BaseModel):
    """Which alert types are enabled for trading."""

    reversals: bool = True
    death_cross: bool = True
    golden_cross: bool = True
    orb: bool = False


class LevelWeights(BaseModel):
    """Weights for different level types in qualification scoring."""

    # Tier 1 - Most important
    prior_rth_high: int = 10
    prior_rth_low: int = 10
    # Tier 2 - Very important
    settlement: int = 8
    top_sp1: int = 8
    top_sp2: int = 8
    top_sp3: int = 8
    bottom_sp1: int = 8
    bottom_sp2: int = 8
    bottom_sp3: int = 8
    # Tier 3 - Important
    poc: int = 6
    vwap: int = 6
    vpoc1: int = 6
    vpoc2: int = 6
    vpoc3: int = 6
    vpoc4: int = 6
    on_halfback: int = 6
    prior_halfback: int = 6
    dvw_2d: int = 6
    # Tier 4 - Moderate
    vah: int = 4
    val: int = 4
    D8EMA: int = 4
    D21EMA: int = 4
    D50EMA: int = 4
    D200EMA: int = 4
    rvw_y: int = 4
    rvw_d: int = 4
    rvw_w: int = 4

    class Config:
        extra = "allow"  # Allow additional level types


class LevelContextSettings(BaseModel):
    """Level context scoring configuration."""

    threshold: float = 5.0
    resistance_penalty: float = 0.5
    max_bonus: int = 25
    max_penalty: int = -25
    weights: LevelWeights = Field(default_factory=LevelWeights)


class FVGSettings(BaseModel):
    """Fair Value Gap settings."""

    in_zone_bonus: int = 10


class TimeAdjustmentsSettings(BaseModel):
    """Time-based confidence adjustments."""

    early_session: int = -5
    early_session_stop_modifier: int = 5
    lunch_session: int = -5
    late_session: int = -10
    unfavorable_stop_modifier: int = 5
    lunch_doldrums_multiplier: float = 0.85


class HardRejectionsSettings(BaseModel):
    """Hard rejection thresholds."""

    bullish_at_resistance_distance: float = 2.0
    bearish_at_support_distance: float = 2.0


class OpinionBoostSettings(BaseModel):
    """Opinion-based confidence boosts."""

    prime: int = 20
    developing: int = 10
    weak: int = -15


class OverextensionBoostSettings(BaseModel):
    """Overextension-based confidence boosts."""

    extreme: int = 15
    high: int = 10


class ConditionsSettings(BaseModel):
    """Market condition qualification settings."""

    min_volatility_percentile: int = 25
    block_freight_train: bool = True
    opinion_boost: OpinionBoostSettings = Field(default_factory=OpinionBoostSettings)
    overextension_boost: OverextensionBoostSettings = Field(
        default_factory=OverextensionBoostSettings
    )
    deceleration_boost: int = 10


class QualificationSettings(BaseModel):
    """Signal qualification configuration."""

    min_confidence: int = Field(
        65, ge=0, le=100, description="Minimum qualified confidence to open trade"
    )
    alert_types: AlertTypesSettings = Field(default_factory=AlertTypesSettings)
    level_context: LevelContextSettings = Field(default_factory=LevelContextSettings)
    fvg: FVGSettings = Field(default_factory=FVGSettings)
    time_adjustments: TimeAdjustmentsSettings = Field(default_factory=TimeAdjustmentsSettings)
    hard_rejections: HardRejectionsSettings = Field(default_factory=HardRejectionsSettings)
    conditions: ConditionsSettings = Field(default_factory=ConditionsSettings)


class BreakevenSettings(BaseModel):
    """Breakeven stop configuration."""

    enabled: bool = True
    trigger_pct: float = Field(35.0, description="Move to breakeven after this % profit")
    lock_pct: float = Field(5.0, description="Lock in this % profit at breakeven")


class TrailingSettings(BaseModel):
    """Trailing stop configuration."""

    enabled: bool = False
    trigger_pct: float = Field(30.0, description="Start trailing after this % profit")
    trail_pct: float = Field(15.0, description="Trail this % behind peak")


class ExitOnLossOfEMASettings(BaseModel):
    """EMA loss exit configuration."""

    ema: Optional[int] = Field(8, description="EMA period to watch (null to disable)")
    reclaim_minutes: int = Field(10, description="Minutes price must hold above EMA")


class EODRiskCloseSettings(BaseModel):
    """End of day risk close configuration."""

    enabled: bool = True
    minutes_before_close: int = Field(
        1, description="Close positions this many minutes before market close"
    )
    min_itm_points: float = Field(5.0, description="Minimum ITM points to trigger early close")


class RestrictionCriterion(BaseModel):
    """
    Auto-trade restriction criterion.

    When any restriction condition is NOT met, trades require manual approval
    instead of auto-executing.
    """

    id: str = Field(..., description="Unique ID for UI tracking")
    type: Literal["price", "time"] = Field(..., description="Restriction type")
    operator: Literal["above", "below", "after", "before"] = Field(
        ..., description="Comparison operator"
    )
    ticker: Optional[str] = Field(
        None, description="Ticker for price restrictions (SPX, MES1, MNQ1)"
    )
    value: Union[float, str] = Field(
        ..., description="Price value (float) or time string (HH:MM in PT)"
    )


class ManagementSettings(BaseModel):
    """Trade management configuration."""

    profit_target_pct: Optional[float] = Field(
        None, description="Fixed profit target % (null for no target)"
    )
    stop_loss_pct: float = Field(30.0, ge=1, le=100, description="Stop loss %")
    max_open_trades: int = Field(3, ge=1, le=10, description="Maximum concurrent open trades")
    breakeven: BreakevenSettings = Field(default_factory=BreakevenSettings)
    trailing: TrailingSettings = Field(default_factory=TrailingSettings)
    exit_on_loss_of_ema: ExitOnLossOfEMASettings = Field(default_factory=ExitOnLossOfEMASettings)
    eod_risk_close: EODRiskCloseSettings = Field(default_factory=EODRiskCloseSettings)
    restrictions: list[RestrictionCriterion] = Field(
        default_factory=list,
        description="Auto-trade restrictions - if any condition not met, trade requires approval",
    )


class ProfileSettings(BaseModel):
    """Complete profile settings (qualification + management)."""

    qualification: QualificationSettings = Field(default_factory=QualificationSettings)
    management: ManagementSettings = Field(default_factory=ManagementSettings)


# === API Request/Response Models ===


class TradingProfileCreate(BaseModel):
    """Request to create a new trading profile."""

    name: str = Field(
        ..., min_length=1, max_length=100, description="Profile name (must be unique)"
    )
    settings: ProfileSettings = Field(..., description="Profile settings")
    description: Optional[str] = Field(None, max_length=500, description="Optional description")


class TradingProfileUpdate(BaseModel):
    """Request to update an existing profile."""

    settings: ProfileSettings = Field(..., description="Updated profile settings")
    description: Optional[str] = Field(None, max_length=500, description="Updated description")


class TradingProfileDuplicate(BaseModel):
    """Request to duplicate a profile."""

    new_name: str = Field(..., min_length=1, max_length=100, description="Name for the new profile")
    description: Optional[str] = Field(
        None, max_length=500, description="Description for the new profile"
    )


class TradingProfileResponse(BaseModel):
    """Trading profile response."""

    name: str
    settings: dict[str, Any]  # Keep as dict for flexibility
    is_active: bool
    is_system: bool
    description: Optional[str]
    created_at: datetime
    updated_at: datetime


class TradingProfileListResponse(BaseModel):
    """List of trading profiles."""

    profiles: list[TradingProfileResponse]
    total: int
