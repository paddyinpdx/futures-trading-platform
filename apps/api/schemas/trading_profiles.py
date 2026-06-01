"""
Pydantic models for trading profile endpoints.

This module defines the complete schema for trading profiles, which are the
single source of truth for all trading configuration.
"""

from datetime import datetime
from typing import Any, Literal, Optional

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


class FVGREVAlertTypeConfig(AlertTypeConfig):
    """Configuration for FVGREV (FVG zone reversal) alert type."""

    stale_trade_be: Optional["StaleTradeBESettings"] = Field(
        None,
        description="Move stop to BE if trade stalls. "
        "Research: ON 60min/+35pts nets +$4,331 for FVGREV.",
    )

    @model_validator(mode="before")
    @classmethod
    def strip_removed_fvgrev_fields(cls, data: Any) -> Any:
        """Silently drop removed FVGREV fields from stored JSONB."""
        if isinstance(data, dict):
            data.pop("rev_dc_exit_enabled", None)
            data.pop("power_dc_exit_enabled", None)
        return data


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

    Alert types (field names = lowercase source acronyms):
    - fvgrev (FVGREV): FVG zone reversal alerts

    BBREV (futures BB %B crossover) is no longer a trade-opening pathway —
    BBREV_CROSS alerts are TTS-only now. The `BBREVAlertTypeConfig` schema
    class remains (used by the SPX detector + some tests) but isn't a
    profile-level pathway. Old JSONB profiles carrying a `bbrev` block are
    silently stripped on load.

    Per-source TTS-only handling lives in TTS_ONLY_SOURCES in
    services/data_availability.py.
    """

    model_config = ConfigDict(extra="forbid")

    fvgrev: FVGREVAlertTypeConfig = Field(
        default_factory=lambda: FVGREVAlertTypeConfig(enabled=True),
        description="FVG zone reversal alerts (FVGREV)",
    )

    @model_validator(mode="before")
    @classmethod
    def strip_removed_alert_types(cls, data: Any) -> Any:
        """Silently drop removed alert types from stored JSONB."""
        if isinstance(data, dict):
            for key in (
                "rev",
                "mac",
                "orb",
                "hls",
                "fvgmo",
                "on_bo",
                "vrev",
                "rclm",
                "pin",
                "pwr",
                "uturn",
                "bbrev",
            ):
                data.pop(key, None)
        return data

    @field_validator("fvgrev", mode="before")
    @classmethod
    def convert_bool_to_config(
        cls, v: bool | AlertTypeConfig | dict[str, bool | str | None]
    ) -> AlertTypeConfig | dict[str, bool | str | None]:
        """Backward compatibility: convert bool or base AlertTypeConfig to dict.

        Pydantic needs a dict to validate into the correct subclass
        (FVGREVAlertTypeConfig, etc.).
        """
        if isinstance(v, bool):
            return {"enabled": v}
        if isinstance(v, AlertTypeConfig) and type(v) is AlertTypeConfig:
            return v.model_dump()
        return v

    # NOTE: the "at least one trade-opening pathway enabled" invariant lives
    # on ProfileSettings, not here — HTFMR is a peer pathway outside
    # alert_types and would otherwise be invisible to a local check.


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

    Uses extra="ignore" so existing profiles with old gate keys (opposing_conviction,
    ranging_market, freight_train, choppiness, adx_exhaustion) in JSONB don't
    break on load — those keys are silently dropped.
    """

    model_config = ConfigDict(extra="ignore")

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


# === HTFMR (HTF Mean Reversion) Settings ===
#
# HTFMR fires off two existing 1H alert sources (LRCTAG, HTFPVTSWP). A state
# machine watches live 1m bars after the alert: it arms the setup, waits for
# price to wick the far edge of a synthetic zone wrapped around the alert
# price, and then triggers a counter-trend bracket when price closes back
# through the near edge. Distinct from qualification.alert_types because the
# state machine is alert-time → trigger-time deferred work, not a
# qualification gate.


def _default_htfmr_sides() -> list[Literal["upper", "lower"]]:
    return ["upper", "lower"]


