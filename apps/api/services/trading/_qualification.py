"""
Trade Alert Qualification - Private module for trade alert qualification

DO NOT IMPORT DIRECTLY - use TradeService public API instead.

Processes trade alerts through a configurable pipeline of rules
to adjust confidence, modify trade parameters, and filter trades.
"""

from dataclasses import dataclass, field
from datetime import datetime, time, tzinfo
from typing import Callable, Mapping, Optional, Union, cast

import pytz

from utils.instruments import is_market_hours_for_ticker

from domain.types import (
    CustomRuleDict,
    CustomRuleResultDict,
    DataCompletenessDict,
    FVGZoneDict,
    LevelContextBreakdownDict,
    LevelContextResultDict,
    LevelEntryDict,
    LevelLookupDict,
    MarketConditionsDict,
    NearestLevelDict,
    ParsedTradeAlertDict,
    QualificationConfigDict,
    QualificationTraceDict,
    ZoneInfoDict,
)
from services.trading.qualification_constants import C
from utils.logger import log_info
from utils.trace_builder import QualificationTrace

# Type alias for levels dict (can be simple prices or rich level entries)
# Uses Mapping for covariance - callers can pass dict[str, LevelLookupDict] etc.
LevelsDict = Mapping[str, Union[float, LevelEntryDict, LevelLookupDict]]


def _format_time_pt(dt: datetime) -> str:
    """Format datetime as 'HH:MM PT' for display."""
    pt_tz = pytz.timezone("America/Los_Angeles")
    pt_time = dt.astimezone(pt_tz)
    return pt_time.strftime("%H:%M PT")


