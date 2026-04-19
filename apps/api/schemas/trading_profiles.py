"""
Pydantic models for trading profile endpoints.

This module defines the complete schema for trading profiles, which are the
single source of truth for all trading configuration.
"""

from datetime import datetime
from typing import Any, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# === Position Settings ===


class PositionSettings(BaseModel):
    """
    Position configuration - defines WHAT to trade.

    This is the key configuration that determines:
    - Which ticker/instrument to trade (only MES and MNQ are allowed)
    - Position sizing (quantity)

    Note: instrument_type is derived from ticker via get_instrument_type(),
    not stored in profile.
    """

    ticker: str = Field(..., description="Position ticker to trade (MES or MNQ) - REQUIRED")
    quantity: int = Field(
        ..., ge=1, le=100, description="Number of contracts/shares per trade - REQUIRED"
    )

    @field_validator("ticker")
    @classmethod
    def validate_position_ticker(cls, v: str) -> str:
        """Validate that ticker is an allowed position ticker (MES or MNQ)."""
        from utils.instruments import ALLOWED_POSITION_TICKERS

        normalized = v.rstrip("!")
        if normalized not in ALLOWED_POSITION_TICKERS:
            raise ValueError(
                f"Invalid position ticker: {v}. Must be one of {ALLOWED_POSITION_TICKERS}"
            )
        return normalized  # Return normalized (without !) for consistency


# === Nested Settings Models ===


class TimeWindow(BaseModel):
    """A time window in PT (e.g., '06:30' to '06:46')."""

    enabled: bool = Field(
        True, description="Whether this window is active (disabled windows persist but are ignored)"
    )
    start: str = Field(..., pattern=r"^\d{2}:\d{2}$", description="Start time HH:MM PT (inclusive)")
    end: str = Field(..., pattern=r"^\d{2}:\d{2}$", description="End time HH:MM PT (inclusive)")
    label: Optional[str] = Field(
        None, description="Rationale for this window (shown in UI tooltip)"
    )


class AlertTypeConfig(BaseModel):
    """Configuration for a single alert type."""

    model_config = ConfigDict(extra="ignore")

    enabled: bool = Field(True, description="Whether this alert type is enabled for trading")
    allowed_windows: list[TimeWindow] = Field(
        default_factory=list,
        description="Time windows when this alert type can trade (PT). Empty = all hours.",
    )
    quality_bypass_window_threshold: Optional[int] = Field(
        default=None,
        ge=0,
        le=100,
        description="REV quality score (0-100) above which alerts bypass the allowed_windows "
        "restriction. None = disabled (window always enforced). Only applies to REV alerts.",
    )


# === MAC-specific exit settings ===


class MACTakeProfitTarget(BaseModel):
    """A fixed-point take profit target with a specific quantity."""

    points: float = Field(ge=1, description="Points from entry for this target")
    quantity: int = Field(ge=1, description="Contracts to close at this target")


class MACSMAExit(BaseModel):
    """Exit when price loses the 1m 200 SMA by a threshold.

    For longs: exit when price < SMA - threshold_points.
    For shorts: exit when price > SMA + threshold_points.
    Closes ALL remaining contracts.
    """

    enabled: bool = Field(False, description="Whether SMA exit is enabled")
    period: int = Field(200, ge=50, description="SMA period (1-minute bars)")
    threshold_points: float = Field(
        5.0, ge=0, description="Points beyond SMA before triggering exit"
    )


class MACExitSettings(BaseModel):
    """Bespoke exit settings for MAC trades.

    MAC is a trend-following ON-session strategy — its exits are independent
    of the profile-level exit_settings used by REV/FVGREV.
    """

    stop_loss: Optional["StopLossSettings"] = Field(None, description="Fixed-point stop loss")
    tp1: Optional[MACTakeProfitTarget] = Field(
        None, description="Partial close at fixed points (fires first)"
    )
    tp2: Optional[MACTakeProfitTarget] = Field(
        None, description="Close remaining at fixed points (requires TP1 hit)"
    )
    sma_exit: Optional[MACSMAExit] = Field(None, description="Exit when price loses 1m 200 SMA")


