"""
Time Context for Keryx Trading Operations

Provides time-aware data lookups for both live and historical trading.
This context is the SINGLE SOURCE OF TRUTH for all timestamps when
operating with historical data (backtesting, replay).

For live trading, services can create a minimal TimeContext with just
current_time set. For backtesting, the context is pre-loaded with
historical prices, levels, zones, and market conditions.

Includes caching for backtest data - historical data is immutable so
once loaded for a (ticker, date) pair, it's cached in memory.

Performance: All lookup methods use bisect-based binary search for
O(log N) time complexity instead of O(N) linear scans. Indexes are
built once at construction time in __post_init__.
"""

from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Optional, cast

from domain.types import (
    ActiveZoneDict,
    CacheStatsDict,
    LevelLookupDict,
    TimeContextLevelDict,
    TimeContextZoneDict,
)
from constants.market import date_to_utc_range
from utils.time import session_range_utc
from utils.logger import log_debug

if TYPE_CHECKING:
    import asyncpg
    import pytz

    from utils.indicators import ConvictionFadingDetail

# =============================================================================
# TimeContext Cache for Backtesting
# =============================================================================
# Historical data is immutable - once we have prices/levels/zones for a date,
# they never change. Cache them to avoid repeated DB queries.

_time_context_cache: dict[tuple[str, date], "TimeContext"] = {}

# Sliding-window cache for warmup prices (backtest optimization).
# Between consecutive backtest days, 44 of 45 days overlap — cache the data
# and fetch only the 1-day delta. Cleared at end of backtest run.
# Key: ticker → value: (end_date, prices_list, volumes_list)
_warmup_cache: dict[
    str,
    tuple[date, list[tuple[datetime, float]], list[Optional[int]], list[str | None]],
] = {}


def clear_warmup_cache() -> None:
    """Clear the warmup sliding-window cache (called at end of backtest run)."""
    _warmup_cache.clear()


def invalidate_cache_for_date(ticker: str, target_date: date) -> bool:
    """
    Invalidate cached TimeContext for a specific ticker and date.

    Called when historical data is modified (e.g., backfill operations).

    Returns:
        True if cache entry was found and removed, False otherwise
    """
    cache_key = (ticker, target_date)
    if cache_key in _time_context_cache:
        del _time_context_cache[cache_key]
        log_debug(f"[CACHE] Invalidated TimeContext cache for {ticker} on {target_date}")
        return True
    return False


def invalidate_cache_for_ticker(ticker: str) -> int:
    """
    Invalidate all cached TimeContexts for a ticker.

    Returns:
        Number of cache entries removed
    """
    keys_to_remove = [k for k in _time_context_cache if k[0] == ticker]
    for key in keys_to_remove:
        del _time_context_cache[key]
    if keys_to_remove:
        log_debug(
            f"[CACHE] Invalidated {len(keys_to_remove)} TimeContext cache entries for {ticker}"
        )
    return len(keys_to_remove)


def clear_time_context_cache() -> int:
    """
    Clear entire TimeContext cache.

    Returns:
        Number of cache entries removed
    """
    count = len(_time_context_cache)
    _time_context_cache.clear()
    if count:
        log_debug(f"[CACHE] Cleared all {count} TimeContext cache entries")
    return count


def get_cache_stats() -> CacheStatsDict:
    """Get cache statistics."""
    return CacheStatsDict(
        entries=len(_time_context_cache),
        tickers=list(set(k[0] for k in _time_context_cache)),
        dates=sorted(set(k[1] for k in _time_context_cache)),
    )


