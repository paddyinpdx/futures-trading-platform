"""
Structural Level Tier System — shared classification for key market levels.

Defines a 4-tier system for ranking market structure levels by significance.
Used by both the Key Level Take Profit resolver and the Level Congestion
qualification gate.

Tier 1 (strongest): Daily MAs — strong magnets, price reacts here
Tier 2: Key structural — prior RTH high/low, settlement, FVG zone boundaries
Tier 3: Other structural + anchored VWAPs
Tier 4: Daily VWAP (rvw_d) — individually weaker

Clustering: if 2+ Tier 3/4 levels are within CLUSTER_DISTANCE pts of each
other, the cluster is promoted to Tier 2.

Zone Health: FVG zones degrade as price bars penetrate them. Damaged zone
boundaries are shifted deeper into the zone proportional to damage. This
adjustment is shared between KL TP resolution and LC gate congestion checks.
"""

from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from typing import TypedDict

from utils.instruments import get_contract_multiplier

from constants.levels import (
    ALL_TIERED_LEVELS,
    PRIOR_DAY_LEVELS,
    TIER_1_LEVELS,
    TIER_2_LEVELS,
    TIER_3_LEVELS,
    TIER_4_LEVELS,
)
from utils.tvid import extract_tvid
from utils.instruments import get_most_recent_trading_day
from utils.logger import log_debug
from domain.types import EnrichedLevelDict, LevelLookupDict, LevelValue, LevelsDict, ZoneLikeDict

# Cross-ticker level name prefix
XT_PREFIX = "xt:"

# FVG zone boundaries injected as synthetic levels use this prefix
FVG_LEVEL_PREFIX = "fvg_"

# =============================================================================
# Distance Constants
# =============================================================================

# KL TP: prefer higher-tier level if within this distance of the nearest
TIER_OVERRIDE_DISTANCE: float = 5.0

# Cluster detection: 2+ Tier 3/4 levels within this distance form a cluster
CLUSTER_DISTANCE: float = 5.0

# Congestion: Tier 1/2 (or cluster center) within this distance → block trade
CONGESTION_DISTANCE: float = 10.0

# =============================================================================
# Zone Health Constants
# =============================================================================

# Zone depth (pts) that gives 100 starting HP
ZONE_HEALTH_DEPTH_BASELINE: float = 5.0

# Bar interval for resampling price series
ZONE_HEALTH_BAR_INTERVAL_SECONDS: int = 300  # 5-minute bars

# =============================================================================
# Level Absorption Constants
# =============================================================================

# Default number of close-based crossings to consider a level absorbed
DEFAULT_ABSORPTION_CROSSES: int = 3

# =============================================================================
# Price Establishment Constants
# =============================================================================

# Default lookback bars to check if price was established beyond a level
DEFAULT_ESTABLISHED_LOOKBACK_BARS: int = 6  # 30 min of 5-min bars

# Default minimum distance (pts) beyond level to count as "established"
DEFAULT_ESTABLISHED_DISTANCE: float = 10.0  # MES; MNQ uses multiplier (25 pts)

# =============================================================================
# Instrument-aware distance scaling
# =============================================================================

# MES is the baseline instrument — all distance constants are in MES points.
_MES_MULTIPLIER = 5  # $/point for MES


def distance_multiplier_for_ticker(ticker: str) -> float:
    """Return the multiplier to scale MES-baseline distances for a given ticker.

    MES ($5/pt) → 1.0, MNQ ($2/pt) → 2.5.  Derived from contract multipliers
    so new instruments are handled automatically.
    """
    if not ticker:
        return 1.0
    mult = get_contract_multiplier(ticker)
    if mult <= 0 or mult == _MES_MULTIPLIER:
        return 1.0
    return _MES_MULTIPLIER / mult


# =============================================================================
# Zone Health Boundary Adjustment (shared by KL TP + LC gate)
# =============================================================================


