"""
Key Level Take Profit — resolve structural levels ahead of trade.

Pure functions, no I/O. Called at trade creation to resolve targets,
which are then stored in exit_settings JSONB for monitoring.
"""

import math
from collections.abc import Mapping, Sequence
from datetime import date

from domain.types import LevelsDict, ResolvedTargetDict, TargetDict, ZoneLikeDict

from ._level_tiers import (
    TIER_OVERRIDE_DISTANCE,
    adjust_fvg_boundary_for_health,
    build_opposing_candidates,
    distance_multiplier_for_ticker,
    inject_fvg_boundaries,
    promote_clusters,
)

# TP2's fallback distance, in multiples of fallback_pts. Tuned empirically
# via backtest analysis; reused by both the replace-all fallback path in
# trade_service and by top_up_with_fallback below.
FALLBACK_TP2_MULTIPLIER = 1.4


def resolve_key_level_targets(
    levels: LevelsDict,
    entry_price: float,
    direction: str,
    min_profit_points: float,
    current_date: date,
    zones: Sequence[ZoneLikeDict] | None = None,
    ticker: str = "",
    max_targets: int = 1,
    min_target_spacing: float = 15.0,
) -> list[ResolvedTargetDict]:
    """
    Find up to max_targets structural levels ahead of the trade.

    Iteratively selects the nearest eligible level, applies tier override and
    zone health adjustment, then excludes candidates within min_target_spacing.

    Args:
        levels: Dict of level_name → LevelLookupDict
        entry_price: Trade entry price
        direction: "long"/"bullish" or "short"/"bearish"
        min_profit_points: Skip levels closer than this to entry
        current_date: Current trading date (for MPL freshness check)
        zones: Optional list of active FVG zones (boundaries added as Tier 2)
        ticker: Ticker for instrument-specific scaling
        max_targets: Max number of targets to resolve
        min_target_spacing: Min points between consecutive targets

    Returns:
        List of ResolvedTargetDict, sorted by distance. May be empty.
    """
    # Enrich levels with FVG zone boundaries (Tier 2)
    enriched = inject_fvg_boundaries(levels, zones)

    # Build candidates sorted by distance (shared with congestion gate)
    candidates = build_opposing_candidates(
        enriched, direction, entry_price, current_date, ticker=ticker
    )

    # Filter by minimum profit threshold
    candidates = [(n, p, t, d) for n, p, t, d in candidates if d >= min_profit_points]

    if not candidates:
        return []

    # Promote clustered Tier 3/4 levels to Tier 2
    candidates = promote_clusters(candidates)

    is_long = direction in ("long", "bullish")
    tier_override_dist = TIER_OVERRIDE_DISTANCE * distance_multiplier_for_ticker(ticker)
    spacing = min_target_spacing * distance_multiplier_for_ticker(ticker)

    selected: list[ResolvedTargetDict] = []

    while candidates and len(selected) < max_targets:
        # Pick nearest, then apply tier override
        nearest = candidates[0]
        best = nearest
        for candidate in candidates[1:]:
            if candidate[3] - nearest[3] > tier_override_dist:
                break
            if candidate[2] < best[2]:
                best = candidate

        resolved = _resolve_single_target(best, enriched, entry_price, is_long)
        if resolved is not None:
            selected.append(resolved)

        # Remove the selected candidate and all candidates within spacing
        selected_distance = best[3]
        candidates = [c for c in candidates if c is not best and c[3] - selected_distance > spacing]

    return selected


def _resolve_single_target(
    candidate: tuple[str, float, int, float],
    enriched: Mapping[str, object],
    entry_price: float,
    is_long: bool,
) -> ResolvedTargetDict | None:
    """Resolve a single candidate into a ResolvedTargetDict.

    Applies zone health adjustment for FVG boundaries. Returns None if
    target_points would be non-positive after adjustment.
    """
    name, level_price, tier, _distance = candidate

    # Zone health adjustment for FVG boundaries: damaged zones offer less
    # resistance, so move the target deeper through the zone.
    level_price, result_health = adjust_fvg_boundary_for_health(
        name, level_price, enriched, is_long
    )

    target_price = level_price
    if is_long:
        target_points = target_price - entry_price
    else:
        target_points = entry_price - target_price

    if target_points <= 0:
        return None

    result = ResolvedTargetDict(
        level_name=name,
        level_price=level_price,
        target_price=target_price,
        target_points=target_points,
        tier=tier,
    )
    if result_health is not None:
        result["zone_health"] = result_health

    # Carry zone TVID for FVG boundary targets
    entry = enriched.get(name)
    if isinstance(entry, dict):
        fvg_tvid = entry.get("fvg_tvid")
        if fvg_tvid:
            result["tvid"] = fvg_tvid

    return result