@dataclass(kw_only=True)
class TimeContext:
    """
    Provides time-aware data lookups for trading operations.

    This context is the AUTHORITY for all timestamps during backtesting
    and simulation. When passed to a service/module, that module MUST use
    context.current_time for any time-dependent operations:
    - Database writes (opened_at, closed_at)
    - Price/level/zone lookups
    - Time-based calculations

    For live trading, create with just current_time:
        context = TimeContext(ticker="SPX", current_time=datetime.now(tz))

    For backtesting, pre-load historical data:
        context = TimeContext(
            ticker="SPX",
            prices=[(ts1, 6900.0), (ts2, 6905.0), ...],
            levels=[{"name": "5m8EMA", "price": 6902.0, "timestamp": ts1}, ...],
            zones=[{"direction": "bullish", "top": 6910, "bottom": 6900, ...}, ...],
        )
        context.current_time = simulation_timestamp  # Update as backtest progresses
    """

    # Ticker for this context (REQUIRED - no default, enforced by type system)
    ticker: str

    # Current time (updated as simulation progresses, or set once for live)
    current_time: Optional[datetime] = None

    # Pre-loaded historical data (empty for live trading, populated for backtesting)
    prices: list[tuple[datetime, float]] = field(default_factory=list)
    levels: list[TimeContextLevelDict] = field(default_factory=list)
    zones: list[TimeContextZoneDict] = field(default_factory=list)
    # Pre-loaded warmup prices from previous days (for EMA seeding)
    warmup_prices: list[tuple[datetime, float]] = field(default_factory=list)

    # Pre-loaded daily closes for daily MA computation (date, close_price)
    daily_closes: list[tuple[date, float]] = field(default_factory=list)

    # Raw ticks for yesterday + today only (for conviction fading parity with live).
    # Live computes conviction from yesterday+today prices; backtest must match.
    # Distinct from warmup_prices which are downsampled and span 45 days.
    conviction_prices: list[tuple[datetime, float]] = field(default_factory=list)

    # Volume data parallel to prices and warmup_prices (same length, aligned by index).
    # None means volume unavailable for that bar.
    price_volumes: list[Optional[int]] = field(default_factory=list)
    warmup_price_volumes: list[Optional[int]] = field(default_factory=list)

    # Precomputed indicator series from indicator_values table
    bb_pctb: list[tuple[datetime, float]] = field(default_factory=list)
    sma_1m_200: list[tuple[datetime, float]] = field(default_factory=list)

    # Lazily computed indicator cache: key = "5m8EMA" or "1m50SMA", value = [(bar_time, value)]
    _computed_emas: dict[str, list[tuple[datetime, float]]] = field(
        default_factory=dict, repr=False
    )

    # =========================================================================
    # Bisect indexes — built once in __post_init__, enable O(log N) lookups
    # =========================================================================
    # Timestamps extracted from prices for bisect
    _price_timestamps: list[datetime] = field(default_factory=list, init=False, repr=False)
    # Pre-extracted SMA timestamps for bisect
    _sma_1m_200_ts: list[datetime] = field(default_factory=list, init=False, repr=False)
    # Levels grouped by name: {name: [(timestamp, price, display_name), ...]}
    _levels_by_name: dict[str, list[tuple[datetime, float, str]]] = field(
        default_factory=dict, init=False, repr=False
    )
    # Parallel timestamp lists for bisect on levels: {name: [ts1, ts2, ...]}
    _levels_by_name_ts: dict[str, list[datetime]] = field(
        default_factory=dict, init=False, repr=False
    )
    # Timestamps extracted from zones for bisect on created_at
    _zone_created_ts: list[datetime] = field(default_factory=list, init=False, repr=False)
    # Parallel timestamp lists for computed EMA series
    _computed_emas_ts: dict[str, list[datetime]] = field(
        default_factory=dict, init=False, repr=False
    )
    # Pre-extracted BB %B timestamps for bisect
    _bb_pctb_ts: list[datetime] = field(default_factory=list, init=False, repr=False)
    # Pre-built 5-min OHLC candles from warmup + day prices (computed once in __post_init__)
    # Format: (bar_close_time, open, high, low, close)
    _candles_5m: list[tuple[datetime, float, float, float, float]] = field(
        default_factory=list, init=False, repr=False
    )
    # Parallel timestamp list for bisect on candles
    _candles_5m_ts: list[datetime] = field(default_factory=list, init=False, repr=False)

    def __post_init__(self) -> None:
        """Build bisect indexes from pre-loaded data."""
        # Price timestamps (prices are already sorted chronologically)
        self._price_timestamps = [ts for ts, _ in self.prices]
        # SMA timestamps for bisect — offset by 1 minute so the value for
        # candle T is only accessible at T+1m (after the candle closes).
        # In live mode the SMA is computed on the first tick of the NEXT minute;
        # without this offset the backtest can see it mid-candle (look-ahead).
        offset_1m = timedelta(minutes=1)
        self._sma_1m_200_ts = [ts + offset_1m for ts, _ in self.sma_1m_200]
        # BB %B timestamps — same treatment, offset by 5 minutes (candle period)
        offset_5m = timedelta(minutes=5)
        self._bb_pctb_ts = [ts + offset_5m for ts, _ in self.bb_pctb]

        # Level index: group by name, preserving chronological order
        self._levels_by_name = {}
        self._levels_by_name_ts = {}
        for level in self.levels:
            name = level["name"]
            if name not in self._levels_by_name:
                self._levels_by_name[name] = []
                self._levels_by_name_ts[name] = []
            self._levels_by_name[name].append(
                (level["timestamp"], float(level["price"]), level.get("display_name") or name)
            )
            self._levels_by_name_ts[name].append(level["timestamp"])

        # Zone created_at timestamps (zones are sorted by created_at)
        self._zone_created_ts = [z["created_at"] for z in self.zones]

        # Pre-build 5-min OHLC candles from warmup + day prices (once, not per-access)
        if self.prices:
            from utils.indicators import build_candles_ohlc_from_ticks

            all_prices = self.warmup_prices + self.prices if self.warmup_prices else self.prices
            self._candles_5m = build_candles_ohlc_from_ticks(all_prices, 5)
            self._candles_5m_ts = [t for t, _, _, _, _ in self._candles_5m]

    def get_price(self, ticker: Optional[str] = None) -> Optional[float]:
        """
        Get the most recent price at or before current simulation time.

        Args:
            ticker: Ticker symbol (validated against context ticker)

        Returns:
            Price as float, or None if no price available
        """
        if ticker and ticker != self.ticker:
            return None

        if not self.current_time or not self._price_timestamps:
            return None

        idx = bisect_right(self._price_timestamps, self.current_time) - 1
        if idx < 0:
            return None
        return self.prices[idx][1]

    def get_price_at(self, ts: datetime, ticker: Optional[str] = None) -> Optional[float]:
        """
        Get the most recent price at or before a specific timestamp.

        Args:
            ts: Timestamp to look up
            ticker: Ticker symbol (validated against context ticker)

        Returns:
            Price as float, or None if no price available
        """
        if ticker and ticker != self.ticker:
            return None

        if not self._price_timestamps:
            return None

        idx = bisect_right(self._price_timestamps, ts) - 1
        if idx < 0:
            return None
        return self.prices[idx][1]

    def get_candles_5m(
        self, ticker: Optional[str] = None
    ) -> list[tuple[datetime, float, float, float, float]]:
        """
        Get pre-built 5-min OHLC candles up to current_time.

        Returns the full candle list sliced to current_time via bisect.
        Each candle is (bar_close_time, open, high, low, close).

        Args:
            ticker: Optional ticker (validated against context ticker)

        Returns:
            List of completed 5-min OHLC candles up to current_time
        """
        if ticker and ticker != self.ticker:
            return []

        if not self.current_time or not self._candles_5m_ts:
            return self._candles_5m

        idx = bisect_right(self._candles_5m_ts, self.current_time)
        return self._candles_5m[:idx]

    def get_level(self, ticker: str, name: str) -> Optional[float]:
        """
        Get a level value (e.g., EMA, support, resistance) at current simulation time.

        For VWAP levels (rvw_d, 2dvw, bands), falls back to
        computed values from price+volume data.

        Args:
            ticker: Ticker symbol
            name: Level name (e.g., "5m8EMA", "prior_rth_high", "rvw_d")

        Returns:
            Level price as float, or None if not available
        """
        if ticker != self.ticker:
            return None

        if not self.current_time:
            return None

        ts_list = self._levels_by_name_ts.get(name)
        if ts_list:
            idx = bisect_right(ts_list, self.current_time) - 1
            if idx >= 0:
                return self._levels_by_name[name][idx][1]

        return None

    def get_level_at(self, ts: datetime, ticker: str, name: str) -> Optional[float]:
        """
        Get a level value at a specific timestamp.

        Args:
            ts: Timestamp to look up
            ticker: Ticker symbol
            name: Level name

        Returns:
            Level price as float, or None if not available
        """
        if ticker != self.ticker:
            return None

        ts_list = self._levels_by_name_ts.get(name)
        if not ts_list:
            return None

        idx = bisect_right(ts_list, ts) - 1
        if idx < 0:
            return None
        return self._levels_by_name[name][idx][1]

    def get_levels(self, ticker: str) -> dict[str, LevelLookupDict]:
        """
        Get all levels as a dictionary at current simulation time.

        Includes computed VWAP levels (rvw_d, 2dvw) if volume data
        is available. These replace stale TV-sourced snapshots.

        Args:
            ticker: Ticker symbol

        Returns:
            Dict mapping level name to LevelLookupDict
        """
        if ticker != self.ticker:
            return {}

        if not self.current_time:
            return {}

        result: dict[str, LevelLookupDict] = {}
        for name, entries in self._levels_by_name.items():
            ts_list = self._levels_by_name_ts[name]
            idx = bisect_right(ts_list, self.current_time) - 1
            if idx >= 0:
                ts, price, display_name = entries[idx]
                result[name] = LevelLookupDict(
                    price=price,
                    display_name=display_name,
                    created_at=ts,
                    ticker=ticker,
                )

        return result

    def get_levels_at(self, ts: datetime, ticker: str) -> dict[str, LevelLookupDict]:
        """
        Get all levels as a dictionary at a specific timestamp.

        Args:
            ts: Timestamp to look up
            ticker: Ticker symbol

        Returns:
            Dict mapping level name to LevelLookupDict
        """
        if ticker != self.ticker:
            return {}

        if not self._levels_by_name:
            return {}

        result: dict[str, LevelLookupDict] = {}
        for name, entries in self._levels_by_name.items():
            ts_list = self._levels_by_name_ts[name]
            idx = bisect_right(ts_list, ts) - 1
            if idx >= 0:
                entry_ts, price, display_name = entries[idx]
                result[name] = LevelLookupDict(
                    price=price,
                    display_name=display_name,
                    created_at=entry_ts,
                    ticker=ticker,
                )
        return result

    def get_active_zones(
        self, ticker: str, excluded_ids: set[int] | None = None
    ) -> list[ActiveZoneDict]:
        """
        Get active FVG zones at current simulation time.

        A zone is active if:
        - It was created before current_time
        - It has not been invalidated, OR was invalidated after current_time
        - It is not in the excluded_ids set (for backtest tracker kills)

        Args:
            ticker: Ticker symbol
            excluded_ids: Optional set of zone IDs to exclude (from ZoneHealthTracker)

        Returns:
            List of active zone dicts with direction, top, bottom
        """
        if ticker != self.ticker:
            return []

        if not self.current_time or not self.zones:
            return []

        # bisect to find how many zones were created at or before current_time
        cutoff = bisect_right(self._zone_created_ts, self.current_time)

        active: list[ActiveZoneDict] = []
        for i in range(cutoff):
            zone = self.zones[i]
            invalidated = zone["invalidated_at"]
            if not invalidated or invalidated > self.current_time:
                # Skip zones killed by the health tracker during backtest replay
                if excluded_ids and zone["id"] in excluded_ids:
                    continue
                azd = ActiveZoneDict(
                    direction=zone["direction"],
                    top=zone["top"],
                    bottom=zone["bottom"],
                    created_at=zone["created_at"],
                )
                if zone.get("tv_alert_message"):
                    azd["tv_alert_message"] = zone["tv_alert_message"]
                if zone.get("tvid"):
                    azd["tvid"] = zone["tvid"]
                active.append(azd)
        return active

    def get_active_zones_at(self, ts: datetime, ticker: str) -> list[ActiveZoneDict]:
        """
        Get active FVG zones at a specific timestamp.

        Args:
            ts: Timestamp to look up
            ticker: Ticker symbol

        Returns:
            List of active zone dicts
        """
        if ticker != self.ticker:
            return []

        if not self.zones:
            return []

        cutoff = bisect_right(self._zone_created_ts, ts)

        active: list[ActiveZoneDict] = []
        for i in range(cutoff):
            zone = self.zones[i]
            invalidated = zone["invalidated_at"]
            if not invalidated or invalidated > ts:
                azd = ActiveZoneDict(
                    direction=zone["direction"],
                    top=zone["top"],
                    bottom=zone["bottom"],
                    created_at=zone["created_at"],
                )
                if zone.get("tv_alert_message"):
                    azd["tv_alert_message"] = zone["tv_alert_message"]
                if zone.get("tvid"):
                    azd["tvid"] = zone["tvid"]
                active.append(azd)
        return active

    def get_computed_ema(self, ticker: str, timeframe: str, period: int) -> Optional[float]:
        """
        Compute EMA from pre-loaded price data and return value at current_time.

        Lazily computes and caches the full EMA series from self.prices the first
        time a (timeframe, period) combination is requested. Subsequent lookups
        are a simple bisect-based search in the cached series.

        Args:
            ticker: Ticker symbol (must match context ticker)
            timeframe: Candle timeframe (e.g., "5m", "1h")
            period: EMA period (e.g., 5, 8, 21)

        Returns:
            EMA value at current_time, or None if insufficient data
        """
        if ticker != self.ticker:
            return None

        if not self.current_time or not self.prices:
            return None

        from utils.indicators import build_candles_from_ticks, compute_ema, parse_timeframe_minutes

        cache_key = f"{timeframe}{period}EMA"

        if cache_key not in self._computed_emas:
            # Build candles from warmup + day prices for proper EMA seeding
            all_prices = self.warmup_prices + self.prices if self.warmup_prices else self.prices
            interval_minutes = parse_timeframe_minutes(timeframe)
            candles = build_candles_from_ticks(all_prices, interval_minutes)

            if not candles:
                return None

            closes = [c for _, c in candles]
            ema_values = compute_ema(closes, period)

            # Store only non-None EMA values with their bar close times
            series: list[tuple[datetime, float]] = []
            ts_list: list[datetime] = []
            for i, ema_val in enumerate(ema_values):
                if ema_val is not None:
                    series.append((candles[i][0], ema_val))
                    ts_list.append(candles[i][0])

            self._computed_emas[cache_key] = series
            self._computed_emas_ts[cache_key] = ts_list

        # Bisect lookup for most recent EMA value at or before current_time
        series = self._computed_emas[cache_key]
        if not series:
            return None

        ts_list = self._computed_emas_ts[cache_key]
        idx = bisect_right(ts_list, self.current_time) - 1
        if idx < 0:
            return None
        return series[idx][1]

    def get_computed_sma(self, ticker: str, timeframe: str, period: int) -> Optional[float]:
        """
        Compute SMA from pre-loaded price data and return value at current_time.

        Same lazy-compute + cache pattern as get_computed_ema().

        Args:
            ticker: Ticker symbol (must match context ticker)
            timeframe: Candle timeframe (e.g., "1m", "5m", "15m")
            period: SMA period (e.g., 50, 150, 200)

        Returns:
            SMA value at current_time, or None if insufficient data
        """
        if ticker != self.ticker:
            return None

        if not self.current_time or not self.prices:
            return None

        from utils.indicators import build_candles_from_ticks, compute_sma, parse_timeframe_minutes

        cache_key = f"{timeframe}{period}SMA"

        if cache_key not in self._computed_emas:
            all_prices = self.warmup_prices + self.prices if self.warmup_prices else self.prices
            interval_minutes = parse_timeframe_minutes(timeframe)
            candles = build_candles_from_ticks(all_prices, interval_minutes)

            if not candles:
                return None

            closes = [c for _, c in candles]
            sma_values = compute_sma(closes, period)

            series: list[tuple[datetime, float]] = []
            ts_list: list[datetime] = []
            for i, sma_val in enumerate(sma_values):
                if sma_val is not None:
                    series.append((candles[i][0], sma_val))
                    ts_list.append(candles[i][0])

            self._computed_emas[cache_key] = series
            self._computed_emas_ts[cache_key] = ts_list

        series = self._computed_emas[cache_key]
        if not series:
            return None

        ts_list = self._computed_emas_ts[cache_key]
        idx = bisect_right(ts_list, self.current_time) - 1
        if idx < 0:
            return None
        return series[idx][1]

    def get_session_atr(self, period: int = 14, min_bars: int = 6) -> Optional[float]:
        """
        Compute ATR from 5-min candles scoped to the current trading session.

        Sessions:
        - RTH: 09:30-16:00 ET (06:30-13:00 PT)
        - ON: 18:00 ET previous day to 09:30 ET (15:00-06:30 PT)

        If the current session has fewer than `min_bars` candles, falls back to
        the most recent ATR value from prior same-session candles (available via
        warmup data). If still insufficient, returns None.

        Uses the same lazy-compute + cache pattern as get_computed_ema().

        Args:
            period: ATR period (default 14)
            min_bars: Minimum bars required in current session before fallback

        Returns:
            Session ATR value at current_time, or None if insufficient data
        """
        if not self.current_time or not self._candles_5m:
            return None

        from bisect import bisect_right as _bisect_right

        cache_key = f"session_atr_{period}_{min_bars}"

        if cache_key not in self._computed_emas:
            from constants.market import PT_TZ, RTH_CLOSE_TIME, RTH_OPEN_TIME

            rth_start = RTH_OPEN_TIME  # 06:30 PT
            rth_end = RTH_CLOSE_TIME  # 13:00 PT

            # Build ATR series per session using incremental Wilder's smoothing.
            # When session switches, reset TR history and ATR state.
            series: list[tuple[datetime, float]] = []
            ts_list: list[datetime] = []

            current_session_type: str | None = None
            prev_close: float | None = None
            tr_buffer: list[float] = []  # Collects TRs until we have `period` for SMA seed
            running_atr: float | None = None

            for bar_time, _, high, low, close in self._candles_5m:
                bar_pt = bar_time.astimezone(PT_TZ).time()
                session = "RTH" if rth_start <= bar_pt < rth_end else "ON"

                if session != current_session_type:
                    # Session changed — reset all state
                    current_session_type = session
                    prev_close = close
                    tr_buffer = []
                    running_atr = None
                    continue

                # Compute True Range (prev_close is always set — first candle per session continues above)
                assert prev_close is not None
                tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
                prev_close = close

                if running_atr is not None:
                    # Wilder's incremental smoothing
                    running_atr = (running_atr * (period - 1) + tr) / period
                    series.append((bar_time, running_atr))
                    ts_list.append(bar_time)
                else:
                    tr_buffer.append(tr)
                    if len(tr_buffer) >= period:
                        # SMA seed for first ATR value
                        running_atr = sum(tr_buffer) / period
                        series.append((bar_time, running_atr))
                        ts_list.append(bar_time)
                    elif len(tr_buffer) >= min_bars:
                        # Rough SMA estimate before full period available
                        approx = sum(tr_buffer) / len(tr_buffer)
                        series.append((bar_time, approx))
                        ts_list.append(bar_time)

            self._computed_emas[cache_key] = series
            self._computed_emas_ts[cache_key] = ts_list

        # Bisect lookup for most recent value at or before current_time
        series = self._computed_emas[cache_key]
        if not series:
            return None

        ts_list = self._computed_emas_ts[cache_key]
        idx = _bisect_right(ts_list, self.current_time) - 1
        if idx < 0:
            return None
        return series[idx][1]

    def get_computed_daily_indicator(
        self, ticker: str, period: int, indicator_type: str = "EMA"
    ) -> Optional[float]:
        """
        Compute a daily EMA or SMA from pre-loaded daily_closes and return
        the value for the most recent completed trading day before current_time.

        Daily MAs are constant for a given trading day (based on prior day's close),
        so this returns the same value regardless of intraday current_time.

        Args:
            ticker: Ticker symbol
            period: Indicator period (e.g., 8, 21, 50, 200)
            indicator_type: "EMA" or "SMA"

        Returns:
            Indicator value or None if insufficient daily close data
        """
        if ticker != self.ticker:
            return None

        if not self.daily_closes:
            return None

        from utils.indicators import compute_ema, compute_sma

        cache_key = f"D{period}{indicator_type}"

        if cache_key not in self._computed_emas:
            closes = [price for _, price in self.daily_closes]

            if indicator_type == "SMA":
                values = compute_sma(closes, period)
            else:
                values = compute_ema(closes, period)

            # Store with date converted to datetime for bisect compatibility
            import pytz

            eastern = pytz.timezone("US/Eastern")
            series: list[tuple[datetime, float]] = []
            ts_list: list[datetime] = []
            for i, val in enumerate(values):
                if val is not None:
                    # Use end of trading day (4pm ET) as the timestamp
                    d = self.daily_closes[i][0]
                    ts = eastern.localize(datetime(d.year, d.month, d.day, 16, 0, 0))
                    series.append((ts, val))
                    ts_list.append(ts)

            self._computed_emas[cache_key] = series
            self._computed_emas_ts[cache_key] = ts_list

        series = self._computed_emas[cache_key]
        if not series:
            return None

        # For daily indicators, return the most recent value before current_time
        if not self.current_time:
            return None

        ts_list = self._computed_emas_ts[cache_key]
        idx = bisect_right(ts_list, self.current_time) - 1
        if idx < 0:
            return None
        return series[idx][1]

    def get_computed_conviction_fading(self, ticker: str) -> tuple[Optional[bool], Optional[bool]]:
        """
        Compute conviction fading from pre-loaded price data at current_time.

        Lazily computes and caches the full conviction fading series from 5m
        candles (warmup + day prices). Subsequent lookups are bisect-based.

        Args:
            ticker: Ticker symbol (must match context ticker)

        Returns:
            (bull_conviction_fading, bear_conviction_fading) at current_time,
            or (None, None) if insufficient data.
        """
        detail = self.get_computed_conviction_fading_detailed(ticker)
        if detail is None:
            return None, None
        return detail.bull_fading, detail.bear_fading

    def get_computed_conviction_fading_detailed(
        self,
        ticker: str,
        sma_period: int = 10,
        lookback: int = 5,
        threshold: float = 0.7,
        normalize_by_range: bool = False,
    ) -> "Optional[ConvictionFadingDetail]":
        """
        Compute conviction fading with ratio details at current_time.

        Returns ConvictionFadingDetail with bull/bear ratios for diagnostics,
        or None if insufficient data. Config params are included in the cache key
        so different configs don't collide.
        """
        if ticker != self.ticker:
            return None

        if not self.current_time or not self.prices:
            return None

        from utils.indicators import (
            compute_conviction_fading_detailed,
        )

        # Build candles from ticks up to current_time only (no look-ahead).
        # Live only has ticks up to "now"; backtest must match by filtering.
        # Not cached — each alert gets candles from its own point in time.
        from utils.indicators import (
            build_candle_open_close_from_ticks,
            build_candles_ohlc_from_ticks,
        )

        source_prices = self.conviction_prices if self.conviction_prices else self.prices
        ticks_so_far = [(ts, price) for ts, price in source_prices if ts <= self.current_time]
        if not ticks_so_far:
            return None

        from utils.time import filter_ticks_rth

        ticks_so_far = filter_ticks_rth(ticks_so_far, self.current_time)
        if not ticks_so_far:
            return None

        if normalize_by_range:
            ohlc = build_candles_ohlc_from_ticks(ticks_so_far, 5)
            candles: (
                list[tuple[datetime, float, float]]
                | list[tuple[datetime, float, float, float, float]]
            ) = ohlc
        else:
            candles = build_candle_open_close_from_ticks(ticks_so_far, 5)

        if not candles:
            return None

        cf_series = compute_conviction_fading_detailed(
            candles,
            sma_period=sma_period,
            lookback=lookback,
            threshold=threshold,
            normalize_by_range=normalize_by_range,
        )

        if not cf_series:
            return None

        return cf_series[-1]


