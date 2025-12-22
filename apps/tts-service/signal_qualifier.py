"""
Signal Qualifier for Keryx

Processes raw signals through a configurable pipeline of rules
to adjust confidence, modify trade parameters, and filter trades.
"""

import logging
from datetime import datetime, time
from decimal import Decimal
from typing import Optional
from dataclasses import dataclass, field
from logger import log_info, log_debug, log_error, log_warning

import pytz

logger = logging.getLogger(__name__)


@dataclass
class SignalQualificationResult:
    """Result of signal qualification pipeline."""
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
    directional_bias: Optional[str] = None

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
            "directional_bias": self.directional_bias
        }


class SignalQualifier:
    """
    Configurable signal signal qualification pipeline.

    Processes signals through multiple stages:
    1. Directional bias calculation
    2. Support/resistance proximity
    3. Confluence scoring
    4. Time-of-day adjustments
    5. Custom rules from config
    6. Final gating
    """

    # Level classifications
    SUPPORT_LEVELS = [
        "prior_rth_low", "val", "on_low", "rthl", "settlement",
        "poc", "vpoc_1", "vpoc_2", "vpoc_3", "vpoc_4"
    ]

    RESISTANCE_LEVELS = [
        "prior_rth_high", "vah", "on_high", "rthh", "settlement",
        "poc", "vpoc_1", "vpoc_2", "vpoc_3", "vpoc_4"
    ]

    # Levels that act as both support and resistance (magnets)
    MAGNET_LEVELS = ["vwap", "poc", "settlement", "developing_halfback"]

    # Default level weights (how "strong" each level is)
    DEFAULT_LEVEL_WEIGHTS = {
        "settlement": 1.5,
        "prior_rth_high": 1.4,
        "prior_rth_low": 1.4,
        "vah": 1.3,
        "poc": 1.3,
        "val": 1.3,
        "on_high": 1.2,
        "on_low": 1.2,
        "vwap": 1.1,
        "rthh": 1.0,
        "rthl": 1.0,
        "developing_halfback": 0.9,
        "prior_halfback": 0.9,
        "on_halfback": 0.8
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
        self.enabled = config.get("enabled", False)
        self.min_confidence = config.get("min_confidence", 75)
        self.level_weights = {
            **self.DEFAULT_LEVEL_WEIGHTS,
            **config.get("level_weights", {})
        }

        # Parse time ranges for rules
        self.time_rules = self._parse_time_rules(config.get("time_rules", []))

        log_info(f"SignalQualifier initialized: enabled={self.enabled}, "
                    f"min_confidence={self.min_confidence}")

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

    def process(
            self,
            signal: dict,
            levels: dict,
            current_price: float,
            fvg_zones: list = None,
            override_config: dict = None
    ) -> SignalQualificationResult:
        """
        Process a signal through the signal qualification pipeline.

        Args:
            signal: Raw signal dict with direction, confidence, price
            levels: Current levels dict {name: price}
            current_price: Current underlying price
            fvg_zones: Active FVG zones [{direction, top, bottom}]
            override_config: Override qualification config (for backtesting)

        Returns:
            SignalQualificationResult with final confidence and parameters
        """
        config = {**self.config, **(override_config or {})}

        if not config.get("enabled", self.enabled):
            # Signal qualification disabled - pass through with defaults
            return SignalQualificationResult(
                action="trade",
                confidence=signal.get("confidence") or 50,
                original_confidence=signal.get("confidence") or 50,
                stop_loss_pct=config.get("stop_loss_pct", 30),
                profit_target_pct=config.get("profit_target_pct", 50),
                tags=["qualification_disabled"]
            )

        direction = signal.get("direction", "").lower()
        original_confidence = signal.get("confidence") or 50
        confidence = original_confidence
        tags = []

        # Base parameters (can be modified by rules)
        stop_loss_pct = config.get("stop_loss_pct", 30)
        profit_target_pct = config.get("profit_target_pct", 50)

        # === Stage 1: Calculate directional bias ===
        bias = self._calculate_directional_bias(current_price, levels)

        bias_adjustment = config.get("bias_adjustment", {})
        if bias:
            if bias == direction:
                adj = bias_adjustment.get("aligned", 10)
                confidence += adj
                tags.append(f"bias_aligned:{bias}:+{adj}")
            else:
                adj = bias_adjustment.get("opposed", -15)
                confidence += adj
                tags.append(f"bias_opposed:{bias}:{adj}")

        # === Stage 2: Support/Resistance proximity ===
        nearest_support = self._find_nearest_level(
            current_price, levels, "support", direction
        )
        nearest_resistance = self._find_nearest_level(
            current_price, levels, "resistance", direction
        )

        proximity_config = config.get("proximity", {})
        max_distance = proximity_config.get("max_distance", 5)

        if direction == "bullish":
            # Bullish near support = good
            if nearest_support and nearest_support["distance"] < max_distance:
                if nearest_support["side"] == "above":
                    weight = self.level_weights.get(nearest_support["name"], 1.0)
                    adj = int(proximity_config.get("near_support", 15) * weight)
                    confidence += adj
                    tags.append(f"near_support:{nearest_support['name']}:{nearest_support['distance']:.1f}:+{adj}")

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
                        f"into_resistance:{nearest_resistance['name']}:{nearest_resistance['distance']:.1f}:{adj}")

        elif direction == "bearish":
            # Bearish near resistance = good
            if nearest_resistance and nearest_resistance["distance"] < max_distance:
                if nearest_resistance["side"] == "below":
                    weight = self.level_weights.get(nearest_resistance["name"], 1.0)
                    adj = int(proximity_config.get("near_resistance", 15) * weight)
                    confidence += adj
                    tags.append(
                        f"near_resistance:{nearest_resistance['name']}:{nearest_resistance['distance']:.1f}:+{adj}")

                    stop_modifier = proximity_config.get("resistance_stop_modifier", -10)
                    stop_loss_pct = max(10, stop_loss_pct + stop_modifier)

            # Bearish into support = bad
            if nearest_support and nearest_support["distance"] < max_distance:
                if nearest_support["side"] == "above":
                    weight = self.level_weights.get(nearest_support["name"], 1.0)
                    adj = int(proximity_config.get("into_support", -20) * weight)
                    confidence += adj
                    tags.append(f"into_support:{nearest_support['name']}:{nearest_support['distance']:.1f}:{adj}")

        # === Stage 3: Confluence scoring ===
        confluence_config = config.get("confluence", {})
        confluence_threshold = confluence_config.get("threshold", 5)
        confluence_count = self._count_nearby_levels(current_price, levels, confluence_threshold)

        if confluence_count >= confluence_config.get("min_for_bonus", 3):
            adj = confluence_config.get("bonus_per_level", 5) * confluence_count
            adj = min(adj, confluence_config.get("max_bonus", 20))
            confidence += adj
            tags.append(f"confluence:{confluence_count}:+{adj}")

        # === Stage 4: FVG zone check ===
        if fvg_zones:
            fvg_result = self._check_fvg_zones(current_price, direction, fvg_zones)
            if fvg_result:
                fvg_config = config.get("fvg", {})
                adj = fvg_config.get("in_zone_bonus", 10)
                confidence += adj
                tags.append(f"in_fvg:{fvg_result['direction']}:{adj}")

        # === Stage 5: Time-based adjustments ===
        current_time = datetime.now(self.tz).time()
        time_config = config.get("time_adjustments", {})

        # Early session (first 90 min)
        early_start = time(6, 30)
        early_end = time(8, 0)
        if early_start <= current_time < early_end:
            adj = time_config.get("early_session", -5)
            confidence += adj
            stop_mod = time_config.get("early_session_stop_modifier", 5)
            stop_loss_pct += stop_mod
            tags.append(f"early_session:{adj}")

        # Lunch doldrums (11:00-12:00 ET = 8:00-9:00 PT)
        lunch_start = time(8, 0)
        lunch_end = time(9, 0)
        if lunch_start <= current_time < lunch_end:
            adj = time_config.get("lunch_session", -5)
            confidence += adj
            tags.append(f"lunch_session:{adj}")

        # Late session (last 30 min)
        late_start = time(12, 30)
        late_end = time(13, 0)
        if late_start <= current_time < late_end:
            adj = time_config.get("late_session", -10)
            confidence += adj
            tags.append(f"late_session:{adj}")

        # === Stage 6: Custom rules from config ===
        custom_rules = config.get("custom_rules", [])
        for rule in custom_rules:
            rule_result = self._apply_custom_rule(
                rule, signal, levels, current_price, current_time
            )
            if rule_result:
                confidence += rule_result.get("adjustment", 0)
                if rule_result.get("stop_modifier"):
                    stop_loss_pct += rule_result["stop_modifier"]
                if rule_result.get("target_modifier"):
                    profit_target_pct += rule_result["target_modifier"]
                if rule_result.get("tag"):
                    tags.append(rule_result["tag"])

        # === Stage 7: Final gating ===
        min_conf = config.get("min_confidence", self.min_confidence)

        # Hard rejection rules
        rejection = self._check_hard_rejections(
            signal, levels, current_price, config
        )
        if rejection:
            return SignalQualificationResult(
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
                directional_bias=bias
            )

        # Confidence gate
        if confidence < min_conf:
            return SignalQualificationResult(
                action="skip",
                confidence=confidence,
                original_confidence=original_confidence,
                stop_loss_pct=stop_loss_pct,
                profit_target_pct=profit_target_pct,
                tags=tags,
                skip_reason=f"confidence {confidence} < {min_conf}",
                nearest_support=nearest_support,
                nearest_resistance=nearest_resistance,
                confluence_count=confluence_count,
                directional_bias=bias
            )

        # Clamp values
        confidence = max(0, min(100, confidence))
        stop_loss_pct = max(10, min(50, stop_loss_pct))
        profit_target_pct = max(20, min(100, profit_target_pct))

        return SignalQualificationResult(
            action="trade",
            confidence=confidence,
            original_confidence=original_confidence,
            stop_loss_pct=stop_loss_pct,
            profit_target_pct=profit_target_pct,
            tags=tags,
            nearest_support=nearest_support,
            nearest_resistance=nearest_resistance,
            confluence_count=confluence_count,
            directional_bias=bias
        )

    def _calculate_directional_bias(
            self,
            price: float,
            levels: dict
    ) -> Optional[str]:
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

    def _find_nearest_level(
            self,
            price: float,
            levels: dict,
            level_type: str,
            direction: str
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
        min_distance = float('inf')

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
                    "side": "above" if price > level_price else "below"
                }

        return nearest

    def _count_nearby_levels(
            self,
            price: float,
            levels: dict,
            threshold: float
    ) -> int:
        """Count how many levels are within threshold distance."""
        count = 0
        for name, level_price in levels.items():
            if level_price and abs(price - level_price) <= threshold:
                count += 1
        return count

    def _check_fvg_zones(
            self,
            price: float,
            direction: str,
            fvg_zones: list
    ) -> Optional[dict]:
        """
        Check if price is in a favorable FVG zone.

        Bullish signal in bullish FVG (unfilled) = good
        Bearish signal in bearish FVG (unfilled) = good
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
            rule: dict,
            signal: dict,
            levels: dict,
            price: float,
            current_time: time
    ) -> Optional[dict]:
        """Apply a custom rule from config."""
        condition = rule.get("condition", {})

        # Check direction match
        if "direction" in condition:
            if signal.get("direction") != condition["direction"]:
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
            "tag": f"rule:{rule.get('name', 'custom')}"
        }

    def _check_hard_rejections(
            self,
            signal: dict,
            levels: dict,
            price: float,
            config: dict
    ) -> Optional[str]:
        """
        Check for hard rejection conditions.

        Returns rejection reason or None if no rejection.
        """
        rejections = config.get("hard_rejections", {})
        direction = signal.get("direction", "")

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


def map_ticker_for_levels(signal_ticker: str) -> str:
    """
    Map signal ticker to the ticker used for levels/zones.

    SPX uses MES1! levels (volume-based analysis on futures)
    MNQ1!/MES1! use their own levels
    """
    ticker_map = {
        "SPX": "MES1!",     # SPX options use MES levels
        "MES1!": "MES1!",   # MES uses own levels
        "MNQ1!": "MNQ1!",   # MNQ uses own levels
        "ES": "MES1!",      # ES maps to MES
        "NQ": "MNQ1!",      # NQ maps to MNQ
    }
    return ticker_map.get(signal_ticker, signal_ticker)


def get_latest_levels(db_pool, ticker: str) -> dict:
    """
    Fetch the most recent value for each level from the database.

    Returns dict like: {"vwap": 6800.5, "poc": 6795.0, ...}
    """
    import asyncio

    async def _fetch():
        # Map ticker for level lookup (e.g., SPX -> MES1)
        level_ticker = map_ticker_for_levels(ticker)
        rows = await db_pool.fetch("""
                                   SELECT DISTINCT ON (name) name, price
                                   FROM levels
                                   WHERE ticker = $1
                                   ORDER BY name, timestamp DESC
                                   """, level_ticker)
        return {row["name"]: float(row["price"]) for row in rows}

    return asyncio.get_event_loop().run_until_complete(_fetch())


async def get_latest_levels_async(db_pool, ticker: str) -> dict:
    """Async version of get_latest_levels."""
    # Map ticker for level lookup (e.g., SPX -> MES1)
    level_ticker = map_ticker_for_levels(ticker)
    rows = await db_pool.fetch("""
                               SELECT DISTINCT ON (name) name, price
                               FROM levels
                               WHERE ticker = $1
                               ORDER BY name, timestamp DESC
                               """, level_ticker)
    return {row["name"]: float(row["price"]) for row in rows}


async def get_active_fvg_zones(db_pool, ticker: str) -> list:
    """Fetch active (unfilled) FVG zones."""
    # Map ticker for zone lookup (e.g., SPX -> MES1)
    level_ticker = map_ticker_for_levels(ticker)
    rows = await db_pool.fetch("""
        SELECT name, top_price as top, bottom_price as bottom, timestamp as created_at
        FROM zones
        WHERE ticker = $1
          AND invalidated_at IS NULL
        ORDER BY timestamp DESC
    """, level_ticker)
    return [dict(row) for row in rows]