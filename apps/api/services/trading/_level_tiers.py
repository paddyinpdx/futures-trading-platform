"""
Structural Level Tier System — shared classification for key market levels.

Defines a 4-tier system for ranking market structure levels by significance.
Used by the Key Level Take Profit resolver for target selection and tier
override.

Tier 1 (strongest): Daily MAs — strong magnets, price reacts here
Tier 2: Key structural — prior RTH high/low, settlement, FVG zone boundaries
Tier 3: Other structural + anchored VWAPs
Tier 4: Daily VWAP (rvw_d) — individually weaker

Clustering: if 2+ Tier 3/4 levels are within CLUSTER_DISTANCE pts of each
other, the cluster is promoted to Tier 2.

Zone Health: FVG zones degrade as price bars penetrate them. Damaged zone
boundaries are shifted deeper into the zone proportional to damage. This
adjustment is used by KL TP resolution.
"""

from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta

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
from domain.types import EnrichedLevelDict, LevelValue, LevelsDict, ZoneLikeDict

# FVG zone boundaries injected as synthetic levels use this prefix
FVG_LEVEL_PREFIX = "fvg_"

# =============================================================================
# Distance Constants
# =============================================================================

# KL TP: prefer higher-tier level if within this distance of the nearest
TIER_OVERRIDE_DISTANCE: float = 5.0

# Cluster detection: 2+ Tier 3/4 levels within this distance form a cluster
CLUSTER_DISTANCE: float = 5.0

# Fill-time level re-attribution buffer. A TP fill within this many points
# of a structural level gets labelled `tp:<level> (<offset>)`; outside the
# buffer it gets `tp:custom (<offset>)`. Per-instrument because MNQ ticks in
# $2/pt and runs 3-4× wider than MES, so the same correctness threshold in
# dollars is a larger point distance. Falls back to MES baseline scaled by
# `distance_multiplier_for_ticker` for any ticker not in the dict.
_LEVEL_MATCH_BUFFER_BY_TICKER: dict[str, float] = {
    "MES": 3.0,
    "MNQ": 10.0,
}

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


def level_match_buffer_for_ticker(ticker: str) -> float:
    """Per-instrument buffer for fill-time TP level re-attribution.

    Returns the override value from ``_LEVEL_MATCH_BUFFER_BY_TICKER`` when
    present; otherwise scales the MES baseline by the ticker's
    distance multiplier.
    """
    if not ticker:
        return _LEVEL_MATCH_BUFFER_BY_TICKER["MES"]
    override = _LEVEL_MATCH_BUFFER_BY_TICKER.get(ticker)
    if override is not None:
        return override
    return _LEVEL_MATCH_BUFFER_BY_TICKER["MES"] * distance_multiplier_for_ticker(ticker)


# =============================================================================
# Zone Health Boundary Adjustment (used by KL TP target resolution)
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


def get_tier(name: str) -> int:
    """Return tier number for a level name (1=highest priority)."""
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

    SpotGamma levels are paste-driven on the morning of the same trading day
    and become stale once the NEXT RTH session opens. The is_level_fresh_for_date
    function only has trading_date (no time-of-day), so for sg_* we require
    level_date == trading_date — strict enough for inside-RTH KL TP/SL eligibility
    (which is where this gate matters). The looser "valid through overnight"
    rule is enforced in services/data_availability.py for live health display.

    Uses PT date (not UTC) to avoid DST edge cases where a 15:00 PT timestamp
    could land on the next UTC calendar day.

    All other levels must be from the trading date to be considered fresh.
    """
    from constants.market import PT_TZ

    # Convert to PT before extracting date to match DB queries that use
    # DATE(created_at AT TIME ZONE 'America/Los_Angeles')
    level_date = created_at.astimezone(PT_TZ).date()

    # SpotGamma: strict same-trading-day rule (see docstring).
    if level_name.startswith("sg_"):
        return level_date == trading_date

    if level_name in PRIOR_DAY_LEVELS:
        if level_date == trading_date:
            return True
        prev_day = get_most_recent_trading_day(ticker, trading_date - timedelta(days=1))
        # Match directly, or map the level's date to its trading day first
        # (handles weekend delivery: Sunday PT date → maps to Friday trading day)
        level_trading_day = get_most_recent_trading_day(ticker, level_date)
        return level_date == prev_day or level_trading_day == prev_day

    return level_date == trading_date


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


def build_opposing_candidates(
    levels: Mapping[str, LevelValue],
    direction: str,
    reference_price: float,
    current_date: date,
    ticker: str = "",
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
