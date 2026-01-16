"""
Pydantic models for trading profile endpoints.

This module defines the complete schema for trading profiles, which are the
single source of truth for all trading configuration.
"""

from datetime import datetime
from typing import Any, Literal, Optional, Union

from pydantic import BaseModel, Field


# === Profile Type ===

ProfileType = Literal["base", "long", "short"]

# === Instrument Types ===

InstrumentType = Literal["option", "future", "stock"]


# === Position Settings (NEW - what instrument to trade) ===


class PositionSettings(BaseModel):
    """
    Position configuration - defines WHAT to trade.

    This is the key configuration that determines:
    - Which ticker/instrument to trade
    - Position sizing (quantity)
    - Strike selection for options
    """

    ticker: str = Field("SPX", description="Default ticker to trade (SPX, SPY, MES1, MNQ1, etc.)")
    instrument_type: InstrumentType = Field(
        "option", description="Instrument type: option, future, or stock"
    )
    quantity: int = Field(1, ge=1, le=100, description="Number of contracts/shares per trade")
    strike_selection: Literal["ATM", "1_OTM", "2_OTM", "1_ITM"] = Field(
        "ATM", description="Strike selection for options (ignored for futures/stocks)"
    )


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


# === Exit Condition Models ===


class ExitCondition(BaseModel):
    """
    A condition that triggers an exit (take profit, stop loss, or breakeven).

    Exactly ONE of the trigger fields should be set:
    - level_name: Dynamic level from database (e.g., "2d_vwap", "ONL", "5m21EMA")
    - static_price: Fixed price value
    - points_from_entry: Offset from trade entry price
    - condition_name + condition_value: Market condition trigger
    - zone_type: Supply/demand zone entry (e.g., "5pts into demand zone")

    The watch_ticker can differ from the trade ticker, enabling cross-ticker exits
    (e.g., exit MES1 trade when MNQ1 hits VWAP).
    """

    # Which ticker to monitor (can differ from trade ticker)
    watch_ticker: str = Field(..., description="Ticker to monitor for this condition")

    # === Trigger Type (mutually exclusive - set ONE) ===

    # Dynamic level from levels table
    level_name: Optional[str] = Field(
        None, description="Level name from DB (e.g., '2d_vwap', 'ONL', '5m21EMA')"
    )

    # Offset from level (used with level_name)
    level_offset: Optional[float] = Field(
        None,
        description="Points offset from level (e.g., -5 for '5 pts below level', +3 for '3 pts above')",
    )

    # Static price
    static_price: Optional[float] = Field(None, description="Fixed price target")

    # Relative to entry price
    points_from_entry: Optional[float] = Field(
        None, description="Points offset from entry (positive for profit, negative for loss)"
    )

    # Market condition trigger
    condition_name: Optional[str] = Field(
        None, description="Market condition field (e.g., 'momentum_state')"
    )
    condition_value: Optional[str] = Field(
        None, description="Value that triggers exit (e.g., 'bearish')"
    )

    # === Zone-based trigger ===

    zone_type: Optional[Literal["demand", "supply"]] = Field(
        None, description="Type of zone to watch for entry ('demand' or 'supply')"
    )
    zone_entry_points: Optional[float] = Field(
        None,
        description="Points into the zone to trigger (e.g., 5 = trigger when 5pts into the zone)",
    )

    # === Zone Tolerance (for price-based conditions) ===

    zone_above: float = Field(0, ge=0, description="Points above level still considered a match")
    zone_below: float = Field(0, ge=0, description="Points below level still considered a match")

    # === Trigger Timing ===

    trigger_on: Literal["tick", "close"] = Field(
        "tick",
        description="When to evaluate: 'tick' (any price update) or 'close' (candle close only)",
    )

    # === Invalidation Zones ===
    # Skip this condition at trade entry if price is within N points of target

    invalidate_zone_above: Optional[float] = Field(
        None,
        ge=0,
        description="Skip condition if entry price is within N pts ABOVE target level",
    )
    invalidate_zone_below: Optional[float] = Field(
        None,
        ge=0,
        description="Skip condition if entry price is within N pts BELOW target level",
    )


