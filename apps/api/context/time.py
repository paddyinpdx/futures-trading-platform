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
from typing import TYPE_CHECKING, Optional

from domain.types import (
    ActiveZoneDict,
    CacheStatsDict,
    LevelLookupDict,
    TimeContextConditionDict,
    TimeContextLevelDict,
    TimeContextZoneDict,
)
from constants.market import date_to_utc_range
from utils.logger import log_debug

if TYPE_CHECKING:
    import asyncpg
    import pytz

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
_warmup_cache: dict[str, tuple[date, list[tuple[datetime, float]], list[Optional[int]]]] = {}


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


# Mapping from VWAP level name → (anchor_type, band_or_None)
# Used by TimeContext.get_level() and TradeMonitoringService._compute_vwap_from_db_prices()
_VWAP_LEVEL_MAP: dict[str, tuple[str, Optional[str]]] = {
    "rvw_d": ("d", None),
    "rvw_dalt": ("dalt", None),
    "rvw_w": ("w", None),
    "2dvw": ("2d", None),
    "rvw_dp1": ("d", "+1"),
    "rvw_dp2": ("d", "+2"),
    "rvw_dp3": ("d", "+3"),
    "rvw_dm1": ("d", "-1"),
    "rvw_dm2": ("d", "-2"),
    "rvw_dm3": ("d", "-3"),
}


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
    market_conditions: list[TimeContextConditionDict] = field(default_factory=list)

    # Pre-loaded warmup prices from previous days (for EMA seeding)
    warmup_prices: list[tuple[datetime, float]] = field(default_factory=list)

    # Pre-loaded daily closes for daily MA computation (date, close_price)
    daily_closes: list[tuple[date, float]] = field(default_factory=list)

    # Volume data parallel to prices and warmup_prices (same length, aligned by index).
    # None means volume unavailable for that bar.
    price_volumes: list[Optional[int]] = field(default_factory=list)
    warmup_price_volumes: list[Optional[int]] = field(default_factory=list)

    # Lazily computed indicator cache: key = "5m8EMA" or "1m50SMA", value = [(bar_time, value)]
    _computed_emas: dict[str, list[tuple[datetime, float]]] = field(
        default_factory=dict, repr=False
    )

    # =========================================================================
    # Bisect indexes — built once in __post_init__, enable O(log N) lookups
    # =========================================================================
    # Timestamps extracted from prices for bisect
    _price_timestamps: list[datetime] = field(default_factory=list, init=False, repr=False)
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
    # Timestamps extracted from market_conditions for bisect
    _condition_timestamps: list[datetime] = field(default_factory=list, init=False, repr=False)
    # Parallel timestamp lists for computed EMA series
    _computed_emas_ts: dict[str, list[datetime]] = field(
        default_factory=dict, init=False, repr=False
    )

    def __post_init__(self) -> None:
        """Build bisect indexes from pre-loaded data."""
        # Price timestamps (prices are already sorted chronologically)
        self._price_timestamps = [ts for ts, _ in self.prices]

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

        # Condition timestamps (conditions are sorted by timestamp)
        self._condition_timestamps = [mc["timestamp"] for mc in self.market_conditions]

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

    def get_level(self, ticker: str, name: str) -> Optional[float]:
        """
        Get a level value (e.g., EMA, support, resistance) at current simulation time.

        For VWAP levels (rvw_d, rvw_dalt, 2dvw, bands), falls back to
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

        # Fall back to computed VWAP if this is a VWAP level name
        vwap_def = _VWAP_LEVEL_MAP.get(name)
        if vwap_def and self.price_volumes:
            anchor_type, band = vwap_def
            if band is None:
                return self.get_computed_vwap(ticker, anchor_type)
            else:
                return self.get_computed_vwap_band(ticker, anchor_type, band)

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

        Includes computed VWAP levels (rvw_d, rvw_dalt, 2dvw) if volume data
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

        # Inject computed VWAP levels (tiered levels used by KL TP resolution)
        _VWAP_LEVEL_DEFS: list[tuple[str, str, str]] = [
            ("rvw_d", "d", "Daily VWAP"),
            ("rvw_dalt", "dalt", "Daily Alt VWAP"),
            ("rvw_w", "w", "Weekly VWAP"),
            ("2dvw", "2d", "2-Day VWAP"),
        ]
        if self.price_volumes:
            for level_name, anchor_type, display_name in _VWAP_LEVEL_DEFS:
                vwap_val = self.get_computed_vwap(ticker, anchor_type)
                if vwap_val is not None:
                    result[level_name] = LevelLookupDict(
                        price=vwap_val,
                        display_name=display_name,
                        created_at=self.current_time,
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

    def get_active_zones(self, ticker: str) -> list[ActiveZoneDict]:
        """
        Get active FVG zones at current simulation time.

        A zone is active if:
        - It was created before current_time
        - It has not been invalidated, OR was invalidated after current_time

        Args:
            ticker: Ticker symbol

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
                active.append(
                    ActiveZoneDict(
                        direction=zone["direction"],
                        top=zone["top"],
                        bottom=zone["bottom"],
                        created_at=zone["created_at"],
                    )
                )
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
                active.append(
                    ActiveZoneDict(
                        direction=zone["direction"],
                        top=zone["top"],
                        bottom=zone["bottom"],
                        created_at=zone["created_at"],
                    )
                )
        return active

    def get_market_conditions(self, ticker: str) -> Optional[TimeContextConditionDict]:
        """
        Get market conditions at current simulation time.

        Args:
            ticker: Ticker symbol

        Returns:
            Market conditions dict or None
        """
        if ticker != self.ticker:
            return None

        if not self.current_time or not self._condition_timestamps:
            return None

        idx = bisect_right(self._condition_timestamps, self.current_time) - 1
        if idx < 0:
            return None
        return self.market_conditions[idx]

    def get_market_conditions_at(
        self, ts: datetime, ticker: str
    ) -> Optional[TimeContextConditionDict]:
        """
        Get market conditions at a specific timestamp.

        Args:
            ts: Timestamp to look up
            ticker: Ticker symbol

        Returns:
            Market conditions dict or None
        """
        if ticker != self.ticker:
            return None

        if not self._condition_timestamps:
            return None

        idx = bisect_right(self._condition_timestamps, ts) - 1
        if idx < 0:
            return None
        return self.market_conditions[idx]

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

    def get_computed_vwap(self, ticker: str, anchor_type: str) -> Optional[float]:
        """
        Compute VWAP from pre-loaded price+volume data and return value at current_time.

        Lazily computes and caches the full VWAP series. Subsequent lookups
        are a simple bisect-based search in the cached series.

        Args:
            ticker: Ticker symbol (must match context ticker)
            anchor_type: "d" (daily), "dalt" (daily alt), "w" (weekly), "2d" (2-day)

        Returns:
            VWAP value at current_time, or None if insufficient data
        """
        if ticker != self.ticker:
            return None

        if not self.current_time or not self.prices or not self.price_volumes:
            return None

        from utils.indicators import compute_vwap, compute_vwap_2d, get_vwap_anchor_resets

        cache_key = f"vwap_{anchor_type}"

        if cache_key not in self._computed_emas:
            # For 2DVW, include warmup prices (previous session)
            if anchor_type in ("2d", "w") and self.warmup_prices and self.warmup_price_volumes:
                all_prices = self.warmup_prices + self.prices
                all_volumes = self.warmup_price_volumes + self.price_volumes
            else:
                all_prices = self.prices
                all_volumes = self.price_volumes

            # Build (timestamp, price, volume) bars
            bars: list[tuple[datetime, float, int]] = []
            for i, (ts, price) in enumerate(all_prices):
                vol = all_volumes[i] if i < len(all_volumes) else None
                if vol is not None and vol > 0:
                    bars.append((ts, price, vol))

            if not bars:
                return None

            if anchor_type == "2d":
                # Rolling 2-session VWAP: use every session reset (dalt) + dedicated function
                session_resets = get_vwap_anchor_resets(bars[0][0], bars[-1][0], "dalt")
                vwap_series = compute_vwap_2d(bars, session_resets)
            else:
                anchor_resets = get_vwap_anchor_resets(bars[0][0], bars[-1][0], anchor_type)
                vwap_series = compute_vwap(bars, anchor_resets)

            ts_list: list[datetime] = [ts for ts, _ in vwap_series]
            self._computed_emas[cache_key] = vwap_series
            self._computed_emas_ts[cache_key] = ts_list

        series = self._computed_emas[cache_key]
        if not series:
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
        if ticker != self.ticker:
            return None, None

        if not self.current_time or not self.prices:
            return None, None

        from utils.indicators import build_candle_open_close_from_ticks, compute_conviction_fading

        cache_key_bull = "cf_bull_fading"
        cache_key_bear = "cf_bear_fading"

        if cache_key_bull not in self._computed_emas:
            all_prices = self.warmup_prices + self.prices if self.warmup_prices else self.prices
            candles = build_candle_open_close_from_ticks(all_prices, 5)

            if not candles:
                return None, None

            cf_series = compute_conviction_fading(candles)

            bull_series: list[tuple[datetime, float]] = []
            bear_series: list[tuple[datetime, float]] = []
            bull_ts: list[datetime] = []
            bear_ts: list[datetime] = []
            for bar_time, bull_f, bear_f in cf_series:
                bull_series.append((bar_time, 1.0 if bull_f else 0.0))
                bear_series.append((bar_time, 1.0 if bear_f else 0.0))
                bull_ts.append(bar_time)
                bear_ts.append(bar_time)

            self._computed_emas[cache_key_bull] = bull_series
            self._computed_emas_ts[cache_key_bull] = bull_ts
            self._computed_emas[cache_key_bear] = bear_series
            self._computed_emas_ts[cache_key_bear] = bear_ts

        # Bisect lookup for bull
        bull_series = self._computed_emas[cache_key_bull]
        bear_series = self._computed_emas[cache_key_bear]
        if not bull_series:
            return None, None

        ts_list = self._computed_emas_ts[cache_key_bull]
        idx = bisect_right(ts_list, self.current_time) - 1
        if idx < 0:
            return None, None

        bull_val = bull_series[idx][1] > 0.5
        bear_val = bear_series[idx][1] > 0.5
        return bull_val, bear_val

    def get_computed_vwap_band(self, ticker: str, anchor_type: str, band: str) -> Optional[float]:
        """
        Get VWAP std dev band value at current_time.

        Args:
            ticker: Ticker symbol
            anchor_type: "d" (daily), "dalt" (daily alt). "2d" not supported
                        (TV doesn't provide 2DVW bands; would need compute_vwap_2d_bands).
            band: Band identifier: "+1", "+2", "+3", "-1", "-2", "-3"

        Returns:
            Band value at current_time, or None if insufficient data
        """
        if ticker != self.ticker:
            return None

        if not self.current_time or not self.prices or not self.price_volumes:
            return None

        # Parse band: "+1" → multiplier=1.0, upper; "-2" → multiplier=2.0, lower
        try:
            mult = float(band.lstrip("+-"))
        except ValueError:
            return None
        is_upper = band.startswith("+")

        from utils.indicators import compute_vwap_bands, get_vwap_anchor_resets

        # Cache key per (anchor_type, multiplier, direction)
        direction = "p" if is_upper else "m"
        cache_key = f"vwap_{anchor_type}_{direction}{int(mult)}"

        if cache_key not in self._computed_emas:
            all_prices = self.prices
            all_volumes = self.price_volumes

            bars: list[tuple[datetime, float, int]] = []
            for i, (ts, price) in enumerate(all_prices):
                vol = all_volumes[i] if i < len(all_volumes) else None
                if vol is not None and vol > 0:
                    bars.append((ts, price, vol))

            if not bars:
                return None

            anchor_resets = get_vwap_anchor_resets(bars[0][0], bars[-1][0], anchor_type)
            bands = compute_vwap_bands(bars, anchor_resets, [mult])

            if mult not in bands:
                return None

            band_data = bands[mult]
            # band_data is [(timestamp, upper, lower)]
            series: list[tuple[datetime, float]] = [
                (ts, upper if is_upper else lower) for ts, upper, lower in band_data
            ]
            ts_list: list[datetime] = [ts for ts, _ in series]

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