# =============================================================================
# MA Level Definitions — computed from price data, not DB
# =============================================================================

# Daily MAs: computed from daily_closes, injected into levels at session start
# All daily MAs (D8EMA, D21EMA, D50SMA, D200SMA) are now DB-sourced from TradingView.
DAILY_MA_DEFINITIONS: list[tuple[str, int, str, str]] = []

# Intraday MAs: computed from tick data via get_computed_ema/get_computed_sma
# Used by compute_ma_levels_for_date (display) and _get_sma_level (MAC SMA exit)
INTRADAY_MA_DEFINITIONS: list[tuple[str, str, int, str, str]] = [
    # (name, timeframe, period, indicator_type, display_name)
    ("5m8EMA", "5m", 8, "EMA", "5m 8 EMA"),
    ("5m21EMA", "5m", 21, "EMA", "5m 21 EMA"),
    ("15m800EMA", "15m", 800, "EMA", "15m 800 EMA"),
    ("15m150SMA", "15m", 150, "SMA", "15m 150 SMA"),
    ("1m50SMA", "1m", 50, "SMA", "1m 50 SMA"),
    ("1m200SMA", "1m", 200, "SMA", "1m 200 SMA"),
]


def compute_daily_ma_levels(
    daily_closes: list[tuple[date, float]],
    session_start: datetime,
    ticker: str,
) -> list[TimeContextLevelDict]:
    """
    Compute daily MA levels and return as TimeContextLevelDict entries.

    Daily MAs are constant for the trading day (based on prior day's close).
    Returns one synthetic level entry per daily MA at session_start time.

    Args:
        daily_closes: Pre-loaded daily closes (date, price) sorted chronologically
        session_start: Start of trading session (for the timestamp field)
        ticker: Ticker symbol (unused but kept for API consistency)

    Returns:
        List of TimeContextLevelDict entries for daily MAs
    """
    if not daily_closes:
        return []

    from constants.levels import DAILY_EMA_SEEDS
    from utils.indicators import compute_ema

    dates = [d for d, _ in daily_closes]
    closes = [price for _, price in daily_closes]
    levels: list[TimeContextLevelDict] = []

    for name, period, indicator_type, display_name in DAILY_MA_DEFINITIONS:
        # Look up seed for this indicator — use the latest seed present in closes
        seed: tuple[int, float] | None = None
        if name in DAILY_EMA_SEEDS:
            for seed_date, seed_val in reversed(DAILY_EMA_SEEDS[name]):
                if seed_date in dates:
                    seed = (dates.index(seed_date), seed_val)
                    break

        # All daily MAs are currently EMAs
        if indicator_type == "EMA":
            values = compute_ema(closes, period, seed=seed)
        else:
            from utils.indicators import compute_sma

            values = compute_sma(closes, period)

        # Get the last computed value (most recent completed day)
        last_val: float | None = None
        for val in reversed(values):
            if val is not None:
                last_val = val
                break

        if last_val is not None:
            levels.append(
                TimeContextLevelDict(
                    name=name,
                    price=round(last_val, 2),
                    timestamp=session_start,
                    display_name=display_name,
                )
            )

    return levels