def adjust_fvg_boundary_for_health(
    name: str,
    level_price: float,
    enriched: Mapping[str, object],
    is_long: bool,
) -> tuple[float, float | None]:
    """Adjust an FVG boundary price based on zone health.

    Damaged zones offer less resistance/support, so the effective boundary
    shifts deeper into the zone proportional to damage.

    Args:
        name: Level name (must start with FVG_LEVEL_PREFIX for adjustment)
        level_price: Original boundary price
        enriched: Enriched levels dict with fvg_zone_* metadata
        is_long: Trade direction (True = long/bullish)

    Returns:
        (adjusted_price, zone_health) — health is None if no adjustment was made
    """
    if not name.startswith(FVG_LEVEL_PREFIX):
        return level_price, None

    entry = enriched.get(name)
    if not isinstance(entry, dict):
        return level_price, None

    zone_health = entry.get("fvg_zone_health")
    zone_depth = entry.get("fvg_zone_depth")
    zone_dir = entry.get("fvg_zone_dir")
    fvg_edge = entry.get("fvg_edge")

    # Near edge of opposing zone:
    #   Long + supply zone → bottom boundary (price enters from below)
    #   Short + demand zone → top boundary (price enters from above)
    is_near_opposing = (is_long and zone_dir == "supply" and fvg_edge == "bottom") or (
        not is_long and zone_dir == "demand" and fvg_edge == "top"
    )

    if (
        is_near_opposing
        and zone_health is not None
        and zone_depth is not None
        and zone_health < 1.0
    ):
        adjustment = zone_depth * (1.0 - zone_health)
        if is_long:
            level_price += adjustment
        else:
            level_price -= adjustment
        return level_price, zone_health

    return level_price, None


# =============================================================================
# Candidate: (name, price, tier, distance_from_reference)
# =============================================================================

Candidate = tuple[str, float, int, float]


class CongestionBlockingLevel(TypedDict):
    name: str
    price: float
    tier: int
    distance: float
    created_at: str | None  # ISO format


class CongestionResult(TypedDict):
    reason: str
    blocking_levels: list[CongestionBlockingLevel]


def get_tier(name: str) -> int:
    """Return tier number for a level name (1=highest priority)."""
    # Strip cross-ticker prefix — same tier as underlying level
    if name.startswith(XT_PREFIX):
        return get_tier(name[len(XT_PREFIX) :])
    if name in TIER_1_LEVELS:
        return 1
    if name in TIER_2_LEVELS or name.startswith(FVG_LEVEL_PREFIX):
        return 2
    if name in TIER_3_LEVELS:
        return 3
    if name in TIER_4_LEVELS:
        return 4
    return 99  # Not eligible


def is_eligible_level(name: str) -> bool:
    """Check if a level name is eligible for tier-based analysis."""
    if name.startswith(XT_PREFIX):
        return is_eligible_level(name[len(XT_PREFIX) :])
    return name in ALL_TIERED_LEVELS or name.startswith(FVG_LEVEL_PREFIX)


def is_level_fresh_for_date(
    level_name: str,
    created_at: datetime,
    trading_date: date,
    ticker: str,
) -> bool:
    """Check if a level is fresh for the given trading date.

    Prior-day levels (KDL RTH levels + VPL levels) are stored on day N but
    relevant for trading on day N+1. They're considered fresh if created on
    the previous trading day or the trading date itself.

    Uses PT date (not UTC) to avoid DST edge cases where a 15:00 PT timestamp
    could land on the next UTC calendar day.

    All other levels must be from the trading date to be considered fresh.
    """
    from constants.market import PT_TZ

    # Convert to PT before extracting date to match DB queries that use
    # DATE(created_at AT TIME ZONE 'America/Los_Angeles')
    level_date = created_at.astimezone(PT_TZ).date()

    # Strip cross-ticker prefix for freshness check
    bare_name = level_name[len(XT_PREFIX) :] if level_name.startswith(XT_PREFIX) else level_name

    if bare_name in PRIOR_DAY_LEVELS:
        if level_date == trading_date:
            return True
        prev_day = get_most_recent_trading_day(ticker, trading_date - timedelta(days=1))
        # Match directly, or map the level's date to its trading day first
        # (handles weekend delivery: Sunday PT date → maps to Friday trading day)
        level_trading_day = get_most_recent_trading_day(ticker, level_date)
        return level_date == prev_day or level_trading_day == prev_day

    return level_date == trading_date


def resample_to_5m_closes(
    prices: list[tuple[datetime, float]],
    up_to: datetime,
) -> list[tuple[datetime, float]]:
    """Resample tick prices to 5-minute bar closes.

    Groups prices by 5-minute floor, takes the last price in each bucket.
    Only includes bars that complete before up_to.

    Used by the Level Congestion gate for absorption analysis.
    Zone health computation has moved to ZoneHealthTracker.
    """
    if not prices:
        return []

    buckets: dict[datetime, tuple[datetime, float]] = {}
    interval = ZONE_HEALTH_BAR_INTERVAL_SECONDS

    for ts, price in prices:
        if ts >= up_to:
            break
        epoch = int(ts.timestamp())
        bucket_epoch = epoch - (epoch % interval)
        bucket_key = datetime.fromtimestamp(bucket_epoch, tz=ts.tzinfo)
        buckets[bucket_key] = (ts, price)

    return [(ts, price) for _, (ts, price) in sorted(buckets.items())]


