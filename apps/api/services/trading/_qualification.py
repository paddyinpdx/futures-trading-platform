"""
Trade Alert Qualification - Private module for trade alert qualification

DO NOT IMPORT DIRECTLY - use TradeService public API instead.

Processes trade alerts through toggleable binary gates, then operational gates.
No scoring pipeline — just: did the indicator see a pattern? Are any gates blocking?
"""

from dataclasses import dataclass, field
from datetime import datetime, time, tzinfo
from typing import Callable, Mapping, Optional, Union, cast

from constants.market import PT_TZ
from utils.instruments import is_market_hours_for_ticker

from domain.types import (
    FVGZoneDict,
    LevelEntryDict,
    LevelLookupDict,
    MarketConditionsDict,
    NearestLevelDict,
    OpposingZoneWallGateConfigDict,
    ParsedTradeAlertDict,
    QualificationConfigDict,
    QualificationTraceDict,
    TradeGatesConfigDict,
)
from utils.trace_builder import QualificationTrace

# Type alias for levels dict (can be simple prices or rich level entries)
# Uses Mapping for covariance - callers can pass dict[str, LevelLookupDict] etc.
LevelsDict = Mapping[str, Union[float, LevelEntryDict, LevelLookupDict]]

# Zone Health constants (used by opposing zone wall gate)
ZONE_HEALTH_DEPTH_BASELINE = 5.0  # Zone depth (pts) that gives 100 HP
ZONE_HEALTH_BAR_INTERVAL_SECONDS = 300  # 5-minute bars


def _format_time_pt(dt: datetime) -> str:
    """Format datetime as 'HH:MM PT' for display."""
    pt_time = dt.astimezone(PT_TZ)
    return pt_time.strftime("%H:%M PT")


def _normalize_zone_direction(direction: str) -> str:
    """Normalize zone direction to canonical 'demand' or 'supply'."""
    d = direction.lower()
    if d in ("demand", "bullish"):
        return "demand"
    if d in ("supply", "bearish"):
        return "supply"
    return d


def _resample_to_5m_closes(
    prices: list[tuple[datetime, float]],
    up_to: datetime,
) -> list[tuple[datetime, float]]:
    """
    Resample 5-second price series to 5-minute bar closes.

    Groups prices by 5-minute floor, takes the last price in each bucket.
    Only includes bars that complete before up_to.

    Args:
        prices: Time-ordered price series [(timestamp, price), ...]
        up_to: Only include bars before this time

    Returns:
        List of (bar_end_timestamp, close_price) tuples
    """
    if not prices:
        return []

    buckets: dict[datetime, tuple[datetime, float]] = {}
    interval = ZONE_HEALTH_BAR_INTERVAL_SECONDS

    for ts, price in prices:
        if ts >= up_to:
            break
        # Floor to 5-minute boundary
        epoch = int(ts.timestamp())
        bucket_epoch = epoch - (epoch % interval)
        bucket_key = datetime.fromtimestamp(bucket_epoch, tz=ts.tzinfo)
        # Always keep the latest price in each bucket
        buckets[bucket_key] = (ts, price)

    return [(ts, price) for _, (ts, price) in sorted(buckets.items())]


def _calculate_zone_health(
    zone_top: float,
    zone_bottom: float,
    zone_created_at: datetime,
    bar_closes: list[tuple[datetime, float]],
) -> tuple[float, int]:
    """
    Calculate zone health ratio (0.0-1.0) based on 5m bar damage.

    Starting HP is proportional to zone depth. Each 5m bar close inside
    the zone deals damage proportional to penetration depth.

    Args:
        zone_top: Zone upper boundary
        zone_bottom: Zone lower boundary
        zone_created_at: When zone was created
        bar_closes: 5-minute bar closes [(timestamp, close_price), ...]

    Returns:
        Tuple of (health_ratio, damage_bar_count)
    """
    zone_depth = zone_top - zone_bottom
    if zone_depth <= 0:
        return 1.0, 0

    # Starting HP proportional to zone depth, capped at 200
    starting_hp = min((zone_depth / ZONE_HEALTH_DEPTH_BASELINE) * 100, 200)
    hp = starting_hp
    damage_bars = 0

    for ts, close in bar_closes:
        # Ensure timezone-aware comparison
        ts_aware = ts if ts.tzinfo is not None else ts.replace(tzinfo=zone_created_at.tzinfo)
        if ts_aware <= zone_created_at:
            continue

        # Check if bar close is inside zone
        if zone_bottom <= close <= zone_top:
            # Penetration depth as fraction of zone depth
            # Use distance from nearest edge
            dist_from_top = zone_top - close
            dist_from_bottom = close - zone_bottom
            penetration = min(dist_from_top, dist_from_bottom)
            damage = (penetration / zone_depth) * 100
            hp = max(0, hp - damage)
            damage_bars += 1

    if starting_hp <= 0:
        return 1.0, 0
    return hp / starting_hp, damage_bars


