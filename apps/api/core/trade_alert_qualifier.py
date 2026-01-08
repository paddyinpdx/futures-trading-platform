"""
Trade Alert Qualifier for Keryx

Processes trade alerts through a configurable pipeline of rules
to adjust confidence, modify trade parameters, and filter trades.

===============================================================================
INTERNAL MODULE - Access only through TradeManager/AlertProcessingService
===============================================================================
DO NOT import directly from backtester or other external code.
This is enforced by import-linter. Run `lint-imports` to check.

External code should use:
- TradeManager.process_trade_alert() for qualification
- The returned dict contains all qualification info
===============================================================================
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime, time
from typing import Optional

import pytz

from core.trace_builder import QualificationTrace
from utils.logger import log_debug, log_info

logger = logging.getLogger(__name__)


class QualificationConstants:
    """Named constants for trade alert qualification thresholds."""

    # === Time Boundaries (Eastern Time - internal use) ===
    MARKET_OPEN = time(9, 30)  # 9:30 AM ET
    MARKET_CLOSE = time(16, 0)  # 4:00 PM ET
    OPENING_HOUR_END = time(10, 0)  # 10:00 AM ET
    DOLDRUMS_START = time(12, 0)  # 12:00 PM ET (lunch)
    DOLDRUMS_END = time(13, 30)  # 1:30 PM ET
    POWER_HOUR_START = time(15, 0)  # 3:00 PM ET

    # === Time Multipliers ===
    MULTIPLIER_PRE_POST_MARKET = 0.5
    MULTIPLIER_OPENING_HOUR = 1.2
    MULTIPLIER_POWER_HOUR = 1.3
    MULTIPLIER_NORMAL = 1.0
    # Note: Doldrums multiplier is configurable via config["time_adjustments"]["lunch_doldrums_multiplier"]

    # === Default Trade Parameters ===
    DEFAULT_STOP_LOSS_PCT = 30
    DEFAULT_PROFIT_TARGET_PCT = 50

    # === Stop/Target Clamps ===
    MIN_STOP_LOSS_PCT = 10
    MAX_STOP_LOSS_PCT = 50
    MIN_PROFIT_TARGET_PCT = 20
    MAX_PROFIT_TARGET_PCT = 100

    # === Level Context Defaults ===
    LEVEL_CONTEXT_THRESHOLD = 5
    LEVEL_CONTEXT_RESISTANCE_PENALTY = 0.5
    LEVEL_CONTEXT_MAX_BONUS = 25
    LEVEL_CONTEXT_MAX_PENALTY = -25
    DEFAULT_LEVEL_WEIGHT = 1

    # === Proximity Defaults ===
    PROXIMITY_MAX_DISTANCE = 5

    # === Opinion Thresholds ===
    OPINION_PRIME_THRESHOLD = 8.0
    OPINION_DEVELOPING_THRESHOLD = 6.0
    OPINION_WEAK_THRESHOLD = 4.0

    # === Overextension Thresholds ===
    OVEREXTENSION_EXTREME = 2.0
    OVEREXTENSION_HIGH = 1.5

    # === Display Limits ===
    LEVEL_BREAKDOWN_DISPLAY_LIMIT = 5


# Alias for shorter access
C = QualificationConstants


def _format_time_pt(dt: datetime) -> str:
    """Format datetime as 'HH:MM PT' for display."""
    pt_tz = pytz.timezone("America/Los_Angeles")
    pt_time = dt.astimezone(pt_tz)
    return pt_time.strftime("%H:%M PT")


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

    # Qualification trace for visualization (table format)
    qualification_trace: Optional[dict] = None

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
            "qualification_trace": self.qualification_trace,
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

        # Pre/post market penalty
        if et_time < C.MARKET_OPEN or et_time >= C.MARKET_CLOSE:
            return C.MULTIPLIER_PRE_POST_MARKET

        # Doldrums period (lunch hour) - configurable multiplier
        if C.DOLDRUMS_START <= et_time < C.DOLDRUMS_END:
            time_config = self.config.get("time_adjustments", {})
            return time_config.get("lunch_doldrums_multiplier", 0.85)

        # Power hour - strong boost
        if et_time >= C.POWER_HOUR_START:
            return C.MULTIPLIER_POWER_HOUR

        # Opening hour - moderate boost
        if et_time < C.OPENING_HOUR_END:
            return C.MULTIPLIER_OPENING_HOUR

        # Normal trading hours
        return C.MULTIPLIER_NORMAL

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

        # Initialize trace builder (simple table format)
        trace = QualificationTrace(direction, original_confidence)

        # Base parameters (can be modified by rules)
        stop_loss_pct = config.get("stop_loss_pct", C.DEFAULT_STOP_LOSS_PCT)
        profit_target_pct = config.get("profit_target_pct", C.DEFAULT_PROFIT_TARGET_PCT)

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
            confidence += level_context_score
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
        def get_level_info(name: str) -> tuple:
            """Returns (display_name, ticker, created_at) for a level."""
            level_data = levels.get(name)
            if isinstance(level_data, dict):
                display_name = level_data.get("display_name", name)
                ticker = level_data.get("ticker", level_ticker or "Unknown")
                created_at = level_data.get("created_at")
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
                    confidence += adj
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

                    # Tighter stop when near support
                    stop_modifier = proximity_config.get("support_stop_modifier", -10)
                    stop_loss_pct = max(C.MIN_STOP_LOSS_PCT, stop_loss_pct + stop_modifier)

            # Bullish into resistance = bad
            if nearest_resistance and nearest_resistance["distance"] < max_distance:
                if nearest_resistance["side"] == "below":
                    weight = self.level_weights.get(nearest_resistance["name"], 1.0)
                    adj = int(proximity_config.get("into_resistance", -20) * weight)
                    confidence += adj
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
                    confidence += adj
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

                    stop_modifier = proximity_config.get("resistance_stop_modifier", -10)
                    stop_loss_pct = max(C.MIN_STOP_LOSS_PCT, stop_loss_pct + stop_modifier)

            # Bearish into support = bad
            if nearest_support and nearest_support["distance"] < max_distance:
                if nearest_support["side"] == "above":
                    weight = self.level_weights.get(nearest_support["name"], 1.0)
                    adj = int(proximity_config.get("into_support", -20) * weight)
                    confidence += adj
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
            # 1. Low volatility - need movement for 0DTE to pay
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
                        qualification_trace=trace.build("skip"),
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
                    confidence += freight_train_penalty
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
                    confidence += freight_train_penalty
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
                    confidence += adj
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
                    confidence += adj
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
                    confidence += adj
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
            if market_conditions.get("overextension") is not None:
                overext = market_conditions["overextension"]
                overext_config = conditions_config.get("overextension_boost", {})

                if overext >= C.OVEREXTENSION_EXTREME:
                    adj = overext_config.get("extreme", 15)
                    confidence += adj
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
                    confidence += adj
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
                    confidence += decel_boost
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
                confidence += adj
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

        # === Stage 5: Time-based adjustments ===
        current_datetime = alert_time if alert_time else datetime.now(self.tz)
        time_pt = _format_time_pt(current_datetime)

        # Apply time-of-day multiplier to confidence
        time_multiplier = self.get_time_multiplier(current_datetime)

        if time_multiplier != C.MULTIPLIER_NORMAL:
            # Apply multiplier to the accumulated confidence adjustments
            pre_time_confidence = confidence
            confidence = int(confidence * time_multiplier)
            time_adj = confidence - pre_time_confidence

            # Tag the time period and add trace step
            # Time checks use alert time as reported_at
            if time_multiplier == C.MULTIPLIER_PRE_POST_MARKET:
                tags.append(f"time:pre_post_market:{time_multiplier}x:{time_adj:+d}")
                trace.add_step(
                    f"Pre/Post Market ({time_pt})",
                    f"{time_multiplier}x → {time_adj:+d}",
                    time_adj,
                    against="time:session",
                    reported_at=current_datetime,
                )
            elif time_multiplier < C.MULTIPLIER_NORMAL:
                # Lunch doldrums (configurable multiplier)
                tags.append(f"time:doldrums:{time_multiplier}x:{time_adj:+d}")
                trace.add_step(
                    f"Lunch Doldrums ({time_pt})",
                    f"{time_multiplier}x → {time_adj:+d}",
                    time_adj,
                    against="time:session",
                    reported_at=current_datetime,
                )
            elif time_multiplier == C.MULTIPLIER_OPENING_HOUR:
                tags.append(f"time:opening_hour:{time_multiplier}x:{time_adj:+d}")
                trace.add_step(
                    f"Opening Hour ({time_pt})",
                    f"{time_multiplier}x → +{time_adj}",
                    time_adj,
                    against="time:session",
                    reported_at=current_datetime,
                )
            elif time_multiplier >= C.MULTIPLIER_POWER_HOUR:
                tags.append(f"time:power_hour:{time_multiplier}x:{time_adj:+d}")
                trace.add_step(
                    f"Power Hour ({time_pt})",
                    f"{time_multiplier}x → +{time_adj}",
                    time_adj,
                    against="time:session",
                    reported_at=current_datetime,
                )
        else:
            # Normal session - no multiplier applied
            trace.add_step(
                f"Session Time ({time_pt})",
                "Normal session (1.0x)",
                against="time:session",
                reported_at=current_datetime,
            )

        # Legacy time config for backwards compatibility (optional)
        time_config = config.get("time_adjustments", {})
        if time_config and time_multiplier < C.MULTIPLIER_NORMAL:
            stop_mod = time_config.get("unfavorable_stop_modifier", 5)
            stop_loss_pct += stop_mod

        # === Stage 6: Custom rules from config ===
        custom_rules = config.get("custom_rules", [])
        for rule in custom_rules:
            rule_result = self._apply_custom_rule(
                rule, alert, levels, level_price, current_datetime.time()
            )
            if rule_result:
                adj = rule_result.get("adjustment", 0)
                confidence += adj
                if rule_result.get("stop_modifier"):
                    stop_loss_pct += rule_result["stop_modifier"]
                if rule_result.get("target_modifier"):
                    profit_target_pct += rule_result["target_modifier"]
                if rule_result.get("tag"):
                    tags.append(rule_result["tag"])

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
                qualification_trace=trace.build("skip"),
            )

        # Clamp values (no upper cap on confidence)
        confidence = max(0, confidence)
        stop_loss_pct = max(C.MIN_STOP_LOSS_PCT, min(C.MAX_STOP_LOSS_PCT, stop_loss_pct))
        profit_target_pct = max(
            C.MIN_PROFIT_TARGET_PCT, min(C.MAX_PROFIT_TARGET_PCT, profit_target_pct)
        )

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
            qualification_trace=trace.build("trade"),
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
        threshold = level_context_config.get("threshold", C.LEVEL_CONTEXT_THRESHOLD)
        resistance_penalty = level_context_config.get(
            "resistance_penalty", C.LEVEL_CONTEXT_RESISTANCE_PENALTY
        )
        max_bonus = level_context_config.get("max_bonus", C.LEVEL_CONTEXT_MAX_BONUS)
        max_penalty = level_context_config.get("max_penalty", C.LEVEL_CONTEXT_MAX_PENALTY)
        weights = level_context_config.get("weights", {})

        breakdown = []
        raw_score = 0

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
            levels: Levels dict (can be {name: price} or {name: {price, display_name}})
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
            level_data = levels.get(name)
            if not level_data:
                continue
            # Handle both old format (price directly) and new format (dict with price/display_name)
            if isinstance(level_data, dict):
                level_price = level_data.get("price")
            else:
                level_price = level_data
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
    ) -> tuple[Optional[str], Optional[str]]:
        """
        Check for hard rejection conditions.

        Returns:
            Tuple of (rejection_reason, level_name) or (None, None) if no rejection.
        """
        rejections = config.get("hard_rejections", {})
        direction = alert.get("direction", "")

        # Reject bullish very close to resistance
        if direction == "bullish":
            reject_distance = rejections.get("bullish_at_resistance_distance", 2)
            for level_name in self.RESISTANCE_LEVELS:
                level_data = levels.get(level_name)
                if level_data:
                    level_price = (
                        level_data["price"] if isinstance(level_data, dict) else level_data
                    )
                    distance = level_price - price
                    if 0 < distance < reject_distance:
                        return f"bullish_at_resistance:{level_name}:{distance:.1f}", level_name

        # Reject bearish very close to support
        if direction == "bearish":
            reject_distance = rejections.get("bearish_at_support_distance", 2)
            for level_name in self.SUPPORT_LEVELS:
                level_data = levels.get(level_name)
                if level_data:
                    level_price = (
                        level_data["price"] if isinstance(level_data, dict) else level_data
                    )
                    distance = price - level_price
                    if 0 < distance < reject_distance:
                        return f"bearish_at_support:{level_name}:{distance:.1f}", level_name

        return None, None


def get_latest_levels(db_pool, ticker: str) -> dict:
    """
    Fetch the most recent value for each level from the database.

    Returns:
        Dict mapping level name to {price, display_name}
    """
    import asyncio

    async def _fetch():
        rows = await db_pool.fetch(
            """
            SELECT DISTINCT ON (name) name, price, display_name
            FROM levels
            WHERE ticker = $1
            ORDER BY name, created_at DESC
            """,
            ticker,
        )
        return {
            row["name"]: {
                "price": float(row["price"]),
                "display_name": row["display_name"] or row["name"],
            }
            for row in rows
        }

    return asyncio.get_event_loop().run_until_complete(_fetch())


async def get_latest_levels_async(db_pool, ticker: str) -> dict:
    """
    Async version of get_latest_levels.

    Returns:
        Dict mapping level name to {price, display_name, created_at, ticker}
    """
    rows = await db_pool.fetch(
        """
        SELECT DISTINCT ON (name) name, price, display_name, created_at
        FROM levels
        WHERE ticker = $1
        ORDER BY name, created_at DESC
        """,
        ticker,
    )
    return {
        row["name"]: {
            "price": float(row["price"]),
            "display_name": row["display_name"] or row["name"],
            "created_at": row["created_at"],
            "ticker": ticker,
        }
        for row in rows
    }


async def get_active_fvg_zones(db_pool, ticker: str) -> list:
    """Fetch active (unfilled) FVG zones."""
    rows = await db_pool.fetch(
        """
        SELECT name, top_price as top, bottom_price as bottom, created_at
        FROM zones
        WHERE ticker = $1
          AND invalidated_at IS NULL
        ORDER BY created_at DESC
    """,
        ticker,
    )
    return [dict(row) for row in rows]


async def get_latest_market_conditions(
    db_pool, ticker: str, max_age_minutes: int = 10
) -> Optional[dict]:
    """
    Fetch the most recent market conditions for a ticker.

    For SPX (which has no volume data), falls back to MES1 conditions
    if SPX conditions are stale or missing.

    Args:
        db_pool: Database connection pool
        ticker: Ticker to fetch conditions for
        max_age_minutes: Maximum age of conditions to consider fresh (default 10)

    Returns dict like: {
        "ticker": "MES1",  # Source ticker for the conditions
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
    Returns None if no fresh conditions available.
    """
    from datetime import datetime, timedelta

    import pytz

    now = datetime.now(pytz.UTC)
    staleness_cutoff = now - timedelta(minutes=max_age_minutes)

    # Determine which tickers to check
    # SPX has no volume, so fall back to MES1 (ES futures proxy)
    tickers_to_check = [ticker]
    if ticker == "SPX":
        tickers_to_check = ["SPX", "MES1"]

    for check_ticker in tickers_to_check:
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
            WHERE ticker = $1 AND created_at >= $2
            ORDER BY created_at DESC
            LIMIT 1
        """,
            check_ticker,
            staleness_cutoff,
        )

        if row:
            result = dict(row)
            result["ticker"] = check_ticker
            return result

    # No fresh conditions found
    return None