def inject_fvg_boundaries(
    levels: LevelsDict,
    zones: Sequence[ZoneLikeDict] | None,
) -> dict[str, LevelValue]:
    """Return levels enriched with FVG zone boundaries as Tier 2 entries.

    Handles multiple zone formats (ActiveZoneDict, FVGZoneDict, ZoneSummaryRow)
    by using .get() with fallbacks for field name differences.

    If zones have a 'health' key (pre-computed), it's propagated to the
    enriched entries as fvg_zone_health / fvg_zone_depth / fvg_zone_dir / fvg_edge
    for use by the KL TP resolver's health adjustment.
    """
    if not zones:
        return dict(levels)
    enriched: dict[str, LevelValue] = dict(levels)
    for zone in zones:
        direction = zone.get("direction", zone.get("name", "unknown"))
        top = float(zone.get("top", zone.get("top_price", 0)))
        bottom = float(zone.get("bottom", zone.get("bottom_price", 0)))
        created_at = zone.get("created_at", zone.get("timestamp", datetime.min))

        if top <= 0 or bottom <= 0:
            continue

        depth = top - bottom
        health = zone.get("health")  # Pre-computed by caller, or None
        ticker = zone.get("ticker", "")

        # Extract TVID from zone's TradingView alert message
        tv_msg = zone.get("tv_alert_message", "")
        tvid = extract_tvid(tv_msg) if tv_msg else None

        top_name = f"fvg_{direction}_top_{top}"
        bottom_name = f"fvg_{direction}_bottom_{bottom}"

        # Build base kwargs shared by both boundaries
        base_top = EnrichedLevelDict(
            price=top,
            display_name=f"FVG {direction} top",
            created_at=created_at,
            ticker=ticker,
        )
        base_bottom = EnrichedLevelDict(
            price=bottom,
            display_name=f"FVG {direction} bottom",
            created_at=created_at,
            ticker=ticker,
        )

        if health is not None:
            base_top["fvg_zone_health"] = float(health)
            base_top["fvg_zone_depth"] = depth
            base_top["fvg_zone_dir"] = direction
            base_top["fvg_edge"] = "top"
            base_bottom["fvg_zone_health"] = float(health)
            base_bottom["fvg_zone_depth"] = depth
            base_bottom["fvg_zone_dir"] = direction
            base_bottom["fvg_edge"] = "bottom"

        if tvid and tvid != "000000":
            base_top["fvg_tvid"] = tvid
            base_bottom["fvg_tvid"] = tvid

        enriched[top_name] = base_top
        enriched[bottom_name] = base_bottom
    return enriched


def convert_sibling_levels(
    sibling_levels: LevelsDict,
    price_ratio: float,
    sibling_ticker: str,
) -> dict[str, LevelLookupDict]:
    """Convert sibling ticker levels to native price space with xt: namespace prefix.

    Args:
        sibling_levels: Levels dict from the sibling ticker
        price_ratio: native_price / sibling_price
        sibling_ticker: Ticker symbol of the sibling instrument
    """
    converted: dict[str, LevelLookupDict] = {}
    for name, level_data in sibling_levels.items():
        if isinstance(level_data, dict):
            raw_price = level_data.get("price")
            if not isinstance(raw_price, (int, float)):
                continue
            price = float(raw_price)
            display = level_data.get("display_name", name)
            created = level_data.get("created_at")
        elif isinstance(level_data, (int, float)):
            price = float(level_data)
            display = name
            created = None
        else:
            continue
        converted[f"{XT_PREFIX}{name}"] = LevelLookupDict(
            price=price * price_ratio,
            display_name=f"XT {display}",
            created_at=created or datetime.min,
            ticker=sibling_ticker,
        )
    return converted