class ExitSettings(BaseModel):
    """
    Exit configuration for a trade or profile.

    Condition-based exits replace the legacy percentage-based system.
    Each condition can reference any ticker and any level type.
    """

    take_profit: Optional[ExitCondition] = Field(
        None, description="Condition that triggers profit-taking exit"
    )
    stop_loss: Optional[ExitCondition] = Field(
        None, description="Condition that triggers stop-loss exit"
    )
    breakeven_trigger: Optional[ExitCondition] = Field(
        None, description="Condition that moves stop to entry price"
    )


class ManagementSettings(BaseModel):
    """Trade management configuration."""

    # === Legacy (deprecated - kept for backward compatibility) ===
    profit_target_pct: Optional[float] = Field(
        None, description="[DEPRECATED] Fixed profit target % - use exit_settings instead"
    )
    stop_loss_pct: float = Field(
        30.0, ge=1, le=100, description="[DEPRECATED] Stop loss % - use exit_settings instead"
    )
    breakeven: BreakevenSettings = Field(
        default_factory=BreakevenSettings,
        description="[DEPRECATED] Use exit_settings.breakeven_trigger instead",
    )
    exit_on_loss_of_ema: ExitOnLossOfEMASettings = Field(
        default_factory=ExitOnLossOfEMASettings,
        description="[DEPRECATED] Use exit_settings with trigger_on='close' instead",
    )

    # === Kept for now (trailing deferred to Phase 2) ===
    trailing: TrailingSettings = Field(default_factory=TrailingSettings)

    # === Direction-specific exit settings ===
    long_exit_settings: Optional[ExitSettings] = Field(
        None,
        description="Exit conditions for bullish/long trades",
    )
    short_exit_settings: Optional[ExitSettings] = Field(
        None,
        description="Exit conditions for bearish/short trades",
    )

    # === Legacy exit_settings (deprecated - use long/short_exit_settings) ===
    exit_settings: Optional[ExitSettings] = Field(
        None,
        description="[DEPRECATED] Use long_exit_settings and short_exit_settings instead",
    )

    # === Other settings ===
    max_open_trades: int = Field(3, ge=1, le=10, description="Maximum concurrent open trades")
    eod_risk_close: EODRiskCloseSettings = Field(default_factory=EODRiskCloseSettings)
    restrictions: list[RestrictionCriterion] = Field(
        default_factory=list,
        description="Auto-trade restrictions - if any condition not met, trade requires approval",
    )


class ProfileSettings(BaseModel):
    """
    Complete profile settings.

    A profile is organized into three logical sections:

    **Position** (what to trade):
    - Ticker, quantity, instrument type, strike selection

    **Entry** (when to enter):
    - Qualification: confidence thresholds, level context, time adjustments
    - Restrictions: price/time conditions that require manual approval if not met

    **Exit** (when to exit):
    - long_exit_settings: Take profit, stop loss, breakeven for bullish trades
    - short_exit_settings: Take profit, stop loss, breakeven for bearish trades

    Note: "Entry" settings are split between qualification and management.restrictions
    in the data model, but presented together in the UI.
    """

    position: PositionSettings = Field(default_factory=PositionSettings)
    qualification: QualificationSettings = Field(default_factory=QualificationSettings)
    management: ManagementSettings = Field(default_factory=ManagementSettings)


# === API Request/Response Models ===


class TradingProfileCreate(BaseModel):
    """Request to create a new trading profile."""

    name: str = Field(
        ..., min_length=1, max_length=100, description="Profile name (must be unique)"
    )
    profile_type: ProfileType = Field(
        "base", description="Profile type: base, long (bullish exits), or short (bearish exits)"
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
    profile_type: ProfileType = "base"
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


class ActiveProfilesResponse(BaseModel):
    """Response for all active profiles."""

    base: Optional[TradingProfileResponse] = None
    long: Optional[TradingProfileResponse] = None
    short: Optional[TradingProfileResponse] = None