@dataclass
class TradeAlertQualificationResult:
    """Result of trade alert qualification pipeline."""

    action: str  # "trade", "skip"
    qualified_score: int
    raw_score: int
    tags: list[str] = field(default_factory=list)
    skip_reason: Optional[str] = None

    # Context for analysis
    nearest_support: Optional[NearestLevelDict] = None
    nearest_resistance: Optional[NearestLevelDict] = None
    confluence_count: int = 0
    level_context_breakdown: list[LevelContextBreakdownDict] = field(default_factory=list)

    # Qualification trace for visualization (table format)
    qualification_trace: Optional[QualificationTraceDict] = None

    def to_dict(self) -> dict[str, object]:
        return {
            "action": self.action,
            "qualified_score": self.qualified_score,
            "raw_score": self.raw_score,
            "tags": self.tags,
            "skip_reason": self.skip_reason,
            "nearest_support": self.nearest_support,
            "nearest_resistance": self.nearest_resistance,
            "confluence_count": self.confluence_count,
            "level_context_breakdown": self.level_context_breakdown,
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
    require_approval: bool  # From system_settings DB (False for backtest)
    last_entry_time: Optional[str]  # "HH:MM" from profile, None = skip check
    allowed_tickers: list[str]  # From system config, empty = all allowed
    system_timezone: str  # For market hours check
    current_market_price: Optional[float]  # Fresh price for MAC check


class TradeAlertQualifier:
    """
    Configurable trade alert qualification pipeline.

    Processes trade alerts through multiple stages:
    1. Level context (support/resistance scoring)
    2. Support/resistance proximity
    3. Market conditions (volatility, momentum, opinion)
    4. FVG zone check
    5. Custom rules from config
    6. Final gating
    """

    # Note: Support/resistance is determined dynamically by price position, not by level name.
    # - Levels BELOW current price act as support
    # - Levels ABOVE current price act as resistance
    # The hardcoded SUPPORT_LEVELS and RESISTANCE_LEVELS lists were removed in Jan 2026
    # because they incorrectly pre-categorized levels that should be classified dynamically.

    # Levels that act as both support and resistance (magnets) - price tends to gravitate to these
    MAGNET_LEVELS = ["vwap", "poc", "settlement", "developing_halfback"]

    # Default level weights (how "strong" each level is for support/resistance)
    # Higher weight = stronger level = bigger confidence boost when near it
    DEFAULT_LEVEL_WEIGHTS = {
        # === TIER 1: Core Market Structure (1.4-1.5) ===
        "settlement": 1.5,  # Previous day's closing price - strongest anchor
        "prior_rth_high": 1.4,  # Previous RTH high
        "prior_rth_low": 1.4,  # Previous RTH low
        # === TIER 2: Market Profile Levels (1.2-1.3) ===
        "vah": 1.3,  # Value Area High
        "poc": 1.3,  # Point of Control (most traded price)
        "val": 1.3,  # Value Area Low
        "vwap": 1.2,  # Daily VWAP - key fair value anchor
        # === TIER 3: Intraday Structure (1.0-1.2) ===
        "on_high": 1.2,  # Overnight high
        "on_low": 1.2,  # Overnight low
        "rthh": 1.0,  # RTH high (today)
        "rthl": 1.0,  # RTH low (today)
        "ibh": 1.0,  # Initial balance high
        "ibl": 1.0,  # Initial balance low
        # === TIER 4: Halfbacks & Secondary Levels (0.8-0.9) ===
        "prior_halfback": 0.9,  # Halfback of prior day's range
        "on_halfback": 0.8,  # Halfback of overnight range
        "developing_halfback": 0.9,  # Halfback of developing range
        # === TIER 5: Rolling VWAPs (0.9-1.1) ===
        "rvw_d": 1.1,  # Rolling VWAP - Daily
        "rvw_dalt": 1.1,  # Rolling VWAP - Daily Alt
        "rvw_w": 1.0,  # Rolling VWAP - Weekly
        "rvw_m": 0.9,  # Rolling VWAP - Monthly
        "dvw_2d": 1.0,  # 2-Day VWAP
        # === TIER 6: Volume Profile Points of Control (0.7-0.9) ===
        "vpoc_1121": 0.8,  # Historical VPOC from specific dates
        "vpoc_1125": 0.8,
        "vpoc_1029": 0.8,
        "vpoc_1103": 0.8,
        # === TIER 7: Single Prints (0.7-0.8) ===
        "top_sp1": 0.8,  # Single print zones (low volume nodes)
        "top_sp2": 0.7,
        "top_sp3": 0.7,
        "bottom_sp1": 0.8,
        "bottom_sp2": 0.7,
        "bottom_sp3": 0.7,
        # === TIER 8: Gap Levels (0.9) ===
        "gap_fill": 0.9,  # Gap fill price - strong magnet
        "hod": 0.8,  # High of day
        "lod": 0.8,  # Low of day
        # === TIER 9: Moving Averages (0.5-0.7) ===
        # Lower weight - more dynamic, less structural
        "5m8EMA": 0.7,  # Short-term trend
        "5m21EMA": 0.6,
        "D8EMA": 0.6,  # Daily 8 EMA
        "D21EMA": 0.6,  # Daily 21 EMA
        "D50EMA": 0.5,  # Daily 50 EMA
        "D200EMA": 0.5,  # Daily 200 EMA
        "15m150SMA": 0.5,
        "15m800EMA": 0.5,
        "1m200SMA": 0.5,
    }

    def __init__(self, config: QualificationConfigDict, tz: tzinfo):
        """
        Initialize qualification engine.

        Args:
            config: Signal qualification configuration dict
            tz: Timezone for time-based rules
        """
        self.config = config
        self.tz = tz
        self.level_weights = {**self.DEFAULT_LEVEL_WEIGHTS, **config.get("level_weights", {})}

        log_info("TradeAlertQualifier initialized: all alerts will be qualified")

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
    ) -> TradeAlertQualificationResult:
        """
        Process a trade alert through the trade alert qualification pipeline.

        Args:
            alert: Trade alert dict with direction, confidence, price
            levels: Current levels dict {name: price}
            current_price: Current underlying price
            fvg_zones: Active FVG zones [{direction, top, bottom}]
            override_config: Override qualification config (for backtesting)
            market_conditions: Market conditions dict from conditions indicator
            level_ticker: Ticker that levels are based on (e.g., "MES1!" for SPX alerts)
            get_price_func: Function to get current price for a ticker (for level evaluation)

        Returns:
            TradeAlertQualificationResult with final confidence and parameters
        """
        # Merge configs - cast to preserve type (both are QualificationConfigDict)
        config = cast(QualificationConfigDict, {**self.config, **(override_config or {})})

        direction = (alert.get("direction") or "").lower()
        raw_score = alert.get("raw_score")
        if raw_score is None:
            raw_score = 0  # Fallback (0 makes parsing issues obvious)
        score = raw_score
        tags = []

        # Initialize trace builder (simple table format)
        trace = QualificationTrace(direction, raw_score)

        # Use the alert price for level evaluation
        # Previous code used cached prices which could be stale, causing incorrect
        # above/below comparisons (e.g., level at 6921.34 appeared above stale cached
        # price 6920.23, but was actually below alert price 6921.50)
        level_price = current_price

        # === Stage 0: Data Requirements Check ===
        # Log what data is available for qualification (first step in trace)
        data_status = self._assess_data_completeness(levels, market_conditions, fvg_zones)
        if data_status["missing"]:
            trace.add_step(
                "Data Requirements",
                f"⚠️ Missing: {', '.join(data_status['missing'])}",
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

        # === Stage 1: Calculate level context (replaces bias + confluence) ===
        level_context = self._calculate_level_context(level_price, levels, direction, level_ticker)
        level_context_score = level_context["score"]
        level_context_breakdown = level_context["breakdown"]

        # Store for result
        confluence_count = level_context["nearby_count"]

        # Get level info for traceability (use the most impactful level for "against")
        context_against = None
        context_reported_at = None
        if level_context_breakdown:
            # Use the first (most impactful) level from breakdown
            top_level = level_context_breakdown[0]
            top_level_name = top_level.get("name")  # breakdown uses "name" not "level"
            if top_level_name:
                level_data = levels.get(top_level_name)
                if isinstance(level_data, dict):
                    lvl_ticker = level_data.get("ticker", level_ticker or "Unknown")
                    context_against = f"{lvl_ticker}:{top_level_name}"
                    context_reported_at = level_data.get("created_at")

        if level_context_score != 0:
            score += level_context_score
            tags.append(f"level_context:{level_context_score:+d}:{confluence_count}_levels")

            # Build effect description for trace
            if level_context_score > 0:
                effect = f"+{level_context_score} ({confluence_count} supportive levels)"
            else:
                effect = f"{level_context_score} ({confluence_count} opposing levels)"

            trace.add_step(
                "Level Context",
                effect,
                level_context_score,
                against=context_against,
                reported_at=context_reported_at,
            )
        else:
            trace.add_step(
                "Level Context",
                f"No effect ({confluence_count} levels nearby)",
                against=context_against,
                reported_at=context_reported_at,
            )

        # === Stage 2: Support/Resistance proximity ===
        nearest_support = self._find_nearest_level(level_price, levels, "support", direction)
        nearest_resistance = self._find_nearest_level(level_price, levels, "resistance", direction)

        proximity_config = config.get("proximity", {})
        max_distance = proximity_config.get("max_distance", C.PROXIMITY_MAX_DISTANCE)

        # Helper to get level info for traceability
        def get_level_info(name: str) -> tuple[str, str, Optional[datetime]]:
            """Returns (display_name, ticker, created_at) for a level."""
            level_data = levels.get(name)
            if isinstance(level_data, dict):
                display_name: str = level_data.get("display_name", name)
                ticker: str = level_data.get("ticker", level_ticker or "Unknown")
                created_at: Optional[datetime] = level_data.get("created_at")
                return display_name, ticker, created_at
            return name, level_ticker or "Unknown", None

        def get_level_display(name: str) -> str:
            display_name, _, _ = get_level_info(name)
            return display_name

        # Track whether proximity adjustments were applied
        support_proximity_applied = False
        resistance_proximity_applied = False

        if direction == "bullish":
            # Bullish near support = good
            if nearest_support and nearest_support["distance"] < max_distance:
                if nearest_support["side"] == "above":
                    weight = self.level_weights.get(nearest_support["name"], 1.0)
                    adj = int(proximity_config.get("near_support", 15) * weight)
                    score += adj
                    tags.append(
                        f"near_support:{nearest_support['name']}:{nearest_support['distance']:.1f}:+{adj}"
                    )

                    display_name, lvl_ticker, lvl_created = get_level_info(nearest_support["name"])
                    trace.add_step(
                        f"Near Support: {display_name}",
                        f"+{adj} ({nearest_support['distance']:.1f} pts away)",
                        adj,
                        against=f"{lvl_ticker}:{nearest_support['name']}",
                        reported_at=lvl_created,
                    )
                    support_proximity_applied = True

            # Bullish into resistance = bad
            if nearest_resistance and nearest_resistance["distance"] < max_distance:
                if nearest_resistance["side"] == "below":
                    weight = self.level_weights.get(nearest_resistance["name"], 1.0)
                    adj = int(proximity_config.get("into_resistance", -20) * weight)
                    score += adj
                    tags.append(
                        f"into_resistance:{nearest_resistance['name']}:{nearest_resistance['distance']:.1f}:{adj}"
                    )

                    display_name, lvl_ticker, lvl_created = get_level_info(
                        nearest_resistance["name"]
                    )
                    trace.add_step(
                        f"Into Resistance: {display_name}",
                        f"{adj} ({nearest_resistance['distance']:.1f} pts away)",
                        adj,
                        against=f"{lvl_ticker}:{nearest_resistance['name']}",
                        reported_at=lvl_created,
                    )
                    resistance_proximity_applied = True

        elif direction == "bearish":
            # Bearish near resistance = good
            if nearest_resistance and nearest_resistance["distance"] < max_distance:
                if nearest_resistance["side"] == "below":
                    weight = self.level_weights.get(nearest_resistance["name"], 1.0)
                    adj = int(proximity_config.get("near_resistance", 15) * weight)
                    score += adj
                    tags.append(
                        f"near_resistance:{nearest_resistance['name']}:{nearest_resistance['distance']:.1f}:+{adj}"
                    )

                    display_name, lvl_ticker, lvl_created = get_level_info(
                        nearest_resistance["name"]
                    )
                    trace.add_step(
                        f"Near Resistance: {display_name}",
                        f"+{adj} ({nearest_resistance['distance']:.1f} pts away)",
                        adj,
                        against=f"{lvl_ticker}:{nearest_resistance['name']}",
                        reported_at=lvl_created,
                    )
                    resistance_proximity_applied = True

            # Bearish into support = bad
            if nearest_support and nearest_support["distance"] < max_distance:
                if nearest_support["side"] == "above":
                    weight = self.level_weights.get(nearest_support["name"], 1.0)
                    adj = int(proximity_config.get("into_support", -20) * weight)
                    score += adj
                    tags.append(
                        f"into_support:{nearest_support['name']}:{nearest_support['distance']:.1f}:{adj}"
                    )

                    display_name, lvl_ticker, lvl_created = get_level_info(nearest_support["name"])
                    trace.add_step(
                        f"Into Support: {display_name}",
                        f"{adj} ({nearest_support['distance']:.1f} pts away)",
                        adj,
                        against=f"{lvl_ticker}:{nearest_support['name']}",
                        reported_at=lvl_created,
                    )
                    support_proximity_applied = True

        # Add trace steps for proximity checks that didn't apply
        if not support_proximity_applied:
            if nearest_support:
                display_name, lvl_ticker, _ = get_level_info(nearest_support["name"])
                trace.add_step(
                    "Support Proximity",
                    f"No effect ({display_name} {nearest_support['distance']:.1f} pts away)",
                )
            else:
                trace.add_step(
                    "Support Proximity",
                    "N/A (no support levels)",
                )

        if not resistance_proximity_applied:
            if nearest_resistance:
                display_name, lvl_ticker, _ = get_level_info(nearest_resistance["name"])
                trace.add_step(
                    "Resistance Proximity",
                    f"No effect ({display_name} {nearest_resistance['distance']:.1f} pts away)",
                )
            else:
                trace.add_step(
                    "Resistance Proximity",
                    "N/A (no resistance levels)",
                )

        # === Stage 2b: Zone proximity (FVG zones as support/resistance) ===
        # Zones provide additional support/resistance beyond levels
        # - Demand zones = support (below price)
        # - Supply zones = resistance (above price)
        # - Adjustments weighted by zone depth
        if fvg_zones:
            zone_proximity_config = config.get("zone_proximity", {})
            zone_max_distance = zone_proximity_config.get("max_distance", max_distance)

            nearest_zone_support = self._find_nearest_zone_support(level_price, fvg_zones)
            nearest_zone_resistance = self._find_nearest_zone_resistance(level_price, fvg_zones)

            zone_ticker = level_ticker or "Unknown"

            if direction == "bullish":
                # Bullish near demand zone = good
                if nearest_zone_support and nearest_zone_support["distance"] < zone_max_distance:
                    base_adj = zone_proximity_config.get("near_zone_support", 12)
                    depth_weight = self._calculate_zone_weight(nearest_zone_support["depth"])
                    adj = int(base_adj * depth_weight)
                    score += adj
                    tags.append(
                        f"near_zone_support:{nearest_zone_support['distance']:.1f}:depth={nearest_zone_support['depth']:.1f}:+{adj}"
                    )
                    trace.add_step(
                        "Near Demand Zone",
                        f"+{adj} ({nearest_zone_support['distance']:.1f} pts away, {nearest_zone_support['depth']:.1f} deep)",
                        adj,
                        against=f"{zone_ticker}:demand_zone",
                        reported_at=nearest_zone_support.get("created_at"),
                    )

                # Bullish into supply zone = bad
                if (
                    nearest_zone_resistance
                    and nearest_zone_resistance["distance"] < zone_max_distance
                ):
                    base_adj = zone_proximity_config.get("into_zone_resistance", -15)
                    depth_weight = self._calculate_zone_weight(nearest_zone_resistance["depth"])
                    adj = int(base_adj * depth_weight)
                    score += adj
                    tags.append(
                        f"into_zone_resistance:{nearest_zone_resistance['distance']:.1f}:depth={nearest_zone_resistance['depth']:.1f}:{adj}"
                    )
                    trace.add_step(
                        "Into Supply Zone",
                        f"{adj} ({nearest_zone_resistance['distance']:.1f} pts away, {nearest_zone_resistance['depth']:.1f} deep)",
                        adj,
                        against=f"{zone_ticker}:supply_zone",
                        reported_at=nearest_zone_resistance.get("created_at"),
                    )

            elif direction == "bearish":
                # Bearish near supply zone = good
                if (
                    nearest_zone_resistance
                    and nearest_zone_resistance["distance"] < zone_max_distance
                ):
                    base_adj = zone_proximity_config.get("near_zone_resistance", 12)
                    depth_weight = self._calculate_zone_weight(nearest_zone_resistance["depth"])
                    adj = int(base_adj * depth_weight)
                    score += adj
                    tags.append(
                        f"near_zone_resistance:{nearest_zone_resistance['distance']:.1f}:depth={nearest_zone_resistance['depth']:.1f}:+{adj}"
                    )
                    trace.add_step(
                        "Near Supply Zone",
                        f"+{adj} ({nearest_zone_resistance['distance']:.1f} pts away, {nearest_zone_resistance['depth']:.1f} deep)",
                        adj,
                        against=f"{zone_ticker}:supply_zone",
                        reported_at=nearest_zone_resistance.get("created_at"),
                    )

                # Bearish into demand zone = bad
                if nearest_zone_support and nearest_zone_support["distance"] < zone_max_distance:
                    base_adj = zone_proximity_config.get("into_zone_support", -15)
                    depth_weight = self._calculate_zone_weight(nearest_zone_support["depth"])
                    adj = int(base_adj * depth_weight)
                    score += adj
                    tags.append(
                        f"into_zone_support:{nearest_zone_support['distance']:.1f}:depth={nearest_zone_support['depth']:.1f}:{adj}"
                    )
                    trace.add_step(
                        "Into Demand Zone",
                        f"{adj} ({nearest_zone_support['distance']:.1f} pts away, {nearest_zone_support['depth']:.1f} deep)",
                        adj,
                        against=f"{zone_ticker}:demand_zone",
                        reported_at=nearest_zone_support.get("created_at"),
                    )

        # === Stage 3: Market Conditions (if available) ===
        if not market_conditions:
            trace.add_step(
                "Market Conditions",
                "Not available",
            )
        else:
            conditions_config = config.get("conditions", {})

            # Extract conditions ticker and timestamp for traceability
            # Use the ticker from conditions (may be fallback e.g., MES1 for SPX)
            # If not present, use level_ticker or "Unknown"
            conditions_ticker = market_conditions.get("ticker", level_ticker or "Unknown")
            conditions_reported_at = market_conditions.get("created_at")

            # BLOCKERS (immediate rejection)
            # 1. Low volatility blocker
            if market_conditions.get("volatility_percentile") is not None:
                vol_threshold = conditions_config.get("min_volatility_percentile", 25)
                if market_conditions["volatility_percentile"] < vol_threshold:
                    trace.add_blocker(
                        "Volatility Check",
                        f"{market_conditions['volatility_percentile']}%ile < {vol_threshold}%ile threshold",
                        against=f"{conditions_ticker}:volatility",
                        reported_at=conditions_reported_at,
                    )
                    return TradeAlertQualificationResult(
                        action="skip",
                        qualified_score=score,
                        raw_score=raw_score,
                        tags=tags
                        + [
                            f"blocked:low_volatility:{market_conditions['volatility_percentile']}%ile"
                        ],
                        skip_reason=f"volatility {market_conditions['volatility_percentile']}%ile < {vol_threshold}",
                        nearest_support=nearest_support,
                        nearest_resistance=nearest_resistance,
                        confluence_count=confluence_count,
                        level_context_breakdown=level_context_breakdown,
                        qualification_trace=trace.build("disqualified"),
                    )
                else:
                    trace.add_step(
                        "Volatility Check",
                        f"Pass ({market_conditions['volatility_percentile']}%ile)",
                        against=f"{conditions_ticker}:volatility",
                        reported_at=conditions_reported_at,
                    )
            else:
                trace.add_step(
                    "Volatility Check",
                    "N/A (not reported)",
                    against=f"{conditions_ticker}:volatility",
                    reported_at=conditions_reported_at,
                )

            # 2. Freight train momentum (accelerating against reversal direction)
            # Now applies a confidence penalty instead of blocking outright
            mom_state = market_conditions.get("momentum_state")
            freight_train_penalty = conditions_config.get("freight_train_penalty", -25)
            if mom_state:
                # Bullish reversal into strong bear acceleration = penalty
                if direction == "bullish" and mom_state == "BearAccel":
                    score += freight_train_penalty
                    tags.append(f"freight_train:{mom_state}:{freight_train_penalty}")
                    trace.add_step(
                        "Freight Train Penalty",
                        f"{freight_train_penalty} (Bullish into {mom_state})",
                        freight_train_penalty,
                        against=f"{conditions_ticker}:{mom_state}",
                        reported_at=conditions_reported_at,
                    )
                # Bearish reversal into strong bull acceleration = penalty
                elif direction == "bearish" and mom_state == "BullAccel":
                    score += freight_train_penalty
                    tags.append(f"freight_train:{mom_state}:{freight_train_penalty}")
                    trace.add_step(
                        "Freight Train Penalty",
                        f"{freight_train_penalty} (Bearish into {mom_state})",
                        freight_train_penalty,
                        against=f"{conditions_ticker}:{mom_state}",
                        reported_at=conditions_reported_at,
                    )
                else:
                    trace.add_step(
                        "Momentum Check",
                        f"Pass ({mom_state})",
                        against=f"{conditions_ticker}:{mom_state}",
                        reported_at=conditions_reported_at,
                    )
            else:
                trace.add_step(
                    "Momentum Check",
                    "N/A (not reported)",
                    against=f"{conditions_ticker}:momentum",
                    reported_at=conditions_reported_at,
                )

            # BOOSTERS (enhance confidence)
            # 1. Opinion score boost
            if market_conditions.get("opinion_score") is not None:
                opinion = market_conditions["opinion_score"]
                opinion_config = conditions_config.get("opinion_boost", {})

                if opinion >= C.OPINION_PRIME_THRESHOLD:
                    adj = opinion_config.get("prime", 20)
                    score += adj
                    tags.append(f"conditions:prime:{opinion}:+{adj}")
                    trace.add_step(
                        "Prime Conditions",
                        f"+{adj} (opinion {opinion:.1f})",
                        adj,
                        against=f"{conditions_ticker}:opinion",
                        reported_at=conditions_reported_at,
                    )
                elif opinion >= C.OPINION_DEVELOPING_THRESHOLD:
                    adj = opinion_config.get("developing", 10)
                    score += adj
                    tags.append(f"conditions:developing:{opinion}:+{adj}")
                    trace.add_step(
                        "Developing Conditions",
                        f"+{adj} (opinion {opinion:.1f})",
                        adj,
                        against=f"{conditions_ticker}:opinion",
                        reported_at=conditions_reported_at,
                    )
                elif opinion < C.OPINION_WEAK_THRESHOLD:
                    adj = opinion_config.get("weak", -15)
                    score += adj
                    tags.append(f"conditions:weak:{opinion}:{adj}")
                    trace.add_step(
                        "Weak Conditions",
                        f"{adj} (opinion {opinion:.1f})",
                        adj,
                        against=f"{conditions_ticker}:opinion",
                        reported_at=conditions_reported_at,
                    )
                else:
                    # Neutral opinion - no effect
                    trace.add_step(
                        "Opinion Score",
                        f"Neutral ({opinion:.1f})",
                        against=f"{conditions_ticker}:opinion",
                        reported_at=conditions_reported_at,
                    )
            else:
                trace.add_step(
                    "Opinion Score",
                    "N/A (not reported)",
                    against=f"{conditions_ticker}:opinion",
                    reported_at=conditions_reported_at,
                )

            # 2. Overextension boost (rubber band effect)
            overext = market_conditions.get("overextension")
            if overext is not None:
                overext_config = conditions_config.get("overextension_boost", {})

                if overext >= C.OVEREXTENSION_EXTREME:
                    adj = overext_config.get("extreme", 15)
                    score += adj
                    tags.append(f"overext:extreme:{overext:.1f}:+{adj}")
                    trace.add_step(
                        "Extreme Overextension",
                        f"+{adj} ({overext:.1f}σ)",
                        adj,
                        against=f"{conditions_ticker}:overextension",
                        reported_at=conditions_reported_at,
                    )
                elif overext >= C.OVEREXTENSION_HIGH:
                    adj = overext_config.get("high", 10)
                    score += adj
                    tags.append(f"overext:high:{overext:.1f}:+{adj}")
                    trace.add_step(
                        "High Overextension",
                        f"+{adj} ({overext:.1f}σ)",
                        adj,
                        against=f"{conditions_ticker}:overextension",
                        reported_at=conditions_reported_at,
                    )
                else:
                    # Normal overextension - no effect
                    trace.add_step(
                        "Overextension",
                        f"Normal ({overext:.1f}σ)",
                        against=f"{conditions_ticker}:overextension",
                        reported_at=conditions_reported_at,
                    )
            else:
                trace.add_step(
                    "Overextension",
                    "N/A (not reported)",
                    against=f"{conditions_ticker}:overextension",
                    reported_at=conditions_reported_at,
                )

            # 3. Deceleration boost (trend fading)
            if mom_state:
                decel_boost = conditions_config.get("deceleration_boost", 10)
                if (direction == "bullish" and mom_state == "BearDecel") or (
                    direction == "bearish" and mom_state == "BullDecel"
                ):
                    score += decel_boost
                    tags.append(f"momentum:decel:{mom_state}:+{decel_boost}")
                    trace.add_step(
                        "Trend Deceleration",
                        f"+{decel_boost} ({mom_state})",
                        decel_boost,
                        against=f"{conditions_ticker}:{mom_state}",
                        reported_at=conditions_reported_at,
                    )
                else:
                    # No favorable deceleration
                    trace.add_step(
                        "Trend Deceleration",
                        f"N/A ({mom_state})",
                        against=f"{conditions_ticker}:{mom_state}",
                        reported_at=conditions_reported_at,
                    )
            else:
                trace.add_step(
                    "Trend Deceleration",
                    "N/A (no momentum data)",
                    against=f"{conditions_ticker}:momentum",
                    reported_at=conditions_reported_at,
                )

        # === Stage 4: FVG zone check ===
        fvg_applied = False
        if fvg_zones:
            fvg_result = self._check_fvg_zones(level_price, direction, fvg_zones)
            if fvg_result:
                fvg_config = config.get("fvg", {})
                adj = fvg_config.get("in_zone_bonus", 10)
                score += adj
                tags.append(f"in_fvg:{fvg_result['direction']}:{adj}")
                # FVG zones include created_at from database
                fvg_ticker = level_ticker or "Unknown"
                fvg_created = fvg_result.get("created_at")
                trace.add_step(
                    "In FVG Zone",
                    f"+{adj} ({fvg_result['direction']} zone)",
                    adj,
                    against=f"{fvg_ticker}:FVG",
                    reported_at=fvg_created,
                )
                fvg_applied = True
            else:
                trace.add_step(
                    "FVG Zone",
                    f"Not in aligned zone ({len(fvg_zones)} zones active)",
                )
                fvg_applied = True

        if not fvg_applied:
            trace.add_step(
                "FVG Zone",
                "N/A (no active zones)",
            )

        # === Stage 4b: FVGREV zone depth bonus ===
        # For FVGREV alerts, add bonus if price hasn't penetrated too deeply into the zone
        alert_source = alert.get("source", "")
        metadata = alert.get("metadata")
        if alert_source == "FVGREV" and metadata is not None:
            # FVGRevAlertMetadata has required fields: zone_low, zone_high, cancel_pending_price
            zone_low = metadata["zone_low"]
            zone_high = metadata["zone_high"]
            alert_price = alert.get("price")

            if alert_price is not None:
                # Convert to float for arithmetic (alert_price can be float or Decimal)
                zone_high_f = float(zone_high)
                zone_low_f = float(zone_low)
                alert_price_f = float(alert_price)
                zone_height = zone_high_f - zone_low_f
                if zone_height > 0:
                    # Calculate penetration percentage based on direction
                    # Bullish: demand zone, penetration is from zone_high downward
                    # Bearish: supply zone, penetration is from zone_low upward
                    if direction == "bullish":
                        penetration = zone_high_f - alert_price_f
                    else:  # bearish
                        penetration = alert_price_f - zone_low_f

                    penetration_pct = (penetration / zone_height) * 100
                    penetration_pct = max(0, min(100, penetration_pct))  # Clamp to 0-100

                    fvgrev_config = config.get("fvgrev", {})
                    depth_threshold = fvgrev_config.get("zone_depth_threshold_pct", 50)
                    depth_bonus = fvgrev_config.get("zone_depth_bonus", 10)

                    if penetration_pct <= depth_threshold:
                        score += depth_bonus
                        tags.append(f"fvgrev_shallow:{penetration_pct:.0f}%:+{depth_bonus}")
                        trace.add_step(
                            "FVGREV Zone Depth",
                            f"+{depth_bonus} (shallow {penetration_pct:.0f}% penetration)",
                            depth_bonus,
                            against=f"{level_ticker or 'Unknown'}:FVGREV_zone",
                        )
                    else:
                        trace.add_step(
                            "FVGREV Zone Depth",
                            f"No bonus ({penetration_pct:.0f}% > {depth_threshold}% threshold)",
                            against=f"{level_ticker or 'Unknown'}:FVGREV_zone",
                        )
                else:
                    trace.add_step(
                        "FVGREV Zone Depth",
                        "N/A (invalid zone height)",
                    )
            else:
                trace.add_step(
                    "FVGREV Zone Depth",
                    "N/A (missing zone data)",
                )

        # === Stage 5: Record alert time (no multiplier applied) ===
        # Time-based multipliers were removed as market conditions from TradingView
        # already capture volatility and session patterns.
        current_datetime = alert_time if alert_time else datetime.now(self.tz)
        time_pt = _format_time_pt(current_datetime)
        trace.add_step(
            f"Alert Time ({time_pt})",
            "Recorded (no adjustment)",
            against="time:session",
            reported_at=current_datetime,
        )

        # === Stage 6: Custom rules from config ===
        custom_rules = config.get("custom_rules", [])
        for rule in custom_rules:
            rule_result = self._apply_custom_rule(
                rule, alert, levels, level_price, current_datetime.time()
            )
            if rule_result:
                adj = rule_result.get("adjustment", 0)
                score += adj
                tag = rule_result.get("tag")
                if tag is not None:
                    tags.append(tag)

                rule_name = rule.get("name", "custom")
                if adj != 0:
                    # Custom rules may check various conditions
                    trace.add_step(
                        f"Rule: {rule_name}",
                        f"{adj:+d}",
                        adj,
                        against=f"rule:{rule_name}",
                        reported_at=current_datetime,
                    )

        # === Stage 7: Final gating ===
        rejection, rejection_level = self._check_hard_rejections(alert, levels, level_price, config)
        if rejection:
            # Get level info for traceability if a level caused the rejection
            rejection_against = None
            rejection_reported_at = None
            if rejection_level:
                _, lvl_ticker, lvl_created = get_level_info(rejection_level)
                rejection_against = f"{lvl_ticker}:{rejection_level}"
                rejection_reported_at = lvl_created
            trace.add_blocker(
                "Hard Rejection",
                rejection,
                against=rejection_against,
                reported_at=rejection_reported_at,
            )
            return TradeAlertQualificationResult(
                action="skip",
                qualified_score=score,
                raw_score=raw_score,
                tags=tags,
                skip_reason=rejection,
                nearest_support=nearest_support,
                nearest_resistance=nearest_resistance,
                confluence_count=confluence_count,
                level_context_breakdown=level_context_breakdown,
                qualification_trace=trace.build("disqualified"),
            )

        # Clamp values (no upper cap on confidence)
        score = max(0, score)

        # === Stage 7: Min Score Threshold check ===
        if "min_qualified_trade_alert_score" not in config:
            raise ValueError(
                "min_qualified_trade_alert_score not set in qualifier config - profile must specify this"
            )
        min_score = config["min_qualified_trade_alert_score"]
        if score < min_score:
            trace.add_step(
                "Min Score Threshold",
                f"DISQUALIFIED ({score} < {min_score})",
                against="profile:min_qualified_trade_alert_score",
            )
            return TradeAlertQualificationResult(
                action="skip",
                qualified_score=score,
                raw_score=raw_score,
                tags=tags + [f"below_min_score:{score}<{min_score}"],
                skip_reason=f"score {score} < min {min_score}",
                nearest_support=nearest_support,
                nearest_resistance=nearest_resistance,
                confluence_count=confluence_count,
                level_context_breakdown=level_context_breakdown,
                qualification_trace=trace.build("disqualified"),
            )

        # Passed min score check
        trace.add_step(
            "Min Score Threshold",
            f"QUALIFIED ({score} >= {min_score})",
            against="profile:min_qualified_trade_alert_score",
        )

        # === Stages 8-13: Trade Gating (if context provided) ===
        if gating_context is not None:
            gate_result = self._apply_trade_gates(
                alert,
                score,
                raw_score,
                tags,
                gating_context,
                trace,
                nearest_support,
                nearest_resistance,
                confluence_count,
                level_context_breakdown,
            )
            if gate_result is not None:
                return gate_result

        return TradeAlertQualificationResult(
            action="trade",
            qualified_score=score,
            raw_score=raw_score,
            tags=tags,
            nearest_support=nearest_support,
            nearest_resistance=nearest_resistance,
            confluence_count=confluence_count,
            level_context_breakdown=level_context_breakdown,
            qualification_trace=trace.build("qualified"),
        )

    def _assess_data_completeness(
        self,
        levels: LevelsDict,
        market_conditions: Optional[MarketConditionsDict],
        fvg_zones: Optional[list[FVGZoneDict]],
    ) -> DataCompletenessDict:
        """
        Assess what qualification data is available.

        This is shown as the first step in the qualification trace to help
        diagnose cases where qualification is degraded due to missing data.

        Returns:
            Dict with 'missing' list of missing data categories
        """
        missing: list[str] = []

        # Check for significant levels (KDL/MPL source)
        if not levels:
            missing.append("levels")
        else:
            # Check for at least some static session levels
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

        # Check for market conditions
        if not market_conditions:
            missing.append("conditions")

        # Zones are optional - don't mark as missing if not present
        # They just won't contribute to proximity scoring

        return {"missing": missing}

    def _calculate_level_context(
        self, price: float, levels: LevelsDict, direction: str, ticker: Optional[str] = None
    ) -> LevelContextResultDict:
        """
        Calculate level context score with direction-aware weighted scoring.

        This replaces both directional bias and confluence with a unified approach:
        - Finds all weighted levels within threshold distance
        - Scores each level based on direction alignment
        - Support below for bullish = bonus, resistance above for bullish = penalty
        - Resistance above for bearish = bonus, support below for bearish = penalty

        Returns:
            Dict with:
                - score: final capped adjustment
                - raw_score: uncapped total
                - breakdown: list of {name, price, distance, side, weight, contribution}
                - nearby_count: total levels found nearby
        """
        level_context_config = self.config.get("level_context", {})
        threshold_config = level_context_config.get("threshold", C.LEVEL_CONTEXT_THRESHOLD)

        # Resolve threshold - can be a simple float or dict with per-ticker values
        if isinstance(threshold_config, dict):
            threshold = float(
                threshold_config.get(ticker or "default", threshold_config.get("default", 3))
            )
        else:
            threshold = float(threshold_config)
        resistance_penalty = float(
            level_context_config.get("resistance_penalty", C.LEVEL_CONTEXT_RESISTANCE_PENALTY)
        )
        max_bonus = int(level_context_config.get("max_bonus", C.LEVEL_CONTEXT_MAX_BONUS))
        max_penalty = int(level_context_config.get("max_penalty", C.LEVEL_CONTEXT_MAX_PENALTY))
        weights: dict[str, float] = level_context_config.get("weights", {})

        breakdown: list[LevelContextBreakdownDict] = []
        raw_score: float = 0.0

        for level_name, level_data in levels.items():
            # Handle both old format (price directly) and new format (dict with price/display_name)
            if isinstance(level_data, dict):
                level_price = level_data.get("price")
            else:
                level_price = level_data

            if level_price is None:
                continue

            distance = abs(price - level_price)
            if distance > threshold:
                continue

            # Get weight for this level (default 1 if not configured)
            weight = weights.get(level_name, C.DEFAULT_LEVEL_WEIGHT)
            if weight == 0:
                continue

            # Determine if level is above or below price
            is_below = level_price < price
            is_above = level_price > price

            # Classify the level role based on direction
            # For bullish: support below = good (+), resistance above = bad (-)
            # For bearish: resistance above = good (+), support below = bad (-)
            contribution: float = 0.0
            role = "neutral"

            if direction == "bullish":
                if is_below:
                    # Level below price acts as support for bullish = good
                    contribution = weight
                    role = "support"
                elif is_above:
                    # Level above price acts as resistance for bullish = bad
                    contribution = -weight * resistance_penalty
                    role = "resistance"
            elif direction == "bearish":
                if is_above:
                    # Level above price acts as resistance for bearish = good
                    contribution = weight
                    role = "resistance"
                elif is_below:
                    # Level below price acts as support for bearish = bad
                    contribution = -weight * resistance_penalty
                    role = "support"

            if contribution != 0:
                raw_score += contribution
                breakdown.append(
                    LevelContextBreakdownDict(
                        name=level_name,
                        price=level_price,
                        distance=round(distance, 2),
                        side="below" if is_below else "above",
                        weight=weight,
                        role=role,
                        contribution=round(contribution, 1),
                    )
                )

        # Sort breakdown by absolute contribution (most impactful first)
        breakdown.sort(key=lambda x: abs(x["contribution"]), reverse=True)

        # Cap the score
        score = max(max_penalty, min(max_bonus, raw_score))

        return {
            "score": int(round(score)),
            "raw_score": round(raw_score, 1),
            "breakdown": breakdown,
            "nearby_count": len(breakdown),
        }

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
        - Support: levels BELOW current price (price is above them)
        - Resistance: levels ABOVE current price (price is below them)

        Args:
            price: Current price
            levels: Levels dict (can be {name: price} or {name: {price, display_name}})
            level_type: "support" or "resistance"
            direction: Trade direction (unused - kept for API compatibility)

        Returns:
            Dict with name, price, distance, side (above/below), or None if not found
        """
        nearest: Optional[NearestLevelDict] = None
        min_distance = float("inf")

        for name, level_data in levels.items():
            # Handle both old format (price directly) and new format (dict with price/display_name)
            if isinstance(level_data, dict):
                level_price = level_data.get("price")
            else:
                level_price = level_data
            if not level_price:
                continue

            # Dynamic classification based on price position
            is_below_price = level_price < price
            is_above_price = level_price > price

            # Support = levels below price, Resistance = levels above price
            if level_type == "support" and not is_below_price:
                continue  # Skip levels that aren't below price (not support)
            if level_type == "resistance" and not is_above_price:
                continue  # Skip levels that aren't above price (not resistance)

            distance = abs(price - level_price)
            if distance < min_distance:
                min_distance = distance
                nearest = {
                    "name": name,
                    "price": level_price,
                    "distance": round(distance, 2),
                    # "side" indicates where PRICE is relative to level
                    # For support (level below): price is "above" the level
                    # For resistance (level above): price is "below" the level
                    "side": "above" if price > level_price else "below",
                }

        return nearest

    def _count_nearby_levels(
        self, price: float, levels: Mapping[str, float], threshold: float
    ) -> int:
        """Count how many levels are within threshold distance."""
        count = 0
        for _name, level_price in levels.items():
            if level_price and abs(price - level_price) <= threshold:
                count += 1
        return count

    def _find_nearest_zone_support(
        self, price: float, fvg_zones: list[FVGZoneDict]
    ) -> Optional[ZoneInfoDict]:
        """
        Find the nearest demand zone below price.

        Demand zones act as support - buyers step in at the top of the zone.
        Returns the nearest demand zone where top_price < current_price.

        Args:
            price: Current price
            fvg_zones: Active FVG zones from database

        Returns:
            Dict with zone info including depth (top - bottom) for weighting, or None
        """
        nearest: Optional[ZoneInfoDict] = None
        min_distance = float("inf")

        for zone in fvg_zones:
            if zone.get("filled"):
                continue

            zone_name = zone.get("direction", zone.get("name", ""))
            if zone_name != "demand":
                continue

            zone_top = float(zone.get("top", zone.get("top_price", 0)))
            zone_bottom = float(zone.get("bottom", zone.get("bottom_price", 0)))

            # Demand zone must be below price to act as support
            if zone_top >= price:
                continue

            # Distance to the top of the demand zone (where price would touch first)
            distance = price - zone_top
            if distance < min_distance:
                min_distance = distance
                depth = zone_top - zone_bottom
                created_at = zone.get("timestamp") or zone.get("created_at")
                nearest = ZoneInfoDict(
                    name="demand_zone",
                    type="demand",
                    top=zone_top,
                    bottom=zone_bottom,
                    distance=round(distance, 2),
                    depth=round(depth, 2),
                    created_at=created_at,
                )

        return nearest

    def _find_nearest_zone_resistance(
        self, price: float, fvg_zones: list[FVGZoneDict]
    ) -> Optional[ZoneInfoDict]:
        """
        Find the nearest supply zone above price.

        Supply zones act as resistance - sellers step in at the bottom of the zone.
        Returns the nearest supply zone where bottom_price > current_price.

        Args:
            price: Current price
            fvg_zones: Active FVG zones from database

        Returns:
            Dict with zone info including depth (top - bottom) for weighting, or None
        """
        nearest: Optional[ZoneInfoDict] = None
        min_distance = float("inf")

        for zone in fvg_zones:
            if zone.get("filled"):
                continue

            zone_name = zone.get("direction", zone.get("name", ""))
            if zone_name != "supply":
                continue

            zone_top = float(zone.get("top", zone.get("top_price", 0)))
            zone_bottom = float(zone.get("bottom", zone.get("bottom_price", 0)))

            # Supply zone must be above price to act as resistance
            if zone_bottom <= price:
                continue

            # Distance to the bottom of the supply zone (where price would touch first)
            distance = zone_bottom - price
            if distance < min_distance:
                min_distance = distance
                depth = zone_top - zone_bottom
                created_at = zone.get("timestamp") or zone.get("created_at")
                nearest = ZoneInfoDict(
                    name="supply_zone",
                    type="supply",
                    top=zone_top,
                    bottom=zone_bottom,
                    distance=round(distance, 2),
                    depth=round(depth, 2),
                    created_at=created_at,
                )

        return nearest

    def _calculate_zone_weight(self, depth: float, base_weight: float = 1.0) -> float:
        """
        Calculate weight for a zone based on its depth.

        Deeper zones = more significant = higher weight.
        Cap at 2x to prevent extreme adjustments.

        Args:
            depth: Zone depth in points (top - bottom)
            base_weight: Base weight to multiply (default 1.0)

        Returns:
            Weight multiplier (1.0 to 2.0)
        """
        # Scale depth: 5 points = 1.0x, 10 points = 2.0x (capped)
        depth_weight = min(depth / 5.0, 2.0)
        return max(base_weight, depth_weight)

    def _check_fvg_zones(
        self, price: float, direction: str, fvg_zones: list[FVGZoneDict]
    ) -> Optional[FVGZoneDict]:
        """
        Check if price is in a favorable FVG zone.

        Bullish alert in bullish FVG (unfilled) = good
        Bearish alert in bearish FVG (unfilled) = good
        """
        for zone in fvg_zones:
            if zone.get("filled"):
                continue

            zone_top = zone.get("top", 0)
            zone_bottom = zone.get("bottom", 0)
            zone_direction = zone.get("direction", "")

            # Price is in the zone
            if zone_bottom <= price <= zone_top:
                # Aligned direction
                if zone_direction == direction:
                    return zone

        return None

    def _apply_custom_rule(
        self,
        rule: CustomRuleDict,
        alert: ParsedTradeAlertDict,
        levels: LevelsDict,
        price: float,
        current_time: time,
    ) -> Optional[CustomRuleResultDict]:
        """Apply a custom rule from config."""
        condition = rule.get("condition", {})

        # Check direction match
        if "direction" in condition:
            if alert.get("direction") != condition["direction"]:
                return None

        # Helper to get price from level data
        def get_level_price(level_name: str) -> Optional[float]:
            level_data = levels.get(level_name)
            if level_data is None:
                return None
            if isinstance(level_data, dict):
                return level_data.get("price")
            return level_data

        # Check price above levels
        price_above = condition.get("price_above")
        if price_above is not None and isinstance(price_above, list):
            for level_name in price_above:
                if isinstance(level_name, str):
                    level_price = get_level_price(level_name)
                    if level_price is not None and price <= level_price:
                        return None

        # Check price below levels
        price_below = condition.get("price_below")
        if price_below is not None and isinstance(price_below, list):
            for level_name in price_below:
                if isinstance(level_name, str):
                    level_price = get_level_price(level_name)
                    if level_price is not None and price >= level_price:
                        return None

        # Check time range
        parsed_range = condition.get("_parsed_time_range")
        if parsed_range is not None and isinstance(parsed_range, tuple) and len(parsed_range) == 2:
            start, end = parsed_range
            if isinstance(start, time) and isinstance(end, time):
                if not (start <= current_time < end):
                    return None

        # All conditions met - apply rule
        return CustomRuleResultDict(
            adjustment=rule.get("adjustment", 0),
            stop_modifier=rule.get("stop_modifier"),
            target_modifier=rule.get("target_modifier"),
            tag=f"rule:{rule.get('name', 'custom')}",
        )

    def _apply_trade_gates(
        self,
        alert: ParsedTradeAlertDict,
        score: int,
        raw_score: int,
        tags: list[str],
        ctx: TradeGatingContext,
        trace: "QualificationTrace",
        nearest_support: Optional[NearestLevelDict],
        nearest_resistance: Optional[NearestLevelDict],
        confluence_count: int,
        level_context_breakdown: list[LevelContextBreakdownDict],
    ) -> Optional[TradeAlertQualificationResult]:
        """
        Apply trade gating checks (Stages 8-13).

        These run AFTER scoring and min score pass. They check external conditions
        (market hours, open trades, etc.) that determine whether the trade can proceed.

        Returns:
            TradeAlertQualificationResult if gated (skip or confirmation_required),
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
                qualified_score=score,
                raw_score=raw_score,
                tags=tags,
                skip_reason=skip_reason,
                nearest_support=nearest_support,
                nearest_resistance=nearest_resistance,
                confluence_count=confluence_count,
                level_context_breakdown=level_context_breakdown,
                qualification_trace=trace.build(trace_outcome),
            )

        # === Stage 8: Market hours ===
        if not is_market_hours_for_ticker(ticker, ctx.current_time, ctx.system_timezone):
            reason = "outside_market_hours"
            trace.add_blocker("Market Hours", f"Outside market hours for {ticker}")
            return _make_result("skip", reason, "disqualified")

        trace.add_step("Market Hours", f"Open for {ticker}")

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
        if ctx.open_trade_count >= ctx.max_open_trades:
            reason = f"max_trades_{ctx.max_open_trades}_reached"
            trace.add_blocker(
                "Max Open Trades",
                f"{ctx.open_trade_count}/{ctx.max_open_trades} trades open",
            )
            return _make_result("skip", reason, "disqualified")

        trace.add_step(
            "Max Open Trades",
            f"Pass ({ctx.open_trade_count}/{ctx.max_open_trades})",
        )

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

        # === Stage 12: Last entry time ===
        if ctx.last_entry_time is not None:
            parts = ctx.last_entry_time.split(":")
            last_entry = time(int(parts[0]), int(parts[1]))
            current_time = ctx.current_time.time()
            if current_time >= last_entry:
                reason = "past_last_entry_time"
                trace.add_step(
                    "Last Entry Time",
                    f"Past {ctx.last_entry_time} → requires confirmation",
                )
                return _make_result("confirmation_required", reason, "confirmation_required")

            trace.add_step("Last Entry Time", f"Before {ctx.last_entry_time}")
        else:
            trace.add_step("Last Entry Time", "N/A (not configured)")

        # === Stage 13: Require approval ===
        if ctx.require_approval:
            reason = "require_approval_enabled"
            trace.add_step("Require Approval", "Enabled → requires confirmation")
            return _make_result("confirmation_required", reason, "confirmation_required")

        trace.add_step("Require Approval", "Not required")

        # All gates passed
        return None

    def _check_hard_rejections(
        self,
        alert: ParsedTradeAlertDict,
        levels: LevelsDict,
        price: float,
        config: QualificationConfigDict,
    ) -> tuple[Optional[str], Optional[str]]:
        """
        Check for hard rejection conditions.

        Levels are classified dynamically based on price position:
        - Levels ABOVE current price act as resistance
        - Levels BELOW current price act as support

        Returns:
            Tuple of (rejection_reason, level_name) or (None, None) if no rejection.
        """
        rejections = config.get("hard_rejections", {})
        direction = alert.get("direction", "")

        # Reject bullish very close to resistance (levels above price)
        if direction == "bullish":
            reject_distance = rejections.get("bullish_at_resistance_distance", 2)
            for level_name, level_data in levels.items():
                if level_data:
                    level_price = (
                        level_data["price"] if isinstance(level_data, dict) else level_data
                    )
                    distance = level_price - price
                    # Level is above price (resistance) and very close
                    if 0 < distance < reject_distance:
                        return f"bullish_at_resistance:{level_name}:{distance:.1f}", level_name

        # Reject bearish very close to support (levels below price)
        if direction == "bearish":
            reject_distance = rejections.get("bearish_at_support_distance", 2)
            for level_name, level_data in levels.items():
                if level_data:
                    level_price = (
                        level_data["price"] if isinstance(level_data, dict) else level_data
                    )
                    distance = price - level_price
                    # Level is below price (support) and very close
                    if 0 < distance < reject_distance:
                        return f"bearish_at_support:{level_name}:{distance:.1f}", level_name

        return None, None
