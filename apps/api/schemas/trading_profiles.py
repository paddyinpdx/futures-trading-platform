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


DirectionPolicy = Literal["auto", "approval", "block"]


class DirectionalBias(BaseModel):
    """Live-only per-direction trading policy.

    A tactical control the operator flips on when they have a directional read:
    the favored direction keeps trading automatically while the counter
    direction is either held for approval or blocked outright. Ignored in
    backtests (like approval_window) — it is not a strategy parameter.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(
        False, description="Master switch; off = both directions trade automatically"
    )
    long: DirectionPolicy = Field(
        "auto", description="Policy for long (bullish) trade alerts: auto / approval / block"
    )
    short: DirectionPolicy = Field(
        "auto", description="Policy for short (bearish) trade alerts: auto / approval / block"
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
    """Configuration for FVGREV (FVG zone reversal) alert type.

    Carries its own `exit_settings` — TP/stop/stale all FVGREV-specific and
    independent of the other trade-opening sources. `stale_trade_be` lives in
    `exit_settings.time_based` (default ON for FVGREV: 60min/+35pts/ON session,
    research nets +$4,331)."""

    exit_settings: "ExitSettings" = Field(
        default_factory=lambda: ExitSettings(
            stop_loss=StopLossSettings(initial=50.0),
            take_profit=TakeProfitSettings(fixed_twotp=FixedTwoTpSettings(enabled=True)),
            time_based=TimeBasedExitSettings(
                enabled=True,
                stale_trade_be=StaleTradeBESettings(
                    enabled=True, minutes=60.0, min_profit_points=35.0, session="on"
                ),
            ),
        ),
        description="FVGREV's own exit settings (TP/stop/stale).",
    )
    # Direction-change close row: which opposing sources an opening FVGREV may
    # close (own FVGREV always closes — hardcoded). Defaults: closes neither HTF
    # source (FVGREV is lowest precedence; it yields to both).
    closes_lrctag: bool = Field(False, description="FVGREV may close opposing LRCTAG trades.")
    closes_htfpvtswp: bool = Field(False, description="FVGREV may close opposing HTFPVTSWP trades.")
    closes_ematag: bool = Field(False, description="FVGREV may close opposing EMATAG trades.")

    @model_validator(mode="before")
    @classmethod
    def strip_removed_fvgrev_fields(cls, data: Any) -> Any:
        """Silently drop removed FVGREV fields from stored JSONB."""
        if isinstance(data, dict):
            data.pop("rev_dc_exit_enabled", None)
            data.pop("power_dc_exit_enabled", None)
            data.pop("stale_trade_be", None)  # moved into exit_settings.time_based
        return data


class FVGCBOAlertTypeConfig(AlertTypeConfig):
    """Configuration for FVGCBO (FVG compression-breakout) alert type.

    A peer of FVGREV under qualification.alert_types — a continuation/momentum
    entry (the coil breaks the b1 midpoint trend-side of the 8 EMA, with a zone
    behind it), distinct from FVGREV's mean-reversion. Carries its own
    `exit_settings`. Default OFF — flip on after forward-testing.

    Direction-change: FVGCBO + FVGREV are ONE single-directional FVG book —
    each always closes the other's opposing trades (hardcoded in
    `_dir_change_filter.py`, not a flag). FVGCBO mirrors FVGREV's HTF-yield row
    exactly, so it carries no `closes_*` flags of its own.
    """

    exit_settings: "ExitSettings" = Field(
        default_factory=lambda: ExitSettings(
            stop_loss=StopLossSettings(initial=50.0),
            take_profit=TakeProfitSettings(fixed_twotp=FixedTwoTpSettings(enabled=True)),
        ),
        description="FVGCBO's own exit settings (TP/stop/stale).",
    )

    @model_validator(mode="before")
    @classmethod
    def strip_removed_fvgcbo_fields(cls, data: Any) -> Any:
        """Reserved strip hook for future FVGCBO field removals (parity with
        FVGREV). No removed keys yet."""
        return data


class EMATagRegimeGateSettings(BaseModel):
    """Higher-TF regime gate for EMATAG entries.

    EMATAG (trend-continuation) bleeds in chop and pays off in sustained trends.
    A coarse HTF regime filter — the slope of a slow MA on a high timeframe —
    separates the two: when the HTF MA is ~flat the market is ranging (skip
    EMATAG, FVG owns it); when it's sloping the market is trending (run EMATAG).

    Backtest-validated axis (2026-06-13): the 4H 200-SMA slope over a 48h (12-bar)
    lookback. Gating EMATAG ON only when |slope| ≥ ~30–90 pts beat the always-on
    combined book by ~+1,400–1,900 pt across a wide threshold band (daily ADX and
    1H-200 did NOT separate — the 4H/slow-lookback axis is the one that works).
    Design: plans/native-ema-tag-trend-continuation.md."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(
        False, description="Gate EMATAG entries on the higher-TF regime (off = always-on)."
    )
    sma_timeframe: str = Field("4h", description="Timeframe of the regime MA (e.g. '4h').")
    sma_period: int = Field(200, ge=2, description="Period of the regime SMA.")
    slope_lookback_bars: int = Field(
        12, ge=1, description="Bars over which the regime-SMA slope is measured (12×4h = 48h)."
    )
    min_slope_pts: float = Field(
        60.0,
        ge=0,
        description="Min |regime-SMA slope over the lookback| to ALLOW an EMATAG entry. "
        "Below this the HTF is too flat (ranging) → skip the entry. Engine-validated "
        "optimum ≈60 (knee of a flat 50–80 plateau; full window +1,325 pt over always-on).",
    )