async def _load_contract_offset_map(
    db_pool: "asyncpg.Pool[asyncpg.Record]",
    ticker: str,
) -> dict[str, float]:
    """Build a mapping from contract_ticker to cumulative offset for TV frame alignment.

    Each contract's offset is the sum of all roll offsets from that contract to the
    current (latest) contract. The current contract has offset 0.

    Example for MNQ with rolls Z25→H26 (+250.75) and H26→M6 (+214.50):
        {"MNQZ25": 465.25, "MNQZ5": 465.25, "MNQH26": 214.50, "MNQH6": 214.50}
    Both year conventions are registered (Databento 2-digit, IBKR 1-digit
    localSymbol) so the lookup matches whichever form prices.contract_ticker holds.
    The current contract is absent, so .get(contract_ticker, 0.0) returns 0.0 for it.

    Cached in module-level dict — roll schedule doesn't change during a session.
    """
    cache_key = f"{ticker}_contract_map"
    if cache_key in _roll_offset_cache:
        return cast(dict[str, float], _roll_offset_cache[cache_key])

    from repositories.contract_rollovers import ContractRolloverRepository

    repo = ContractRolloverRepository(db_pool)
    rows = await repo.get_roll_schedule(ticker)

    # Build contract symbols and their offsets from the schedule.
    # Each row has expiry_month (H/M/U/Z) + expiry_year (25/26), and offset_points.
    # The expiring contract is e.g., MNQH26; the new contract is the next row's expiring contract.
    contract_offsets: dict[str, float] = {}
    cumulative = 0.0

    # Process in reverse (most recent roll first) to accumulate offsets
    rolls_with_offsets = [row for row in rows if row["offset_points"] is not None]
    for row in reversed(rolls_with_offsets):
        expiry_month = cast(str, row["expiry_month"]).strip()
        expiry_year = cast(int, row["expiry_year"])
        offset = float(cast(float, row["offset_points"]))
        cumulative += offset
        # Register both year conventions so the lookup matches whichever form
        # prices.contract_ticker holds: Databento writes 2-digit (MNQM26),
        # IBKR writes the canonical 1-digit localSymbol (MNQM6).
        contract_offsets[f"{ticker}{expiry_month}{expiry_year}"] = cumulative
        contract_offsets[f"{ticker}{expiry_month}{expiry_year % 10}"] = cumulative

    # The current contract (after all rolls) has offset 0.
    # We don't know its symbol from the schedule alone, but any contract_ticker
    # not in the map is assumed current (offset 0).

    _roll_offset_cache[cache_key] = contract_offsets  # type: ignore[assignment]
    return contract_offsets


