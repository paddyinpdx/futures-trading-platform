"""
Structural Level Tier System — shared classification for key market levels.

Defines a 4-tier system for ranking market structure levels by significance.
Used by both the Key Level Take Profit resolver and the Level Congestion
qualification gate.

Tier 1 (strongest): Daily MAs — strong magnets, price reacts here
Tier 2: Key structural — prior RTH high/low, settlement, FVG zone boundaries
Tier 3: Other structural + anchored VWAPs
Tier 4: Daily VWAP (rvw_d, rvw_dalt) — individually weaker

Clustering: if 2+ Tier 3/4 levels are within CLUSTER_DISTANCE pts of each
other, the cluster is promoted to Tier 2.

Zone Health: FVG zones degrade as price bars penetrate them. Health is used
by the Opposing Zone Wall gate and by the KL TP resolver (to adjust targets
deeper through damaged zones).
"""

from collections.abc import Mapping, Sequence
from datetime import date, datetime

from domain.types import EnrichedLevelDict, LevelValue, LevelsDict, ZoneLikeDict

# =============================================================================
# Tier Definitions (code constants — not user-configurable)
# =============================================================================

TIER_1_LEVELS: frozenset[str] = frozenset(
    {
        "D8EMA",
        "D21EMA",
        "D50EMA",
        "D200EMA",
    }
)

TIER_2_LEVELS: frozenset[str] = frozenset(
    {
        "prior_rth_high",
        "prior_rth_low",
        "settlement",
    }
)

TIER_3_LEVELS: frozenset[str] = frozenset(
    {
        "on_high",
        "on_low",
        "prior_halfback",
        "poc",
        "vah",
        "val",
        "rvw_w",
        "rvw_m",
        "rvw_q",
        "rvw_y",
        "dvw_2d",
    }
)

TIER_4_LEVELS: frozenset[str] = frozenset(
    {
        "rvw_d",
        "rvw_dalt",
    }
)

ALL_ELIGIBLE_LEVELS: frozenset[str] = TIER_1_LEVELS | TIER_2_LEVELS | TIER_3_LEVELS | TIER_4_LEVELS

# MPL levels that require freshness check (must be from current trading date)
MPL_FRESHNESS_LEVELS: frozenset[str] = frozenset({"poc", "vah", "val"})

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
    return name in ALL_ELIGIBLE_LEVELS or name.startswith(FVG_LEVEL_PREFIX)


