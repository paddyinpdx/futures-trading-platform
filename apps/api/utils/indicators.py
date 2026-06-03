"""
Pure indicator calculation utilities.

All functions are pure (no I/O, no state) — take data in, return data out.
Testable without mocking.

Usage:
    from utils.indicators import compute_ema, compute_sma, build_candles_from_ticks, parse_timeframe_minutes

    candles = build_candles_from_ticks(ticks, interval_minutes=5)
    ema_values = compute_ema([c for _, c in candles], period=8)
    sma_values = compute_sma([c for _, c in candles], period=50)
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta

import pytz


@dataclass(frozen=True)
class WickAlert:
    """A 1H candle whose dominant wick met the alert threshold."""

    side: str  # "lower" | "upper"
    wick_points: float
    open: float
    high: float
    low: float
    close: float

    @property
    def bias(self) -> str:
        """Lower wick = rejection of lows (bullish); upper = bearish."""
        return "bullish" if self.side == "lower" else "bearish"


def evaluate_wick(
    open_p: float, high: float, low: float, close: float, threshold: float
) -> WickAlert | None:
    """Return a WickAlert if either wick is >= threshold, else None.

    When both wicks qualify, the larger (dominant) one is reported. A long
    lower wick is a rejection of lows (bullish); a long upper wick is a
    rejection of highs (bearish).
    """
    upper = high - max(open_p, close)
    lower = min(open_p, close) - low
    if lower >= threshold and lower >= upper:
        return WickAlert("lower", round(lower, 2), open_p, high, low, close)
    if upper >= threshold:
        return WickAlert("upper", round(upper, 2), open_p, high, low, close)
    return None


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
        total_minutes = ts.hour * 60 + ts.minute
        bucket_minutes = (total_minutes // interval_minutes) * interval_minutes
        bucket_start = ts.replace(
            hour=bucket_minutes // 60,
            minute=bucket_minutes % 60,
            second=0,
            microsecond=0,
        )
        bar_close_time = bucket_start + interval

        candles[bar_close_time] = price

    return sorted(candles.items())


def build_candle_open_close_from_ticks(
    ticks: list[tuple[datetime, float]],
    interval_minutes: int,
) -> list[tuple[datetime, float, float]]:
    """
    Aggregate tick data into candle open+close prices.

    Same bucketing logic as build_candles_from_ticks but tracks both
    the first (open) and last (close) price per bucket.

    Args:
        ticks: Sorted list of (timestamp, price) tuples
        interval_minutes: Candle interval in minutes (e.g., 5 for 5m candles)

    Returns:
        List of (bar_close_time, open, close) tuples, sorted by time.
    """
    if not ticks or interval_minutes <= 0:
        return []

    interval = timedelta(minutes=interval_minutes)
    # Track (open, close) per bucket
    candles: dict[datetime, tuple[float, float]] = {}

    for ts, price in ticks:
        total_minutes = ts.hour * 60 + ts.minute
        bucket_minutes = (total_minutes // interval_minutes) * interval_minutes
        bucket_start = ts.replace(
            hour=bucket_minutes // 60,
            minute=bucket_minutes % 60,
            second=0,
            microsecond=0,
        )
        bar_close_time = bucket_start + interval

        if bar_close_time in candles:
            candles[bar_close_time] = (candles[bar_close_time][0], price)
        else:
            candles[bar_close_time] = (price, price)

    return [(t, o, c) for t, (o, c) in sorted(candles.items())]


def build_candles_ohlc_from_ticks(
    ticks: list[tuple[datetime, float]],
    interval_minutes: int,
) -> list[tuple[datetime, float, float, float, float]]:
    """
    Aggregate tick data into OHLC candles.

    Same bucketing logic as build_candle_open_close_from_ticks but also
    tracks high and low per bucket.

    Args:
        ticks: Sorted list of (timestamp, price) tuples
        interval_minutes: Candle interval in minutes (e.g., 5 for 5m candles)

    Returns:
        List of (bar_close_time, open, high, low, close) tuples, sorted by time.
    """
    if not ticks or interval_minutes <= 0:
        return []

    interval = timedelta(minutes=interval_minutes)
    # Track (open, high, low, close) per bucket
    candles: dict[datetime, tuple[float, float, float, float]] = {}

    for ts, price in ticks:
        total_minutes = ts.hour * 60 + ts.minute
        bucket_minutes = (total_minutes // interval_minutes) * interval_minutes
        bucket_start = ts.replace(
            hour=bucket_minutes // 60,
            minute=bucket_minutes % 60,
            second=0,
            microsecond=0,
        )
        bar_close_time = bucket_start + interval

        if bar_close_time in candles:
            o, h, l, _ = candles[bar_close_time]
            candles[bar_close_time] = (o, max(h, price), min(l, price), price)
        else:
            candles[bar_close_time] = (price, price, price, price)

    return [(t, o, h, l, c) for t, (o, h, l, c) in sorted(candles.items())]


def compute_conviction_fading(
    candles: list[tuple[datetime, float, float]],
    sma_period: int = 10,
    lookback: int = 5,
    threshold: float = 0.7,
) -> list[tuple[datetime, bool, bool]]:
    """
    Compute conviction fading from candle open/close data.

    Mirrors the Pine Script logic:
        bullBody = max(close - open, 0)
        bearBody = max(open - close, 0)
        avgBullBody = SMA(bullBody, sma_period)
        avgBearBody = SMA(bearBody, sma_period)
        bullConvictionFading = avgBullBody < avgBullBody[lookback] * threshold
                               AND avgBullBody[lookback] > 0
        bearConvictionFading = avgBearBody < avgBearBody[lookback] * threshold
                               AND avgBearBody[lookback] > 0

    Args:
        candles: List of (bar_time, open, close) tuples, chronologically sorted
        sma_period: Period for SMA of body sizes (default 10)
        lookback: How many bars back to compare the SMA (default 5)
        threshold: Fraction threshold for fading (default 0.7)

    Returns:
        List of (bar_time, bull_conviction_fading, bear_conviction_fading) tuples.
        Only bars with enough history (sma_period + lookback - 1) produce results.
    """
    if not candles:
        return []

    n = len(candles)

    bull_bodies = [max(close - open_, 0.0) for _, open_, close in candles]
    bear_bodies = [max(open_ - close, 0.0) for _, open_, close in candles]

    avg_bull = compute_sma(bull_bodies, sma_period)
    avg_bear = compute_sma(bear_bodies, sma_period)

    # Minimum bars needed: sma_period - 1 (for first SMA) + lookback (for comparison)
    min_bars = sma_period - 1 + lookback

    result: list[tuple[datetime, bool, bool]] = []
    for i in range(n):
        if i < min_bars or avg_bull[i] is None or avg_bull[i - lookback] is None:
            result.append((candles[i][0], False, False))
            continue

        # Type narrowing: we checked for None above
        curr_bull = avg_bull[i]
        prev_bull = avg_bull[i - lookback]
        curr_bear = avg_bear[i]
        prev_bear = avg_bear[i - lookback]
        assert curr_bull is not None and prev_bull is not None
        assert curr_bear is not None and prev_bear is not None

        bull_fading = prev_bull > 0 and curr_bull < prev_bull * threshold
        bear_fading = prev_bear > 0 and curr_bear < prev_bear * threshold

        result.append((candles[i][0], bull_fading, bear_fading))

    return result


class ConvictionFadingDetail:
    """Detailed conviction fading result with ratios for diagnostics."""

    __slots__ = (
        "bar_time",
        "bull_fading",
        "bear_fading",
        "bull_ratio",
        "bear_ratio",
        "bull_avg",
        "bear_avg",
    )

    def __init__(
        self,
        bar_time: datetime,
        bull_fading: bool,
        bear_fading: bool,
        bull_ratio: float | None,
        bear_ratio: float | None,
        bull_avg: float | None = None,
        bear_avg: float | None = None,
    ):
        self.bar_time = bar_time
        self.bull_fading = bull_fading
        self.bear_fading = bear_fading
        self.bull_ratio = bull_ratio  # curr_avg / prev_avg (< threshold = fading)
        self.bear_ratio = bear_ratio
        self.bull_avg = bull_avg  # Current smoothed bull body average (for ratio mode)
        self.bear_avg = bear_avg  # Current smoothed bear body average (for ratio mode)


def compute_conviction_fading_detailed(
    candles: (
        list[tuple[datetime, float, float]] | list[tuple[datetime, float, float, float, float]]
    ),
    sma_period: int = 10,
    lookback: int = 5,
    threshold: float = 0.7,
    normalize_by_range: bool = False,
) -> list[ConvictionFadingDetail]:
    """
    Compute conviction fading with ratios for diagnostic display.

    Same logic as compute_conviction_fading but also returns the ratio
    (curr_avg / prev_avg) so the UI can show how close to the threshold
    the conviction is. Also populates bull_avg/bear_avg (current SMA values)
    for ratio mode gate computation.

    Args:
        candles: Chronologically sorted candles.
            When normalize_by_range=False: (bar_time, open, close) tuples.
            When normalize_by_range=True: (bar_time, open, high, low, close) tuples.
        sma_period: Period for SMA of body sizes (default 10)
        lookback: How many bars back to compare the SMA (default 5)
        threshold: Fraction threshold for fading (default 0.7)
        normalize_by_range: When True, use body/range instead of raw body size.

    Returns:
        List of ConvictionFadingDetail. Ratios/avgs are None when insufficient data.
    """
    if not candles:
        return []

    n = len(candles)

    if normalize_by_range:
        bull_bodies: list[float] = []
        bear_bodies: list[float] = []
        for candle in candles:
            _, open_, high, low, close = candle  # type: ignore[misc]
            bar_range = high - low
            if bar_range > 0:
                bull_bodies.append(max(close - open_, 0.0) / bar_range)
                bear_bodies.append(max(open_ - close, 0.0) / bar_range)
            else:
                bull_bodies.append(0.0)
                bear_bodies.append(0.0)
    else:
        bull_bodies = [max(candle[2] - candle[1], 0.0) for candle in candles]
        bear_bodies = [max(candle[1] - candle[2], 0.0) for candle in candles]

    avg_bull = compute_sma(bull_bodies, sma_period)
    avg_bear = compute_sma(bear_bodies, sma_period)

    min_bars = sma_period - 1 + lookback

    result: list[ConvictionFadingDetail] = []
    for i in range(n):
        bar_time = candles[i][0]
        if i < min_bars or avg_bull[i] is None or avg_bull[i - lookback] is None:
            # Still populate bull_avg/bear_avg if SMA is available (for ratio mode)
            b_avg = avg_bull[i] if i >= sma_period - 1 and avg_bull[i] is not None else None
            r_avg = avg_bear[i] if i >= sma_period - 1 and avg_bear[i] is not None else None
            result.append(
                ConvictionFadingDetail(
                    bar_time, False, False, None, None, bull_avg=b_avg, bear_avg=r_avg
                )
            )
            continue

        curr_bull = avg_bull[i]
        prev_bull = avg_bull[i - lookback]
        curr_bear = avg_bear[i]
        prev_bear = avg_bear[i - lookback]
        assert curr_bull is not None and prev_bull is not None
        assert curr_bear is not None and prev_bear is not None

        bull_fading = prev_bull > 0 and curr_bull < prev_bull * threshold
        bear_fading = prev_bear > 0 and curr_bear < prev_bear * threshold

        bull_ratio = (curr_bull / prev_bull) if prev_bull > 0 else None
        bear_ratio = (curr_bear / prev_bear) if prev_bear > 0 else None

        result.append(
            ConvictionFadingDetail(
                bar_time,
                bull_fading,
                bear_fading,
                bull_ratio,
                bear_ratio,
                bull_avg=curr_bull,
                bear_avg=curr_bear,
            )
        )

    return result


def compute_ema(
    closes: list[float],
    period: int,
    seed: tuple[int, float] | None = None,
) -> list[float | None]:
    """
    Compute Exponential Moving Average from a list of close prices.

    Uses the standard EMA formula:
    - First EMA value = SMA of first `period` closes (or seed if provided)
    - Subsequent: EMA = close * k + prev_ema * (1 - k)
    - Where k = 2 / (period + 1)

    Args:
        closes: List of close prices (chronological order)
        period: EMA period (e.g., 8, 21)
        seed: Optional (index, value) tuple. When provided, the EMA starts
              from this value at the given index instead of using SMA seeding.
              Used for daily EMAs where TV's last known value bootstraps the
              computation without needing years of history.

    Returns:
        List of same length as closes. Values before the seed/SMA start are None,
        remaining are EMA values.
    """
    if not closes or period <= 0:
        return []

    result: list[float | None] = [None] * len(closes)

    k = 2.0 / (period + 1)

    if seed is not None:
        seed_idx, seed_val = seed
        if seed_idx < 0 or seed_idx >= len(closes):
            # Seed index out of range — fall through to SMA seeding
            seed = None
        else:
            result[seed_idx] = seed_val
            prev_ema = seed_val
            for i in range(seed_idx + 1, len(closes)):
                ema = closes[i] * k + prev_ema * (1 - k)
                result[i] = ema
                prev_ema = ema
            return result

    if len(closes) < period:
        return result

    sma = sum(closes[:period]) / period
    result[period - 1] = sma

    prev_ema = sma
    for i in range(period, len(closes)):
        ema = closes[i] * k + prev_ema * (1 - k)
        result[i] = ema
        prev_ema = ema

    return result


def compute_bb_pctb(
    closes: list[float], period: int = 20, num_std: float = 2.0
) -> list[float | None]:
    """
    Compute Bollinger Band %B from close prices.

    %B = (price - lower band) / (upper band - lower band)
    Where bands = SMA +/- num_std * stddev over the period.

    Returns:
        List of same length as closes. First (period-1) values are None.
    """
    import math

    if not closes or period <= 0 or len(closes) < period:
        return [None] * len(closes) if closes else []

    result: list[float | None] = [None] * len(closes)

    for i in range(period - 1, len(closes)):
        window = closes[i - period + 1 : i + 1]
        sma = sum(window) / period
        variance = sum((x - sma) ** 2 for x in window) / (period - 1)
        std = math.sqrt(variance)
        band_width = 2 * num_std * std
        if band_width > 0:
            result[i] = (closes[i] - (sma - num_std * std)) / band_width
        else:
            result[i] = 0.5

    return result


def compute_sma(closes: list[float], period: int) -> list[float | None]:
    """
    Compute Simple Moving Average from a list of close prices.

    Args:
        closes: List of close prices (chronological order)
        period: SMA period (e.g., 50, 150, 200)

    Returns:
        List of same length as closes. First (period-1) values are None,
        remaining are SMA values.
    """
    if not closes or period <= 0:
        return []

    result: list[float | None] = [None] * len(closes)

    if len(closes) < period:
        return result

    window_sum = sum(closes[:period])
    result[period - 1] = window_sum / period

    for i in range(period, len(closes)):
        window_sum += closes[i] - closes[i - period]
        result[i] = window_sum / period

    return result


def compute_atr(
    candles: list[tuple[datetime, float, float, float, float]],
    period: int = 14,
) -> list[float | None]:
    """
    Compute Average True Range from OHLC candles using Wilder's smoothing.

    True Range = max(high - low, |high - prev_close|, |low - prev_close|)
    ATR uses RMA (Wilder's) smoothing: SMA for first `period`, then
    ATR[i] = (ATR[i-1] * (period - 1) + TR[i]) / period

    Args:
        candles: List of (bar_time, open, high, low, close) tuples, chronological.
        period: ATR period (default 14).

    Returns:
        List of same length as candles. First `period` values are None
        (except index period-1 which is the first ATR). Remaining are ATR values.
    """
    if not candles or period <= 0:
        return []

    n = len(candles)
    result: list[float | None] = [None] * n

    if n < 2:
        return result

    # Compute True Range for each bar (starting from index 1)
    tr_values: list[float] = []
    for i in range(1, n):
        _, _, high, low, _ = candles[i]
        prev_close = candles[i - 1][4]  # close of previous bar
        tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
        tr_values.append(tr)

    if len(tr_values) < period:
        return result

    first_atr = sum(tr_values[:period]) / period
    # ATR[period] in result (offset by 1 because TR starts at candle index 1)
    result[period] = first_atr

    prev_atr = first_atr
    for i in range(period, len(tr_values)):
        atr = (prev_atr * (period - 1) + tr_values[i]) / period
        result[i + 1] = atr  # offset by 1 for candle index
        prev_atr = atr

    return result


def build_daily_closes(
    ticks: list[tuple[datetime, float]],
) -> list[tuple[date, float]]:
    """
    Extract daily close prices from tick data using RTH close (4:00 PM ET).

    Groups ticks by trading date (ET timezone), takes the last price at or
    before 4:00 PM ET each day. This matches TradingView's daily close for
    CME futures (ES/MES).

    Args:
        ticks: Sorted list of (timestamp, price) tuples (timezone-aware)

    Returns:
        List of (date, close_price) tuples sorted by date.
    """
    if not ticks:
        return []

    eastern = pytz.timezone("US/Eastern")
    rth_close_hour = 16  # 4:00 PM ET

    daily: dict[date, float] = {}
    for ts, price in ticks:
        ts_et = ts.astimezone(eastern)
        if ts_et.hour >= rth_close_hour:
            continue
        trading_date = ts_et.date()
        daily[trading_date] = price

    return sorted(daily.items())


# =============================================================================
# VWAP Computation
# =============================================================================


def get_vwap_anchor_resets(
    start: datetime,
    end: datetime,
    anchor_type: str,
) -> list[datetime]:
    """
    Generate VWAP anchor reset timestamps for a date range.

    Args:
        start: Range start (timezone-aware)
        end: Range end (timezone-aware)
        anchor_type: "d" (daily, 21:00 PST = midnight ET),
                     "dalt" (daily alt, 15:00 PST = 6 PM ET / Globex open),
                     "2d" (2-day, same as daily but every other session),
                     "w" (weekly, 15:00 PST on Sundays / Globex open)

    Returns:
        Sorted list of reset timestamps (timezone-aware, US/Pacific)
    """
    pacific = pytz.timezone("US/Pacific")

    if anchor_type == "d":
        anchor_hour = 21  # 21:00 PST = midnight ET
    elif anchor_type == "dalt":
        anchor_hour = 15  # 15:00 PST = 6 PM ET (CME Globex open)
    elif anchor_type == "w":
        anchor_hour = 15  # 15:00 PST on Sundays (Globex open)
    else:
        raise ValueError(f"Unknown VWAP anchor type: {anchor_type!r}")

    # Start offset: 8 days for weekly (catch previous Sunday), 2 days otherwise
    days_back = 8 if anchor_type == "w" else 2
    current_date = (start.astimezone(pacific) - timedelta(days=days_back)).date()
    end_date = end.astimezone(pacific).date() + timedelta(days=1)

    resets: list[datetime] = []
    while current_date <= end_date:
        # Weekly resets only on Sundays (weekday() == 6)
        if anchor_type != "w" or current_date.weekday() == 6:
            reset_dt = pacific.localize(
                datetime(current_date.year, current_date.month, current_date.day, anchor_hour, 0, 0)
            )
            if reset_dt <= end:
                resets.append(reset_dt)
        current_date += timedelta(days=1)

    resets.sort()
    return resets


def compute_vwap(
    bars: list[tuple[datetime, float, int]],
    anchor_resets: list[datetime],
) -> list[tuple[datetime, float]]:
    """
    Compute VWAP from price+volume bars with anchor resets.

    Formula: cumulative SUM(price * volume) / SUM(volume), resetting at each anchor.

    Args:
        bars: Sorted list of (timestamp, price, volume) tuples.
              Bars with volume=0 or None are skipped.
        anchor_resets: Sorted reset timestamps. VWAP cumulatives reset at each anchor.

    Returns:
        List of (timestamp, vwap_value) for each bar with valid volume.
    """
    if not bars:
        return []

    result: list[tuple[datetime, float]] = []
    cum_pv = 0.0
    cum_v = 0
    reset_idx = 0

    for ts, price, volume in bars:
        if volume is None or volume <= 0:
            continue

        while reset_idx < len(anchor_resets) and ts >= anchor_resets[reset_idx]:
            cum_pv = 0.0
            cum_v = 0
            reset_idx += 1

        cum_pv += price * volume
        cum_v += volume

        if cum_v > 0:
            result.append((ts, cum_pv / cum_v))

    return result


def compute_vwap_2d(
    bars: list[tuple[datetime, float, int]],
    session_resets: list[datetime],
) -> list[tuple[datetime, float]]:
    """
    Compute rolling 2-session VWAP.

    Mirrors TradingView's 2-Day VWAP: on each session boundary, current session
    becomes previous, then fresh accumulation starts. VWAP is always computed
    from current + previous session combined.

    Args:
        bars: Sorted (timestamp, price, volume) tuples.
        session_resets: ALL session boundaries (every session start, NOT every-other).
                        Use dalt anchors at 15:00 PST.
    """
    if not bars:
        return []

    result: list[tuple[datetime, float]] = []
    prev_pv = 0.0
    prev_v = 0
    curr_pv = 0.0
    curr_v = 0
    reset_idx = 0

    for ts, price, volume in bars:
        if volume is None or volume <= 0:
            continue

        # Check if we've passed a session reset
        while reset_idx < len(session_resets) and ts >= session_resets[reset_idx]:
            if curr_v > 0:
                # Shift current → previous (rolling window)
                prev_pv = curr_pv
                prev_v = curr_v
                curr_pv = 0.0
                curr_v = 0
            # else: no data in current session (weekend/holiday gap) — keep previous
            reset_idx += 1

        curr_pv += price * volume
        curr_v += volume

        total_v = curr_v + prev_v
        if total_v > 0:
            result.append((ts, (curr_pv + prev_pv) / total_v))

    return result


def compute_vwap_bands(
    bars: list[tuple[datetime, float, int]],
    anchor_resets: list[datetime],
    multipliers: list[float] | None = None,
) -> dict[float, list[tuple[datetime, float, float]]]:
    """
    Compute VWAP standard deviation bands.

    VWAP std dev = sqrt(SUM(volume * (price - vwap)^2) / SUM(volume))

    Args:
        bars: Sorted list of (timestamp, price, volume) tuples.
        anchor_resets: Sorted reset timestamps.
        multipliers: Band multipliers (default [1.0, 2.0, 3.0]).

    Returns:
        Dict mapping multiplier → [(timestamp, upper_band, lower_band)]
    """
    import math

    if multipliers is None:
        multipliers = [1.0, 2.0, 3.0]

    if not bars:
        return {m: [] for m in multipliers}

    result: dict[float, list[tuple[datetime, float, float]]] = {m: [] for m in multipliers}
    cum_pv = 0.0
    cum_v = 0
    cum_pv2 = 0.0  # cumulative price^2 * volume (for variance)
    reset_idx = 0

    for ts, price, volume in bars:
        if volume is None or volume <= 0:
            continue

        while reset_idx < len(anchor_resets) and ts >= anchor_resets[reset_idx]:
            cum_pv = 0.0
            cum_v = 0
            cum_pv2 = 0.0
            reset_idx += 1

        cum_pv += price * volume
        cum_v += volume
        cum_pv2 += price * price * volume

        if cum_v > 0:
            vwap = cum_pv / cum_v
            # Variance = E[X^2] - E[X]^2 = SUM(v*p^2)/SUM(v) - vwap^2
            variance = cum_pv2 / cum_v - vwap * vwap
            stddev = math.sqrt(max(variance, 0.0))

            for mult in multipliers:
                result[mult].append((ts, vwap + mult * stddev, vwap - mult * stddev))

    return result