class HTFMRSourceSettings(BaseModel):
    """Per-source HTFMR config (one of: LRCTAG, HTFPVTSWP).

    `tp1_pts` / `tp2_pts` are the HTFMR take-profit targets in entry-relative
    points, fully independent of FVGREV's `take_profit`. The first lot banks at
    tp1 (stop → break-even), the runner rides to tp2. Backtest (MNQ, IS+OOS):
    HTFPVTSWP wants wide targets (150/300), LRCTAG moderate (120/260).

    SL stays anchored to the synthetic zone's far edge (zone-relative, not
    entry-relative), so it carries its own `sl_pad_pts` rather than scaling
    the profile's stop.
    """

    enabled: bool = Field(True, description="Enable this source as an HTFMR origin.")
    sides: list[Literal["upper", "lower"]] = Field(
        default_factory=_default_htfmr_sides,
        description="Which alert sides spawn setups. LRCTAG: ['upper'] only "
        "(lower had no edge); HTFPVTSWP: both.",
    )
    require_slope_with_trend: bool = Field(
        False,
        description="LRCTAG-only: require slope_dir matches trade direction "
        "(upper→bull slope, lower→bear slope). Ignored for HTFPVTSWP.",
    )
    tp1_pts: float = Field(
        120.0,
        ge=10,
        le=600,
        description="HTFMR TP1 distance in points (entry-relative). The first "
        "lot banks here and the stop moves to break-even. Independent of "
        "FVGREV's `take_profit` — HTFMR owns its TP geometry per source.",
    )
    tp2_pts: float = Field(
        240.0,
        ge=10,
        le=600,
        description="HTFMR TP2 (runner) distance in points (entry-relative). "
        "The second lot rides to here. Must be >= tp1_pts.",
    )
    sl_pad_pts: float = Field(
        60.0,
        ge=5,
        le=200,
        description="Stop distance in points past the far edge of the synthetic "
        "zone (absolute SL = far_edge ± sl_pad).",
    )

    @model_validator(mode="after")
    def _validate_tp_order(self) -> "HTFMRSourceSettings":
        if self.tp2_pts < self.tp1_pts:
            raise ValueError(f"tp2_pts ({self.tp2_pts}) must be >= tp1_pts ({self.tp1_pts})")
        return self


class HTFMRZoneSettings(BaseModel):
    """Synthetic-zone geometry shared across sources.

    `width_pts` and `near_offset_pts` define a box wrapped around the alert
    price. The alert price sits `near_offset_pts` inside the near (entry-side)
    edge; the far edge sits `width_pts - near_offset_pts` away on the deep
    side.
    """

    width_pts: float = Field(50.0, ge=10, le=200, description="Total zone width.")
    near_offset_pts: float = Field(
        5.0,
        ge=0,
        le=50,
        description="How far inside the near edge the alert price sits.",
    )

    @model_validator(mode="after")
    def validate_offset_lt_width(self) -> "HTFMRZoneSettings":
        if self.near_offset_pts >= self.width_pts:
            raise ValueError(
                f"near_offset_pts ({self.near_offset_pts}) must be less than "
                f"width_pts ({self.width_pts})"
            )
        return self


class HTFMRSourcesSettings(BaseModel):
    """Container for per-source HTFMR config."""

    model_config = ConfigDict(extra="forbid")

    lrctag: HTFMRSourceSettings = Field(
        default_factory=lambda: HTFMRSourceSettings(
            enabled=True,
            sides=["upper"],
            require_slope_with_trend=True,
            tp1_pts=120.0,
            tp2_pts=260.0,
            sl_pad_pts=60.0,
        ),
        description="LRCTAG (linreg σ-band tag) config. Moderate TP "
        "(120/260) — wide targets hurt LRCTAG's win rate in BT.",
    )
    htfpvtswp: HTFMRSourceSettings = Field(
        default_factory=lambda: HTFMRSourceSettings(
            enabled=True,
            sides=["upper", "lower"],
            require_slope_with_trend=False,
            tp1_pts=150.0,
            tp2_pts=300.0,
            sl_pad_pts=60.0,
        ),
        description="HTFPVTSWP (HTF pivot sweep) config. Wide runner TP "
        "(150/300) — deep reversion that runs far; biggest BT profit source.",
    )


