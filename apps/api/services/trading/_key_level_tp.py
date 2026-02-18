"""
Key Level Take Profit — resolve nearest structural level ahead of trade.

Pure function, no I/O. Called at trade creation to resolve the target,
which is then stored in exit_settings JSONB for monitoring.
"""

from collections.abc import Sequence
from datetime import date
from typing import Optional, cast

from domain.types import EnrichedLevelDict, LevelsDict, ResolvedKeyLevelTargetDict, ZoneLikeDict

from ._level_tiers import (
    FVG_LEVEL_PREFIX,
    TIER_OVERRIDE_DISTANCE,
    build_opposing_candidates,
    inject_fvg_boundaries,
    promote_clusters,
)


def resolve_key_level_target(
    levels: LevelsDict,
    entry_price: float,
    direction: str,
    offset_points: float,
    min_profit_points: float,
    quantity_pct: float,
    current_date: date,
    zones: Sequence[ZoneLikeDict] | None = None,
) -> ResolvedKeyLevelTargetDict | None:
    """
    Find the best key level ahead of the trade and return a resolved target.

    Args:
        levels: Dict of level_name → LevelLookupDict (price, display_name, created_at, ticker)
        entry_price: Trade entry price
        direction: "long"/"bullish" or "short"/"bearish"
        offset_points: Exit N pts before the level (buffer)
        min_profit_points: Skip levels closer than this to entry
        quantity_pct: Percentage of position to close
        current_date: Current trading date (for MPL freshness check)
        zones: Optional list of active FVG zones (boundaries added as Tier 2)

    Returns:
        ResolvedKeyLevelTargetDict if a target was found, None otherwise.
    """
    # Enrich levels with FVG zone boundaries (Tier 2)
    enriched = inject_fvg_boundaries(levels, zones)

    # Build candidates sorted by distance (shared with congestion gate)
    candidates = build_opposing_candidates(enriched, direction, entry_price, current_date)

    # Filter by minimum profit threshold
    candidates = [(n, p, t, d) for n, p, t, d in candidates if d >= min_profit_points]

    if not candidates:
        return None

    # Promote clustered Tier 3/4 levels to Tier 2
    candidates = promote_clusters(candidates)

    nearest = candidates[0]
    best = nearest

    # Tier override: if a higher-tier level is within TIER_OVERRIDE_DISTANCE
    # of the nearest, prefer the higher-tier one
    for candidate in candidates[1:]:
        if candidate[3] - nearest[3] > TIER_OVERRIDE_DISTANCE:
            break  # Too far from nearest — stop checking
        if candidate[2] < best[2]:
            # Higher tier (lower number = higher priority)
            best = candidate

    name, level_price, tier, _distance = best
    is_long = direction in ("long", "bullish")

    # Zone health adjustment for FVG boundaries: damaged zones offer less
    # resistance, so move the target deeper through the zone.
    # Only applies to the NEAR edge of opposing zones (the edge price hits first).
    result_health: Optional[float] = None
    if name.startswith(FVG_LEVEL_PREFIX):
        entry = enriched.get(name)
        if isinstance(entry, dict):
            # FVG entries are EnrichedLevelDicts with zone metadata
            enriched_entry = cast(EnrichedLevelDict, entry)
            zone_health = enriched_entry.get("fvg_zone_health")
            zone_depth = enriched_entry.get("fvg_zone_depth")
            zone_dir = enriched_entry.get("fvg_zone_dir")
            fvg_edge = enriched_entry.get("fvg_edge")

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
                result_health = zone_health

    # Apply offset: exit before the level
    if is_long:
        target_price = level_price - offset_points
        target_points = target_price - entry_price
    else:
        target_price = level_price + offset_points
        target_points = entry_price - target_price

    # Sanity: target_points must still be positive after offset
    if target_points <= 0:
        return None

    result = ResolvedKeyLevelTargetDict(
        level_name=name,
        level_price=level_price,
        target_price=target_price,
        target_points=target_points,
        quantity_pct=quantity_pct,
        tier=tier,
    )
    if result_health is not None:
        result["zone_health"] = result_health
    return result