class MACAlertTypeConfig(AlertTypeConfig):
    """Configuration for MAC (Moving Average Cross) alert type.

    Extends AlertTypeConfig with MAC-specific settings:
    - same_dir_policy: controls when same-direction re-entry is allowed
    - exit_settings: bespoke MAC exit config (independent of profile-level exits)
    """

    same_dir_policy: Literal["strict", "tp_continuation", "any_after_exit"] = Field(
        "tp_continuation",
        description="Same-direction re-entry policy. "
        "'strict' = always alternate direction per session. "
        "'tp_continuation' = allow same-dir only if previous trade hit all TPs. "
        "'any_after_exit' = re-enter same dir after any exit.",
    )
    exit_settings: Optional[MACExitSettings] = Field(
        None, description="Bespoke MAC exit settings (independent of profile-level exits)"
    )
    subordinate_to_fvgrev: bool = Field(
        False,
        description="When True, MAC only opens trades when no FVGREV trade is currently open. "
        "Prevents MAC from competing for slots that FVGREV uses more profitably.",
    )


class FVGREVAlertTypeConfig(AlertTypeConfig):
    """Configuration for FVGREV (FVG zone reversal) alert type.

    Extends AlertTypeConfig with FVGREV-specific exit controls:
    - rev_dc_exit_enabled: allow REV direction_change to close FVGREV trades
    - power_dc_exit_enabled: allow PWR/ORB direction_change to close FVGREV trades
    """

    rev_dc_exit_enabled: bool = Field(
        True,
        description="Allow REV direction_change alerts to close opposing FVGREV trades. "
        "When disabled, REV exits only close REV-family trades, not FVGREV.",
    )
    power_dc_exit_enabled: bool = Field(
        False,
        description="Allow PWR/ORB direction_change alerts to close opposing FVGREV trades. "
        "Defaults to False until the FVGREV-interaction backtest in "
        "plans/pwr_orb_keryx_integration.md confirms no P&L degradation. "
        "Keep disabled for FVGREV-only profiles until backtest validates.",
    )
    stale_trade_be: Optional["StaleTradeBESettings"] = Field(
        None,
        description="Move stop to BE if trade stalls. "
        "Research: ON 60min/+35pts nets +$4,331 for FVGREV.",
    )


class BBREVAlertTypeConfig(AlertTypeConfig):
    """Configuration for BBREV (BB %B crossover) alert type.

    Extends AlertTypeConfig with BBREV-specific entry filters:
    - source: alert source name (BBREV)
    - min_overextension: how far past the boundary %B must go before a crossover counts
    - min_penetration: how far through the boundary the crossover must penetrate
    - cooldown_minutes: minimum time between same-direction alerts
    """

    source: str = Field(
        "BBREV_CROSS",
        description="Alert source name.",
    )
    min_overextension: float = Field(
        0.05,
        ge=0,
        le=0.5,
        description="Minimum %B depth past boundary before crossover counts. "
        "0.05 means %B must reach >= 1.05 (short) or <= -0.05 (long). "
        "0 = no overextension filter (accept all crossovers).",
    )
    min_penetration: float = Field(
        0.02,
        ge=0,
        le=0.5,
        description="Minimum penetration through boundary on crossover. "
        "0.02 means %B must reach <= 0.98 (short) or >= 0.02 (long). "
        "0 = no penetration filter.",
    )
    cooldown_minutes: Optional[int] = Field(
        None,
        ge=1,
        le=240,
        description="Minimum minutes between same-direction BBREV alerts. "
        "Reduces clustering noise. None = disabled.",
    )
    stop_initial: float = Field(
        60.0,
        ge=5,
        le=200,
        description="Initial stop loss in points against trade.",
    )
    tighter_trigger: Optional[float] = Field(
        None,
        ge=5,
        le=200,
        description="Move stop to breakeven when profit reaches this many points. None = disabled.",
    )
    tp_points: Optional[float] = Field(
        None,
        ge=10,
        le=500,
        description="Partial close at this many points from entry (1 contract). "
        "Remainder rides to BB %B exit. None = no fixed TP (full exit via BB %B).",
    )
    sma_exit_enabled: bool = Field(
        False,
        description="Exit when price loses the 1m 200 SMA (same logic as MAC SMA exit). "
        "On trend days, this rides the move longer than BB %B boundary exit.",
    )
    stale_trade_be: Optional["StaleTradeBESettings"] = Field(
        None,
        description="Move stop to BE if trade stalls. "
        "Research: RTH 5min/+30pts nets +$7,952 for BBREV.",
    )