# =============================================================================
# MA Level Definitions — computed from price data, not DB
# =============================================================================

# Daily MAs: computed from daily_closes, injected into levels at session start
DAILY_MA_DEFINITIONS: list[tuple[str, int, str, str]] = [
    # (name, period, indicator_type, display_name)
    ("D8EMA", 8, "EMA", "Daily 8 EMA"),
    ("D21EMA", 21, "EMA", "Daily 21 EMA"),
    ("D50SMA", 50, "SMA", "Daily 50 SMA"),
    ("D200SMA", 200, "SMA", "Daily 200 SMA"),
]

# Intraday MAs: computed from tick data via get_computed_ema/get_computed_sma
# These don't need injection into levels (used only by _get_ema_level for exit checks)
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

    Uses PriceService for price loading (from DB).
    All data (prices, levels, zones) uses the same ticker from position.ticker.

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
            market_conditions=cached.market_conditions,
            warmup_prices=cached.warmup_prices,
            daily_closes=cached.daily_closes,
            price_volumes=cached.price_volumes,
            warmup_price_volumes=cached.warmup_price_volumes,
        )

    from services.price_service import get_price_service

    # Use PriceService if available, otherwise fall back to direct loading
    price_service = get_price_service()

    price_volumes: list[Optional[int]]
    if price_service:
        # Use unified PriceService (same fallback chain as live trading)
        price_data = await price_service.get_historical_prices(
            ticker=ticker,
            target_date=backtest_date,
        )
        prices = [(p["timestamp"], p["price"]) for p in price_data]
        price_volumes = [p.get("volume") for p in price_data]
    else:
        # Fallback: Direct DB loading (for when PriceService not initialized)
        prices = await _load_historical_prices_direct(db_pool, ticker, backtest_date, tz)
        price_volumes = [None] * len(prices)

    # Load warmup prices (previous 45 cal days) for EMA seeding (supports 15m 800 EMA)
    # Also loads volume for 2-day VWAP computation
    warmup_prices, warmup_price_volumes = await _load_warmup_prices(
        db_pool, ticker, backtest_date, tz
    )

    # Load daily closes (~300 cal days) for daily MA computation
    daily_closes = await _load_daily_closes(db_pool, ticker, backtest_date, tz)

    # Load levels from database
    # Use pre-computed UTC range instead of DATE(AT TIME ZONE) for index usage
    levels_start, levels_end = date_to_utc_range(backtest_date, tz)

    # Also load prior-day RTH levels (stored on day N, relevant for trading day N+1)
    from constants.levels import RTH_SESSION_LEVELS
    from utils.instruments import get_most_recent_trading_day

    prev_trading_day = get_most_recent_trading_day(ticker, backtest_date - timedelta(days=1))
    prev_start, prev_end = date_to_utc_range(prev_trading_day, tz)
    rth_level_names = list(RTH_SESSION_LEVELS)

    levels_raw = await db_pool.fetch(
        """
        SELECT name, price, display_name, created_at as timestamp
        FROM levels
        WHERE ticker = $1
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
        rth_level_names,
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
        import pytz as pytz_mod

        session_start = pytz_mod.timezone(str(tz)).localize(
            datetime(backtest_date.year, backtest_date.month, backtest_date.day, 0, 0, 0)
        )
        daily_ma_levels = compute_daily_ma_levels(daily_closes, session_start, ticker)
        if daily_ma_levels:
            # Replace any existing DB-sourced daily MA levels with computed ones
            daily_ma_names = {l["name"] for l in daily_ma_levels}
            levels = [l for l in levels if l["name"] not in daily_ma_names]
            levels.extend(daily_ma_levels)
            # Re-sort by timestamp to maintain chronological order
            levels.sort(key=lambda l: l["timestamp"])

    # Remove DB-sourced VWAP levels — computed VWAP values replace stale TV snapshots.
    # Weekly/monthly/quarterly/yearly VWAPs stay from TV (not computed locally).
    from constants.levels import COMPUTED_VWAP_LEVELS

    levels = [l for l in levels if l["name"] not in COMPUTED_VWAP_LEVELS]

    # Load zones — include zones from prior days that are still active
    # (matches live behavior: all non-invalidated zones are visible)
    # Use pre-computed UTC range instead of AT TIME ZONE for index usage
    zones_start, zones_end = date_to_utc_range(backtest_date, tz)
    zones_raw = await db_pool.fetch(
        """
        SELECT
            name as direction,
            top_price as top,
            bottom_price as bottom,
            created_at,
            invalidated_at
        FROM zones
        WHERE ticker = $1
          AND created_at < $2
          AND (invalidated_at IS NULL OR invalidated_at > $3)
        ORDER BY created_at
        """,
        ticker,
        zones_end,
        zones_start,
    )
    zones: list[TimeContextZoneDict] = [
        TimeContextZoneDict(
            direction=row["direction"],
            top=float(row["top"]),
            bottom=float(row["bottom"]),
            created_at=row["created_at"],
            invalidated_at=row["invalidated_at"],
        )
        for row in zones_raw
    ]

    # Load market conditions
    # SPX has no volume data, so conditions are reported under MES (ES futures proxy)
    # Try SPX first, fall back to MES
    conditions_tickers = [ticker]
    if ticker == "SPX":
        conditions_tickers = ["SPX", "MES"]

    conditions_raw = []
    conditions_ticker = ticker
    cond_start, cond_end = date_to_utc_range(backtest_date, tz)
    for ct in conditions_tickers:
        conditions_raw = await db_pool.fetch(
            """
            SELECT
                created_at as timestamp,
                volatility_percentile,
                opinion_score,
                overextension,
                momentum_state,
                price_structure,
                adx,
                adx_exhausted,
                choppiness,
                bull_conviction_fading,
                bear_conviction_fading
            FROM conditions
            WHERE ticker = $1
              AND created_at >= $2 AND created_at < $3
            ORDER BY created_at
            """,
            ct,
            cond_start,
            cond_end,
        )
        if conditions_raw:
            conditions_ticker = ct
            break

    market_conditions: list[TimeContextConditionDict] = [
        TimeContextConditionDict(
            timestamp=row["timestamp"],
            ticker=conditions_ticker,
            volatility_percentile=row["volatility_percentile"],
            opinion_score=float(row["opinion_score"]) if row["opinion_score"] else None,
            overextension=float(row["overextension"]) if row["overextension"] else None,
            momentum_state=row["momentum_state"],
            price_structure=row["price_structure"],
            adx=float(row["adx"]) if row["adx"] is not None else None,
            adx_exhausted=row["adx_exhausted"],
            choppiness=float(row["choppiness"]) if row["choppiness"] is not None else None,
            bull_conviction_fading=row["bull_conviction_fading"],
            bear_conviction_fading=row["bear_conviction_fading"],
        )
        for row in conditions_raw
    ]

    context = TimeContext(
        ticker=ticker,
        prices=prices,
        levels=levels,
        zones=zones,
        market_conditions=market_conditions,
        warmup_prices=warmup_prices,
        daily_closes=daily_closes,
        price_volumes=price_volumes,
        warmup_price_volumes=warmup_price_volumes,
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
) -> list[tuple[datetime, float]]:
    """
    Load historical prices directly (fallback when PriceService not available).

    Prices must be pre-loaded in DB (via IBKR, Databento, or Yahoo).

    Args:
        db_pool: asyncpg connection pool
        price_ticker: Ticker symbol
        backtest_date: Date to load
        tz: Timezone

    Returns:
        List of (timestamp, price) tuples
    """
    # Load prices from DB — use UTC range for index usage
    day_start, day_end = date_to_utc_range(backtest_date, tz)
    prices_raw = await db_pool.fetch(
        """
        SELECT price, created_at as timestamp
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
    return [(row["timestamp"], float(row["price"])) for row in prices_raw]


async def _load_warmup_prices(
    db_pool: "asyncpg.Pool[asyncpg.Record]",
    ticker: str,
    backtest_date: date,
    tz: "pytz.BaseTzInfo",
) -> tuple[list[tuple[datetime, float]], list[Optional[int]]]:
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
        Tuple of (prices, volumes) where prices is [(timestamp, price)] and
        volumes is [Optional[int]], both sorted chronologically and aligned by index.
    """
    warmup_start = backtest_date - timedelta(days=45)
    warmup_end = backtest_date - timedelta(days=1)

    # Check sliding-window cache for delta fetch optimization
    cached = _warmup_cache.get(ticker)
    if cached is not None:
        cached_end, cached_prices, cached_volumes = cached
        # Cache hit: cached window ends 1 day before our new window end
        if cached_end < warmup_end and cached_prices:
            # Trim prices older than new warmup_start
            new_start_utc, _ = date_to_utc_range(warmup_start, tz)
            trim_idx = 0
            for i, (ts, _) in enumerate(cached_prices):
                if ts >= new_start_utc:
                    trim_idx = i
                    break
            trimmed_prices = cached_prices[trim_idx:]
            trimmed_volumes = cached_volumes[trim_idx:]

            # Fetch only the new day(s) — from day after cached_end to warmup_end
            fetch_start_date = cached_end + timedelta(days=1)
            delta_start, _ = date_to_utc_range(fetch_start_date, tz)
            _, delta_end = date_to_utc_range(warmup_end, tz)

            new_rows = await db_pool.fetch(
                """
                SELECT price, timestamp, volume FROM (
                    SELECT price, created_at as timestamp, volume,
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

            result_prices = trimmed_prices + new_prices
            result_volumes = trimmed_volumes + new_volumes
            _warmup_cache[ticker] = (warmup_end, result_prices, result_volumes)
            log_debug(
                f"[WARMUP] Cache hit for {ticker}: trimmed + {len(new_rows)} new rows "
                f"(delta {fetch_start_date} to {warmup_end})"
            )
            return result_prices, result_volumes

    # Full load (first day or cache miss)
    range_start, _ = date_to_utc_range(warmup_start, tz)
    _, range_end = date_to_utc_range(warmup_end, tz)

    rows = await db_pool.fetch(
        """
        SELECT price, timestamp, volume FROM (
            SELECT price, created_at as timestamp, volume,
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
    _warmup_cache[ticker] = (warmup_end, warmup, warmup_volumes)
    if warmup:
        log_debug(
            f"[WARMUP] Full load {len(warmup)} warmup candle closes for {ticker} "
            f"({warmup_start} to {warmup_end})"
        )
    return warmup, warmup_volumes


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
    by PriceService after market close.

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
        compute_vwap,
        compute_vwap_2d,
        get_vwap_anchor_resets,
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

    # Load intraday prices (target_date + warmup) for intraday MAs
    warmup_prices, _warmup_vols = await _load_warmup_prices(db_pool, ticker, target_date, tz)
    day_start, day_end = date_to_utc_range(target_date, tz)
    day_prices_raw = await db_pool.fetch(
        """
        SELECT price, created_at as timestamp, volume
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
    day_volumes: list[Optional[int]] = [row["volume"] for row in day_prices_raw]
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

    # Compute VWAPs from price+volume data
    # Build bars: combine warmup + day prices with volumes, filtering volume > 0
    warmup_vols = _warmup_vols if _warmup_vols else []
    all_bars: list[tuple[datetime, float, int]] = []
    for i, (ts, price) in enumerate(warmup_prices if warmup_prices else []):
        raw_vol = warmup_vols[i] if i < len(warmup_vols) else None
        if raw_vol is not None and raw_vol > 0:
            all_bars.append((ts, price, raw_vol))
    for i, (ts, price) in enumerate(day_prices):
        raw_vol = day_volumes[i] if i < len(day_volumes) else None
        if raw_vol is not None and raw_vol > 0:
            all_bars.append((ts, price, raw_vol))

    if all_bars:
        _VWAP_DEFS: list[tuple[str, str, str, str]] = [
            ("rvw_d", "d", "Daily VWAP", "RVW"),
            ("rvw_dalt", "dalt", "Daily Alt VWAP", "RVW"),
            ("rvw_w", "w", "Weekly VWAP", "RVW"),
            ("2dvw", "2d", "2-Day VWAP", "2DVW"),
        ]
        bar_start = all_bars[0][0]
        bar_end = all_bars[-1][0]

        for vwap_name, anchor_type, vwap_display, source in _VWAP_DEFS:
            if anchor_type == "2d":
                # 2DVW uses session resets (dalt anchors) and compute_vwap_2d
                session_resets = get_vwap_anchor_resets(bar_start, bar_end, "dalt")
                vwap_series = compute_vwap_2d(all_bars, session_resets)
            else:
                anchor_resets = get_vwap_anchor_resets(bar_start, bar_end, anchor_type)
                vwap_series = compute_vwap(all_bars, anchor_resets)

            if vwap_series:
                last_ts, last_val = vwap_series[-1]
                results.append(
                    {
                        "name": vwap_name,
                        "display_name": vwap_display,
                        "price": round(last_val, 2),
                        "source": source,
                        "timestamp": last_ts,
                    }
                )

    return results