def _apply_contract_offsets(
    prices: list[tuple[datetime, float]],
    contract_tickers: list[str | None],
    contract_offsets: dict[str, float],
) -> list[tuple[datetime, float]]:
    """Adjust prices to TV's back-adjusted frame using contract_ticker metadata.

    Each price's contract_ticker is looked up in the offset map. Prices on the
    current contract (or with unknown contract) get offset 0.

    Args:
        prices: List of (timestamp, price) tuples
        contract_tickers: Parallel list of contract_ticker values (one per price)
        contract_offsets: Mapping from contract symbol to cumulative offset

    Returns:
        New list with adjusted prices (same timestamps)
    """
    if not contract_offsets or not prices:
        return prices

    return [
        (ts, price + contract_offsets.get(ct or "", 0.0))
        for (ts, price), ct in zip(prices, contract_tickers, strict=False)
    ]


def _apply_contract_offsets_daily(
    daily_closes: list[tuple[date, float]],
    contract_offsets: dict[str, float],
    roll_schedule: list[dict[str, object]],
) -> list[tuple[date, float]]:
    """Adjust daily closes to TV frame. Uses date-based lookup since daily_closes
    table doesn't have contract_ticker.

    Determines the contract for each date from the roll schedule's expiration_date
    boundaries (matching .c.0 behavior for historical data).
    """
    if not contract_offsets or not daily_closes:
        return daily_closes

    # Build date→contract mapping from expiration dates
    # Sorted by expiration_date ascending
    boundaries: list[tuple[date, str]] = []
    for row in roll_schedule:
        if row["offset_points"] is None:
            continue
        exp = cast(date, row["expiration_date"])
        month = cast(str, row["expiry_month"]).strip()
        year = cast(int, row["expiry_year"])
        # Infer ticker prefix from the offset map keys
        contract_sym = f"{month}{year}"
        for key in contract_offsets:
            if key.endswith(contract_sym):
                boundaries.append((exp, key))
                break

    boundaries.sort()

    def contract_for_date(d: date) -> str:
        """Find which contract was active on date d (using expiry boundaries)."""
        for exp_date, contract in boundaries:
            if d <= exp_date:
                return contract
        return ""  # Current contract (offset 0)

    return [
        (d, price + contract_offsets.get(contract_for_date(d), 0.0)) for d, price in daily_closes
    ]