@dataclass
class TradeAlertQualificationResult:
    """Result of trade alert qualification pipeline."""

    action: str  # "trade" or "skip"
    tags: list[str] = field(default_factory=list)
    skip_reason: Optional[str] = None

    # Context for analysis
    nearest_support: Optional[NearestLevelDict] = None
    nearest_resistance: Optional[NearestLevelDict] = None

    # Qualification trace for visualization (table format)
    qualification_trace: Optional[QualificationTraceDict] = None

    def to_dict(self) -> dict[str, object]:
        return {
            "action": self.action,
            "tags": self.tags,
            "skip_reason": self.skip_reason,
            "nearest_support": self.nearest_support,
            "nearest_resistance": self.nearest_resistance,
            "qualification_trace": self.qualification_trace,
        }


@dataclass
class TradeGatingContext:
    """
    Per-alert context for trade gating checks (Stages 8-13).

    Built by the caller (AlertQualifierSubscriber) and passed to qualifier.process().
    Keeps the qualifier synchronous and pure — no DB access.
    """

    current_time: datetime  # For market hours + last entry time
    open_trade_count: int  # Count of currently open trades
    max_open_trades: int  # From profile.management.max_open_trades
    last_entry_time_during_rth: Optional[str]  # "HH:MM" from profile, None = skip check
    allowed_tickers: list[str]  # From system config, empty = all allowed
    system_timezone: str  # For market hours check
    current_market_price: Optional[float]  # Fresh price for MAC check
    opposing_trade_count: int = 0  # Open trades in opposite direction to alert
    has_same_direction_rev_trade: bool = False  # Open REV/REVM trade in same direction
    has_nearby_opposing_fvgrev_trade: bool = False  # Open FVGREV trade opposing this REV, nearby
    allow_opening_trades_during_extended_hours: bool = False  # From profile management settings
    allowed_windows: list[tuple[int, int]] = field(
        default_factory=list
    )  # Pre-computed (start_minutes, end_minutes) pairs from profile


