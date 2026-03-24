"""
Entry Logic - Pure functions for calculating trade entry parameters.

DO NOT IMPORT DIRECTLY - use TradeService public API instead.

These functions are pure (no I/O) and can be used by both live trading
and backtester to ensure consistent behavior.
"""

from typing import Literal, NamedTuple


class FVGRevEntryResult(NamedTuple):
    """Result of FVGREV entry calculation."""

    entry_type: Literal["immediate", "limit", "skip"]
    entry_price: float
    stop_price: float
    limit_price: float | None  # Only set when entry_type == "limit"
    retracement_level: float | None  # Which fib was used (e.g. 0.618, 0.786)


def compute_fvgrev_entry(
    alert_entry: float,
    cancel_pending_price: float,
    profile_stop_points: float,
    direction: str,
    retracement_levels: list[float] | None = None,
    stop_buffer_pts: float = 15.0,
) -> FVGRevEntryResult:
    """
    Calculate FVGREV entry parameters with cascading Fibonacci retracement.

    First checks if the alert can be taken immediately (extreme within profile stop).
    If not, cascades through Fibonacci retracement levels to find a limit order entry
    where the stop (extreme + buffer) fits within the profile stop.

    Args:
        alert_entry: Entry price from the FVGREV alert
        cancel_pending_price: The extreme price (reversal high/low)
        profile_stop_points: Profile's stop_loss points setting (e.g., 60.0)
        direction: "bullish" or "bearish" (or "long"/"short")
        retracement_levels: Fib levels to try in order (default [0.618, 0.786])
        stop_buffer_pts: Points beyond extreme for stop loss (default 15.0)

    Returns:
        FVGRevEntryResult with entry_type, prices, and which fib level was used

    Examples:
        # Case A: Normal trade (delta within profile stop)
        >>> compute_fvgrev_entry(6912, 6905, 10.0, "bullish")
        FVGRevEntryResult(entry_type='immediate', ..., retracement_level=None)

        # Case B: Limit order at 0.618 retracement
        >>> compute_fvgrev_entry(24403.75, 24305, 60.0, "bullish")
        FVGRevEntryResult(entry_type='limit', ..., retracement_level=0.618)

        # Case C: Too far even for deepest fib
        >>> compute_fvgrev_entry(25000, 24000, 60.0, "bullish")
        FVGRevEntryResult(entry_type='skip', ..., retracement_level=None)
    """
    if retracement_levels is None:
        retracement_levels = [0.618, 0.786]

    is_bullish = direction.lower() in ("bullish", "long")
    price_range = abs(alert_entry - cancel_pending_price)

    # Case A: Extreme within profile stop — immediate entry, no buffer
    if price_range <= profile_stop_points:
        if is_bullish:
            stop_price = alert_entry - profile_stop_points
        else:
            stop_price = alert_entry + profile_stop_points

        return FVGRevEntryResult(
            entry_type="immediate",
            entry_price=alert_entry,
            stop_price=stop_price,
            limit_price=None,
            retracement_level=None,
        )

    # Case B: Cascade through fib levels
    for level in retracement_levels:
        if is_bullish:
            limit_price = alert_entry - level * price_range
            stop_price = cancel_pending_price - stop_buffer_pts
        else:
            limit_price = alert_entry + level * price_range
            stop_price = cancel_pending_price + stop_buffer_pts

        required_stop = abs(limit_price - stop_price)
        if required_stop <= profile_stop_points:
            return FVGRevEntryResult(
                entry_type="limit",
                entry_price=limit_price,
                stop_price=stop_price,
                limit_price=limit_price,
                retracement_level=level,
            )

    # Case C: No fib level works — skip
    return FVGRevEntryResult(
        entry_type="skip",
        entry_price=alert_entry,
        stop_price=0.0,
        limit_price=None,
        retracement_level=None,
    )