class AlertTypesSettings(BaseModel):
    """Which alert types are enabled for trading and their watch tickers.

    Default: Only REV enabled. At least one alert type must be enabled.

    Alert types (field names = lowercase source acronyms):
    - rev (REV, REVM): TradingView reversal alerts
    - mac (MAC): Moving Average Cross alerts (ON session trend-following)
    - fvgrev (FVGREV): FVG zone reversal alerts
    - bbrev (BBREV): BB %B crossover reversal alerts (computed server-side)
    - pwr (PWR): Power move alerts from power-move.pine (v0.21+)
    - vrev (VREV): V-reversal alerts from power-move.pine (alert-only, enabled=False by default)
    - rclm (RCLM): Reclaim alerts from power-move.pine (alert-only, enabled=False by default)
    """

    model_config = ConfigDict(extra="forbid")

    rev: AlertTypeConfig = Field(default_factory=lambda: AlertTypeConfig(enabled=True))
    mac: MACAlertTypeConfig = Field(
        default_factory=lambda: MACAlertTypeConfig(enabled=False),
        description="Moving Average Cross alerts (MAC)",
    )
    fvgrev: FVGREVAlertTypeConfig = Field(
        default_factory=lambda: FVGREVAlertTypeConfig(enabled=False),
        description="FVG zone reversal alerts (FVGREV)",
    )
    bbrev: BBREVAlertTypeConfig = Field(
        default_factory=lambda: BBREVAlertTypeConfig(enabled=False),
        description="BB %B crossover reversal alerts (BBREV)",
    )
    pwr: AlertTypeConfig = Field(
        default_factory=lambda: AlertTypeConfig(enabled=False),
        description="Power move alerts from power-move.pine (PWR path)",
    )
    vrev: AlertTypeConfig = Field(
        default_factory=lambda: AlertTypeConfig(enabled=False),
        description="V-reversal alerts from power-move.pine (alert/TTS only; not a trade entry by default)",
    )
    rclm: AlertTypeConfig = Field(
        default_factory=lambda: AlertTypeConfig(enabled=False),
        description="Reclaim alerts from power-move.pine (alert/TTS only; not a trade entry by default)",
    )

    @model_validator(mode="before")
    @classmethod
    def strip_removed_alert_types(cls, data: Any) -> Any:
        """Silently drop removed alert types from stored JSONB."""
        if isinstance(data, dict):
            for key in ("orb", "hls", "fvgmo", "on_bo"):
                data.pop(key, None)
        return data

    @field_validator(
        "rev",
        "mac",
        "fvgrev",
        "bbrev",
        "pwr",
        "vrev",
        "rclm",
        mode="before",
    )
    @classmethod
    def convert_bool_to_config(
        cls, v: bool | AlertTypeConfig | dict[str, bool | str | None]
    ) -> AlertTypeConfig | dict[str, bool | str | None]:
        """Backward compatibility: convert bool or base AlertTypeConfig to dict.

        Pydantic needs a dict to validate into the correct subclass
        (FVGREVAlertTypeConfig, BBREVAlertTypeConfig, etc.).
        """
        if isinstance(v, bool):
            return {"enabled": v}
        if isinstance(v, AlertTypeConfig) and type(v) is AlertTypeConfig:
            return v.model_dump()
        return v

    @model_validator(mode="after")
    def at_least_one_enabled(self) -> "AlertTypesSettings":
        """Ensure at least one alert type is enabled."""
        enabled_count = sum(
            [
                self.rev.enabled,
                self.mac.enabled,
                self.fvgrev.enabled,
                self.bbrev.enabled,
                self.pwr.enabled,
                self.vrev.enabled,
                self.rclm.enabled,
            ]
        )
        if enabled_count == 0:
            raise ValueError("At least one alert type must be enabled")
        return self


