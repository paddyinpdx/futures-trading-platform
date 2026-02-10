"""
Pure indicator calculation utilities.

All functions are pure (no I/O, no state) — take data in, return data out.
Testable without mocking.

Usage:
    from utils.indicators import compute_ema, build_candles_from_ticks, parse_timeframe_minutes

    candles = build_candles_from_ticks(ticks, interval_minutes=5)
    ema_values = compute_ema([c for _, c in candles], period=8)
"""

from datetime import datetime, timedelta


def parse_timeframe_minutes(timeframe: str) -> int:
    """
    Convert a timeframe string to minutes.

    Examples:
        "5m" → 5
        "15m" → 15
        "1h" → 60

    Args:
        timeframe: Timeframe string (e.g., "5m", "15m", "1h")

    Returns:
        Number of minutes

    Raises:
        ValueError: If timeframe format is invalid
    """
    if not timeframe:
        raise ValueError("Empty timeframe string")

    suffix = timeframe[-1].lower()
    try:
        value = int(timeframe[:-1])
    except ValueError:
        raise ValueError(f"Invalid timeframe: {timeframe!r}") from None

    if value <= 0:
        raise ValueError(f"Timeframe value must be positive: {timeframe!r}")

    if suffix == "m":
        return value
    elif suffix == "h":
        return value * 60
    else:
        raise ValueError(
            f"Unknown timeframe suffix {suffix!r} in {timeframe!r} (expected 'm' or 'h')"
        )


def build_candles_from_ticks(
    ticks: list[tuple[datetime, float]],
    interval_minutes: int,
) -> list[tuple[datetime, float]]:
    """
    Aggregate tick data into candle close prices.

    Ticks are grouped into fixed-interval buckets. Each bucket's close
    is the last tick price in that interval. Only intervals that contain
    at least one tick produce a candle.

    Args:
        ticks: Sorted list of (timestamp, price) tuples
        interval_minutes: Candle interval in minutes (e.g., 5 for 5m candles)

    Returns:
        List of (bar_close_time, close_price) tuples, sorted by time.
        bar_close_time is the END of the interval (e.g., for a 5m candle
        starting at 09:30, bar_close_time is 09:35).
    """
    if not ticks or interval_minutes <= 0:
        return []

    interval = timedelta(minutes=interval_minutes)
    candles: dict[datetime, float] = {}

    for ts, price in ticks:
        # Floor timestamp to interval boundary
        # Use minutes since midnight to compute the bucket
        total_minutes = ts.hour * 60 + ts.minute
        bucket_minutes = (total_minutes // interval_minutes) * interval_minutes
        bucket_start = ts.replace(
            hour=bucket_minutes // 60,
            minute=bucket_minutes % 60,
            second=0,
            microsecond=0,
        )
        bar_close_time = bucket_start + interval

        # Last tick in bucket wins (close price)
        candles[bar_close_time] = price

    return sorted(candles.items())


def compute_ema(closes: list[float], period: int) -> list[float | None]:
    """
    Compute Exponential Moving Average from a list of close prices.

    Uses the standard EMA formula:
    - First EMA value = SMA of first `period` closes
    - Subsequent: EMA = close * k + prev_ema * (1 - k)
    - Where k = 2 / (period + 1)

    Args:
        closes: List of close prices (chronological order)
        period: EMA period (e.g., 8, 21)

    Returns:
        List of same length as closes. First (period-1) values are None,
        remaining are EMA values.
    """
    if not closes or period <= 0:
        return []

    result: list[float | None] = [None] * len(closes)

    if len(closes) < period:
        return result

    # SMA for first EMA value
    sma = sum(closes[:period]) / period
    result[period - 1] = sma

    # EMA multiplier
    k = 2.0 / (period + 1)

    prev_ema = sma
    for i in range(period, len(closes)):
        ema = closes[i] * k + prev_ema * (1 - k)
        result[i] = ema
        prev_ema = ema

    return result
