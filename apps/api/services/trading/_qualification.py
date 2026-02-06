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
    ConditionsConfigDict,
    DataCompletenessDict,
    FVGZoneDict,
    HardRejectionsConfigDict,
    LevelAlignmentBreakdownDict,
    LevelAlignmentConfigDict,
    LevelAlignmentResultDict,
    LevelEntryDict,
    LevelLookupDict,
    MarketConditionsDict,
    NearestLevelDict,
    OpinionBoostConfigDict,
    OverextensionBoostConfigDict,
    ParsedTradeAlertDict,
    QualificationConfigDict,
    QualificationTraceDict,
    ZoneHealthBreakdownDict,
    ZoneHealthConfigDict,
)
from utils.logger import log_info
from utils.trace_builder import QualificationTrace

# Type alias for levels dict (can be simple prices or rich level entries)
# Uses Mapping for covariance - callers can pass dict[str, LevelLookupDict] etc.
LevelsDict = Mapping[str, Union[float, LevelEntryDict, LevelLookupDict]]

# Mathematical breakpoints — not trading preferences, not per-profile configurable.
# These define statistical/structural boundaries (e.g., "what counts as prime opinion").
OPINION_PRIME_THRESHOLD = 8.0
OPINION_DEVELOPING_THRESHOLD = 6.0
OPINION_WEAK_THRESHOLD = 4.0
OVEREXTENSION_EXTREME_THRESHOLD = 2.0  # σ from mean
OVEREXTENSION_HIGH_THRESHOLD = 1.5  # σ from mean
# Zone Health scoring constants
ZONE_HEALTH_MAX_DISTANCE = 50.0  # Max scoring distance in points
ZONE_HEALTH_ALIGNED_BONUS = 40  # Base bonus for aligned zone
ZONE_HEALTH_OPPOSING_PENALTY = -50  # Base penalty for opposing zone
ZONE_HEALTH_DEPTH_BASELINE = 5.0  # Zone depth (pts) that gives 100 HP
ZONE_HEALTH_BAR_INTERVAL_SECONDS = 300  # 5-minute bars

LEVEL_TOUCH_THRESHOLD_POINTS = 5.0  # Within 5 pts of level = a "touch"
MAX_FRESH_TOUCHES = 3  # 3+ touches = stale
STALE_LEVEL_FACTOR = 0.25  # Stale levels contribute 25% of normal


def _format_time_pt(dt: datetime) -> str:
    """Format datetime as 'HH:MM PT' for display."""
    pt_tz = pytz.timezone("America/Los_Angeles")
    pt_time = dt.astimezone(pt_tz)
    return pt_time.strftime("%H:%M PT")


def _count_level_touches(
    prices: list[tuple[datetime, float]],
    level_price: float,
    threshold: float,
    up_to: datetime,
) -> int:
    """
    Count how many times price has tagged a level before the given time.

    Uses a state machine: each transition from outside → inside the threshold
    zone counts as one touch. Staying in the zone does not double-count.

    Args:
        prices: Time-ordered price series [(timestamp, price), ...]
        level_price: The level price to check touches against
        threshold: Distance in points that counts as "at the level"
        up_to: Only count touches before this time (the alert time)

    Returns:
        Number of distinct touches
    """
    touches = 0
    in_zone = False

    for ts, price in prices:
        if ts >= up_to:
            break
        within = abs(price - level_price) <= threshold
        if within and not in_zone:
            touches += 1
        in_zone = within

    return touches