class CrossTickerLevelSettings(BaseModel):
    """Cross-ticker level settings for the level congestion gate."""

    enabled: bool = Field(False, description="Include sibling ticker levels in congestion check")
    ticker: str = Field("", description="Sibling ticker (e.g., MNQ for MES profile)")
    weight: float = Field(
        0.5,
        gt=0,
        le=1.0,
        description="Weight for cross-ticker levels. 1.0 = same as native, "
        "0.5 = need to be twice as close to block.",
    )

    @model_validator(mode="after")
    def validate_cross_ticker(self) -> "CrossTickerLevelSettings":
        """Ensure ticker is set when enabled."""
        if self.enabled and not self.ticker:
            raise ValueError("cross_ticker.ticker is required when cross_ticker is enabled")
        return self


class LevelCongestionGateSettings(BaseModel):
    """Level congestion gate - blocks trades with clustered structural levels ahead."""

    enabled: bool = Field(False, description="Enable level congestion gate (tier-aware)")
    absorption_crosses: int = Field(
        3,
        ge=0,
        description="Number of price crossings to consider a level absorbed (0 = disabled). "
        "When price oscillates around a level repeatedly, it loses significance.",
    )
    congestion_distance: Optional[float] = Field(
        None,
        gt=0,
        description="Max distance (pts) for Tier 1/2 levels to block. Default: 10 (MES), 25 (MNQ).",
    )
    cluster_distance: Optional[float] = Field(
        None,
        gt=0,
        description="Max distance (pts) between Tier 3/4 levels to form a cluster. Default: 5 (MES), 12.5 (MNQ).",
    )
    established_lookback_bars: int = Field(
        6,
        ge=0,
        description="Number of recent 5-min bars to check for price establishment beyond a level "
        "(0 = disabled). If price was never meaningfully on the far side of a level, "
        "it's just resistance/support — not congestion. Default: 6 (30 min).",
    )
    established_distance: Optional[float] = Field(
        None,
        gt=0,
        description="Min pts beyond level for price to count as 'established'. "
        "Default: 10 (MES), 25 (MNQ).",
    )
    cross_ticker: CrossTickerLevelSettings = Field(default_factory=CrossTickerLevelSettings)


class OpposingConvictionGateSettings(BaseModel):
    """Opposing conviction gate - blocks trades when the opposing side's conviction is not weakening."""

    enabled: bool = Field(False, description="Enable opposing conviction gate")
    mode: Literal["fading", "ratio"] = Field(
        "ratio",
        description="Gate algorithm. 'fading': blocks when opposing side's body SMA hasn't declined enough. "
        "'ratio': blocks when opposing avg / trade direction avg exceeds threshold.",
    )
    sma_period: int = Field(10, ge=2, description="SMA period for body size smoothing")
    lookback: int = Field(5, ge=1, description="Bars back to compare for fading mode")
    threshold: float = Field(
        0.5,
        gt=0,
        lt=10,
        description="Mode-dependent threshold. Fading: ratio below which side is 'fading' (e.g. 0.7 = 30%% decline). "
        "Ratio: max opposing/trade_direction ratio to allow trade (e.g. 0.5 = opposing must be < 50%% of trade direction).",
    )
    normalize_by_range: bool = Field(
        True,
        description="Use body/range instead of raw body size. Makes measure volatility-independent.",
    )


