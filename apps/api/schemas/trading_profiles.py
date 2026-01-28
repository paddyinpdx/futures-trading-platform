"""
Pydantic models for trading profile endpoints.

This module defines the complete schema for trading profiles, which are the
single source of truth for all trading configuration.
"""

from datetime import datetime
from typing import Any, Literal, Optional, Union

from pydantic import BaseModel, Field, field_validator, model_validator


# === Position Settings ===


class PositionSettings(BaseModel):
    """
    Position configuration - defines WHAT to trade.

    This is the key configuration that determines:
    - Which ticker/instrument to trade
    - Position sizing (quantity)

    Note: instrument_type is derived from ticker via get_instrument_type(),
    not stored in profile.
    """

    ticker: str = Field(..., description="Ticker to trade (SPY, QQQ, MES1, MNQ1) - REQUIRED")
    quantity: int = Field(
        ..., ge=1, le=100, description="Number of contracts/shares per trade - REQUIRED"
    )


# === Nested Settings Models ===


class AlertTypeConfig(BaseModel):
    """Configuration for a single alert type."""

    enabled: bool = Field(True, description="Whether this alert type is enabled for trading")
    trade_alert_ticker: Optional[str] = Field(
        None,
        description="Ticker to watch for this alert type. None = use position ticker.",
    )


class AlertTypesSettings(BaseModel):
    """Which alert types are enabled for trading and their watch tickers.

    Default: Only reversals enabled. At least one alert type must be enabled.
    """

    reversals: AlertTypeConfig = Field(
        default_factory=lambda: AlertTypeConfig(enabled=True, trade_alert_ticker=None)
    )
    death_cross: AlertTypeConfig = Field(
        default_factory=lambda: AlertTypeConfig(enabled=False, trade_alert_ticker=None)
    )
    golden_cross: AlertTypeConfig = Field(
        default_factory=lambda: AlertTypeConfig(enabled=False, trade_alert_ticker=None)
    )
    orb: AlertTypeConfig = Field(
        default_factory=lambda: AlertTypeConfig(enabled=False, trade_alert_ticker=None)
    )

    @field_validator("reversals", "death_cross", "golden_cross", "orb", mode="before")
    @classmethod
    def convert_bool_to_config(cls, v: Any) -> AlertTypeConfig | dict[str, Any]:
        """Backward compatibility: convert bool to AlertTypeConfig."""
        if isinstance(v, bool):
            return AlertTypeConfig(enabled=v, trade_alert_ticker=None)
        return v  # type: ignore[no-any-return]

    @model_validator(mode="after")
    def at_least_one_enabled(self) -> "AlertTypesSettings":
        """Ensure at least one alert type is enabled."""
        enabled_count = sum(
            [
                self.reversals.enabled,
                self.death_cross.enabled,
                self.golden_cross.enabled,
                self.orb.enabled,
            ]
        )
        if enabled_count == 0:
            raise ValueError("At least one alert type must be enabled")
        return self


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

    min_qualified_trade_alert_score: int = Field(
        ..., ge=0, le=100, description="Minimum qualified score to open trade - REQUIRED"
    )
    alert_types: AlertTypesSettings = Field(default_factory=AlertTypesSettings)
    level_context: LevelContextSettings = Field(default_factory=LevelContextSettings)
    fvg: FVGSettings = Field(default_factory=FVGSettings)
    hard_rejections: HardRejectionsSettings = Field(default_factory=HardRejectionsSettings)
    conditions: ConditionsSettings = Field(default_factory=ConditionsSettings)


class BreakevenSettings(BaseModel):
    """Breakeven stop configuration - move stop to entry when trigger condition met."""

    enabled: bool = True
    trigger_type: Literal["points", "percentage"] = Field(
        "points", description="Type of trigger: 'points' (from entry) or 'percentage' (gain)"
    )
    trigger_value: float = Field(
        10.0, description="Trigger value: points if type=points, percentage if type=percentage"
    )


class TrailingSettings(BaseModel):
    """Trailing stop configuration."""

    enabled: bool = False
    trigger_pct: float = Field(30.0, description="Start trailing after this % profit")
    trail_pct: float = Field(15.0, description="Trail this % behind peak")


class EMAExitSettings(BaseModel):
    """EMA exit configuration - exit when price crosses EMA against position.

    State machine:
    1. Trade opens on RIGHT side of EMA → ema_held=true → monitor for LOSS
    2. Trade opens on WRONG side of EMA → ema_held=false → monitor for RECLAIM
    3. RECLAIM: price crosses to right side → start timer → if held for reclaim_minutes → reclaimed
    4. LOSS: if ema_held and price crosses loss_buffer_points past EMA → exit

    For longs: right side = above EMA, wrong side = below EMA
    For shorts: right side = below EMA, wrong side = above EMA
    """

    enabled: bool = Field(True, description="Whether EMA exit is enabled")
    timeframe: str = Field("5m", description="EMA timeframe (e.g., '5m', '1h')")
    period: int = Field(8, description="EMA period (e.g., 8, 21)")
    reclaim_minutes: int = Field(
        10, description="Minutes price must hold on right side to confirm reclaim"
    )
    loss_buffer_points: float = Field(
        3.0, description="Points past EMA before triggering loss exit (wiggle room)"
    )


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
    # Optional - if None, defaults to trade ticker during monitoring
    watch_ticker: Optional[str] = Field(
        None, description="Ticker to monitor for this condition (defaults to trade ticker)"
    )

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

    # Percentage from entry price
    pct_from_entry: Optional[float] = Field(
        None, description="Percentage offset from entry (positive for profit, negative for loss)"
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

    All exit conditions in one place with 1:1 mapping to UI controls and monitoring functions:
    - stop_loss: ExitCondition → check_stop_loss() - REQUIRED
    - take_profit: ExitCondition → check_take_profit()
    - breakeven: BreakevenSettings → check_breakeven()
    - trailing: TrailingSettings → check_trailing_stop()
    - ema_exit: EMAExitSettings → check_ema_exit()
    """

    # Condition-based exits (price/level targets)
    stop_loss: ExitCondition = Field(
        ..., description="Condition that triggers stop-loss exit - REQUIRED"
    )
    take_profit: Optional[ExitCondition] = Field(
        None, description="Condition that triggers profit-taking exit"
    )

    # Percentage-based exits
    breakeven: Optional[BreakevenSettings] = Field(
        None, description="Move stop to breakeven after reaching trigger % profit"
    )
    trailing: Optional[TrailingSettings] = Field(
        None, description="Trail stop behind peak P&L after trigger % reached"
    )

    # EMA-based exit
    ema_exit: Optional[EMAExitSettings] = Field(
        None, description="Exit when price crosses EMA against position direction"
    )


class ManagementSettings(BaseModel):
    """Trade management configuration."""

    # All exit settings consolidated into single field
    exit_settings: ExitSettings = Field(
        ...,
        description="Exit configuration (stop loss required, others optional) - REQUIRED",
    )

    # Other settings
    max_open_trades: int = Field(
        ..., ge=1, le=10, description="Maximum concurrent open trades - REQUIRED"
    )
    eod_risk_close: EODRiskCloseSettings = Field(
        default_factory=lambda: EODRiskCloseSettings(
            enabled=True, minutes_before_close=1, min_itm_points=5.0
        )
    )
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

    position: PositionSettings = Field(..., description="Position settings - REQUIRED")
    qualification: QualificationSettings = Field(
        ..., description="Qualification settings - REQUIRED"
    )
    management: ManagementSettings = Field(..., description="Management settings - REQUIRED")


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