def build_opposing_candidates(
    levels: Mapping[str, LevelValue],
    direction: str,
    reference_price: float,
    current_date: date,
    ticker: str = "",
    cross_ticker_weight: float = 1.0,
) -> list[Candidate]:
    """Build sorted list of eligible opposing levels with tier classification.

    For bullish/long: opposing = above reference price.
    For bearish/short: opposing = below reference price.

    Handles both simple float prices and rich level dicts.
    """
    is_long = direction in ("long", "bullish")
    candidates: list[Candidate] = []

    for name, level_data in levels.items():
        if not is_eligible_level(name):
            continue

        # Extract price from float or dict
        if isinstance(level_data, dict):
            raw_price = level_data.get("price")
            if not isinstance(raw_price, (int, float)):
                continue
            price = float(raw_price)
        elif isinstance(level_data, (int, float)):
            price = float(level_data)
        else:
            continue

        tier = get_tier(name)

        # Level freshness: RTH levels allow prev-day, others require same-day
        # FVG zone boundaries exempt — zones have their own health lifecycle
        if isinstance(level_data, dict) and not name.startswith(FVG_LEVEL_PREFIX):
            created_at = level_data.get("created_at")
            if isinstance(created_at, datetime) and not is_level_fresh_for_date(
                name, created_at, current_date, ticker
            ):
                continue

        # Opposing direction filter
        if is_long:
            if price <= reference_price:
                continue
            distance = price - reference_price
        else:
            if price >= reference_price:
                continue
            distance = reference_price - price

        # Apply cross-ticker distance inflation
        if name.startswith(XT_PREFIX) and cross_ticker_weight < 1.0:
            distance = distance / cross_ticker_weight

        candidates.append((name, price, tier, distance))

    candidates.sort(key=lambda c: c[3])
    return candidates


def find_clusters(
    candidates: list[Candidate],
    cluster_distance: float = CLUSTER_DISTANCE,
) -> list[list[int]]:
    """Find clusters of Tier 3/4 candidates within cluster_distance.

    Candidates must be sorted by distance. Returns lists of indices into
    the candidates list for each cluster (2+ members).
    """
    weak = [(i, c) for i, c in enumerate(candidates) if c[2] in (3, 4)]
    if len(weak) < 2:
        return []

    clusters: list[list[int]] = []
    current_cluster: list[int] = [weak[0][0]]

    for j in range(1, len(weak)):
        prev_dist = weak[j - 1][1][3]
        curr_dist = weak[j][1][3]
        if curr_dist - prev_dist <= cluster_distance:
            current_cluster.append(weak[j][0])
        else:
            if len(current_cluster) >= 2:
                clusters.append(current_cluster)
            current_cluster = [weak[j][0]]

    if len(current_cluster) >= 2:
        clusters.append(current_cluster)

    return clusters


def promote_clusters(
    candidates: list[Candidate],
    cluster_distance: float = CLUSTER_DISTANCE,
) -> list[Candidate]:
    """Promote Tier 3/4 levels to Tier 2 if they cluster within cluster_distance."""
    cluster_groups = find_clusters(candidates, cluster_distance=cluster_distance)
    if not cluster_groups:
        return candidates

    promoted_indices: set[int] = set()
    for cluster in cluster_groups:
        promoted_indices.update(cluster)

    result: list[Candidate] = []
    for i, c in enumerate(candidates):
        if i in promoted_indices:
            result.append((c[0], c[1], 2, c[3]))  # Promote to Tier 2
        else:
            result.append(c)

    return result


def is_level_absorbed(
    level_price: float,
    bar_closes: list[tuple[datetime, float]],
    min_crosses: int = DEFAULT_ABSORPTION_CROSSES,
) -> bool:
    """Check if a level has been absorbed by repeated price crossings.

    A crossing occurs when consecutive bar closes land on opposite sides
    of the level. When price oscillates around a level enough times,
    it loses significance as support/resistance.

    Args:
        level_price: The price level to check.
        bar_closes: List of (timestamp, close_price) tuples, sorted by time.
        min_crosses: Minimum crossings to consider the level absorbed.

    Returns:
        True if the level has been crossed >= min_crosses times.
    """
    if len(bar_closes) < 2 or min_crosses <= 0:
        return False

    crosses = 0
    # Track which side of the level the previous close was on
    # Skip bars that close exactly on the level (ambiguous)
    prev_above: bool | None = None

    for _, close in bar_closes:
        if close == level_price:
            continue
        currently_above = close > level_price
        if prev_above is not None and currently_above != prev_above:
            crosses += 1
            if crosses >= min_crosses:
                return True
        prev_above = currently_above

    return False