class BBPctbTrendGateSettings(BaseModel):
    """BB %B trend gate - blocks FVGREV when %B average is extreme (trending regime)."""

    enabled: bool = Field(False, description="Enable BB %B trend gate (FVGREV only)")
    lookback_bars: int = Field(8, ge=2, le=30, description="5-min BB %B bars to average")
    extreme_threshold: float = Field(
        0.80,
        gt=0.5,
        le=1.0,
        description="Symmetric threshold. Blocks bearish when avg > threshold, "
        "bullish when avg < (1 - threshold).",
    )


class TradeGatesSettings(BaseModel):
    """Collection of toggleable trade gates. All disabled by default.

    Uses extra="ignore" so existing profiles with old gate keys (ranging_market,
    freight_train, choppiness, adx_exhaustion) in JSONB don't break on load —
    those keys are silently dropped.
    """

    model_config = ConfigDict(extra="ignore")

    level_congestion: LevelCongestionGateSettings = Field(
        default_factory=lambda: LevelCongestionGateSettings(enabled=False)
    )
    opposing_conviction: OpposingConvictionGateSettings = Field(
        default_factory=lambda: OpposingConvictionGateSettings(enabled=False)
    )
    bb_pctb_trend: BBPctbTrendGateSettings = Field(
        default_factory=lambda: BBPctbTrendGateSettings(enabled=False)
    )


class QualificationSettings(BaseModel):
    """
    Trade alert qualification configuration.

    Uses toggleable binary gates instead of scoring. Each gate can be
    independently enabled/disabled for backtesting on different market conditions.
    """

    model_config = ConfigDict(extra="forbid")

    # Alert type routing (which tickers/sources trigger trades)
    alert_types: AlertTypesSettings = Field(default_factory=AlertTypesSettings)

    # Toggleable trade gates (all disabled by default)
    gates: TradeGatesSettings = Field(default_factory=TradeGatesSettings)


class KeyLevelSettings(BaseModel):
    """Key level take profit sub-settings within TakeProfitSettings."""

    enabled: bool = False
    max_targets: int = Field(1, ge=1, le=5, description="Max key level targets to resolve")
    distribution: list[int] = Field(
        default=[100],
        description="Percentage distribution per target position (must sum to 100)",
    )
    min_target_spacing: float = Field(
        15.0, ge=5.0, description="Min points between consecutive targets (MES baseline)"
    )

    @model_validator(mode="after")
    def validate_distribution(self) -> "KeyLevelSettings":
        if len(self.distribution) != self.max_targets:
            msg = f"distribution length ({len(self.distribution)}) must equal max_targets ({self.max_targets})"
            raise ValueError(msg)
        if any(v <= 0 for v in self.distribution):
            msg = "all distribution values must be positive"
            raise ValueError(msg)
        if sum(self.distribution) > 100:
            msg = f"distribution must sum to at most 100, got {sum(self.distribution)}"
            raise ValueError(msg)
        return self


class RemainderSettings(BaseModel):
    """Remainder take profit — close contracts at fixed points from entry."""

    enabled: bool = False
    points: float = Field(40.0, ge=1, description="Close remaining at X pts from open")
    quantity: Optional[int] = Field(
        None, ge=1, description="Contracts to close. None = all remaining"
    )