# Module-level cache for roll offsets (per ticker, doesn't change during session)
_roll_offset_cache: dict[str, list[tuple[date, float]]] = {}


def invalidate_roll_offset_cache() -> None:
    """Clear the roll offset cache (e.g., after a new rollover is detected)."""
    _roll_offset_cache.clear()
    from services.price_fetch_service import invalidate_offset_cache

    invalidate_offset_cache()


async def load_time_context(
    db_pool: "asyncpg.Pool[asyncpg.Record]",
    backtest_date: date,
    ticker: str,
    tz: "pytz.BaseTzInfo",
) -> TimeContext:
    """
    Load all historical data for a backtest date into a TimeContext.

    Uses caching - historical data is immutable, so once loaded for a
    (ticker, date) pair, it's returned from cache on subsequent calls.

    Loads prices directly from DB via _load_historical_prices_direct.
    All data (prices, levels, zones) uses the same ticker from position.ticker.

    Prices from Databento are adjusted for contract rollovers using the
    cumulative offset from the contract_rollovers schedule. This brings
    raw contract-specific prices into alignment with TV's back-adjusted
    continuous contract frame (which zones/levels are stored in after CSV backfill).

    Args:
        db_pool: asyncpg connection pool
        backtest_date: Date to load data for
        ticker: Ticker symbol (from profile.position.ticker)
        tz: Timezone

    Returns:
        TimeContext with all data pre-loaded
    """
    # Check cache first - historical data is immutable
    cache_key = (ticker, backtest_date)
    if cache_key in _time_context_cache:
        cached = _time_context_cache[cache_key]
        log_debug(f"[CACHE] TimeContext cache hit for {ticker} on {backtest_date}")
        # Return a new instance with same data (current_time will be set by caller)
        return TimeContext(
            ticker=cached.ticker,
            prices=cached.prices,
            levels=cached.levels,
            zones=cached.zones,
            warmup_prices=cached.warmup_prices,
            conviction_prices=cached.conviction_prices,
            daily_closes=cached.daily_closes,
            price_volumes=cached.price_volumes,
            warmup_price_volumes=cached.warmup_price_volumes,
        )

    price_volumes: list[Optional[int]]
    price_contracts: list[str | None]

    prices, price_contracts = await _load_historical_prices_direct(
        db_pool, ticker, backtest_date, tz
    )
    price_volumes = [None] * len(prices)

    # Load warmup prices (previous 45 cal days) for EMA seeding (supports 15m 800 EMA)
    # Also loads volume for 2-day VWAP computation
    warmup_prices, warmup_price_volumes, warmup_contracts = await _load_warmup_prices(
        db_pool, ticker, backtest_date, tz
    )

    # Load daily closes (~300 cal days) for daily MA computation
    daily_closes = await _load_daily_closes(db_pool, ticker, backtest_date, tz)

    # Load yesterday's raw (non-downsampled) prices for conviction fading parity.
    # Live computes conviction from yesterday+today raw ticks; backtest must match.
    # Warmup prices are downsampled (1 tick/5min) and produce degenerate candles.
    prev_day = backtest_date - timedelta(days=1)
    yesterday_raw, yesterday_contracts = await _load_historical_prices_direct(
        db_pool, ticker, prev_day, tz
    )

    # Adjust prices for contract rollovers using contract_ticker metadata.
    # Each price row declares its contract; the offset map converts to TV's frame.
    contract_offsets = await _load_contract_offset_map(db_pool, ticker)
    if contract_offsets:
        prices = _apply_contract_offsets(prices, price_contracts, contract_offsets)
        warmup_prices = _apply_contract_offsets(warmup_prices, warmup_contracts, contract_offsets)
        yesterday_raw = _apply_contract_offsets(
            yesterday_raw, yesterday_contracts, contract_offsets
        )
        # Daily closes use date-based lookup (no contract_ticker column on that table)
        from repositories.contract_rollovers import ContractRolloverRepository

        roll_schedule = await ContractRolloverRepository(db_pool).get_roll_schedule(ticker)
        daily_closes = _apply_contract_offsets_daily(daily_closes, contract_offsets, roll_schedule)

    conviction_prices = yesterday_raw + prices

    # Load levels from database
    # Use pre-computed UTC range instead of DATE(AT TIME ZONE) for index usage
    levels_start, levels_end = date_to_utc_range(backtest_date, tz)

    # Also load prior-day levels (stored on day N, relevant for trading day N+1)
    # For Monday backtests, TV delivers Friday's closing levels on Sat/Sun,
    # so we expand the range from prev_trading_day through backtest_date start.
    from constants.levels import PRIOR_DAY_LEVELS
    from utils.instruments import get_most_recent_trading_day

    prev_trading_day = get_most_recent_trading_day(ticker, backtest_date - timedelta(days=1))
    prev_start, _ = date_to_utc_range(prev_trading_day, tz)
    prev_end = levels_start  # covers weekend gap (Fri→Mon)
    prior_day_level_names = list(PRIOR_DAY_LEVELS)

    levels_raw = await db_pool.fetch(
        """
        SELECT name, price, display_name, created_at as timestamp
        FROM levels
        WHERE ticker = $1
          AND replaced_by_backfill_id IS NULL
          AND (
            (created_at >= $2 AND created_at < $3)
            OR
            (created_at >= $4 AND created_at < $5 AND name = ANY($6))
          )
        ORDER BY created_at
        """,
        ticker,
        levels_start,
        levels_end,
        prev_start,
        prev_end,
        prior_day_level_names,
    )
    levels: list[TimeContextLevelDict] = [
        TimeContextLevelDict(
            name=row["name"],
            price=float(row["price"]),
            timestamp=row["timestamp"],
            display_name=row["display_name"],
        )
        for row in levels_raw
    ]

    # Inject computed daily MA levels from price data
    # These are constant for the day (based on prior day's close)
    if daily_closes:
        from utils.time import session_start_pt

        session_start = session_start_pt(backtest_date)
        daily_ma_levels = compute_daily_ma_levels(daily_closes, session_start, ticker)
        if daily_ma_levels:
            # Replace any existing DB-sourced daily MA levels with computed ones
            daily_ma_names = {l["name"] for l in daily_ma_levels}
            levels = [l for l in levels if l["name"] not in daily_ma_names]
            levels.extend(daily_ma_levels)
            # Re-sort by timestamp to maintain chronological order
            levels.sort(key=lambda l: l["timestamp"])

    # Load zones — include zones from prior days that are still active
    # (matches live behavior: all non-invalidated zones are visible)
    # Use pre-computed UTC range instead of AT TIME ZONE for index usage
    zones_start, zones_end = date_to_utc_range(backtest_date, tz)
    zones_raw = await db_pool.fetch(
        """
        SELECT
            id,
            name as direction,
            top_price as top,
            bottom_price as bottom,
            created_at,
            invalidated_at,
            tv_alert_message,
            tvid
        FROM zones
        WHERE ticker = $1
          AND created_at < $2
          AND (invalidated_at IS NULL OR invalidated_at > $3)
          AND replaced_by_backfill_id IS NULL
        ORDER BY created_at
        """,
        ticker,
        zones_end,
        zones_start,
    )
    zones: list[TimeContextZoneDict] = [
        TimeContextZoneDict(
            id=row["id"],
            direction=row["direction"],
            top=float(row["top"]),
            bottom=float(row["bottom"]),
            created_at=row["created_at"],
            invalidated_at=row["invalidated_at"],
            tv_alert_message=row["tv_alert_message"],
            tvid=row["tvid"],
        )
        for row in zones_raw
    ]

    # Load precomputed BB %B from indicator_values (with warmup from prior day)
    bb_pctb_start, bb_pctb_end = date_to_utc_range(backtest_date, tz)
    bb_pctb_warmup = bb_pctb_start - timedelta(hours=24)
    bb_pctb_rows = await db_pool.fetch(
        """
        SELECT ts, value FROM indicator_values
        WHERE ticker = $1 AND indicator = 'bb_pctb_5m_20_2'
          AND ts >= $2 AND ts < $3
        ORDER BY ts
        """,
        ticker,
        bb_pctb_warmup,
        bb_pctb_end,
    )
    bb_pctb: list[tuple[datetime, float]] = [
        (row["ts"], float(row["value"])) for row in bb_pctb_rows
    ]

    # Load precomputed 1m 200 SMA from indicator_values
    sma_rows = await db_pool.fetch(
        """
        SELECT ts, value FROM indicator_values
        WHERE ticker = $1 AND indicator = 'sma_1m_200'
          AND ts >= $2 AND ts < $3
        ORDER BY ts
        """,
        ticker,
        bb_pctb_warmup,
        bb_pctb_end,
    )
    sma_1m_200: list[tuple[datetime, float]] = [
        (row["ts"], float(row["value"])) for row in sma_rows
    ]

    context = TimeContext(
        ticker=ticker,
        prices=prices,
        levels=levels,
        zones=zones,
        warmup_prices=warmup_prices,
        conviction_prices=conviction_prices,
        daily_closes=daily_closes,
        price_volumes=price_volumes,
        warmup_price_volumes=warmup_price_volumes,
        bb_pctb=bb_pctb,
        sma_1m_200=sma_1m_200,
    )

    # Cache for future use
    _time_context_cache[cache_key] = context
    log_debug(f"[CACHE] Cached TimeContext for {ticker} on {backtest_date}")

    return context


