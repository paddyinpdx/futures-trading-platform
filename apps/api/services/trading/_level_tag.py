"""
ON Key Level Tag — checks if recent price action tags a structural level.

"Tagging" means price reached the level or pushed slightly through it within
the last N 5-minute candles (configurable via candle_lookback):
- Bearish REV: high of recent candles >= level_price (swept up to/through the level)
- Bullish REV: low of recent candles <= level_price (swept down to/through the level)

Overshoot = how far past the level price was reached. Must be within `level_buffer` points.
"""

from __future__ import annotations

from datetime import datetime
from typing import Mapping, Optional, Sequence, Union

from domain.types import LevelLookupDict

# Prior-day structural levels to check (hardcoded per analysis findings)
LEVEL_TAG_LEVELS = frozenset({"prior_rth_high", "prior_rth_low", "prior_halfback", "settlement"})

# ON session: 15:00 - 06:30 PT
_ON_START_MINUTES = 15 * 60  # 900
_ON_END_MINUTES = 6 * 60 + 30  # 390

# 5m candle tuple: (bar_close_time, open, high, low, close)
Candle5m = tuple[datetime, float, float, float, float]


def is_on_session(hour_pt: int, minute_pt: int) -> bool:
    """Check if a PT time falls within the ON session (15:00 - 06:30)."""
    t = hour_pt * 60 + minute_pt
    return t >= _ON_START_MINUTES or t < _ON_END_MINUTES


def check_level_tag(
    alert_price: float,
    direction: str,
    levels: Mapping[str, Union[float, LevelLookupDict]],
    level_buffer: float,
    tag_buffer: float,
    recent_candles: Sequence[Candle5m],
) -> Optional[dict[str, object]]:
    """Check if recent candles tagged a qualifying structural level.

    Three conditions must be met:
    1. Recent candle highs/lows reached within tag_buffer of the level, or
       overshot it by up to level_buffer. This captures the common pattern where
       price sweeps a level on one bar and the REV fires on the next bar.
    2. The alert price confirms the reversal: bearish alert price must be BELOW
       the level (reversing down from it), bullish must be ABOVE (reversing up).

    The "tag zone" around a level extends from tag_buffer below to level_buffer above
    (for bearish) or tag_buffer above to level_buffer below (for bullish).

    Args:
        alert_price: The REV alert's price (must confirm reversal direction).
        direction: "bullish" or "bearish".
        levels: Mapping of level name → price (float) or LevelLookupDict.
                Only names in LEVEL_TAG_LEVELS are checked.
        level_buffer: Max points past the level (overshoot allowance).
        tag_buffer: Max points away from the level that still counts as a tag.
        recent_candles: Last N 5m candles (bar_close_time, O, H, L, C).

    Returns:
        Dict with tag info if a level is tagged, None otherwise.
        Example: {"level": "settlement", "level_price": 25066.25, "distance": 3.5}
    """
    if not recent_candles:
        return None

    is_bearish = direction == "bearish"

    # For bearish: price must have reached UP toward the level → use max high
    # For bullish: price must have reached DOWN toward the level → use min low
    if is_bearish:
        extreme_price = max(c[2] for c in recent_candles)  # max high
    else:
        extreme_price = min(c[3] for c in recent_candles)  # min low

    best: Optional[dict[str, object]] = None
    best_distance = float("inf")

    for name, value in levels.items():
        if name not in LEVEL_TAG_LEVELS:
            continue

        if isinstance(value, dict):
            price = float(value["price"])
        else:
            price = float(value)

        if not price:
            continue

        if is_bearish:
            # Bearish: recent high must be within tag_buffer below level
            # or up to level_buffer above it
            # i.e., extreme_price >= (price - tag_buffer)
            #    AND extreme_price <= (price + level_buffer)
            if extreme_price < price - tag_buffer:
                continue
            if extreme_price > price + level_buffer:
                continue
            distance = abs(extreme_price - price)
            # Alert price must be BELOW the level (confirming reversal down)
            if alert_price >= price:
                continue
        else:
            # Bullish: recent low must be within tag_buffer above level
            # or up to level_buffer below it
            # i.e., extreme_price <= (price + tag_buffer)
            #    AND extreme_price >= (price - level_buffer)
            if extreme_price > price + tag_buffer:
                continue
            if extreme_price < price - level_buffer:
                continue
            distance = abs(extreme_price - price)
            # Alert price must be ABOVE the level (confirming reversal up)
            if alert_price <= price:
                continue

        if distance < best_distance:
            best_distance = distance
            best = {
                "level": name,
                "level_price": price,
                "distance": round(distance, 2),
            }

    return best