class AtrScaleConfig(BaseModel):
    """ATR-based scaling for stop distances.

    When set on a stop setting, the stop distance is computed as
    `max(floor, factor * session_ATR)` instead of using the fixed point value.
    Session ATR uses 5-min bars scoped to the current session (RTH or ON).
    """

    factor: float = Field(ge=0.5, le=10.0, description="Session ATR multiplier")
    period: int = Field(default=14, ge=5, le=50, description="ATR period (5-min bars)")
    min_bars: int = Field(
        default=6, ge=1, le=30, description="Min bars in session before fallback to prior session"
    )
    floor: Optional[float] = Field(
        default=None, ge=0, description="Minimum stop in points. Defaults to the fixed value."
    )


class TighterStopSettings(BaseModel):
    """Tighter stop — move stop closer when profit threshold reached."""

    enabled: bool = False
    stop_points: float = Field(5.0, ge=0, description="Move stop to X pts against entry")
    trigger_points: float = Field(15.0, ge=1, description="When profit reaches this, tighten stop")
    atr_scale: Optional[AtrScaleConfig] = Field(
        None, description="ATR-based scaling for stop_points. When set, stop_points becomes floor."
    )


class StopLossSettings(BaseModel):
    """Stop loss configuration.

    Profile level: `initial` (points template) + optional `tighter`.
    Trade level: `price` (resolved absolute) + optional `tighter`.
    """

    @model_validator(mode="before")
    @classmethod
    def strip_renamed_fields(cls, data: Any) -> Any:
        if isinstance(data, dict):
            data.pop("breakeven_on_tp", None)
        return data

    initial: Optional[float] = Field(
        None,
        ge=0,
        description="Stop loss in points against the trade (profile config template). "
        "Resolved to absolute `price` at trade creation time.",
    )
    price: Optional[float] = Field(
        None,
        description="Absolute stop loss price. Set at trade creation (resolved from "
        "initial + entry_price) or by manual edit.",
    )
    level: Optional[str] = Field(
        None,
        description="Level/zone name the stop is placed at (e.g., 'D21EMA'). "
        "Set by manual trades or UI edits.",
    )
    tighter: Optional[TighterStopSettings] = Field(
        None, description="Move stop closer when profit threshold reached"
    )
    stop_on_tp_points: Optional[float] = Field(
        0,
        ge=0,
        description="Move stop to this many points against entry when first TP target is hit. "
        "0 = breakeven. None = disabled.",
    )
    atr_scale: Optional[AtrScaleConfig] = Field(
        None, description="ATR-based scaling for initial stop. When set, initial becomes floor."
    )


class TakeProfitSettings(BaseModel):
    """Unified take profit configuration — replaces old breakeven, trailing."""

    min_level_distance_points: float = Field(
        20.0, ge=1, description="Only consider levels at least this far from entry"
    )
    key_level: Optional[KeyLevelSettings] = Field(
        None, description="Partial close at nearest structural key level"
    )
    remainder: Optional[RemainderSettings] = Field(
        None, description="Close remaining contracts at fixed points from entry"
    )
    fallback_pts: Optional[float] = Field(
        100.0,
        description="If no KL target within this distance, use as fixed TP. "
        "Prevents trades from running without any profit target.",
    )


class StaleTradeBESettings(BaseModel):
    """Move stop to breakeven if trade hasn't reached profit threshold within time window.

    Research (2026-04-08): FVGREV ON trades not at +35pts within 60min → move to BE
    nets +$4,331. BBREV RTH trades not at +30pts within 5min → move to BE nets +$7,952.
    Configured per-source on FVGREVAlertTypeConfig and BBREVAlertTypeConfig.
    """

    enabled: bool = Field(False, description="Whether stale-trade BE rule is active")
    minutes: float = Field(60.0, ge=5, description="Minutes after entry before rule activates")
    min_profit_points: float = Field(
        35.0, ge=1, description="If peak P&L hasn't reached this by deadline, move to BE"
    )
    session: Literal["on", "rth", "both"] = Field(
        "both",
        description="Which session to apply: 'on' (overnight only), 'rth' (RTH only), 'both'",
    )