async def get_levels_at_timestamp(db_pool, ticker: str, timestamp) -> dict:
    """
    Fetch levels as they existed at a specific timestamp.
    Returns the most recent level values before or at the timestamp.

    Returns:
        Dict mapping level name to {price, display_name}
    """
    rows = await db_pool.fetch(
        """
        SELECT DISTINCT ON (name) name, price, display_name
        FROM levels
        WHERE ticker = $1 AND created_at <= $2
        ORDER BY name, created_at DESC
    """,
        ticker,
        timestamp,
    )
    return {
        row["name"]: {
            "price": float(row["price"]),
            "display_name": row["display_name"] or row["name"],
        }
        for row in rows
    }


async def get_fvg_zones_at_timestamp(db_pool, ticker: str, timestamp) -> list:
    """
    Fetch FVG zones that were active at a specific timestamp.
    Returns zones that existed and were not yet invalidated at that time.
    """
    rows = await db_pool.fetch(
        """
        SELECT name, top_price as top, bottom_price as bottom, created_at
        FROM zones
        WHERE ticker = $1
          AND created_at <= $2
          AND (invalidated_at IS NULL OR invalidated_at > $2)
        ORDER BY created_at DESC
    """,
        ticker,
        timestamp,
    )
    return [dict(row) for row in rows]


async def get_market_conditions_at_timestamp(
    db_pool, ticker: str, timestamp, max_age_minutes: int = 10
) -> Optional[dict]:
    """
    Fetch market conditions as they existed at a specific timestamp.
    Returns the most recent conditions before or at the timestamp,
    but no older than max_age_minutes.

    For SPX, falls back to MES1 if SPX conditions are stale or missing.
    """
    from datetime import timedelta

    staleness_cutoff = timestamp - timedelta(minutes=max_age_minutes)

    # Determine which tickers to check
    # SPX has no volume, so fall back to MES1 (ES futures proxy)
    tickers_to_check = [ticker]
    if ticker == "SPX":
        tickers_to_check = ["SPX", "MES1"]

    for check_ticker in tickers_to_check:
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
            WHERE ticker = $1 AND created_at <= $2 AND created_at >= $3
            ORDER BY created_at DESC
            LIMIT 1
        """,
            check_ticker,
            timestamp,
            staleness_cutoff,
        )

        if row:
            result = dict(row)
            result["ticker"] = check_ticker
            return result

    # No fresh conditions found
    return None