async def _load_historical_prices_direct(
    db_pool: "asyncpg.Pool[asyncpg.Record]",
    price_ticker: str,
    backtest_date: date,
    tz: "pytz.BaseTzInfo",
) -> tuple[list[tuple[datetime, float]], list[str | None]]:
    """
    Load historical prices directly from DB.

    Prices must be pre-loaded in DB (via IBKR, Databento, or Yahoo).

    Args:
        db_pool: asyncpg connection pool
        price_ticker: Ticker symbol
        backtest_date: Date to load
        tz: Timezone

    Returns:
        Tuple of (prices, contract_tickers) where prices is [(timestamp, price)]
    """
    # Load prices from DB — use session range (prev day 3PM → day 3PM PT)
    day_start, day_end = session_range_utc(backtest_date)
    prices_raw = await db_pool.fetch(
        """
        SELECT price, created_at as timestamp, contract_ticker
        FROM prices
        WHERE ticker = $1
          AND created_at >= $2 AND created_at < $3
          AND source IN ('IBKR', 'SCHWAB', 'DATABENTO')
        ORDER BY created_at
        """,
        price_ticker,
        day_start,
        day_end,
    )
    prices = [(row["timestamp"], float(row["price"])) for row in prices_raw]
    contract_tickers = [row["contract_ticker"] for row in prices_raw]
    return prices, contract_tickers


async def _load_warmup_prices(
    db_pool: "asyncpg.Pool[asyncpg.Record]",
    ticker: str,
    backtest_date: date,
    tz: "pytz.BaseTzInfo",
) -> tuple[list[tuple[datetime, float]], list[Optional[int]], list[str | None]]:
    """
    Load downsampled prices from the 45 calendar days before backtest_date for EMA warmup.

    Returns one price per 5-minute interval (the last tick in each interval),
    reducing raw ticks to ~3,500 rows while producing identical candle closes
    and EMA values. The 5-minute granularity is sufficient because EMA is computed
    from candle closes (smallest timeframe: 5m).

    The 45-day window supports the 15m 800 EMA which needs ~35 trading days of data.
    Also loads volume for 2-day VWAP computation.

    Uses a sliding-window cache during backtests: between consecutive days,
    44 of 45 days overlap. On cache hit, trims the oldest day and fetches
    only the 1-day delta (~350 rows vs ~548K raw rows).

    Args:
        db_pool: asyncpg connection pool
        ticker: Ticker symbol
        backtest_date: The backtest date (prices loaded from days BEFORE this)
        tz: Timezone

    Returns:
        Tuple of (prices, volumes, contract_tickers) sorted chronologically and
        aligned by index.
    """
    warmup_start = backtest_date - timedelta(days=45)
    warmup_end = backtest_date - timedelta(days=1)

    # Check sliding-window cache for delta fetch optimization
    cached = _warmup_cache.get(ticker)
    if cached is not None and len(cached) == 4:
        cached_end, cached_prices, cached_volumes, cached_contracts = cached
        # Cache hit: cached window ends 1 day before our new window end
        if cached_end < warmup_end and cached_prices:
            # Trim prices older than new warmup_start
            new_start_utc, _ = session_range_utc(warmup_start)
            trim_idx = 0
            for i, (ts, _) in enumerate(cached_prices):
                if ts >= new_start_utc:
                    trim_idx = i
                    break
            trimmed_prices = cached_prices[trim_idx:]
            trimmed_volumes = cached_volumes[trim_idx:]
            trimmed_contracts = cached_contracts[trim_idx:]

            # Fetch only the new day(s) — from day after cached_end to warmup_end
            fetch_start_date = cached_end + timedelta(days=1)
            delta_start, _ = session_range_utc(fetch_start_date)
            _, delta_end = session_range_utc(warmup_end)

            new_rows = await db_pool.fetch(
                """
                SELECT price, timestamp, volume, contract_ticker FROM (
                    SELECT price, created_at as timestamp, volume, contract_ticker,
                           ROW_NUMBER() OVER (
                               PARTITION BY (EXTRACT(EPOCH FROM created_at)::bigint / 300)
                               ORDER BY created_at DESC
                           ) as rn
                    FROM prices
                    WHERE ticker = $1
                      AND created_at >= $2 AND created_at < $3
                      AND source IN ('IBKR', 'SCHWAB', 'DATABENTO')
                ) sub
                WHERE rn = 1
                ORDER BY timestamp
                """,
                ticker,
                delta_start,
                delta_end,
            )
            new_prices = [(r["timestamp"], float(r["price"])) for r in new_rows]
            new_volumes: list[Optional[int]] = [r["volume"] for r in new_rows]
            new_contracts: list[str | None] = [r["contract_ticker"] for r in new_rows]

            result_prices = trimmed_prices + new_prices
            result_volumes = trimmed_volumes + new_volumes
            result_contracts = trimmed_contracts + new_contracts
            _warmup_cache[ticker] = (warmup_end, result_prices, result_volumes, result_contracts)
            log_debug(
                f"[WARMUP] Cache hit for {ticker}: trimmed + {len(new_rows)} new rows "
                f"(delta {fetch_start_date} to {warmup_end})"
            )
            return result_prices, result_volumes, result_contracts

    # Full load (first day or cache miss)
    range_start, _ = session_range_utc(warmup_start)
    _, range_end = session_range_utc(warmup_end)

    rows = await db_pool.fetch(
        """
        SELECT price, timestamp, volume, contract_ticker FROM (
            SELECT price, created_at as timestamp, volume, contract_ticker,
                   ROW_NUMBER() OVER (
                       PARTITION BY (EXTRACT(EPOCH FROM created_at)::bigint / 300)
                       ORDER BY created_at DESC
                   ) as rn
            FROM prices
            WHERE ticker = $1
              AND created_at >= $2 AND created_at < $3
              AND source IN ('IBKR', 'SCHWAB', 'DATABENTO')
        ) sub
        WHERE rn = 1
        ORDER BY timestamp
        """,
        ticker,
        range_start,
        range_end,
    )

    warmup = [(row["timestamp"], float(row["price"])) for row in rows]
    warmup_volumes: list[Optional[int]] = [row["volume"] for row in rows]
    warmup_contracts: list[str | None] = [row["contract_ticker"] for row in rows]
    _warmup_cache[ticker] = (warmup_end, warmup, warmup_volumes, warmup_contracts)
    if warmup:
        log_debug(
            f"[WARMUP] Full load {len(warmup)} warmup candle closes for {ticker} "
            f"({warmup_start} to {warmup_end})"
        )
    return warmup, warmup_volumes, warmup_contracts