class TimeBasedExitSettings(BaseModel):
    """Time-based early exit — close or tighten based on post-entry behavior.

    Research finding: trades going 10+ pts adverse in the first 5 minutes
    have only 38.5% win rate (vs 67% for clean trades). This provides an
    early warning signal to cut losers faster than the standard stop loss.
    """

    enabled: bool = Field(False, description="Whether time-based exit rules are enabled")
    early_adverse_exit: Optional["EarlyAdverseExitSettings"] = Field(
        None, description="Close trade if adverse excursion exceeds threshold after N minutes"
    )
    stale_trade_be: Optional[StaleTradeBESettings] = Field(
        None,
        description="Move stop to BE if trade stalls. "
        "Configured per-source on alert type configs, stored here on the trade.",
    )


class EarlyAdverseExitSettings(BaseModel):
    """Close trade if it's too far against you after a time window."""

    enabled: bool = Field(True, description="Whether early adverse exit is active")
    minutes: float = Field(5.0, ge=1, le=30, description="Minutes after entry to evaluate")
    adverse_points: float = Field(
        10.0, ge=1, description="Close if trade is this many points adverse after the time window"
    )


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
    ticker: Optional[str] = Field(None, description="Ticker for price restrictions (SPX, MES, MNQ)")
    value: Union[float, str] = Field(
        ..., description="Price value (float) or time string (HH:MM in PT)"
    )


class ExitSettings(BaseModel):
    """
    Exit configuration for a trade or profile.

    Two main exit mechanisms:
    - stop_loss: StopLossSettings → initial stop + optional tighter stop
    - take_profit: TakeProfitSettings → key level TP, remainder TP

    Stop loss convention: Always positive, always means "points against the trade".
    e.g., stop_loss.initial: 10 = exit if trade goes 10 points against you.
    Direction handling is automatic (code flips for shorts).
    """

    # Stop loss (initial + optional tighter stop)
    stop_loss: Optional[StopLossSettings] = Field(
        None,
        description="Stop loss: initial points against trade + optional tighter stop trigger.",
    )

    # Unified take profit (key level + remainder)
    take_profit: Optional[TakeProfitSettings] = Field(
        None,
        description="Unified take profit: key level TP, remainder target.",
    )

    # Time-based exit rules
    time_based: Optional[TimeBasedExitSettings] = Field(
        None, description="Time-based early exit rules (close/tighten based on post-entry behavior)"
    )

    @model_validator(mode="before")
    @classmethod
    def migrate_legacy_exit_settings(cls, data: Any) -> Any:
        """Silently drop old keys from stored JSONB to avoid validation errors."""
        if isinstance(data, dict):
            data.pop("breakeven", None)
            data.pop("trailing", None)
            data.pop("scale_out", None)
            data.pop("ema_exit", None)
            data.pop("use_alert_stop", None)
            data.pop("fvgrev_limit_order", None)
        return data