def was_price_established_beyond(
    level_price: float,
    bar_closes: list[tuple[datetime, float]],
    is_long: bool,
    lookback_bars: int = DEFAULT_ESTABLISHED_LOOKBACK_BARS,
    min_distance: float = DEFAULT_ESTABLISHED_DISTANCE,
) -> bool:
    """Check if price was recently established beyond a level.

    For a level to count as congestion, price should have been meaningfully
    on the far side of it recently. If price only approached the level from
    one side and bounced, the level isn't real congestion — it's just
    resistance/support that the trade is moving toward.

    For bullish trades (level above price): checks if any recent bar close
    was >= level_price + min_distance (price was established above).
    For bearish trades (level below price): checks if any recent bar close
    was <= level_price - min_distance (price was established below).

    Args:
        level_price: The price of the level to check.
        bar_closes: List of (timestamp, close_price) tuples, sorted by time.
        is_long: True for bullish/long trades (checking levels above).
        lookback_bars: Number of recent bars to check.
        min_distance: Minimum pts beyond level to count as established.

    Returns:
        True if price was established beyond the level recently.
    """
    if not bar_closes or lookback_bars <= 0:
        return True  # No data = permissive (don't filter)

    recent = bar_closes[-lookback_bars:]

    if is_long:
        # Level is above price — was price ever established above the level?
        threshold = level_price + min_distance
        return any(close >= threshold for _, close in recent)
    else:
        # Level is below price — was price ever established below the level?
        threshold = level_price - min_distance
        return any(close <= threshold for _, close in recent)


def has_price_crossed_level(
    level_price: float,
    bar_closes: list[tuple[datetime, float]],
    is_long: bool,
    lookback_bars: int,
) -> bool:
    """Check if price recently crossed to the far side of a level.

    Used to distinguish pierce-and-reverse (price crossed through a level
    briefly) from first-approach (price heading toward an untested level).
    The establishment filter should only apply to pierced levels — untested
    levels are strong support/resistance and should not be filtered out.

    For long (level above): did any recent bar close above the level?
    For short (level below): did any recent bar close below the level?
    """
    if not bar_closes or lookback_bars <= 0:
        return False  # No data = assume not crossed (conservative)
    recent = bar_closes[-lookback_bars:]
    if is_long:
        return any(close > level_price for _, close in recent)
    else:
        return any(close < level_price for _, close in recent)