async def _load_daily_closes(
    db_pool: "asyncpg.Pool[asyncpg.Record]",
    ticker: str,
    backtest_date: date,
    tz: "pytz.BaseTzInfo",
) -> list[tuple[date, float]]:
    """
    Load daily close prices (~300 calendar days before backtest_date) for daily MA computation.

    Reads from the pre-computed `daily_closes` table (~200 rows via index scan).
    The table is populated by migration 097 for historical data and kept current
    by IBKRPriceIngestPubService after market close.

    Args:
        db_pool: asyncpg connection pool
        ticker: Ticker symbol
        backtest_date: The backtest date (daily closes loaded up to and including the day before)
        tz: Timezone (unused, kept for API compatibility)

    Returns:
        List of (date, close_price) tuples sorted chronologically
    """
    daily_start = backtest_date - timedelta(days=300)
    daily_end = backtest_date - timedelta(days=1)

    rows = await db_pool.fetch(
        """
        SELECT trading_date, close_price
        FROM daily_closes
        WHERE ticker = $1
          AND trading_date >= $2 AND trading_date <= $3
        ORDER BY trading_date
        """,
        ticker,
        daily_start,
        daily_end,
    )

    daily_closes = [(row["trading_date"], float(row["close_price"])) for row in rows]
    if daily_closes:
        log_debug(
            f"[DAILY] Loaded {len(daily_closes)} daily closes for {ticker} "
            f"({daily_start} to {daily_end})"
        )
    return daily_closes


async def compute_ma_levels_for_date(
    db_pool: "asyncpg.Pool[asyncpg.Record]",
    ticker: str,
    target_date: date,
    tz_str: str = "America/Los_Angeles",
) -> list[dict[str, object]]:
    """
    Compute all MA levels for a date from price data. Used by the levels API.

    Returns computed MA levels as dicts compatible with LevelSummaryRow.
    MA data is ephemeral — computed on demand, never stored.

    Args:
        db_pool: asyncpg connection pool
        ticker: Ticker symbol
        target_date: Date to compute MAs for
        tz_str: Timezone string

    Returns:
        List of level dicts with name, display_name, price, source, timestamp
    """
    import pytz as pytz_mod

    from utils.indicators import (
        build_candles_from_ticks,
        compute_ema,
        compute_sma,
        parse_timeframe_minutes,
    )

    tz = pytz_mod.timezone(tz_str)
    results: list[dict[str, object]] = []

    # Load daily closes for daily MAs
    daily_closes = await _load_daily_closes(db_pool, ticker, target_date, tz)
    if daily_closes:
        session_start = tz.localize(
            datetime(target_date.year, target_date.month, target_date.day, 0, 0, 0)
        )
        daily_ma_levels = compute_daily_ma_levels(daily_closes, session_start, ticker)
        for level in daily_ma_levels:
            results.append(
                {
                    "name": level["name"],
                    "display_name": level["display_name"],
                    "price": level["price"],
                    "source": "MA",
                    "timestamp": level["timestamp"],
                }
            )

    # Load intraday prices in continuous frame (warmup + target day)
    from services.price_fetch_service import get_price_fetch_service

    pfs = get_price_fetch_service()
    if pfs:
        all_prices = await pfs.get_continuous_prices(ticker, target_date, tz_str, warmup_days=3)
    else:
        # Fallback: raw prices (no offset — only for when service not initialized)
        warmup_prices, _warmup_vols, _warmup_cts = await _load_warmup_prices(
            db_pool, ticker, target_date, tz
        )
        day_start, day_end = date_to_utc_range(target_date, tz)
        day_prices_raw = await db_pool.fetch(
            """
            SELECT price, created_at as timestamp
            FROM prices
            WHERE ticker = $1
              AND created_at >= $2 AND created_at < $3
              AND source IN ('IBKR', 'SCHWAB', 'DATABENTO')
            ORDER BY created_at
            """,
            ticker,
            day_start,
            day_end,
        )
        day_prices = [(row["timestamp"], float(row["price"])) for row in day_prices_raw]
        all_prices = warmup_prices + day_prices if warmup_prices else day_prices

    if all_prices:
        for name, timeframe, period, indicator_type, display_name in INTRADAY_MA_DEFINITIONS:
            interval_minutes = parse_timeframe_minutes(timeframe)
            candles = build_candles_from_ticks(all_prices, interval_minutes)
            if not candles:
                continue

            closes = [c for _, c in candles]
            if indicator_type == "SMA":
                values = compute_sma(closes, period)
            else:
                values = compute_ema(closes, period)

            # Get the last computed value
            last_val: float | None = None
            last_ts: datetime | None = None
            for i in range(len(values) - 1, -1, -1):
                if values[i] is not None:
                    last_val = values[i]
                    last_ts = candles[i][0]
                    break

            if last_val is not None and last_ts is not None:
                results.append(
                    {
                        "name": name,
                        "display_name": display_name,
                        "price": round(last_val, 2),
                        "source": "MA",
                        "timestamp": last_ts,
                    }
                )

    # VWAPs (rvw_d, rvw_w, 2dvw) are now streamed from TradingView
    # every 5m bar and stored in the levels table. No local computation needed.

    return results