def _freshness_factor(touch_count: int) -> float:
    """Return freshness multiplier: 1.0 if fresh (< MAX_FRESH_TOUCHES), else STALE_LEVEL_FACTOR."""
    if touch_count < MAX_FRESH_TOUCHES:
        return 1.0
    return STALE_LEVEL_FACTOR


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
            # For demand zones: damage from top down
            # For supply zones: damage from bottom up
            # Since we don't know direction here, use distance from nearest edge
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

    action: str  # "trade", "skip"
    qualified_score: int
    raw_score: int
    tags: list[str] = field(default_factory=list)
    skip_reason: Optional[str] = None

    # Context for analysis
    nearest_support: Optional[NearestLevelDict] = None
    nearest_resistance: Optional[NearestLevelDict] = None
    confluence_count: int = 0
    level_alignment_breakdown: list[LevelAlignmentBreakdownDict] = field(default_factory=list)
    zone_health_breakdown: list[ZoneHealthBreakdownDict] = field(default_factory=list)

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
            "level_alignment_breakdown": self.level_alignment_breakdown,
            "zone_health_breakdown": self.zone_health_breakdown,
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
    1. Level alignment (distance-weighted support/resistance scoring)
    2. Zone health (unified FVG zone scoring with HP-based health decay)
    3. Market conditions (volatility, momentum, opinion)
    4. Final gating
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

        self.level_weights: dict[str, float] = dict(self.DEFAULT_LEVEL_WEIGHTS)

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
        price_series: Optional[list[tuple[datetime, float]]] = None,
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

        # Extract typed config sections once — avoids .get("section", {}) type widening
        # that defeats TypedDict field-name checking downstream.
        alignment_cfg: LevelAlignmentConfigDict = config.get("level_alignment") or {}
        zone_health_cfg: ZoneHealthConfigDict = config.get("zone_health") or {}
        conditions_cfg: ConditionsConfigDict = config.get("conditions") or {}
        opinion_cfg: OpinionBoostConfigDict = conditions_cfg.get("opinion_boost") or {}
        overext_cfg: OverextensionBoostConfigDict = conditions_cfg.get("overextension_boost") or {}
        hard_rej_cfg: HardRejectionsConfigDict = config.get("hard_rejections") or {}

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

        # === Stage 1: Level Alignment (unified level scoring with distance decay) ===
        alignment_result = self._calculate_level_alignment(
            level_price,
            levels,
            direction,
            alignment_cfg,
            level_ticker,
            price_series=price_series,
            alert_time=alert_time,
        )
        alignment_score = alignment_result["score"]
        alignment_breakdown = alignment_result["breakdown"]
        confluence_count = alignment_result["nearby_count"]

        # Find nearest support/resistance for result metadata and hard rejections
        nearest_support = self._find_nearest_level(level_price, levels, "support", direction)
        nearest_resistance = self._find_nearest_level(level_price, levels, "resistance", direction)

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

        # Get traceability info from the most impactful level
        alignment_against = None
        alignment_reported_at = None
        if alignment_breakdown:
            top_level = alignment_breakdown[0]
            top_level_name = top_level["name"]
            if top_level_name:
                level_data = levels.get(top_level_name)
                if isinstance(level_data, dict):
                    lvl_ticker = level_data.get("ticker", level_ticker or "Unknown")
                    alignment_against = f"{lvl_ticker}:{top_level_name}"
                    alignment_reported_at = level_data.get("created_at")

        if alignment_score != 0:
            score += alignment_score
            tags.append(f"level_alignment:{alignment_score:+d}:{confluence_count}_levels")

            if alignment_score > 0:
                effect = f"+{alignment_score} ({confluence_count} levels, decay-weighted)"
            else:
                effect = f"{alignment_score} ({confluence_count} levels, decay-weighted)"

            trace.add_step(
                "Level Alignment",
                effect,
                alignment_score,
                against=alignment_against,
                reported_at=alignment_reported_at,
            )
        else:
            trace.add_step(
                "Level Alignment",
                f"No effect ({confluence_count} levels nearby)"
                if confluence_count > 0
                else "No levels within range",
                against=alignment_against,
                reported_at=alignment_reported_at,
            )

        # === Stage 2b: Zone Health (unified FVG zone scoring) ===
        # Each zone is scored based on: health (HP decay from bar damage) × distance decay
        # Aligned zones boost, opposing zones penalize
        zone_health_breakdown: list[ZoneHealthBreakdownDict] = []
        if fvg_zones:
            max_dist = zone_health_cfg.get("max_distance", ZONE_HEALTH_MAX_DISTANCE)
            aligned_base = zone_health_cfg.get("aligned_bonus", ZONE_HEALTH_ALIGNED_BONUS)
            opposing_base = zone_health_cfg.get("opposing_penalty", ZONE_HEALTH_OPPOSING_PENALTY)

            # Resample price series to 5m bar closes for zone health calculation
            bar_closes: list[tuple[datetime, float]] = []
            if price_series and alert_time:
                bar_closes = _resample_to_5m_closes(price_series, alert_time)

            zone_ticker = level_ticker or "Unknown"
            zone_total_adj = 0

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

                # Calculate distance from price to nearest zone edge
                if zone_dir == "demand":
                    # Demand below price: distance to top of zone
                    distance = level_price - zone_top
                else:
                    # Supply above price: distance to bottom of zone
                    distance = zone_bottom - level_price

                # Skip zones beyond max distance (including zones on wrong side)
                if distance < 0 or distance > max_dist:
                    continue

                # Calculate zone health
                zone_created = zone.get("created_at")
                if zone_created and bar_closes:
                    health, damage_bars = _calculate_zone_health(
                        zone_top, zone_bottom, zone_created, bar_closes
                    )
                else:
                    health = 1.0
                    damage_bars = 0

                # Distance decay: closer = bigger impact
                distance_decay = max(0.0, 1.0 - (distance / max_dist))

                # Determine aligned vs opposing
                # bullish + demand = aligned, bullish + supply = opposing
                # bearish + supply = aligned, bearish + demand = opposing
                is_aligned = (direction == "bullish" and zone_dir == "demand") or (
                    direction == "bearish" and zone_dir == "supply"
                )
                base = aligned_base if is_aligned else opposing_base
                adj = int(base * health * distance_decay)

                if adj != 0:
                    zone_total_adj += adj
                    zone_health_breakdown.append(
                        ZoneHealthBreakdownDict(
                            zone_type=zone_dir,
                            zone_top=zone_top,
                            zone_bottom=zone_bottom,
                            zone_depth=round(zone_depth, 2),
                            health_ratio=round(health, 3),
                            damage_bars=damage_bars,
                            distance=round(distance, 2),
                            distance_decay=round(distance_decay, 3),
                            adjustment=adj,
                        )
                    )

                    role = "aligned" if is_aligned else "opposing"
                    trace.add_step(
                        f"Zone Health ({zone_dir})",
                        f"{adj:+d} ({role}, hp={health:.0%}, dist={distance:.1f}, decay={distance_decay:.2f})",
                        adj,
                        against=f"{zone_ticker}:{zone_dir}_zone",
                        reported_at=zone_created,
                    )

            if zone_total_adj != 0:
                score += zone_total_adj
                tags.append(f"zone_health:{zone_total_adj:+d}:{len(zone_health_breakdown)}_zones")
            elif not zone_health_breakdown:
                trace.add_step(
                    "Zone Health",
                    f"No zones within {max_dist} pts",
                )
        else:
            trace.add_step(
                "Zone Health",
                "N/A (no active zones)",
            )

        # === Stage 3: Market Conditions (if available) ===
        if not market_conditions:
            trace.add_step(
                "Market Conditions",
                "Not available",
            )
        else:
            # Extract conditions ticker and timestamp for traceability
            # Use the ticker from conditions (may be fallback e.g., MES1 for SPX)
            # If not present, use level_ticker or "Unknown"
            conditions_ticker = market_conditions.get("ticker", level_ticker or "Unknown")
            conditions_reported_at = market_conditions.get("created_at")

            # 1. Freight train momentum (accelerating against reversal direction)
            # Now applies a confidence penalty instead of blocking outright
            mom_state = market_conditions.get("momentum_state")
            freight_train_penalty = conditions_cfg.get("freight_train_penalty", -25)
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
                if opinion >= OPINION_PRIME_THRESHOLD:
                    adj = opinion_cfg.get("prime", 20)
                    score += adj
                    tags.append(f"conditions:prime:{opinion}:+{adj}")
                    trace.add_step(
                        "Prime Conditions",
                        f"+{adj} (opinion {opinion:.1f})",
                        adj,
                        against=f"{conditions_ticker}:opinion",
                        reported_at=conditions_reported_at,
                    )
                elif opinion >= OPINION_DEVELOPING_THRESHOLD:
                    adj = opinion_cfg.get("developing", 10)
                    score += adj
                    tags.append(f"conditions:developing:{opinion}:+{adj}")
                    trace.add_step(
                        "Developing Conditions",
                        f"+{adj} (opinion {opinion:.1f})",
                        adj,
                        against=f"{conditions_ticker}:opinion",
                        reported_at=conditions_reported_at,
                    )
                elif opinion < OPINION_WEAK_THRESHOLD:
                    adj = opinion_cfg.get("weak", -15)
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
                if overext >= OVEREXTENSION_EXTREME_THRESHOLD:
                    adj = overext_cfg.get("extreme", 15)
                    score += adj
                    tags.append(f"overext:extreme:{overext:.1f}:+{adj}")
                    trace.add_step(
                        "Extreme Overextension",
                        f"+{adj} ({overext:.1f}σ)",
                        adj,
                        against=f"{conditions_ticker}:overextension",
                        reported_at=conditions_reported_at,
                    )
                elif overext >= OVEREXTENSION_HIGH_THRESHOLD:
                    adj = overext_cfg.get("high", 10)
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
                decel_boost = conditions_cfg.get("deceleration_boost", 10)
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

        # === Stage 7: Final gating ===
        rejection, rejection_level = self._check_hard_rejections(
            alert, levels, level_price, hard_rej_cfg
        )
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
                level_alignment_breakdown=alignment_breakdown,
                zone_health_breakdown=zone_health_breakdown,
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
                level_alignment_breakdown=alignment_breakdown,
                zone_health_breakdown=zone_health_breakdown,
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
                alignment_breakdown,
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
            level_alignment_breakdown=alignment_breakdown,
            zone_health_breakdown=zone_health_breakdown,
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

    def _calculate_level_alignment(
        self,
        price: float,
        levels: LevelsDict,
        direction: str,
        alignment_config: LevelAlignmentConfigDict,
        ticker: Optional[str] = None,
        price_series: Optional[list[tuple[datetime, float]]] = None,
        alert_time: Optional[datetime] = None,
    ) -> LevelAlignmentResultDict:
        """
        Calculate unified level alignment score with distance-weighted decay.

        For each level within max_distance:
            contribution = base_adjustment × weight × decay(distance)

        Where:
            base_adjustment = aligned_bonus (supportive) or opposing_penalty (opposing)
            weight = per-level importance from level_weights
            decay = max(0, 1 - distance / max_distance) — closer = bigger impact

        Returns:
            Dict with:
                - score: final capped adjustment
                - raw_score: uncapped total
                - breakdown: list of per-level details
                - nearby_count: total levels found nearby
        """
        max_distance = float(alignment_config.get("max_distance", 30.0))
        aligned_bonus = int(alignment_config.get("aligned_bonus", 15))
        opposing_penalty = int(alignment_config.get("opposing_penalty", -20))
        max_bonus = int(alignment_config.get("max_bonus", 25))
        max_penalty = int(alignment_config.get("max_penalty", -25))

        # Merge level weights: defaults + any per-call overrides from config
        level_weights = {**self.level_weights, **alignment_config.get("weights", {})}

        breakdown: list[LevelAlignmentBreakdownDict] = []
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
            if distance > max_distance:
                continue

            # Get weight for this level from the merged level_weights
            weight = level_weights.get(level_name, 1.0)
            if weight == 0:
                continue

            # Distance decay: closer = bigger impact (1.0 at distance=0, 0.0 at max_distance)
            decay = max(0.0, 1.0 - distance / max_distance) if max_distance > 0 else 1.0

            # Determine if level is above or below price
            is_below = level_price < price
            is_above = level_price > price

            # Classify role and compute contribution based on direction
            contribution: float = 0.0
            role = "neutral"

            if direction == "bullish":
                if is_below:
                    # Support below for bullish = aligned (good)
                    contribution = aligned_bonus * weight * decay
                    role = "support"
                elif is_above:
                    # Resistance above for bullish = opposing (bad)
                    contribution = opposing_penalty * weight * decay
                    role = "resistance"
            elif direction == "bearish":
                if is_above:
                    # Resistance above for bearish = aligned (good)
                    contribution = aligned_bonus * weight * decay
                    role = "resistance"
                elif is_below:
                    # Support below for bearish = opposing (bad)
                    contribution = opposing_penalty * weight * decay
                    role = "support"

            if contribution != 0:
                # Apply level freshness: stale levels (3+ touches) contribute less
                touch_count = 0
                freshness = 1.0
                if price_series is not None and alert_time is not None:
                    touch_count = _count_level_touches(
                        price_series, level_price, LEVEL_TOUCH_THRESHOLD_POINTS, alert_time
                    )
                    freshness = _freshness_factor(touch_count)
                    contribution *= freshness

                raw_score += contribution
                breakdown.append(
                    LevelAlignmentBreakdownDict(
                        name=level_name,
                        price=level_price,
                        distance=round(distance, 2),
                        side="below" if is_below else "above",
                        weight=weight,
                        decay=round(decay, 3),
                        role=role,
                        contribution=round(contribution, 1),
                        touch_count=touch_count,
                        freshness=freshness,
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
        level_alignment_breakdown: list[LevelAlignmentBreakdownDict],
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
                level_alignment_breakdown=level_alignment_breakdown,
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
        rejections: HardRejectionsConfigDict,
    ) -> tuple[Optional[str], Optional[str]]:
        """
        Check for hard rejection conditions.

        Levels are classified dynamically based on price position:
        - Levels ABOVE current price act as resistance
        - Levels BELOW current price act as support

        Returns:
            Tuple of (rejection_reason, level_name) or (None, None) if no rejection.
        """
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