class HTFMRSettings(BaseModel):
    """HTF Mean Reversion subsystem configuration.

    Default disabled (master toggle off). Per-source toggles let one origin
    run while the other is paused. See `plans/htfmr-implementation.md`.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(False, description="Master toggle for HTFMR.")
    sources: HTFMRSourcesSettings = Field(default_factory=HTFMRSourcesSettings)
    zone: HTFMRZoneSettings = Field(default_factory=HTFMRZoneSettings)
    window_hr: float = Field(
        24.0,
        ge=1,
        le=72,
        description="Drop pending setup if neither tag nor trigger fires within "
        "this many hours of the alert.",
    )
    fvg_overlap_lookback_hr: float = Field(
        2.0,
        ge=0,
        le=12,
        description="Skip setup registration if a same-direction FVGREV alert "
        "fired in the trailing N hours.",
    )
    source_dedup_window_min: float = Field(
        180.0,
        ge=0,
        le=720,
        description="At trigger time, skip if a same-direction HTFMR trade was "
        "opened in the last N minutes (opened_at).",
    )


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


class FixedTwoTpSettings(BaseModel):
    """Two fixed-point take-profit targets with explicit per-leg quantity.

    Mutually exclusive with key_level scanning. When enabled, key_level is
    ignored and targets are placed at exactly entry ± tp1_pts and entry ± tp2_pts.

    Defaults (100/100, qty 1+1) reflect the FVGREV BT peak across the
    2025-11 → 2026-05 IS + OOS windows: +11.7% IS / +25.3% OOS vs KL TP.
    Both targets at the same distance is intentional — sweep across TP1
    showed monotone improvement up to 100, sharp decline past it, and
    TP2 > 100 hurt at every TP1 setting. Equivalent to a single +100pt TP
    on the whole position, wrapped to satisfy the 2-target bracket invariant.
    """

    enabled: bool = Field(False, description="Enable fixed-twotp targets")
    tp1_pts: float = Field(100.0, gt=0, description="TP1 distance from entry in pts")
    tp1_qty: int = Field(1, ge=1, description="TP1 contracts")
    tp2_pts: float = Field(100.0, gt=0, description="TP2 distance from entry in pts")
    tp2_qty: int = Field(1, ge=1, description="TP2 contracts")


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
    fixed_twotp: Optional[FixedTwoTpSettings] = Field(
        None,
        description="Fixed two-target TP mode (mutually exclusive with key_level).",
    )

    @model_validator(mode="after")
    def validate_mutually_exclusive_kl_twotp(self) -> "TakeProfitSettings":
        if (
            self.fixed_twotp
            and self.fixed_twotp.enabled
            and self.key_level
            and self.key_level.enabled
        ):
            raise ValueError("key_level and fixed_twotp cannot both be enabled")
        return self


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

    close_opposite_dir_trades_before_opening: bool = Field(
        True,
        description="Before opening a new trade, close opposing-direction trades "
        "on the same ticker from any trade-opening family (FVGREV + HTFMR), not "
        "just the new trade's own source family. Prevents holding a simultaneous "
        "long and short on one ticker (meaningless on a netting futures account). "
        "When false, only same-family opposing trades are closed.",
    )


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
    approval_window: Optional[TimeWindow] = Field(
        default=None,
        description=(
            "PT window during which qualified trade alerts produce pending_approval "
            "trades that the operator must approve before submission to IBKR. "
            "Outside the window, behavior is unchanged. Live-only — ignored in backtests."
        ),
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
    extended_hours_start: Literal["post_1300", "post_1500"] = Field(
        default="post_1300",
        description=(
            "When extended-hours opening is enabled, choose when ext-hours entries become "
            "active. 'post_1300' = current behavior (allow 13:00-14:15 pre-ON window + "
            "overnight). 'post_1500' = skip 13:00-15:00, allow only the ON session "
            "(15:00 PT onward). Ignored when allow_opening_trades_during_extended_hours "
            "is False."
        ),
    )
    close_trades_before_on_session: bool = Field(
        default=True,
        description="Manage open trades into the pre-ON window: from 13:00 PT, "
        "best-effort move in-profit trades' stops to break-even; at 14:15 PT "
        "force-close anything still open so the account is flat before the CME "
        "maintenance window and the ON session. When disabled, trades carry over.",
    )
    go_flat_friday: bool = Field(
        default=True,
        description="Force-close any trades still open at 13:55 PT on Friday "
        "so nothing carries over the weekend. Runs independently of "
        "close_trades_before_on_session. When disabled, trades can carry "
        "through the weekend.",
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
            data.pop("restrictions", None)
            # Migrate close_trades_at_end_of_rth → close_trades_before_on_session
            # (runs before the older allow_extended_hours shim so the more-recent
            # explicit key wins if both somehow coexist).
            if (
                "close_trades_at_end_of_rth" in data
                and "close_trades_before_on_session" not in data
            ):
                data["close_trades_before_on_session"] = data.pop("close_trades_at_end_of_rth")
            else:
                data.pop("close_trades_at_end_of_rth", None)
            # Migrate old allow_extended_hours to new split fields
            if "allow_extended_hours" in data:
                old = data.pop("allow_extended_hours")
                data.setdefault("allow_opening_trades_during_extended_hours", old)
                data.setdefault("close_trades_before_on_session", not old)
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

    **Exit** (when to exit):
    - long_exit_settings: Take profit, stop loss, breakeven for bullish trades
    - short_exit_settings: Take profit, stop loss, breakeven for bearish trades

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
    htfmr: HTFMRSettings = Field(
        default_factory=HTFMRSettings,
        description="HTF Mean Reversion subsystem (default disabled).",
    )

    @model_validator(mode="before")
    @classmethod
    def strip_removed_settings(cls, data: Any) -> Any:
        """Silently drop removed top-level settings from stored JSONB."""
        if isinstance(data, dict):
            data.pop("hls_strategy", None)
        return data

    @model_validator(mode="after")
    def at_least_one_pathway_enabled(self) -> "ProfileSettings":
        """At least one trade-opening pathway must be enabled.

        Pathways: FVGREV (under qualification.alert_types) or HTFMR
        (peer-level, opens trades from LRCTAG / HTFPVTSWP origin alerts).
        """
        if not self.qualification.alert_types.fvgrev.enabled and not self.htfmr.enabled:
            raise ValueError(
                "At least one trade-opening pathway must be enabled "
                "(qualification.alert_types.fvgrev or htfmr)"
            )
        return self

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