class TradeAlertQualifier:
    """
    Configurable trade alert qualification engine.

    Processes trade alerts through:
    1. Data assessment (what context is available)
    2. Qualification gates (toggleable binary checks)
    3. Operational gates (market hours, max trades, etc.)

    All gates disabled by default. Missing data = gate passes (permissive).
    """

    def __init__(self, config: QualificationConfigDict, tz: tzinfo):
        """
        Initialize qualification engine.

        Args:
            config: Qualification configuration dict (includes gates)
            tz: Timezone for time-based rules
        """
        self.config = config
        self.tz = tz

    def process(
        self,
        alert: ParsedTradeAlertDict,
        levels: LevelsDict,
        current_price: float,
        fvg_zones: Optional[list[FVGZoneDict]] = None,
        override_config: Optional[QualificationConfigDict] = None,
        market_conditions: Optional[MarketConditionsDict] = None,
        level_ticker: Optional[str] = None,
        get_price_func: Optional[Callable[[str], Optional[float]]] = None,
        alert_time: Optional[datetime] = None,
        gating_context: Optional[TradeGatingContext] = None,
        price_series: Optional[list[tuple[datetime, float]]] = None,
    ) -> TradeAlertQualificationResult:
        """
        Process a trade alert through the qualification pipeline.

        Args:
            alert: Trade alert dict with direction, price
            levels: Current levels dict {name: price}
            current_price: Current underlying price
            fvg_zones: Active FVG zones [{direction, top, bottom}]
            override_config: Override qualification config (for backtesting)
            market_conditions: Market conditions dict from conditions indicator
            level_ticker: Ticker that levels are based on
            get_price_func: Function to get current price for a ticker
            alert_time: Alert timestamp
            gating_context: Context for operational gates
            price_series: Historical price series for zone health

        Returns:
            TradeAlertQualificationResult with action and metadata
        """
        # Merge configs
        config = cast(QualificationConfigDict, {**self.config, **(override_config or {})})

        direction = (alert.get("direction") or "").lower()
        tags: list[str] = []

        # Initialize trace builder
        trace = QualificationTrace(direction)

        # Use the alert price for level evaluation
        level_price = current_price

        # === Stage 0: Data Requirements Check ===
        self._trace_data_completeness(levels, market_conditions, fvg_zones, level_ticker, trace)

        # Find nearest support/resistance for result metadata
        nearest_support = self._find_nearest_level(level_price, levels, "support", direction)
        nearest_resistance = self._find_nearest_level(level_price, levels, "resistance", direction)

        # === Qualification Gates (toggleable binary checks) ===
        gates_config: TradeGatesConfigDict = config.get("gates") or {}
        gate_result = self._apply_qualification_gates(
            direction=direction,
            tags=tags,
            gates_config=gates_config,
            market_conditions=market_conditions,
            fvg_zones=fvg_zones,
            levels=levels,
            level_price=level_price,
            level_ticker=level_ticker,
            trace=trace,
            nearest_support=nearest_support,
            nearest_resistance=nearest_resistance,
            price_series=price_series,
            alert_time=alert_time,
        )
        if gate_result is not None:
            return gate_result

        # === Operational Gates (Stages 8-12) ===
        if gating_context is not None:
            op_result = self._apply_trade_gates(
                alert,
                tags,
                gating_context,
                trace,
                nearest_support,
                nearest_resistance,
            )
            if op_result is not None:
                return op_result

        return TradeAlertQualificationResult(
            action="trade",
            tags=tags,
            nearest_support=nearest_support,
            nearest_resistance=nearest_resistance,
            qualification_trace=trace.build("qualified"),
        )

    def _trace_data_completeness(
        self,
        levels: LevelsDict,
        market_conditions: Optional[MarketConditionsDict],
        fvg_zones: Optional[list[FVGZoneDict]],
        level_ticker: Optional[str],
        trace: QualificationTrace,
    ) -> None:
        """Log data availability as the first step in the trace."""
        missing: list[str] = []

        if not levels:
            missing.append("levels")
        else:
            static_level_names = [
                "prior_rth_high",
                "prior_rth_low",
                "settlement",
                "val",
                "vah",
                "poc",
            ]
            has_static = any(name in levels for name in static_level_names)
            if not has_static:
                missing.append("static_levels")

        if not market_conditions:
            missing.append("conditions")

        if missing:
            trace.add_step(
                "Data Requirements",
                f"⚠️ Missing: {', '.join(missing)}",
                against=f"{level_ticker or 'Unknown'}:data",
            )
        else:
            available = []
            if levels:
                available.append("levels")
            if market_conditions:
                available.append("conditions")
            if fvg_zones:
                available.append("zones")
            trace.add_step(
                "Data Requirements",
                f"✓ {', '.join(available) if available else 'minimal'}",
                against=f"{level_ticker or 'Unknown'}:{','.join(available)}",
            )

    def _apply_qualification_gates(
        self,
        direction: str,
        tags: list[str],
        gates_config: TradeGatesConfigDict,
        market_conditions: Optional[MarketConditionsDict],
        fvg_zones: Optional[list[FVGZoneDict]],
        levels: LevelsDict,
        level_price: float,
        level_ticker: Optional[str],
        trace: QualificationTrace,
        nearest_support: Optional[NearestLevelDict],
        nearest_resistance: Optional[NearestLevelDict],
        price_series: Optional[list[tuple[datetime, float]]],
        alert_time: Optional[datetime],
    ) -> Optional[TradeAlertQualificationResult]:
        """
        Apply qualification gates (toggleable binary checks).

        Each gate either passes or blocks. No scores. Missing data = pass (permissive).

        Returns:
            TradeAlertQualificationResult if blocked, None if all gates pass.
        """

        def _make_blocked(skip_reason: str) -> TradeAlertQualificationResult:
            return TradeAlertQualificationResult(
                action="skip",
                tags=tags,
                skip_reason=skip_reason,
                nearest_support=nearest_support,
                nearest_resistance=nearest_resistance,
                qualification_trace=trace.build("disqualified"),
            )

        conditions_ticker = (
            market_conditions.get("ticker", level_ticker or "Unknown")
            if market_conditions
            else level_ticker or "Unknown"
        )
        conditions_reported_at = market_conditions.get("created_at") if market_conditions else None

        # --- Gate 1: Ranging Market ---
        ranging_cfg = gates_config.get("ranging_market") or {}
        if ranging_cfg.get("enabled", False):
            # Resolve mode: "mode" field is primary, fall back to deprecated "require_acceleration"
            ranging_mode = ranging_cfg.get("mode")
            if ranging_mode is None:
                ranging_mode = (
                    "block_opposing_momentum_only"
                    if ranging_cfg.get("require_acceleration", False)
                    else "block_all"
                )

            price_structure = (
                market_conditions.get("price_structure") if market_conditions else None
            )
            if price_structure is not None:
                if price_structure == "Ranging":
                    if ranging_mode == "block_opposing_momentum_only":
                        mom_state = (
                            market_conditions.get("momentum_state") if market_conditions else None
                        )
                        # Determine if momentum opposes the trade direction
                        is_opposing = (direction == "bullish" and mom_state == "BearAccel") or (
                            direction == "bearish" and mom_state == "BullAccel"
                        )
                        if is_opposing:
                            tags.append(f"gate:ranging_market:blocked:{mom_state}")
                            trace.add_blocker(
                                "Ranging Market Gate",
                                f"Ranging + opposing {mom_state}",
                                against=f"{conditions_ticker}:price_structure",
                                reported_at=conditions_reported_at,
                            )
                            return _make_blocked(f"ranging_market:{mom_state}")
                        else:
                            trace.add_step(
                                "Ranging Market Gate",
                                f"Ranging but momentum not opposing ({mom_state or 'N/A'})",
                                against=f"{conditions_ticker}:price_structure",
                                reported_at=conditions_reported_at,
                            )
                    else:
                        tags.append("gate:ranging_market:blocked")
                        trace.add_blocker(
                            "Ranging Market Gate",
                            "Ranging market",
                            against=f"{conditions_ticker}:price_structure",
                            reported_at=conditions_reported_at,
                        )
                        return _make_blocked("ranging_market")
                else:
                    trace.add_step(
                        "Ranging Market Gate",
                        f"Pass ({price_structure})",
                        against=f"{conditions_ticker}:price_structure",
                        reported_at=conditions_reported_at,
                    )
            else:
                trace.add_step(
                    "Ranging Market Gate",
                    "Pass (no price_structure data)",
                    against=f"{conditions_ticker}:price_structure",
                    reported_at=conditions_reported_at,
                )

        # --- Gate 2: Opposing Zone Wall ---
        zone_wall_cfg = gates_config.get("opposing_zone_wall") or {}
        if zone_wall_cfg.get("enabled", False):
            zone_result = self._check_opposing_zone_wall(
                direction=direction,
                level_price=level_price,
                fvg_zones=fvg_zones,
                zone_wall_cfg=zone_wall_cfg,
                level_ticker=level_ticker,
                trace=trace,
                price_series=price_series,
                alert_time=alert_time,
            )
            if zone_result is not None:
                tags.append(f"gate:opposing_zone_wall:blocked:{zone_result}")
                return _make_blocked(f"opposing_zone_wall:{zone_result}")

        # --- Gate 3: Freight Train ---
        freight_cfg = gates_config.get("freight_train") or {}
        if freight_cfg.get("enabled", False):
            mom_state = market_conditions.get("momentum_state") if market_conditions else None
            if mom_state is not None:
                blocked = (direction == "bullish" and mom_state == "BearAccel") or (
                    direction == "bearish" and mom_state == "BullAccel"
                )
                if blocked:
                    tags.append(f"gate:freight_train:blocked:{mom_state}")
                    trace.add_blocker(
                        "Freight Train Gate",
                        f"{direction.title()} into {mom_state}",
                        against=f"{conditions_ticker}:{mom_state}",
                        reported_at=conditions_reported_at,
                    )
                    return _make_blocked(f"freight_train:{mom_state}")
                else:
                    trace.add_step(
                        "Freight Train Gate",
                        f"Pass ({mom_state})",
                        against=f"{conditions_ticker}:{mom_state}",
                        reported_at=conditions_reported_at,
                    )
            else:
                trace.add_step(
                    "Freight Train Gate",
                    "Pass (no momentum data)",
                    against=f"{conditions_ticker}:momentum",
                    reported_at=conditions_reported_at,
                )

        # --- Gate 4: Level Congestion ---
        congestion_cfg = gates_config.get("level_congestion") or {}
        if congestion_cfg.get("enabled", False):
            opposing_count = self._count_opposing_levels(
                direction=direction,
                level_price=level_price,
                levels=levels,
                scan_distance=congestion_cfg.get("scan_distance", 20.0),
            )
            min_opposing = congestion_cfg.get("min_opposing_levels", 3)
            if opposing_count >= min_opposing:
                tags.append(f"gate:level_congestion:blocked:{opposing_count}_levels")
                trace.add_blocker(
                    "Level Congestion Gate",
                    f"{opposing_count} opposing levels within scan distance (min: {min_opposing})",
                    against=f"{level_ticker or 'Unknown'}:levels",
                )
                return _make_blocked(f"level_congestion:{opposing_count}_opposing_levels")
            else:
                trace.add_step(
                    "Level Congestion Gate",
                    f"Pass ({opposing_count} opposing, need {min_opposing} to block)",
                    against=f"{level_ticker or 'Unknown'}:levels",
                )

        # --- Gate 5: Choppiness ---
        choppiness_cfg = gates_config.get("choppiness") or {}
        if choppiness_cfg.get("enabled", False):
            chop_value = market_conditions.get("choppiness") if market_conditions else None
            if chop_value is not None:
                max_chop = choppiness_cfg.get("max_choppiness", 61.8)
                if float(chop_value) > max_chop:
                    tags.append(f"gate:choppiness:blocked:{chop_value}")
                    trace.add_blocker(
                        "Choppiness Gate",
                        f"Choppiness {chop_value:.1f} > {max_chop}",
                        against=f"{conditions_ticker}:choppiness",
                        reported_at=conditions_reported_at,
                    )
                    return _make_blocked(f"choppiness:{chop_value}")
                else:
                    trace.add_step(
                        "Choppiness Gate",
                        f"Pass ({chop_value:.1f} <= {max_chop})",
                        against=f"{conditions_ticker}:choppiness",
                        reported_at=conditions_reported_at,
                    )
            else:
                trace.add_step(
                    "Choppiness Gate",
                    "Pass (no choppiness data)",
                    against=f"{conditions_ticker}:choppiness",
                    reported_at=conditions_reported_at,
                )

        # --- Gate 6: ADX Exhaustion ---
        adx_cfg = gates_config.get("adx_exhaustion") or {}
        if adx_cfg.get("enabled", False):
            adx_exhausted = market_conditions.get("adx_exhausted") if market_conditions else None
            adx_value = market_conditions.get("adx") if market_conditions else None
            if adx_exhausted is not None:
                if not adx_exhausted:
                    # ADX is strong but NOT exhausting — trend still strong, bad for reversals
                    tags.append("gate:adx_exhaustion:blocked")
                    trace.add_blocker(
                        "ADX Exhaustion Gate",
                        f"ADX not exhausted (ADX={adx_value})"
                        if adx_value
                        else "ADX not exhausted",
                        against=f"{conditions_ticker}:adx",
                        reported_at=conditions_reported_at,
                    )
                    return _make_blocked("adx_exhaustion:not_exhausted")
                else:
                    trace.add_step(
                        "ADX Exhaustion Gate",
                        f"Pass (ADX exhausted, ADX={adx_value})"
                        if adx_value
                        else "Pass (ADX exhausted)",
                        against=f"{conditions_ticker}:adx",
                        reported_at=conditions_reported_at,
                    )
            else:
                trace.add_step(
                    "ADX Exhaustion Gate",
                    "Pass (no ADX data)",
                    against=f"{conditions_ticker}:adx",
                    reported_at=conditions_reported_at,
                )

        # --- Gate 7: Conviction Fading ---
        conviction_cfg = gates_config.get("conviction_fading") or {}
        if conviction_cfg.get("enabled", False):
            if market_conditions:
                bull_fading = market_conditions.get("bull_conviction_fading")
                bear_fading = market_conditions.get("bear_conviction_fading")
                if bull_fading is not None or bear_fading is not None:
                    # For bullish trade: require bear_conviction_fading (opposing conviction weakening)
                    # For bearish trade: require bull_conviction_fading
                    if direction == "bullish":
                        if bear_fading is not None and not bear_fading:
                            tags.append("gate:conviction_fading:blocked:bear_not_fading")
                            trace.add_blocker(
                                "Conviction Fading Gate",
                                "Bear conviction not fading (bullish trade blocked)",
                                against=f"{conditions_ticker}:conviction",
                                reported_at=conditions_reported_at,
                            )
                            return _make_blocked("conviction_fading:bear_not_fading")
                        else:
                            trace.add_step(
                                "Conviction Fading Gate",
                                f"Pass (bear_fading={bear_fading})",
                                against=f"{conditions_ticker}:conviction",
                                reported_at=conditions_reported_at,
                            )
                    elif direction == "bearish":
                        if bull_fading is not None and not bull_fading:
                            tags.append("gate:conviction_fading:blocked:bull_not_fading")
                            trace.add_blocker(
                                "Conviction Fading Gate",
                                "Bull conviction not fading (bearish trade blocked)",
                                against=f"{conditions_ticker}:conviction",
                                reported_at=conditions_reported_at,
                            )
                            return _make_blocked("conviction_fading:bull_not_fading")
                        else:
                            trace.add_step(
                                "Conviction Fading Gate",
                                f"Pass (bull_fading={bull_fading})",
                                against=f"{conditions_ticker}:conviction",
                                reported_at=conditions_reported_at,
                            )
                else:
                    trace.add_step(
                        "Conviction Fading Gate",
                        "Pass (no conviction data)",
                        against=f"{conditions_ticker}:conviction",
                        reported_at=conditions_reported_at,
                    )
            else:
                trace.add_step(
                    "Conviction Fading Gate",
                    "Pass (no conditions data)",
                    against=f"{conditions_ticker}:conviction",
                    reported_at=conditions_reported_at,
                )

        # All qualification gates passed
        return None

    def _check_opposing_zone_wall(
        self,
        direction: str,
        level_price: float,
        fvg_zones: Optional[list[FVGZoneDict]],
        zone_wall_cfg: OpposingZoneWallGateConfigDict,
        level_ticker: Optional[str],
        trace: QualificationTrace,
        price_series: Optional[list[tuple[datetime, float]]],
        alert_time: Optional[datetime],
    ) -> Optional[str]:
        """
        Check if a healthy opposing FVG zone is blocking the trade.

        Returns:
            Blocking reason string if blocked, None if pass.
        """
        if not fvg_zones:
            trace.add_step(
                "Opposing Zone Wall Gate",
                "Pass (no active zones)",
                against=f"{level_ticker or 'Unknown'}:zones",
            )
            return None

        min_health = float(zone_wall_cfg.get("min_health", 0.5))
        max_distance = float(zone_wall_cfg.get("max_distance", 30.0))

        # Resample price series for zone health calculation
        bar_closes: list[tuple[datetime, float]] = []
        if price_series and alert_time:
            bar_closes = _resample_to_5m_closes(price_series, alert_time)

        zone_ticker = level_ticker or "Unknown"

        for zone in fvg_zones:
            if zone.get("filled"):
                continue

            raw_dir = zone.get("direction", zone.get("name", ""))
            zone_dir = _normalize_zone_direction(raw_dir)
            zone_top = float(zone.get("top", zone.get("top_price", 0)))
            zone_bottom = float(zone.get("bottom", zone.get("bottom_price", 0)))
            zone_depth = zone_top - zone_bottom
            if zone_depth <= 0:
                continue

            # Only check opposing zones
            # bullish trade → supply zones are opposing
            # bearish trade → demand zones are opposing
            is_opposing = (direction == "bullish" and zone_dir == "supply") or (
                direction == "bearish" and zone_dir == "demand"
            )
            if not is_opposing:
                continue

            # Calculate distance from price to zone
            if zone_dir == "supply":
                distance = zone_bottom - level_price  # Supply above price
            else:
                distance = level_price - zone_top  # Demand below price

            # Skip zones beyond max distance or on wrong side
            if distance < 0 or distance > max_distance:
                continue

            # Calculate zone health
            zone_created = zone.get("created_at")
            if zone_created and bar_closes:
                health, damage_bars = _calculate_zone_health(
                    zone_top, zone_bottom, zone_created, bar_closes
                )
            else:
                health = 1.0

            if health >= min_health:
                reason = (
                    f"{zone_dir}_zone_at_{zone_bottom:.1f}-{zone_top:.1f}"
                    f"_health={health:.0%}_dist={distance:.1f}"
                )
                trace.add_blocker(
                    "Opposing Zone Wall Gate",
                    f"Healthy {zone_dir} zone ({health:.0%} HP, {distance:.1f} pts away)",
                    against=f"{zone_ticker}:{zone_dir}_zone",
                    reported_at=zone_created,
                )
                return reason
            else:
                trace.add_step(
                    "Opposing Zone Wall Gate",
                    f"Damaged {zone_dir} zone ({health:.0%} HP < {min_health:.0%} min)",
                    against=f"{zone_ticker}:{zone_dir}_zone",
                    reported_at=zone_created,
                )

        # No blocking zone found
        if not any(not z.get("filled") for z in fvg_zones):
            trace.add_step(
                "Opposing Zone Wall Gate",
                "Pass (all zones filled)",
                against=f"{zone_ticker}:zones",
            )
        else:
            # If we got here, zones existed but none were opposing/close/healthy enough
            trace.add_step(
                "Opposing Zone Wall Gate",
                "Pass (no blocking opposing zones)",
                against=f"{zone_ticker}:zones",
            )
        return None

    def _count_opposing_levels(
        self,
        direction: str,
        level_price: float,
        levels: LevelsDict,
        scan_distance: float,
    ) -> int:
        """
        Count opposing levels within scan distance.

        For bullish: count resistance levels (above price)
        For bearish: count support levels (below price)

        Returns:
            Count of opposing levels within scan_distance
        """
        count = 0
        for _name, level_data in levels.items():
            if isinstance(level_data, dict):
                price = level_data.get("price")
            else:
                price = level_data
            if price is None:
                continue

            distance = abs(level_price - price)
            if distance > scan_distance:
                continue

            # Opposing: above price for bullish, below price for bearish
            if direction == "bullish" and price > level_price:
                count += 1
            elif direction == "bearish" and price < level_price:
                count += 1

        return count

    def _find_nearest_level(
        self,
        price: float,
        levels: LevelsDict,
        level_type: str,
        direction: str,
    ) -> Optional[NearestLevelDict]:
        """
        Find the nearest support or resistance level using dynamic classification.

        Support/resistance is determined by price position, not level name:
        - Support: levels BELOW current price
        - Resistance: levels ABOVE current price

        Args:
            price: Current price
            levels: Levels dict
            level_type: "support" or "resistance"
            direction: Trade direction (unused - kept for API compatibility)

        Returns:
            Dict with name, price, distance, side, or None if not found
        """
        nearest: Optional[NearestLevelDict] = None
        min_distance = float("inf")

        for name, level_data in levels.items():
            if isinstance(level_data, dict):
                level_price = level_data.get("price")
            else:
                level_price = level_data
            if not level_price:
                continue

            is_below_price = level_price < price
            is_above_price = level_price > price

            if level_type == "support" and not is_below_price:
                continue
            if level_type == "resistance" and not is_above_price:
                continue

            distance = abs(price - level_price)
            if distance < min_distance:
                min_distance = distance
                nearest = {
                    "name": name,
                    "price": level_price,
                    "distance": round(distance, 2),
                    "side": "above" if price > level_price else "below",
                }

        return nearest

    def _apply_trade_gates(
        self,
        alert: ParsedTradeAlertDict,
        tags: list[str],
        ctx: TradeGatingContext,
        trace: "QualificationTrace",
        nearest_support: Optional[NearestLevelDict],
        nearest_resistance: Optional[NearestLevelDict],
    ) -> Optional[TradeAlertQualificationResult]:
        """
        Apply operational trade gating checks (Stages 8-12).

        These run AFTER qualification gates. They check external conditions
        (market hours, open trades, etc.) that determine whether the trade can proceed.

        Returns:
            TradeAlertQualificationResult if gated (skip),
            None if all gates pass.
        """
        ticker = alert.get("ticker") or ""
        direction = (alert.get("direction") or "").lower()
        source = alert.get("source") or ""

        def _make_result(
            action: str, skip_reason: str, trace_outcome: str
        ) -> TradeAlertQualificationResult:
            return TradeAlertQualificationResult(
                action=action,
                tags=tags,
                skip_reason=skip_reason,
                nearest_support=nearest_support,
                nearest_resistance=nearest_resistance,
                qualification_trace=trace.build(trace_outcome),
            )

        # === Stage 8: Market hours ===
        if not is_market_hours_for_ticker(
            ticker,
            ctx.current_time,
            ctx.system_timezone,
            ctx.allow_opening_trades_during_extended_hours,
        ):
            reason = "outside_market_hours"
            trace.add_blocker("Market Hours", f"Outside market hours for {ticker}")
            return _make_result("skip", reason, "disqualified")

        trace.add_step("Market Hours", f"Open for {ticker}")

        # === Stage 8b: Allowed trading windows ===
        if ctx.allowed_windows:
            current_minutes = ctx.current_time.hour * 60 + ctx.current_time.minute

            def _in_window(start: int, end: int) -> bool:
                if start <= end:
                    return start <= current_minutes <= end
                # Overnight window wraps past midnight (e.g., 15:00→06:30)
                return current_minutes >= start or current_minutes <= end

            in_window = any(_in_window(start, end) for start, end in ctx.allowed_windows)
            if not in_window:
                hh, mm = divmod(current_minutes, 60)
                reason = f"outside_allowed_window:{hh:02d}:{mm:02d}"
                trace.add_blocker(
                    "Allowed Windows",
                    f"Time {hh:02d}:{mm:02d} PT not in allowed windows",
                )
                return _make_result("skip", reason, "disqualified")
            trace.add_step("Allowed Windows", "In allowed window")
        else:
            trace.add_step("Allowed Windows", "N/A (no restrictions)")

        # === Stage 9: Allowed tickers ===
        if ctx.allowed_tickers and ticker not in ctx.allowed_tickers:
            reason = f"ticker_{ticker}_not_allowed"
            trace.add_blocker("Allowed Tickers", f"{ticker} not in allowed list")
            return _make_result("skip", reason, "disqualified")

        trace.add_step(
            "Allowed Tickers",
            "Pass" if ctx.allowed_tickers else "No restrictions",
        )

        # === Stage 10: Max open trades ===
        # Use same-direction count: opposing trades will be closed by direction_change
        # logic before the new trade opens, so they don't count against the limit.
        same_direction_count = ctx.open_trade_count - ctx.opposing_trade_count
        if same_direction_count >= ctx.max_open_trades:
            reason = f"max_trades_{ctx.max_open_trades}_reached"
            trace.add_blocker(
                "Max Open Trades",
                f"{same_direction_count}/{ctx.max_open_trades} same-direction trades"
                f" ({ctx.opposing_trade_count} opposing will close)",
            )
            return _make_result("skip", reason, "disqualified")

        trace.add_step(
            "Max Open Trades",
            f"Pass ({same_direction_count}/{ctx.max_open_trades} same-direction"
            f", {ctx.opposing_trade_count} opposing)",
        )

        # === Stage 10b: REV one-per-direction ===
        if source in ("REV", "REVM") and ctx.has_same_direction_rev_trade:
            reason = f"duplicate_rev_direction:{direction}"
            trace.add_blocker(
                "REV One Per Direction",
                f"Already have a {direction} REV trade open",
            )
            return _make_result("skip", reason, "disqualified")
        if source in ("REV", "REVM"):
            trace.add_step("REV One Per Direction", "Pass")
        else:
            trace.add_step("REV One Per Direction", "N/A")

        # === Stage 10c: REV counter-FVGREV ===
        if source in ("REV", "REVM") and ctx.has_nearby_opposing_fvgrev_trade:
            reason = f"rev_counter_fvgrev:{direction}"
            trace.add_blocker(
                "REV Counter-FVGREV",
                f"{direction.title()} REV near opposing open FVGREV trade",
            )
            return _make_result("skip", reason, "disqualified")
        if source in ("REV", "REVM"):
            trace.add_step("REV Counter-FVGREV", "Pass")
        else:
            trace.add_step("REV Counter-FVGREV", "N/A")

        # === Stage 11: MAC price movement ===
        if source == "MAC" and ctx.current_market_price is not None:
            alert_price = alert.get("price")
            if alert_price is not None:
                alert_price_f = float(alert_price)
                current_price_f = ctx.current_market_price
                if direction == "bearish" and current_price_f >= alert_price_f:
                    reason = (
                        f"mac_price_moved_up_bearish:{alert_price_f:.2f}->{current_price_f:.2f}"
                    )
                    trace.add_blocker(
                        "MAC Price Movement",
                        f"Bearish but price moved up ({alert_price_f:.2f} → {current_price_f:.2f})",
                    )
                    return _make_result("skip", reason, "disqualified")
                elif direction == "bullish" and current_price_f <= alert_price_f:
                    reason = (
                        f"mac_price_moved_down_bullish:{alert_price_f:.2f}->{current_price_f:.2f}"
                    )
                    trace.add_blocker(
                        "MAC Price Movement",
                        f"Bullish but price moved down ({alert_price_f:.2f} → {current_price_f:.2f})",
                    )
                    return _make_result("skip", reason, "disqualified")

            trace.add_step("MAC Price Movement", "Pass (price moved favorably)")
        elif source == "MAC":
            trace.add_step("MAC Price Movement", "N/A (no current price)")

        # === Stage 12: Last entry time (RTH only) ===
        if ctx.last_entry_time_during_rth is not None:
            # Only apply during RTH — extended hours are not subject to this gate
            in_rth = is_market_hours_for_ticker(
                ticker, ctx.current_time, ctx.system_timezone, allow_extended_hours=False
            )
            if in_rth:
                parts = ctx.last_entry_time_during_rth.split(":")
                last_entry = time(int(parts[0]), int(parts[1]))
                current_time_val = ctx.current_time.time()
                if current_time_val >= last_entry:
                    reason = "past_last_entry_time_during_rth"
                    trace.add_blocker(
                        "Last Entry Time (RTH)",
                        f"Past {ctx.last_entry_time_during_rth} during RTH",
                    )
                    return _make_result("skip", reason, "disqualified")

                trace.add_step("Last Entry Time (RTH)", f"Before {ctx.last_entry_time_during_rth}")
            else:
                trace.add_step("Last Entry Time (RTH)", "N/A (extended hours, RTH-only gate)")
        else:
            trace.add_step("Last Entry Time (RTH)", "N/A (not configured)")

        # All gates passed
        return None