def distribute_contracts(
    initial_qty: int,
    distribution: list[int],
    num_found: int,
) -> list[int]:
    """Distribute contracts across found targets using ceil-then-reduce.

    Each target position gets ceil(pct/100 * initial_qty). If the total
    exceeds initial_qty, the largest allocation is reduced by 1 repeatedly
    until it fits. Targets that reduce to 0 are dropped.

    Args:
        initial_qty: Total contracts in the trade.
        distribution: Percentage per target position (e.g., [30, 60, 10]).
        num_found: Number of levels actually found (may be < len(distribution)).

    Returns:
        List of contract quantities, one per found target. May be shorter
        than num_found if a target reduces to 0.
    """
    if num_found <= 0 or initial_qty <= 0:
        return []

    pcts = distribution[:num_found]
    result = [math.ceil(p / 100 * initial_qty) for p in pcts]

    # Reduce largest until total fits
    while sum(result) > initial_qty:
        max_idx = result.index(max(result))
        result[max_idx] -= 1

    return [q for q in result if q > 0]


def top_up_with_fallback(
    unified_targets: list[TargetDict],
    *,
    trade_quantity: int,
    kl_max_targets: int,
    kl_distribution: list[int],
    kl_spacing: float,
    fallback_pts: float,
    origin: str,
) -> None:
    """Fill missing TP slots with fallback-distance targets when KL resolution
    returned fewer real targets than ``kl_max_targets``. Mutates
    ``unified_targets`` in place.

    Re-distributes contracts across existing real targets using the full
    max_targets distribution, then appends fallback targets for the
    remaining slots at ``fallback_pts`` (1.0x for slot 0,
    FALLBACK_TP2_MULTIPLIER for slot 1), never closer than ``kl_spacing``
    past the last real target.

    Without this, ``pad_targets_with_placeholders`` would insert unreachable
    placeholders at +1000/+1500 pts for the missing slots, leaving the
    second contract effectively un-TP'd at IBKR (witnessed on trade
    e067980d, 2026-05-10).
    """
    real_targets = [t for t in unified_targets if t.get("level") != "remainder"]
    n_real = len(real_targets)
    if n_real == 0 or n_real >= kl_max_targets:
        return

    full_qtys = distribute_contracts(
        initial_qty=trade_quantity,
        distribution=kl_distribution,
        num_found=kl_max_targets,
    )
    if len(full_qtys) < kl_max_targets:
        # Trade qty too small to honor every slot (e.g., qty=1 trade with
        # max_targets=2). Leave the single real target alone; downstream
        # padding handles the trim/non-partition case.
        return

    for t, new_qty in zip(real_targets, full_qtys[:n_real], strict=False):
        t["quantity"] = new_qty

    last_pts = max(t["points"] for t in real_targets)
    for i in range(n_real, kl_max_targets):
        qty = full_qtys[i]
        if qty <= 0:
            continue
        multiplier = 1.0 if i == 0 else FALLBACK_TP2_MULTIPLIER
        fb_distance = max(fallback_pts * multiplier, last_pts + kl_spacing)
        unified_targets.append(
            {
                "points": fb_distance,
                "quantity": qty,
                "level": "fallback",
                "origin": origin,
                "status": "pending",
            }
        )
        last_pts = fb_distance


def compute_remainder_points(
    remainder_points: float,
    kl_target_points: list[float],
) -> float:
    """Compute remainder target distance from entry.

    Anchors remainder to the furthest KL target, or to entry (0) if none found.

    Args:
        remainder_points: Configured "pts past last target" value.
        kl_target_points: List of KL target distances from entry.

    Returns:
        Absolute distance from entry for the remainder target.
    """
    last_kl = max(kl_target_points, default=0.0)
    return last_kl + remainder_points
