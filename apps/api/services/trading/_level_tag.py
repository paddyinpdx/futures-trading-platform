"""
ON Key Level Tag — checks if a REV alert tags a structural level.

"Tagging" means the alert price reached the level or pushed slightly through it:
- Bearish REV: alert_price >= level_price (reversed down from/through the level)
- Bullish REV: alert_price <= level_price (reversed up from/through the level)

Overshoot = how far past the level. Must be within `level_buffer` points.
"""

from __future__ import annotations

from typing import Mapping, Optional, Union

from domain.types import LevelLookupDict

# Prior-day structural levels to check (hardcoded per analysis findings)
LEVEL_TAG_LEVELS = frozenset({"prior_rth_high", "prior_rth_low", "prior_halfback", "settlement"})

# ON session: 15:00 - 06:30 PT
_ON_START_MINUTES = 15 * 60  # 900
_ON_END_MINUTES = 6 * 60 + 30  # 390


def is_on_session(hour_pt: int, minute_pt: int) -> bool:
    """Check if a PT time falls within the ON session (15:00 - 06:30)."""
    t = hour_pt * 60 + minute_pt
    return t >= _ON_START_MINUTES or t < _ON_END_MINUTES


def check_level_tag(
    alert_price: float,
    direction: str,
    levels: Mapping[str, Union[float, LevelLookupDict]],
    level_buffer: float,
) -> Optional[dict[str, object]]:
    """Check if an alert tags a qualifying structural level.

    Args:
        alert_price: The alert's price.
        direction: "bullish" or "bearish".
        levels: Mapping of level name → price (float) or LevelLookupDict ({"price": float, ...}).
                Only names in LEVEL_TAG_LEVELS are checked.
        level_buffer: Max overshoot past the level (points).

    Returns:
        Dict with tag info if a level is tagged, None otherwise.
        Example: {"level": "settlement", "level_price": 25066.25, "overshoot": 7.8}
    """
    is_bearish = direction == "bearish"

    best: Optional[dict[str, object]] = None
    best_overshoot = float("inf")

    for name, value in levels.items():
        if name not in LEVEL_TAG_LEVELS:
            continue

        # Support both dict-style (LevelLookupDict) and plain float values
        if isinstance(value, dict):
            price = float(value["price"])
        else:
            price = float(value)

        if not price:
            continue

        if is_bearish:
            # Bearish: alert must be AT or ABOVE the level (reversing down)
            if alert_price < price:
                continue
            overshoot = alert_price - price
        else:
            # Bullish: alert must be AT or BELOW the level (reversing up)
            if alert_price > price:
                continue
            overshoot = price - alert_price

        if overshoot > level_buffer:
            continue

        # Track the closest tag (smallest overshoot)
        if overshoot < best_overshoot:
            best_overshoot = overshoot
            best = {
                "level": name,
                "level_price": price,
                "overshoot": round(overshoot, 2),
            }

    return best
