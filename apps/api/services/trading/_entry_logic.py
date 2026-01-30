"""
Entry Logic - Pure functions for calculating trade entry parameters.

DO NOT IMPORT DIRECTLY - use TradeService public API instead.

These functions are pure (no I/O) and can be used by both live trading
and backtester to ensure consistent behavior.
"""

from typing import Literal, NamedTuple


class FVGRevEntryResult(NamedTuple):
    """Result of FVGREV entry calculation."""

    entry_type: Literal["immediate", "limit"]
    entry_price: float
    stop_price: float
    limit_price: float | None  # Only set when entry_type == "limit"


def calculate_fvgrev_entry(
    alert_entry: float,
    cancel_pending_price: float,
    profile_stop_points: float,
    direction: str,
) -> FVGRevEntryResult:
    """
    Calculate FVGREV entry parameters.

    Uses profile's existing stop_loss setting as the threshold:
    - If delta <= profile_stop: Open immediately, use normal stop calculation
    - If delta > profile_stop: Use limit order, stop at extreme

    Args:
        alert_entry: Entry price from the FVGREV alert (setupHigh/setupLow breakout level)
        cancel_pending_price: The extreme price (stop reference, cancels pending if exceeded)
        profile_stop_points: Profile's stop_loss points setting (e.g., 10.0)
        direction: "bullish" or "bearish" (or "long"/"short")

    Returns:
        FVGRevEntryResult with entry_type, entry_price, stop_price, and limit_price

    Examples:
        # Case A: Normal trade (delta within comfort zone)
        >>> calculate_fvgrev_entry(6912, 6905, 10.0, "bullish")
        FVGRevEntryResult(entry_type='immediate', entry_price=6912, stop_price=6902.0, limit_price=None)

        # Case B: Limit order (delta exceeds comfort zone)
        >>> calculate_fvgrev_entry(6920, 6905, 10.0, "bullish")
        FVGRevEntryResult(entry_type='limit', entry_price=6915.0, stop_price=6905, limit_price=6915.0)
    """
    is_bullish = direction.lower() in ("bullish", "long")
    delta = abs(alert_entry - cancel_pending_price)

    if delta <= profile_stop_points:
        # Case A: Normal trade (extreme is within comfort zone)
        # Ignore the extreme, use standard stop calculation
        if is_bullish:
            stop_price = alert_entry - profile_stop_points
        else:
            stop_price = alert_entry + profile_stop_points

        return FVGRevEntryResult(
            entry_type="immediate",
            entry_price=alert_entry,
            stop_price=stop_price,
            limit_price=None,
        )
    else:
        # Case B: Extreme is too far - use limit order for better entry
        # Limit price calculated to achieve profile_stop_points distance from extreme
        if is_bullish:
            limit_price = cancel_pending_price + profile_stop_points
        else:
            limit_price = cancel_pending_price - profile_stop_points

        return FVGRevEntryResult(
            entry_type="limit",
            entry_price=limit_price,  # Entry will be at limit price
            stop_price=cancel_pending_price,  # Stop at the extreme
            limit_price=limit_price,
        )