def check_congestion(
    levels: LevelsDict,
    direction: str,
    reference_price: float,
    current_date: date,
    zones: Sequence[ZoneLikeDict] | None = None,
    ticker: str = "",
    bar_closes: list[tuple[datetime, float]] | None = None,
    absorption_crosses: int = 0,
    congestion_distance: float = CONGESTION_DISTANCE,
    cluster_distance: float = CLUSTER_DISTANCE,
    established_lookback_bars: int = 0,
    established_distance: float = DEFAULT_ESTABLISHED_DISTANCE,
    qualification_logs: list[str] | None = None,
    cross_ticker_weight: float = 1.0,
) -> CongestionResult | None:
    """Check opposing levels for structural congestion.

    Returns CongestionResult with reason and blocking levels if congested, None if clear.

    Blocks if:
    - Any Tier 1/2 level is within congestion_distance opposing
    - 2+ Tier 3/4 levels cluster (within cluster_distance of each other)
      with cluster center within congestion_distance opposing

    Level absorption: if bar_closes and absorption_crosses > 0, levels
    that price has crossed >= absorption_crosses times are skipped
    (they've been "worked through" and lost significance).

    Price establishment: if bar_closes and established_lookback_bars > 0,
    levels where price was never established beyond (never had a bar close
    >= min_distance pts past the level) are skipped — price only approached
    from one side and bounced, not real congestion.
    """
    # Enrich with FVG boundaries
    enriched = inject_fvg_boundaries(dict(levels), zones)

    candidates = build_opposing_candidates(
        enriched,
        direction,
        reference_price,
        current_date,
        ticker=ticker,
        cross_ticker_weight=cross_ticker_weight,
    )
    if not candidates:
        if qualification_logs is not None:
            qualification_logs.append("LC gate: no opposing levels found")
        return None

    is_long = direction in ("long", "bullish")

    # Adjust FVG boundary prices for zone health — damaged zones shift deeper
    adjusted: list[Candidate] = []
    for name, price, tier, distance in candidates:
        adj_price, _health = adjust_fvg_boundary_for_health(name, price, enriched, is_long)
        if adj_price != price:
            # Recalculate distance from reference after adjustment
            new_dist = abs(adj_price - reference_price)
            adjusted.append((name, adj_price, tier, new_dist))
        else:
            adjusted.append((name, price, tier, distance))
    candidates = adjusted
    position_word = "above" if is_long else "below"

    if qualification_logs is not None:
        for name, price, tier, distance in candidates:
            if name.startswith(XT_PREFIX) and cross_ticker_weight < 1.0:
                raw_dist = distance * cross_ticker_weight
                qualification_logs.append(
                    f"LC gate: opposing T{tier} {name} at {price:.2f} "
                    f"({raw_dist:.1f} pts raw, wt={cross_ticker_weight}, "
                    f"eff={distance:.1f} pts {position_word})"
                )
            else:
                qualification_logs.append(
                    f"LC gate: opposing T{tier} {name} at {price:.2f} "
                    f"({distance:.1f} pts {position_word})"
                )

    # Filter out absorbed levels before both checks
    if bar_closes and absorption_crosses > 0:
        filtered: list[Candidate] = []
        for name, price, tier, distance in candidates:
            if is_level_absorbed(price, bar_closes, absorption_crosses):
                msg = (
                    f"LC gate: {name} at {price} absorbed "
                    f"(price crossed {absorption_crosses}+ times), skipping"
                )
                log_debug(msg)
                if qualification_logs is not None:
                    qualification_logs.append(msg)
                continue
            filtered.append((name, price, tier, distance))
        candidates = filtered
        if not candidates:
            return None

    # Filter out levels that were pierced but not established beyond.
    # Only apply to levels price has actually crossed through (pierce-and-reverse).
    # Untested levels (price never crossed) are strong S/R — keep them.
    if bar_closes and established_lookback_bars > 0:
        filtered2: list[Candidate] = []
        for name, price, tier, distance in candidates:
            if has_price_crossed_level(
                price, bar_closes, is_long, established_lookback_bars
            ) and not was_price_established_beyond(
                price, bar_closes, is_long, established_lookback_bars, established_distance
            ):
                msg = (
                    f"LC gate: {name} at {price} skipped "
                    f"(pierced but not established {established_distance:.1f}+ pts beyond "
                    f"in last {established_lookback_bars} bars)"
                )
                log_debug(msg)
                if qualification_logs is not None:
                    qualification_logs.append(msg)
                continue
            filtered2.append((name, price, tier, distance))
        candidates = filtered2
        if not candidates:
            return None

    def _blocking_level(c: Candidate) -> CongestionBlockingLevel:
        """Build a CongestionBlockingLevel from a candidate using enriched dict."""
        name, price, tier, distance = c
        created_at_iso: str | None = None
        level_data = enriched.get(name)
        if isinstance(level_data, dict):
            ca = level_data.get("created_at")
            if isinstance(ca, datetime):
                created_at_iso = ca.isoformat()
        return CongestionBlockingLevel(
            name=name, price=price, tier=tier, distance=distance, created_at=created_at_iso
        )

    # Check 1: Any Tier 1/2 level within congestion_distance
    for name, _price, tier, distance in candidates:
        if tier <= 2 and distance <= congestion_distance:
            reason = f"{name} is {distance:.1f} pts {position_word}"
            if qualification_logs is not None:
                qualification_logs.append(f"LC gate: BLOCKED — T{tier} {reason}")
            blocker = (name, _price, tier, distance)
            return CongestionResult(reason=reason, blocking_levels=[_blocking_level(blocker)])

    # Check 2: Tier 3/4 cluster with center within congestion_distance
    cluster_groups = find_clusters(candidates, cluster_distance=cluster_distance)
    for cluster_indices in cluster_groups:
        cluster_candidates = [candidates[i] for i in cluster_indices]
        cluster_center_dist = sum(c[3] for c in cluster_candidates) / len(cluster_candidates)
        if cluster_center_dist <= congestion_distance:
            names = ", ".join(c[0] for c in cluster_candidates)
            reason = (
                f"{len(cluster_candidates)} opposing levels clustered "
                f"({names}) {cluster_center_dist:.1f} pts {position_word}"
            )
            if qualification_logs is not None:
                qualification_logs.append(f"LC gate: BLOCKED — cluster {reason}")
            return CongestionResult(
                reason=reason,
                blocking_levels=[_blocking_level(c) for c in cluster_candidates],
            )

    if qualification_logs is not None:
        qualification_logs.append("LC gate: passed (no congestion within range)")
    return None