class ManagementSettings(BaseModel):
    """Trade management configuration."""

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def migrate_legacy_management(cls, data: Any) -> Any:
        """Migrate legacy max_open_trades to max_open_contracts_rth."""
        if isinstance(data, dict) and "max_open_trades" in data:
            if "max_open_contracts_rth" not in data:
                data["max_open_contracts_rth"] = data.pop("max_open_trades")
            else:
                data.pop("max_open_trades")
        return data

    # All exit settings consolidated into single field
    exit_settings: ExitSettings = Field(
        ...,
        description="Exit configuration (stop loss required, others optional) - REQUIRED",
    )

    # Contract limits
    max_open_contracts_rth: int = Field(
        ..., ge=1, le=100, description="Maximum open contracts during RTH - REQUIRED"
    )
    max_open_contracts_overnight: Optional[int] = Field(
        default=None,
        ge=1,
        le=100,
        description="Maximum contracts allowed overnight. "
        "At EOD, excess trades are closed (most profitable kept). None = no limit.",
    )
    last_entry_time_during_rth: Optional[str] = Field(
        default="12:50",
        pattern=r"^\d{2}:\d{2}$",
        description="Block new auto-trades after this time during RTH (HH:MM in PT). "
        "Does not apply during extended hours. None = disabled.",
    )
    restrictions: list[RestrictionCriterion] = Field(
        default_factory=list,
        description="Auto-trade restrictions - if any condition not met, trade requires approval",
    )
    daily_loss_limit: Optional[float] = Field(
        default=None,
        ge=0,
        description="Daily loss limit in dollars. Closes all open trades AND blocks new trades "
        "when combined realized + unrealized P&L exceeds limit. None = disabled.",
    )
    allow_opening_trades_during_extended_hours: bool = Field(
        default=False,
        description="Allow opening new trades outside RTH. Extends futures hours to 14:15 PT / 15:00+ PT "
        "and shows extended hours alerts in UI.",
    )
    close_trades_at_end_of_rth: bool = Field(
        default=True,
        description="Auto-close all open trades 1 minute before market close. "
        "When disabled, trades carry over past RTH.",
    )

    @model_validator(mode="before")
    @classmethod
    def migrate_legacy_fields(cls, data: Any) -> Any:
        """Migrate/strip legacy fields from stored profiles."""
        if isinstance(data, dict):
            # Strip removed fields
            data.pop("eod_risk_close", None)
            data.pop("only_close_rev_on_dir_change", None)
            data.pop("rev_as_exit", None)
            data.pop("rev_as_exit_skip_gates", None)
            data.pop("rev_exit_outside_windows", None)
            # Migrate old allow_extended_hours to new split fields
            if "allow_extended_hours" in data:
                old = data.pop("allow_extended_hours")
                data.setdefault("allow_opening_trades_during_extended_hours", old)
                data.setdefault("close_trades_at_end_of_rth", not old)
            # Migrate last_entry_time → last_entry_time_during_rth
            if "last_entry_time" in data and "last_entry_time_during_rth" not in data:
                data["last_entry_time_during_rth"] = data.pop("last_entry_time")
            elif "last_entry_time" in data:
                data.pop("last_entry_time")
        return data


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

    IMPORTANT: When renaming or restructuring fields in this model (or any nested model
    it references), also update the `path` props on `<Label>` components in
    apps/web/src/views/TradingProfiles.tsx — these display the JSON property path
    as tooltips on the Profiles page.
    """

    model_config = ConfigDict(extra="forbid")

    position: PositionSettings = Field(..., description="Position settings - REQUIRED")
    qualification: QualificationSettings = Field(
        ..., description="Qualification settings - REQUIRED"
    )
    management: ManagementSettings = Field(..., description="Management settings - REQUIRED")

    @model_validator(mode="before")
    @classmethod
    def strip_removed_settings(cls, data: Any) -> Any:
        """Silently drop removed top-level settings from stored JSONB."""
        if isinstance(data, dict):
            data.pop("hls_strategy", None)
        return data

    @model_validator(mode="after")
    def coerce_remainder_quantity(self) -> "ProfileSettings":
        """Coerce remainder.quantity to None when it exceeds position.quantity.

        remainder.quantity is not exposed in the UI and the trade engine
        hardcodes quantity=0 (all remaining), so silently fix rather than reject.
        """
        tp = self.management.exit_settings.take_profit
        if tp and tp.remainder and tp.remainder.quantity is not None:
            if tp.remainder.quantity > self.position.quantity:
                tp.remainder.quantity = None
        return self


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
    settings: dict[str, object]  # JSON-compatible settings dict
    is_active: bool
    is_system: bool
    description: Optional[str]
    created_at: datetime
    updated_at: datetime


class TradingProfileListResponse(BaseModel):
    """List of trading profiles."""

    profiles: list[TradingProfileResponse]
    total: int