class EMATagAlertConfig(AlertTypeConfig):
    """Configuration for EMATAG (5m EMA-tag trend-continuation) — a NATIVE source
    detected off the Keryx price stream (no TradingView indicator).

    Enter WITH the trend when price tags the 5m 21 EMA (or the 8 EMA on steep
    slopes) in a hard trend; full size at the first tag (no pyramiding). Companion
    exit: 8/21-EMA cross or EOD, with a WIDE backstop SL and NO fixed TP. The
    detection dials below are the validated sniff defaults. Default OFF —
    forward-test first. Design: plans/native-ema-tag-trend-continuation.md."""

    # RTH-only by default (the validated sniff window). The detector fires 24h;
    # this allowed_windows gate (applied by the qualifier) restricts entries.
    allowed_windows: list[TimeWindow] = Field(
        default_factory=lambda: [TimeWindow(start="06:30", end="13:00", label="RTH")],
        description="EMATAG entry windows (PT). Default RTH 06:30–13:00.",
    )

    # Detection dials (validated defaults from the sniff).
    slope_pts: float = Field(
        50.0,
        ge=0,
        description="Min |5m 21-EMA slope| over the lookback to call the trend hard. "
        "Engine-validated 50 (cut the Apr/May ranging bleed vs the original 35).",
    )
    slope_lookback_bars: int = Field(
        6, ge=1, description="5m bars for the 21-EMA slope (6 = 30 min)."
    )
    tag_dist: float = Field(
        20.0, ge=0, description="A tag = price within this many pts of the tagged EMA."
    )
    ema8_slope_tol: float = Field(
        10.0, ge=0, description="Max pts the 8 EMA may slope against the trend (flatness gate)."
    )
    steep_slope_pts: float = Field(
        80.0,
        ge=0,
        description="When |21-slope| >= this, tag the 8 EMA instead of the 21 (0 = off).",
    )
    cooldown_min: float = Field(
        60.0, ge=0, description="Min minutes between EMATAG entries (one position at a time)."
    )
    regime_gate: EMATagRegimeGateSettings = Field(
        default_factory=EMATagRegimeGateSettings,
        description="Higher-TF regime gate (4H-200-SMA slope) — skip EMATAG in flat/ranging regimes.",
    )

    exit_settings: "ExitSettings" = Field(
        default_factory=lambda: ExitSettings(
            stop_loss=StopLossSettings(initial=150.0),  # wide catastrophe backstop
            take_profit=None,  # no fixed TP — ride the trend to the cross
            ema_cross=EmaCrossExitSettings(enabled=True),
        ),
        description="EMATAG exits: wide backstop SL + 8/21-cross, no fixed TP.",
    )

    # Direction-change close row: independent book to start (closes nothing /
    # closed by nothing). Every flag is backtest-sweepable.
    closes_fvgrev: bool = Field(False, description="EMATAG may close opposing FVGREV trades.")
    closes_fvgcbo: bool = Field(False, description="EMATAG may close opposing FVGCBO trades.")
    closes_lrctag: bool = Field(False, description="EMATAG may close opposing LRCTAG trades.")
    closes_htfpvtswp: bool = Field(False, description="EMATAG may close opposing HTFPVTSWP trades.")

    @model_validator(mode="before")
    @classmethod
    def strip_removed_ematag_fields(cls, data: Any) -> Any:
        """Reserved strip hook for future EMATAG field removals (parity w/ FVGREV)."""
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
    fvgcbo: FVGCBOAlertTypeConfig = Field(
        default_factory=lambda: FVGCBOAlertTypeConfig(enabled=False),
        description="FVG compression-breakout continuation alerts (FVGCBO). "
        "Default off — forward-test before enabling.",
    )
    lrctag: "LRCTAGAlertConfig" = Field(
        default_factory=lambda: _lrctag_default(),
        description="LRCTAG (linreg σ-band) HTF mean-reversion alerts.",
    )
    htfpvtswp: "HTFPVTSWPAlertConfig" = Field(
        default_factory=lambda: _htfpvtswp_default(),
        description="HTFPVTSWP (HTF pivot sweep) HTF mean-reversion alerts.",
    )
    ematag: EMATagAlertConfig = Field(
        default_factory=lambda: EMATagAlertConfig(enabled=False),
        description="EMATAG (5m EMA-tag trend-continuation) native source. "
        "Default off — forward-test before enabling.",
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

    @field_validator("fvgrev", "fvgcbo", mode="before")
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

    def exit_settings_for_source(self, source: str | None) -> "ExitSettings | None":
        """The per-source exit_settings for a trade-opening source, or None for
        an unknown/manual source. Each trade-opening source owns its exits;
        this is the single resolver both the trade service and the alert
        subscriber call (no per-source branch duplicated across call sites)."""
        by_source: dict[str, ExitSettings] = {
            "FVGREV": self.fvgrev.exit_settings,
            "FVGCBO": self.fvgcbo.exit_settings,
            "LRCTAG": self.lrctag.exit_settings,
            "HTFPVTSWP": self.htfpvtswp.exit_settings,
            "EMATAG": self.ematag.exit_settings,
        }
        return by_source.get((source or "").upper())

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


class TrendFilterGateSettings(BaseModel):
    """HTF trend filter — blocks FVGREV reversals that fight the higher-TF trend.

    Trend = current price vs a higher-TF moving average computed on rollover-adjusted
    CONTINUOUS prices. UP blocks bearish (supply-zone SHORT); DOWN blocks bullish
    (demand-zone LONG); chop (|price − MA| ≤ chop_band) stands aside (blocks both).
    chop_band=0 ⇒ binary (no stand-aside). Keep timeframe ≥5m for BT/live parity.
    """

    enabled: bool = Field(False, description="Enable HTF trend filter (FVGREV only)")
    timeframe: str = Field(
        "1h", description="HTF for the trend MA (e.g. 15m/30m/1h/2h/4h). Keep ≥5m for parity."
    )
    ma_period: int = Field(50, ge=2, le=400, description="MA period in HTF bars")
    ma_type: Literal["ema", "sma"] = Field("ema", description="Moving-average type")
    chop_band: float = Field(
        0.0,
        ge=0.0,
        description="Stand-aside band (points): block BOTH directions when "
        "|reference − MA| ≤ chop_band. 0 = binary (no stand-aside).",
    )
    signal: Literal["price", "bar_close", "slope"] = Field(
        "price",
        description="What is compared to the MA to read the trend. 'price' (v1) = the "
        "FVGREV trigger price (the reversal extreme) vs MA — noisy at the wick. "
        "'bar_close' (v2a) = the last CLOSED HTF-bar close vs MA — a settled price. "
        "'slope' (v2b) = MA now vs MA slope_lookback bars ago (rising = uptrend) — "
        "direction independent of where price spiked.",
    )
    slope_lookback: int = Field(
        1, ge=1, le=20, description="HTF bars back for the slope signal (signal='slope' only)."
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
    trend_filter: TrendFilterGateSettings = Field(
        default_factory=lambda: TrendFilterGateSettings(enabled=False)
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


def _both_directions() -> list[Literal["bullish", "bearish"]]:
    return ["bullish", "bearish"]


class HTFMeanReversionAlertConfig(AlertTypeConfig):
    """Per-source config for an HTF mean-reversion trade-opening source
    (LRCTAG or HTFPVTSWP).

    The reversal is confirmed in-Pine — the indicator emits a `rev` payload
    once its EMA-2/2 reversal confirms — so Keryx keeps only the DB-bound
    entry gates (FVG-overlap, source-dedup) plus this source's own exit
    settings. `lrctag` and `htfpvtswp` are independent instances of this class:
    same field shape, separate values, separately backtest-sweepable. Nothing
    is shared at the instance level.

    Default OFF — enable per source after forward-testing the indicator.
    Exit TP geometry rides `exit_settings.take_profit.fixed_twotp`; the stop is
    an ordinary `exit_settings.stop_loss` (the old far-edge-anchored `sl_pad`
    is gone — the far edge was Keryx-side synthetic-zone bookkeeping that now
    lives entirely in Pine as the pre-confirmation invalidation boundary).
    """

    enabled: bool = Field(False, description="Enable this HTF reversion source for trading.")
    enabled_directions: list[Literal["bullish", "bearish"]] = Field(
        default_factory=_both_directions,
        description="Which reversal directions this source may open. Default both. "
        "Use to exploit the HTF directional skew (e.g. bear-only when bull "
        "reversals are near-dead-weight). Empty list disables both directions.",
    )
    fvg_overlap_lookback_hr: float = Field(
        2.0,
        ge=0,
        le=12,
        description="Skip a confirmed reversal if a same-direction FVGREV alert "
        "fired in the trailing N hours (0 = gate off).",
    )
    source_dedup_window_min: float = Field(
        180.0,
        ge=0,
        le=720,
        description="Skip a confirmed reversal if a same-direction LRCTAG/HTFPVTSWP "
        "trade opened in the last N minutes (0 = gate off).",
    )
    exit_settings: "ExitSettings" = Field(
        default_factory=lambda: ExitSettings(),
        description="This source's own exit settings (TP/stop/stale), independent "
        "of the other sources.",
    )


class LRCTAGAlertConfig(HTFMeanReversionAlertConfig):
    """LRCTAG (linreg σ-band) HTF mean-reversion source config.

    Direction-change close row: an opening LRCTAG closes both other sources'
    opposing trades by default (highest signal-quality precedence)."""

    closes_fvgrev: bool = Field(True, description="LRCTAG may close opposing FVGREV trades.")
    closes_htfpvtswp: bool = Field(True, description="LRCTAG may close opposing HTFPVTSWP trades.")


class HTFPVTSWPAlertConfig(HTFMeanReversionAlertConfig):
    """HTFPVTSWP (HTF pivot sweep) HTF mean-reversion source config.

    Direction-change close row: an opening HTFPVTSWP closes opposing FVGREV but
    yields to LRCTAG (mid precedence) by default."""

    closes_fvgrev: bool = Field(True, description="HTFPVTSWP may close opposing FVGREV trades.")
    closes_lrctag: bool = Field(False, description="HTFPVTSWP may close opposing LRCTAG trades.")


def _lrctag_default() -> "LRCTAGAlertConfig":
    return LRCTAGAlertConfig(
        exit_settings=ExitSettings(
            stop_loss=StopLossSettings(initial=80.0),
            take_profit=TakeProfitSettings(
                fixed_twotp=FixedTwoTpSettings(enabled=True, tp1_pts=120.0, tp2_pts=260.0)
            ),
        )
    )


def _htfpvtswp_default() -> "HTFPVTSWPAlertConfig":
    return HTFPVTSWPAlertConfig(
        exit_settings=ExitSettings(
            stop_loss=StopLossSettings(initial=80.0),
            take_profit=TakeProfitSettings(
                fixed_twotp=FixedTwoTpSettings(enabled=True, tp1_pts=150.0, tp2_pts=300.0)
            ),
        )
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
    stop_points: float = Field(
        5.0,
        description="Where to move the stop when profit reaches trigger_points, in points "
        "from entry. SIGNED: + = stop sits in profit (e.g. +40 → entry+40 for a long), "
        "0 = breakeven, - = stop still in loss (e.g. -40 → entry-40). Mutually exclusive "
        "with atr_scale (ATR-scaled stops are against-entry distances, always >= 0).",
    )
    trigger_points: float = Field(15.0, ge=1, description="When profit reaches this, tighten stop")
    atr_scale: Optional[AtrScaleConfig] = Field(
        None, description="ATR-based scaling for stop_points. When set, stop_points becomes floor."
    )

    @model_validator(mode="after")
    def _atr_scale_requires_nonneg_stop(self) -> "TighterStopSettings":
        if self.atr_scale is not None and self.stop_points < 0:
            raise ValueError(
                "tighter.stop_points must be >= 0 when atr_scale is set "
                "(ATR-scaled stop is an against-entry distance, not a profit lock)"
            )
        return self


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
        description="Where to move the stop when the first TP target fills, in points from "
        "entry. SIGNED, same convention as tighter.stop_points: + = stop in profit, "
        "0 = breakeven, - = stop in loss. None = disabled.",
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


class EmaCrossExitSettings(BaseModel):
    """8/21-EMA-cross trend-death exit (EMATAG companion model).

    Close the whole position when the 5m fast EMA is on the FAR side of the slow
    EMA against the trade by at least `min_separation_pts` (a confirmed cross, not
    a graze), evaluated on 5m bar closes. Paired with a wide backstop SL and no
    fixed TP — it is the primary exit, capturing the trend to its death or EOD."""

    enabled: bool = Field(False, description="Enable the 8/21-EMA-cross exit.")
    ema_fast: int = Field(8, ge=1, description="Fast EMA period.")
    ema_slow: int = Field(21, ge=2, description="Slow EMA period.")
    timeframe: str = Field("5m", description="Bar timeframe for the EMAs.")
    min_separation_pts: float = Field(
        20.0,
        ge=0,
        description="Min pts the fast EMA must be past the slow to confirm the cross.",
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

    # 8/21-EMA-cross trend-death exit (EMATAG)
    ema_cross: Optional[EmaCrossExitSettings] = Field(
        None, description="8/21-EMA-cross trend-death exit (EMATAG companion model)."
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
    directional_bias: Optional[DirectionalBias] = Field(
        default=None,
        description=(
            "Live-only per-direction policy (auto / approval / block per side). "
            "block → trade skipped (counter_bias) with a TTS + push heads-up; "
            "approval → pending_approval. Ignored in backtests."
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
    disallow_gated_trade_alerts: bool = Field(
        default=True,
        description=(
            "Backtest-only: skip trade alerts the indicator flagged as gated "
            "(metadata.gated) instead of opening them. Mirrors live, where a gated "
            "alert requires operator approval before it can open. Set False to open "
            "gated alerts so their quality can be measured (gated-vs-ungated A/B). "
            "Ignored in live trading — there, gated alerts always route to "
            "approval-required regardless of this flag."
        ),
    )

    @model_validator(mode="before")
    @classmethod
    def migrate_legacy_fields(cls, data: Any) -> Any:
        """Migrate/strip legacy fields from stored profiles."""
        if isinstance(data, dict):
            # Strip removed fields
            data.pop("exit_settings", None)  # exits are now per-source under alert_types
            data.pop("eod_risk_close", None)
            data.pop("only_close_rev_on_dir_change", None)
            data.pop("rev_as_exit", None)
            data.pop("rev_as_exit_skip_gates", None)
            data.pop("rev_exit_outside_windows", None)
            data.pop("restrictions", None)
            # Direction-change closure is now the per-source close-matrix
            # (alert_types.<src>.closes_*); the old global toggles are gone.
            data.pop("close_opposite_dir_trades_before_opening", None)
            data.pop("cross_family_close", None)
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

    @model_validator(mode="before")
    @classmethod
    def strip_removed_settings(cls, data: Any) -> Any:
        """Silently drop removed top-level settings from stored JSONB."""
        if isinstance(data, dict):
            data.pop("hls_strategy", None)
            data.pop("htfmr", None)  # HTFMR subsystem dissolved into per-source alert_types
        return data

    @model_validator(mode="after")
    def at_least_one_pathway_enabled(self) -> "ProfileSettings":
        """At least one trade-opening source must be enabled.

        The trade-opening sources are peers under qualification.alert_types:
        fvgrev, fvgcbo, lrctag, htfpvtswp.
        """
        alert_types = self.qualification.alert_types
        if not (
            alert_types.fvgrev.enabled
            or alert_types.fvgcbo.enabled
            or alert_types.lrctag.enabled
            or alert_types.htfpvtswp.enabled
            or alert_types.ematag.enabled
        ):
            raise ValueError(
                "At least one trade-opening source must be enabled "
                "(qualification.alert_types.fvgrev / .fvgcbo / .lrctag / .htfpvtswp / .ematag)"
            )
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