def resample_to_5m_closes(
    prices: list[tuple[datetime, float]],
    up_to: datetime,
) -> list[tuple[datetime, float]]:
    """Resample tick prices to 5-minute bar closes.

    Groups prices by 5-minute floor, takes the last price in each bucket.
    Only includes bars that complete before up_to.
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


def calculate_zone_health(
    zone_top: float,
    zone_bottom: float,
    zone_created_at: datetime,
    bar_closes: list[tuple[datetime, float]],
) -> tuple[float, int]:
    """Calculate zone health ratio (0.0-1.0) based on 5m bar damage.

    Starting HP is proportional to zone depth. Each 5m bar close inside
    the zone deals damage proportional to penetration depth from nearest edge.

    Returns (health_ratio, damage_bar_count).
    """
    zone_depth = zone_top - zone_bottom
    if zone_depth <= 0:
        return 1.0, 0

    starting_hp = min((zone_depth / ZONE_HEALTH_DEPTH_BASELINE) * 100, 200)
    hp = starting_hp
    damage_bars = 0

    for ts, close in bar_closes:
        ts_aware = ts if ts.tzinfo is not None else ts.replace(tzinfo=zone_created_at.tzinfo)
        if ts_aware <= zone_created_at:
            continue

        if zone_bottom <= close <= zone_top:
            dist_from_top = zone_top - close
            dist_from_bottom = close - zone_bottom
            penetration = min(dist_from_top, dist_from_bottom)
            damage = (penetration / zone_depth) * 100
            hp = max(0, hp - damage)
            damage_bars += 1

    if starting_hp <= 0:
        return 1.0, 0
    return hp / starting_hp, damage_bars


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

        top_name = f"fvg_{direction}_top_{top}"
        bottom_name = f"fvg_{direction}_bottom_{bottom}"
        if health is not None:
            enriched[top_name] = EnrichedLevelDict(
                price=top,
                display_name=f"FVG {direction} top",
                created_at=created_at,
                ticker=ticker,
                fvg_zone_health=float(health),
                fvg_zone_depth=depth,
                fvg_zone_dir=direction,
                fvg_edge="top",
            )
            enriched[bottom_name] = EnrichedLevelDict(
                price=bottom,
                display_name=f"FVG {direction} bottom",
                created_at=created_at,
                ticker=ticker,
                fvg_zone_health=float(health),
                fvg_zone_depth=depth,
                fvg_zone_dir=direction,
                fvg_edge="bottom",
            )
        else:
            enriched[top_name] = EnrichedLevelDict(
                price=top,
                display_name=f"FVG {direction} top",
                created_at=created_at,
                ticker=ticker,
            )
            enriched[bottom_name] = EnrichedLevelDict(
                price=bottom,
                display_name=f"FVG {direction} bottom",
                created_at=created_at,
                ticker=ticker,
            )
    return enriched


def build_opposing_candidates(
    levels: Mapping[str, LevelValue],
    direction: str,
    reference_price: float,
    current_date: date,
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

        # MPL freshness: poc/vah/val must be from current trading date
        if name in MPL_FRESHNESS_LEVELS and isinstance(level_data, dict):
            created_at = level_data.get("created_at")
            if isinstance(created_at, datetime) and created_at.date() != current_date:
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


def find_clusters(candidates: list[Candidate]) -> list[list[int]]:
    """Find clusters of Tier 3/4 candidates within CLUSTER_DISTANCE.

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
        if curr_dist - prev_dist <= CLUSTER_DISTANCE:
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
) -> list[Candidate]:
    """Promote Tier 3/4 levels to Tier 2 if they cluster within CLUSTER_DISTANCE."""
    cluster_groups = find_clusters(candidates)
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


def check_congestion(
    levels: LevelsDict,
    direction: str,
    reference_price: float,
    current_date: date,
    zones: Sequence[ZoneLikeDict] | None = None,
) -> str | None:
    """Check opposing levels for structural congestion.

    Returns descriptive block reason if congested, None if clear.

    Blocks if:
    - Any Tier 1/2 level is within CONGESTION_DISTANCE opposing
    - 2+ Tier 3/4 levels cluster (within CLUSTER_DISTANCE of each other)
      with cluster center within CONGESTION_DISTANCE opposing
    """
    # Enrich with FVG boundaries
    enriched = inject_fvg_boundaries(dict(levels), zones)

    candidates = build_opposing_candidates(enriched, direction, reference_price, current_date)
    if not candidates:
        return None

    is_long = direction in ("long", "bullish")
    position_word = "above" if is_long else "below"

    # Check 1: Any Tier 1/2 level within CONGESTION_DISTANCE
    for name, _price, tier, distance in candidates:
        if tier <= 2 and distance <= CONGESTION_DISTANCE:
            return f"{name} is {distance:.1f} pts {position_word}"

    # Check 2: Tier 3/4 cluster with center within CONGESTION_DISTANCE
    cluster_groups = find_clusters(candidates)
    for cluster_indices in cluster_groups:
        cluster_candidates = [candidates[i] for i in cluster_indices]
        cluster_center_dist = sum(c[3] for c in cluster_candidates) / len(cluster_candidates)
        if cluster_center_dist <= CONGESTION_DISTANCE:
            names = ", ".join(c[0] for c in cluster_candidates)
            return (
                f"{len(cluster_candidates)} opposing levels clustered "
                f"({names}) {cluster_center_dist:.1f} pts {position_word}"
            )

    return None
