"""
Trade Alert Qualifier for Keryx

Processes trade alerts through a configurable pipeline of rules
to adjust confidence, modify trade parameters, and filter trades.
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime, time
from typing import Optional

import pytz

from core.flowchart_builder import FlowchartBuilder
from utils.logger import log_debug, log_info

logger = logging.getLogger(__name__)


@dataclass
class TradeAlertQualificationResult:
    """Result of trade alert qualification pipeline."""

    action: str  # "trade", "skip"
    confidence: int
    original_confidence: int
    stop_loss_pct: float
    profit_target_pct: float
    tags: list = field(default_factory=list)
    skip_reason: Optional[str] = None

    # Context for analysis
    nearest_support: Optional[dict] = None
    nearest_resistance: Optional[dict] = None
    confluence_count: int = 0
    directional_bias: Optional[str] = None  # Deprecated, kept for compatibility
    level_context_breakdown: list = field(default_factory=list)

    # Flowchart trace for visualization
    flowchart_trace: Optional[dict] = None

    def to_dict(self) -> dict:
        return {
            "action": self.action,
            "confidence": self.confidence,
            "original_confidence": self.original_confidence,
            "stop_loss_pct": self.stop_loss_pct,
            "profit_target_pct": self.profit_target_pct,
            "tags": self.tags,
            "skip_reason": self.skip_reason,
            "nearest_support": self.nearest_support,
            "nearest_resistance": self.nearest_resistance,
            "confluence_count": self.confluence_count,
            "directional_bias": self.directional_bias,
            "level_context_breakdown": self.level_context_breakdown,
            "flowchart_trace": self.flowchart_trace,
        }


class TradeAlertQualifier:
    """
    Configurable trade alert qualification pipeline.

    Processes trade alerts through multiple stages:
    1. Directional bias calculation
    2. Support/resistance proximity
    3. Confluence scoring
    4. Time-of-day adjustments
    5. Custom rules from config
    6. Final gating
    """

    # Level classifications
    SUPPORT_LEVELS = [
        "prior_rth_low",
        "val",
        "on_low",
        "rthl",
        "settlement",
        "poc",
        "vpoc_1",
        "vpoc_2",
        "vpoc_3",
        "vpoc_4",
    ]

    RESISTANCE_LEVELS = [
        "prior_rth_high",
        "vah",
        "on_high",
        "rthh",
        "settlement",
        "poc",
        "vpoc_1",
        "vpoc_2",
        "vpoc_3",
        "vpoc_4",
    ]

    # Levels that act as both support and resistance (magnets)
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

    def __init__(self, config: dict, tz: pytz.timezone):
        """
        Initialize qualification engine.

        Args:
            config: Signal qualification configuration dict
            tz: Timezone for time-based rules
        """
        self.config = config
        self.tz = tz
        self.level_weights = {**self.DEFAULT_LEVEL_WEIGHTS, **config.get("level_weights", {})}

        # Parse time ranges for rules
        self.time_rules = self._parse_time_rules(config.get("time_rules", []))

        log_info("TradeAlertQualifier initialized: all alerts will be qualified")

    def _parse_time_rules(self, rules: list) -> list:
        """Parse time range strings into time objects."""
        parsed = []
        for rule in rules:
            if "time_range" in rule.get("condition", {}):
                start_str, end_str = rule["condition"]["time_range"]
                start = time(*map(int, start_str.split(":")))
                end = time(*map(int, end_str.split(":")))
                rule["condition"]["_parsed_time_range"] = (start, end)
            parsed.append(rule)
        return parsed

    def get_time_multiplier(self, current_datetime: datetime) -> float:
        """
        Calculate time-of-day multiplier for trade alert confidence.

        Returns a multiplier (0.5-1.3x) based on time of day:
        - Opening hour (9:30-10:00 ET): 1.2x boost
        - Power hour (3:00-4:00 ET): 1.3x boost
        - Doldrums (12:00-1:30 ET): configurable (default 0.85x)
        - Pre/post market: 0.5x penalty
        - Normal hours: 1.0x neutral

        Args:
            current_datetime: Current datetime (will be converted to ET)

        Returns:
            Multiplier value between 0.5 and 1.3
        """
        # Convert to Eastern Time for market hours logic
        et_tz = pytz.timezone("America/New_York")
        et_time = current_datetime.astimezone(et_tz).time()

        # Market hours in ET
        market_open = time(9, 30)  # 9:30 AM ET
        market_close = time(16, 0)  # 4:00 PM ET
        opening_hour_end = time(10, 0)  # 10:00 AM ET
        doldrums_start = time(12, 0)  # 12:00 PM ET (lunch)
        doldrums_end = time(13, 30)  # 1:30 PM ET
        power_hour_start = time(15, 0)  # 3:00 PM ET

        # Pre/post market penalty
        if et_time < market_open or et_time >= market_close:
            return 0.5

        # Doldrums period (lunch hour) - configurable multiplier
        if doldrums_start <= et_time < doldrums_end:
            time_config = self.config.get("time_adjustments", {})
            return time_config.get("lunch_doldrums_multiplier", 0.85)

        # Power hour - strong boost
        if et_time >= power_hour_start:
            return 1.3

        # Opening hour - moderate boost
        if et_time < opening_hour_end:
            return 1.2

        # Normal trading hours
        return 1.0

    def process(
        self,
        alert: dict,
        levels: dict,
        current_price: float,
        fvg_zones: list = None,
        override_config: dict = None,
        market_conditions: dict = None,
        level_ticker: str = None,
        get_price_func: callable = None,
        alert_time: datetime = None,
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
        config = {**self.config, **(override_config or {})}

        direction = alert.get("direction", "").lower()
        original_confidence = alert.get("confidence") or 50
        confidence = original_confidence
        tags = []

        # Initialize flowchart builder
        builder = FlowchartBuilder(direction, original_confidence)
        builder.add_start()

        # Base parameters (can be modified by rules)
        stop_loss_pct = config.get("stop_loss_pct", 30)
        profit_target_pct = config.get("profit_target_pct", 50)

        # Determine price to use for level evaluation
        # If levels are based on a different ticker (e.g., MES1! for SPX alerts),
        # use the cached price for that ticker
        level_price = current_price
        if level_ticker and get_price_func:
            cached_price = get_price_func(level_ticker)
            log_debug(
                f"Level price lookup: ticker={level_ticker}, "
                f"cached_price={cached_price}, type={type(cached_price).__name__}"
            )
            if cached_price and isinstance(cached_price, (int, float)):
                level_price = cached_price
                tags.append(f"level_price:{level_ticker}@{level_price:.2f}")
            else:
                log_debug(
                    f"Using alert price {current_price} for levels (no cached {level_ticker} price)"
                )

        # === Stage 1: Calculate level context (replaces bias + confluence) ===
        level_context = self._calculate_level_context(level_price, levels, direction)
        level_context_score = level_context["score"]
        level_context_breakdown = level_context["breakdown"]

        # Store for result
        confluence_count = level_context["nearby_count"]
        bias = None  # No longer calculating separate bias

        if level_context_score != 0:
            confidence += level_context_score
            tags.append(f"level_context:{level_context_score:+d}:{confluence_count}_levels")

            # Build detailed breakdown for flowchart
            breakdown_lines = []
            for item in level_context_breakdown[:5]:  # Show top 5 contributors
                sign = "+" if item["contribution"] > 0 else ""
                breakdown_lines.append(
                    f"{item['name']}: {sign}{item['contribution']} ({item['role']}, {item['distance']:.1f}pts)"
                )

            if len(level_context_breakdown) > 5:
                breakdown_lines.append(f"... +{len(level_context_breakdown) - 5} more levels")

            passed = level_context_score > 0
            builder.add_decision(
                "level_context",
                "Level Context",
                passed=passed,
                condition=f"{confluence_count} levels within threshold",
                value="\\n".join(breakdown_lines) if breakdown_lines else "No nearby levels",
                adjustment=level_context_score,
            )
        else:
            builder.add_process(
                "level_context",
                "Level Context Check",
                f"No significant level context ({confluence_count} levels nearby)",
            )

        # === Stage 2: Support/Resistance proximity ===
        nearest_support = self._find_nearest_level(level_price, levels, "support", direction)
        nearest_resistance = self._find_nearest_level(level_price, levels, "resistance", direction)

        proximity_config = config.get("proximity", {})
        max_distance = proximity_config.get("max_distance", 5)

        if direction == "bullish":
            # Bullish near support = good
            if nearest_support and nearest_support["distance"] < max_distance:
                if nearest_support["side"] == "above":
                    weight = self.level_weights.get(nearest_support["name"], 1.0)
                    adj = int(proximity_config.get("near_support", 15) * weight)
                    confidence += adj
                    tags.append(
                        f"near_support:{nearest_support['name']}:{nearest_support['distance']:.1f}:+{adj}"
                    )

                    builder.add_process(
                        "support_proximity",
                        "Near Support",
                        f"Level: {nearest_support['name']}\\nDistance: {nearest_support['distance']:.1f} pts\\nWeight: {weight:.1f}x",
                        adjustment=adj,
                    )

                    # Tighter stop when near support
                    stop_modifier = proximity_config.get("support_stop_modifier", -10)
                    stop_loss_pct = max(10, stop_loss_pct + stop_modifier)

            # Bullish into resistance = bad
            if nearest_resistance and nearest_resistance["distance"] < max_distance:
                if nearest_resistance["side"] == "below":
                    weight = self.level_weights.get(nearest_resistance["name"], 1.0)
                    adj = int(proximity_config.get("into_resistance", -20) * weight)
                    confidence += adj
                    tags.append(
                        f"into_resistance:{nearest_resistance['name']}:{nearest_resistance['distance']:.1f}:{adj}"
                    )

                    builder.add_decision(
                        "resistance_proximity",
                        "Into Resistance",
                        passed=False,
                        condition=f"Level: {nearest_resistance['name']}\\nDistance: {nearest_resistance['distance']:.1f} pts\\nWeight: {weight:.1f}x",
                        value="PENALTY",
                        adjustment=adj,
                    )

        elif direction == "bearish":
            # Bearish near resistance = good
            if nearest_resistance and nearest_resistance["distance"] < max_distance:
                if nearest_resistance["side"] == "below":
                    weight = self.level_weights.get(nearest_resistance["name"], 1.0)
                    adj = int(proximity_config.get("near_resistance", 15) * weight)
                    confidence += adj
                    tags.append(
                        f"near_resistance:{nearest_resistance['name']}:{nearest_resistance['distance']:.1f}:+{adj}"
                    )

                    builder.add_process(
                        "resistance_proximity",
                        "Near Resistance",
                        f"Level: {nearest_resistance['name']}\\nDistance: {nearest_resistance['distance']:.1f} pts\\nWeight: {weight:.1f}x",
                        adjustment=adj,
                    )

                    stop_modifier = proximity_config.get("resistance_stop_modifier", -10)
                    stop_loss_pct = max(10, stop_loss_pct + stop_modifier)

            # Bearish into support = bad
            if nearest_support and nearest_support["distance"] < max_distance:
                if nearest_support["side"] == "above":
                    weight = self.level_weights.get(nearest_support["name"], 1.0)
                    adj = int(proximity_config.get("into_support", -20) * weight)
                    confidence += adj
                    tags.append(
                        f"into_support:{nearest_support['name']}:{nearest_support['distance']:.1f}:{adj}"
                    )

                    builder.add_decision(
                        "support_proximity",
                        "Into Support",
                        passed=False,
                        condition=f"Level: {nearest_support['name']}\\nDistance: {nearest_support['distance']:.1f} pts\\nWeight: {weight:.1f}x",
                        value="PENALTY",
                        adjustment=adj,
                    )

        # === Stage 3: Market Conditions (if available) ===
        if market_conditions:
            conditions_config = config.get("conditions", {})

            # BLOCKERS (immediate rejection)
            # 1. Low volatility - need movement for 0DTE to pay
            if market_conditions.get("volatility_percentile"):
                vol_threshold = conditions_config.get("min_volatility_percentile", 25)
                if market_conditions["volatility_percentile"] < vol_threshold:
                    builder.add_blocker(
                        "volatility_blocker",
                        "Low Volatility",
                        f"Volatility {market_conditions['volatility_percentile']}%ile < {vol_threshold}%ile threshold",
                    )
                    builder.add_end("skip", confidence)
                    return TradeAlertQualificationResult(
                        action="skip",
                        confidence=confidence,
                        original_confidence=original_confidence,
                        stop_loss_pct=stop_loss_pct,
                        profit_target_pct=profit_target_pct,
                        tags=tags
                        + [
                            f"blocked:low_volatility:{market_conditions['volatility_percentile']}%ile"
                        ],
                        skip_reason=f"volatility {market_conditions['volatility_percentile']}%ile < {vol_threshold}",
                        nearest_support=nearest_support,
                        nearest_resistance=nearest_resistance,
                        confluence_count=confluence_count,
                        directional_bias=bias,
                        level_context_breakdown=level_context_breakdown,
                        flowchart_trace=builder.build(),
                    )
                else:
                    builder.add_decision(
                        "volatility_check",
                        "Volatility Check",
                        passed=True,
                        condition=f"{market_conditions['volatility_percentile']}%ile >= {vol_threshold}%ile",
                        value="PASS",
                    )

            # 2. Freight train momentum (accelerating against reversal direction)
            mom_state = market_conditions.get("momentum_state")
            if mom_state and conditions_config.get("block_freight_train", True):
                # Bullish reversal into strong bear acceleration = bad
                if direction == "bullish" and mom_state == "BearAccel":
                    builder.add_blocker(
                        "freight_train_blocker",
                        "Freight Train Momentum",
                        f"Bullish alert into {mom_state}",
                    )
                    builder.add_end("skip", confidence)
                    return TradeAlertQualificationResult(
                        action="skip",
                        confidence=confidence,
                        original_confidence=original_confidence,
                        stop_loss_pct=stop_loss_pct,
                        profit_target_pct=profit_target_pct,
                        tags=tags + [f"blocked:freight_train:{mom_state}"],
                        skip_reason=f"freight_train:{mom_state}",
                        nearest_support=nearest_support,
                        nearest_resistance=nearest_resistance,
                        confluence_count=confluence_count,
                        directional_bias=bias,
                        level_context_breakdown=level_context_breakdown,
                        flowchart_trace=builder.build(),
                    )
                # Bearish reversal into strong bull acceleration = bad
                elif direction == "bearish" and mom_state == "BullAccel":
                    builder.add_blocker(
                        "freight_train_blocker",
                        "Freight Train Momentum",
                        f"Bearish alert into {mom_state}",
                    )
                    builder.add_end("skip", confidence)
                    return TradeAlertQualificationResult(
                        action="skip",
                        confidence=confidence,
                        original_confidence=original_confidence,
                        stop_loss_pct=stop_loss_pct,
                        profit_target_pct=profit_target_pct,
                        tags=tags + [f"blocked:freight_train:{mom_state}"],
                        skip_reason=f"freight_train:{mom_state}",
                        nearest_support=nearest_support,
                        nearest_resistance=nearest_resistance,
                        confluence_count=confluence_count,
                        directional_bias=bias,
                        level_context_breakdown=level_context_breakdown,
                        flowchart_trace=builder.build(),
                    )
                else:
                    builder.add_decision(
                        "freight_train_check",
                        "Freight Train Check",
                        passed=True,
                        condition=f"Momentum {mom_state} not blocking",
                        value="PASS",
                    )

            # BOOSTERS (enhance confidence)
            # 1. Opinion score boost
            if market_conditions.get("opinion_score"):
                opinion = market_conditions["opinion_score"]
                opinion_config = conditions_config.get("opinion_boost", {})

                if opinion >= 8.0:
                    adj = opinion_config.get("prime", 20)  # Prime conditions
                    confidence += adj
                    tags.append(f"conditions:prime:{opinion}:+{adj}")
                    builder.add_process(
                        "opinion_boost",
                        "Prime Market Conditions",
                        f"Opinion Score: {opinion:.1f}/10\\nExcellent setup quality",
                        adjustment=adj,
                    )
                elif opinion >= 6.0:
                    adj = opinion_config.get("developing", 10)  # Developing
                    confidence += adj
                    tags.append(f"conditions:developing:{opinion}:+{adj}")
                    builder.add_process(
                        "opinion_boost",
                        "Developing Conditions",
                        f"Opinion Score: {opinion:.1f}/10\\nGood setup quality",
                        adjustment=adj,
                    )
                elif opinion < 4.0:
                    adj = opinion_config.get("weak", -15)  # Weak conditions
                    confidence += adj
                    tags.append(f"conditions:weak:{opinion}:{adj}")
                    builder.add_decision(
                        "opinion_penalty",
                        "Weak Market Conditions",
                        passed=False,
                        condition=f"Opinion Score: {opinion:.1f}/10",
                        value="PENALTY",
                        adjustment=adj,
                    )

            # 2. Overextension boost (rubber band effect)
            if market_conditions.get("overextension"):
                overext = market_conditions["overextension"]
                overext_config = conditions_config.get("overextension_boost", {})

                if overext >= 2.0:
                    adj = overext_config.get("extreme", 15)
                    confidence += adj
                    tags.append(f"overext:extreme:{overext:.1f}:+{adj}")
                    builder.add_process(
                        "overextension_boost",
                        "Extreme Overextension",
                        f"Overext: {overext:.1f}σ\\nRubber band snap likely",
                        adjustment=adj,
                    )
                elif overext >= 1.5:
                    adj = overext_config.get("high", 10)
                    confidence += adj
                    tags.append(f"overext:high:{overext:.1f}:+{adj}")
                    builder.add_process(
                        "overextension_boost",
                        "High Overextension",
                        f"Overext: {overext:.1f}σ\\nMean reversion setup",
                        adjustment=adj,
                    )

            # 3. Deceleration boost (trend fading)
            if mom_state:
                decel_boost = conditions_config.get("deceleration_boost", 10)
                if (direction == "bullish" and mom_state == "BearDecel") or (
                    direction == "bearish" and mom_state == "BullDecel"
                ):
                    confidence += decel_boost
                    tags.append(f"momentum:decel:{mom_state}:+{decel_boost}")
                    builder.add_process(
                        "deceleration_boost",
                        "Trend Deceleration",
                        f"Momentum: {mom_state}\\nTrend losing steam",
                        adjustment=decel_boost,
                    )

        # === Stage 4: FVG zone check ===
        if fvg_zones:
            fvg_result = self._check_fvg_zones(level_price, direction, fvg_zones)
            if fvg_result:
                fvg_config = config.get("fvg", {})
                adj = fvg_config.get("in_zone_bonus", 10)
                confidence += adj
                tags.append(f"in_fvg:{fvg_result['direction']}:{adj}")

                builder.add_process(
                    "fvg_zone",
                    "In FVG Zone",
                    f"Direction: {fvg_result['direction'].upper()}\\nZone: {fvg_result.get('bottom', 0):.1f} - {fvg_result.get('top', 0):.1f}",
                    adjustment=adj,
                )
            else:
                builder.add_process("fvg_check", "FVG Check", "Not in favorable FVG zone")

        # === Stage 5: Time-based adjustments ===
        current_datetime = alert_time if alert_time else datetime.now(self.tz)
        current_time = current_datetime.time()

        # Apply time-of-day multiplier to confidence
        # This replaces the old flat adjustments with a multiplicative approach
        time_multiplier = self.get_time_multiplier(current_datetime)

        if time_multiplier != 1.0:
            # Apply multiplier to the accumulated confidence adjustments
            # Store original for comparison
            pre_time_confidence = confidence

            # Apply multiplier (e.g., 0.6x for doldrums, 1.3x for power hour)
            confidence = int(confidence * time_multiplier)

            # Calculate effective adjustment for logging
            time_adj = confidence - pre_time_confidence

            # Tag the time period and add flowchart node
            if time_multiplier == 0.5:
                tags.append(f"time:pre_post_market:{time_multiplier}x:{time_adj:+d}")
                builder.add_decision(
                    "time_adjustment",
                    "Pre/Post Market",
                    passed=False,
                    condition=f"Time: {current_time.strftime('%H:%M')} ET",
                    value=f"{time_multiplier}x multiplier",
                    adjustment=time_adj,
                )
            elif 0.5 < time_multiplier < 1.0:
                # Lunch doldrums (configurable multiplier)
                tags.append(f"time:doldrums:{time_multiplier}x:{time_adj:+d}")
                builder.add_decision(
                    "time_adjustment",
                    "Lunch Doldrums",
                    passed=False,
                    condition=f"Time: {current_time.strftime('%H:%M')} ET\\n12:00-13:30 low activity",
                    value=f"{time_multiplier}x multiplier",
                    adjustment=time_adj,
                )
            elif time_multiplier == 1.2:
                tags.append(f"time:opening_hour:{time_multiplier}x:{time_adj:+d}")
                builder.add_process(
                    "time_adjustment",
                    "Opening Hour Boost",
                    f"Time: {current_time.strftime('%H:%M')} ET\\n9:30-10:00 high volatility",
                    adjustment=time_adj,
                )
            elif time_multiplier >= 1.3:
                tags.append(f"time:power_hour:{time_multiplier}x:{time_adj:+d}")
                builder.add_process(
                    "time_adjustment",
                    "Power Hour Boost",
                    f"Time: {current_time.strftime('%H:%M')} ET\\n15:00-16:00 high activity",
                    adjustment=time_adj,
                )
        else:
            builder.add_process(
                "time_check",
                "Time Check",
                f"Time: {current_time.strftime('%H:%M')} ET\\nNormal trading hours (1.0x)",
            )

        # Legacy time config for backwards compatibility (optional)
        # Keep stop loss modifiers if configured
        time_config = config.get("time_adjustments", {})
        if time_config and time_multiplier < 1.0:
            # Widen stops during unfavorable times
            stop_mod = time_config.get("unfavorable_stop_modifier", 5)
            stop_loss_pct += stop_mod

        # === Stage 6: Custom rules from config ===
        custom_rules = config.get("custom_rules", [])
        for rule in custom_rules:
            rule_result = self._apply_custom_rule(rule, alert, levels, level_price, current_time)
            if rule_result:
                adj = rule_result.get("adjustment", 0)
                confidence += adj
                if rule_result.get("stop_modifier"):
                    stop_loss_pct += rule_result["stop_modifier"]
                if rule_result.get("target_modifier"):
                    profit_target_pct += rule_result["target_modifier"]
                if rule_result.get("tag"):
                    tags.append(rule_result["tag"])

                # Add flowchart node for custom rule
                rule_name = rule.get("name", "custom")
                if adj != 0:
                    builder.add_process(
                        "custom_rule",
                        f"Custom Rule: {rule_name}",
                        "Rule conditions met",
                        adjustment=adj,
                    )

        # === Stage 7: Final gating ===
        # Hard rejection rules
        rejection = self._check_hard_rejections(alert, levels, level_price, config)
        if rejection:
            builder.add_blocker("hard_rejection", "Hard Rejection Rule", rejection)
            builder.add_end("skip", confidence)
            return TradeAlertQualificationResult(
                action="skip",
                confidence=confidence,
                original_confidence=original_confidence,
                stop_loss_pct=stop_loss_pct,
                profit_target_pct=profit_target_pct,
                tags=tags,
                skip_reason=rejection,
                nearest_support=nearest_support,
                nearest_resistance=nearest_resistance,
                confluence_count=confluence_count,
                directional_bias=bias,
                level_context_breakdown=level_context_breakdown,
                flowchart_trace=builder.build(),
            )

        # Clamp values (no upper cap on confidence)
        confidence = max(0, confidence)
        stop_loss_pct = max(10, min(50, stop_loss_pct))
        profit_target_pct = max(20, min(100, profit_target_pct))

        builder.add_end("trade", confidence)

        return TradeAlertQualificationResult(
            action="trade",
            confidence=confidence,
            original_confidence=original_confidence,
            stop_loss_pct=stop_loss_pct,
            profit_target_pct=profit_target_pct,
            tags=tags,
            nearest_support=nearest_support,
            nearest_resistance=nearest_resistance,
            confluence_count=confluence_count,
            directional_bias=bias,
            level_context_breakdown=level_context_breakdown,
            flowchart_trace=builder.build(),
        )

    def _calculate_directional_bias(self, price: float, levels: dict) -> Optional[str]:
        """
        Calculate directional bias based on price vs key levels.

        Returns "bullish", "bearish", or None if neutral.
        """
        bias_levels = self.config.get("bias_levels", ["vwap", "poc", "settlement"])

        above_count = 0
        below_count = 0

        for level_name in bias_levels:
            level_price = levels.get(level_name)
            if level_price:
                if price > level_price:
                    above_count += 1
                elif price < level_price:
                    below_count += 1

        total = above_count + below_count
        if total == 0:
            return None

        threshold = self.config.get("bias_threshold", 0.6)

        if above_count / total >= threshold:
            return "bullish"
        elif below_count / total >= threshold:
            return "bearish"

        return None

    def _calculate_level_context(self, price: float, levels: dict, direction: str) -> dict:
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
        threshold = level_context_config.get("threshold", 5)
        resistance_penalty = level_context_config.get("resistance_penalty", 0.5)
        max_bonus = level_context_config.get("max_bonus", 25)
        max_penalty = level_context_config.get("max_penalty", -25)
        weights = level_context_config.get("weights", {})

        breakdown = []
        raw_score = 0

        for level_name, level_price in levels.items():
            if level_price is None:
                continue

            distance = abs(price - level_price)
            if distance > threshold:
                continue

            # Get weight for this level (default 1 if not configured)
            weight = weights.get(level_name, 1)
            if weight == 0:
                continue

            # Determine if level is above or below price
            is_below = level_price < price
            is_above = level_price > price

            # Classify the level role based on direction
            # For bullish: support below = good (+), resistance above = bad (-)
            # For bearish: resistance above = good (+), support below = bad (-)
            contribution = 0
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
                    {
                        "name": level_name,
                        "price": level_price,
                        "distance": round(distance, 2),
                        "side": "below" if is_below else "above",
                        "weight": weight,
                        "role": role,
                        "contribution": round(contribution, 1),
                    }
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
        self, price: float, levels: dict, level_type: str, direction: str
    ) -> Optional[dict]:
        """
        Find the nearest support or resistance level.

        Args:
            price: Current price
            levels: Levels dict
            level_type: "support" or "resistance"
            direction: Trade direction

        Returns:
            Dict with name, price, distance, side (above/below)
        """
        if level_type == "support":
            level_names = self.SUPPORT_LEVELS
        else:
            level_names = self.RESISTANCE_LEVELS

        nearest = None
        min_distance = float("inf")

        for name in level_names:
            level_price = levels.get(name)
            if not level_price:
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

    def _count_nearby_levels(self, price: float, levels: dict, threshold: float) -> int:
        """Count how many levels are within threshold distance."""
        count = 0
        for _name, level_price in levels.items():
            if level_price and abs(price - level_price) <= threshold:
                count += 1
        return count

    def _check_fvg_zones(self, price: float, direction: str, fvg_zones: list) -> Optional[dict]:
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
        self, rule: dict, alert: dict, levels: dict, price: float, current_time: time
    ) -> Optional[dict]:
        """Apply a custom rule from config."""
        condition = rule.get("condition", {})

        # Check direction match
        if "direction" in condition:
            if alert.get("direction") != condition["direction"]:
                return None

        # Check price above levels
        if "price_above" in condition:
            for level_name in condition["price_above"]:
                level_price = levels.get(level_name)
                if level_price and price <= level_price:
                    return None

        # Check price below levels
        if "price_below" in condition:
            for level_name in condition["price_below"]:
                level_price = levels.get(level_name)
                if level_price and price >= level_price:
                    return None

        # Check time range
        if "_parsed_time_range" in condition:
            start, end = condition["_parsed_time_range"]
            if not (start <= current_time < end):
                return None

        # All conditions met - apply rule
        return {
            "adjustment": rule.get("adjustment", 0),
            "stop_modifier": rule.get("stop_modifier"),
            "target_modifier": rule.get("target_modifier"),
            "tag": f"rule:{rule.get('name', 'custom')}",
        }

    def _check_hard_rejections(
        self, alert: dict, levels: dict, price: float, config: dict
    ) -> Optional[str]:
        """
        Check for hard rejection conditions.

        Returns rejection reason or None if no rejection.
        """
        rejections = config.get("hard_rejections", {})
        direction = alert.get("direction", "")

        # Reject bullish very close to resistance
        if direction == "bullish":
            reject_distance = rejections.get("bullish_at_resistance_distance", 2)
            for level_name in self.RESISTANCE_LEVELS:
                level_price = levels.get(level_name)
                if level_price:
                    distance = level_price - price
                    if 0 < distance < reject_distance:
                        return f"bullish_at_resistance:{level_name}:{distance:.1f}"

        # Reject bearish very close to support
        if direction == "bearish":
            reject_distance = rejections.get("bearish_at_support_distance", 2)
            for level_name in self.SUPPORT_LEVELS:
                level_price = levels.get(level_name)
                if level_price:
                    distance = price - level_price
                    if 0 < distance < reject_distance:
                        return f"bearish_at_support:{level_name}:{distance:.1f}"

        return None


def map_ticker_for_levels(alert_ticker: str) -> str:
    """
    Map alert ticker to the ticker used for levels/zones.

    SPX uses MES1 levels (volume-based analysis on futures)
    MNQ1/MES1 use their own levels
    """
    ticker_map = {
        "SPX": "MES1",  # SPX options use MES levels
        "MES1": "MES1",  # MES uses own levels
        "MNQ1": "MNQ1",  # MNQ uses own levels
        "ES": "MES1",  # ES maps to MES
        "NQ": "MNQ1",  # NQ maps to MNQ
    }
    return ticker_map.get(alert_ticker, alert_ticker)


def get_latest_levels(db_pool, ticker: str) -> dict:
    """
    Fetch the most recent value for each level from the database.

    Returns dict like: {"vwap": 6800.5, "poc": 6795.0, ...}
    """
    import asyncio

    async def _fetch():
        # Map ticker for level lookup (e.g., SPX -> MES1)
        level_ticker = map_ticker_for_levels(ticker)
        rows = await db_pool.fetch(
            """
                                   SELECT DISTINCT ON (name) name, price
                                   FROM levels
                                   WHERE ticker = $1
                                   ORDER BY name, created_at DESC
                                   """,
            level_ticker,
        )
        return {row["name"]: float(row["price"]) for row in rows}

    return asyncio.get_event_loop().run_until_complete(_fetch())


async def get_latest_levels_async(db_pool, ticker: str) -> dict:
    """Async version of get_latest_levels."""
    # Map ticker for level lookup (e.g., SPX -> MES1)
    level_ticker = map_ticker_for_levels(ticker)
    rows = await db_pool.fetch(
        """
                               SELECT DISTINCT ON (name) name, price
                               FROM levels
                               WHERE ticker = $1
                               ORDER BY name, created_at DESC
                               """,
        level_ticker,
    )
    return {row["name"]: float(row["price"]) for row in rows}


async def get_active_fvg_zones(db_pool, ticker: str) -> list:
    """Fetch active (unfilled) FVG zones."""
    # Map ticker for zone lookup (e.g., SPX -> MES1)
    level_ticker = map_ticker_for_levels(ticker)
    rows = await db_pool.fetch(
        """
        SELECT name, top_price as top, bottom_price as bottom, created_at
        FROM zones
        WHERE ticker = $1
          AND invalidated_at IS NULL
        ORDER BY created_at DESC
    """,
        level_ticker,
    )
    return [dict(row) for row in rows]


async def get_latest_market_conditions(db_pool, ticker: str) -> Optional[dict]:
    """
    Fetch the most recent market conditions for a ticker.

    Returns dict like: {
        "opinion_score": 7.5,
        "overextension": 1.8,
        "momentum_state": "BearDecel",
        "volatility_percentile": 65,
        "price_deviation": 1.2,
        "volume_surge": True,
        "price_structure": "TrendingUp",
        "time_multiplier": 1.2,
        "session_progress": 45,
        "created_at": datetime
    }
    """
    # Map ticker to get real volume data from futures
    # SPX → MES1, MNQ1 → MNQ1, etc. (use futures for accurate volume metrics)
    conditions_ticker = map_ticker_for_levels(ticker)

    row = await db_pool.fetchrow(
        """
        SELECT
            opinion_score,
            overextension,
            momentum_state,
            volatility_percentile,
            price_deviation,
            volume_surge,
            price_structure,
            time_multiplier,
            session_progress,
            created_at
        FROM market_conditions
        WHERE ticker = $1
        ORDER BY created_at DESC
        LIMIT 1
    """,
        conditions_ticker,
    )

    if not row:
        return None

    return dict(row)


async def get_levels_at_timestamp(db_pool, ticker: str, timestamp) -> dict:
    """
    Fetch levels as they existed at a specific timestamp.
    Returns the most recent level values before or at the timestamp.
    """
    level_ticker = map_ticker_for_levels(ticker)
    rows = await db_pool.fetch(
        """
        SELECT DISTINCT ON (name) name, price
        FROM levels
        WHERE ticker = $1 AND created_at <= $2
        ORDER BY name, created_at DESC
    """,
        level_ticker,
        timestamp,
    )
    return {row["name"]: float(row["price"]) for row in rows}


async def get_fvg_zones_at_timestamp(db_pool, ticker: str, timestamp) -> list:
    """
    Fetch FVG zones that were active at a specific timestamp.
    Returns zones that existed and were not yet invalidated at that time.
    """
    level_ticker = map_ticker_for_levels(ticker)
    rows = await db_pool.fetch(
        """
        SELECT name, top_price as top, bottom_price as bottom, created_at
        FROM zones
        WHERE ticker = $1
          AND created_at <= $2
          AND (invalidated_at IS NULL OR invalidated_at > $2)
        ORDER BY created_at DESC
    """,
        level_ticker,
        timestamp,
    )
    return [dict(row) for row in rows]


async def get_market_conditions_at_timestamp(db_pool, ticker: str, timestamp) -> Optional[dict]:
    """
    Fetch market conditions as they existed at a specific timestamp.
    Returns the most recent conditions before or at the timestamp.
    """
    conditions_ticker = map_ticker_for_levels(ticker)

    row = await db_pool.fetchrow(
        """
        SELECT
            opinion_score,
            overextension,
            momentum_state,
            volatility_percentile,
            price_deviation,
            volume_surge,
            price_structure,
            time_multiplier,
            session_progress,
            created_at
        FROM market_conditions
        WHERE ticker = $1 AND created_at <= $2
        ORDER BY created_at DESC
        LIMIT 1
    """,
        conditions_ticker,
        timestamp,
    )

    if not row:
        return None

    return dict(row)
