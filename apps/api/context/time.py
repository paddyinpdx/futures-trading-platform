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
"""

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import TYPE_CHECKING, Optional

from domain.types import (
    ActiveZoneDict,
    CacheStatsDict,
    LevelLookupDict,
    TimeContextConditionDict,
    TimeContextLevelDict,
    TimeContextZoneDict,
)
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
    market_conditions: list[TimeContextConditionDict] = field(default_factory=list)

    # Pre-loaded warmup prices from previous days (for EMA seeding)
    warmup_prices: list[tuple[datetime, float]] = field(default_factory=list)

    # Lazily computed EMA cache: key = "5m8EMA", value = [(bar_close_time, ema_value)]
    _computed_emas: dict[str, list[tuple[datetime, float]]] = field(
        default_factory=dict, repr=False
    )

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

        if not self.current_time or not self.prices:
            return None

        price = None
        for ts, p in self.prices:
            if ts <= self.current_time:
                price = p
            else:
                break
        return price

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

        if not self.prices:
            return None

        price = None
        for pts, p in self.prices:
            if pts <= ts:
                price = p
            else:
                break
        return price

    def get_level(self, ticker: str, name: str) -> Optional[float]:
        """
        Get a level value (e.g., EMA, support, resistance) at current simulation time.

        Args:
            ticker: Ticker symbol
            name: Level name (e.g., "5m8EMA", "prior_rth_high")

        Returns:
            Level price as float, or None if not available
        """
        if ticker != self.ticker:
            return None

        if not self.current_time or not self.levels:
            return None

        level_price = None
        for level in self.levels:
            if level["name"] == name and level["timestamp"] <= self.current_time:
                level_price = float(level["price"])
        return level_price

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

        if not self.levels:
            return None

        level_price = None
        for level in self.levels:
            if level["name"] == name and level["timestamp"] <= ts:
                level_price = float(level["price"])
        return level_price

    def get_levels(self, ticker: str) -> dict[str, LevelLookupDict]:
        """
        Get all levels as a dictionary at current simulation time.

        Args:
            ticker: Ticker symbol

        Returns:
            Dict mapping level name to LevelLookupDict
        """
        if ticker != self.ticker:
            return {}

        if not self.current_time or not self.levels:
            return {}

        # Get most recent value for each level name
        result: dict[str, LevelLookupDict] = {}
        for level in self.levels:
            if level["timestamp"] <= self.current_time:
                result[level["name"]] = LevelLookupDict(
                    price=float(level["price"]),
                    display_name=level.get("display_name") or level["name"],
                    created_at=level["timestamp"],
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

        if not self.levels:
            return {}

        result: dict[str, LevelLookupDict] = {}
        for level in self.levels:
            if level["timestamp"] <= ts:
                result[level["name"]] = LevelLookupDict(
                    price=float(level["price"]),
                    display_name=level.get("display_name") or level["name"],
                    created_at=level["timestamp"],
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

        active: list[ActiveZoneDict] = []
        for zone in self.zones:
            created = zone["created_at"]
            invalidated = zone["invalidated_at"]

            if created <= self.current_time:
                if not invalidated or invalidated > self.current_time:
                    active.append(
                        ActiveZoneDict(
                            direction=zone["direction"],
                            top=zone["top"],
                            bottom=zone["bottom"],
                            created_at=created,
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

        active: list[ActiveZoneDict] = []
        for zone in self.zones:
            created = zone["created_at"]
            invalidated = zone["invalidated_at"]

            if created <= ts:
                if not invalidated or invalidated > ts:
                    active.append(
                        ActiveZoneDict(
                            direction=zone["direction"],
                            top=zone["top"],
                            bottom=zone["bottom"],
                            created_at=created,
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

        if not self.current_time or not self.market_conditions:
            return None

        conditions: Optional[TimeContextConditionDict] = None
        for mc in self.market_conditions:
            if mc["timestamp"] <= self.current_time:
                conditions = mc
        return conditions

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

        if not self.market_conditions:
            return None

        conditions: Optional[TimeContextConditionDict] = None
        for mc in self.market_conditions:
            if mc["timestamp"] <= ts:
                conditions = mc
        return conditions

    def get_computed_ema(self, ticker: str, timeframe: str, period: int) -> Optional[float]:
        """
        Compute EMA from pre-loaded price data and return value at current_time.

        Lazily computes and caches the full EMA series from self.prices the first
        time a (timeframe, period) combination is requested. Subsequent lookups
        are a simple time-based search in the cached series.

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
            for i, ema_val in enumerate(ema_values):
                if ema_val is not None:
                    series.append((candles[i][0], ema_val))

            self._computed_emas[cache_key] = series

        # Look up the most recent EMA value at or before current_time
        series = self._computed_emas[cache_key]
        if not series:
            return None

        ema_value: Optional[float] = None
        for bar_time, val in series:
            if bar_time <= self.current_time:
                ema_value = val
            else:
                break

        return ema_value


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

    Uses PriceService for price loading (with fallback chain: DB -> ThetaData).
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
        )

    from services.price_service import PRICE_POLLING_INTERVAL_SECONDS, get_price_service

    # Use PriceService if available, otherwise fall back to direct loading
    price_service = get_price_service()

    if price_service:
        # Use unified PriceService (same fallback chain as live trading)
        price_data = await price_service.get_historical_prices(
            ticker=ticker,
            target_date=backtest_date,
            interval_ms=PRICE_POLLING_INTERVAL_SECONDS * 1000,
        )
        prices = [(p["timestamp"], p["price"]) for p in price_data]
    else:
        # Fallback: Direct DB + ThetaData loading (for when PriceService not initialized)
        prices = await _load_historical_prices_direct(db_pool, ticker, backtest_date, tz)

    # Load warmup prices (previous 7 days) for EMA seeding
    warmup_prices = await _load_warmup_prices(db_pool, ticker, backtest_date, tz)

    # Load levels from database
    levels_raw = await db_pool.fetch(
        """
        SELECT name, price, display_name, created_at as timestamp
        FROM levels
        WHERE ticker = $1
          AND DATE(created_at AT TIME ZONE $2) = $3
        ORDER BY created_at
        """,
        ticker,
        str(tz),
        backtest_date,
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

    # Load zones — include zones from prior days that are still active
    # (matches live behavior: all non-invalidated zones are visible)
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
          AND created_at < ($3::date + interval '1 day') AT TIME ZONE $2
          AND (invalidated_at IS NULL OR invalidated_at > $3::date AT TIME ZONE $2)
        ORDER BY created_at
        """,
        ticker,
        str(tz),
        backtest_date,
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
    # SPX has no volume data, so conditions are reported under MES1 (ES futures proxy)
    # Try SPX first, fall back to MES1
    conditions_tickers = [ticker]
    if ticker == "SPX":
        conditions_tickers = ["SPX", "MES1"]

    conditions_raw = []
    conditions_ticker = ticker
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
              AND DATE(created_at AT TIME ZONE $2) = $3
            ORDER BY created_at
            """,
            ct,
            str(tz),
            backtest_date,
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

    Prices must be pre-loaded in DB (via Databento or Schwab).

    Args:
        db_pool: asyncpg connection pool
        price_ticker: Ticker symbol
        backtest_date: Date to load
        tz: Timezone

    Returns:
        List of (timestamp, price) tuples
    """
    # Load prices from DB
    prices_raw = await db_pool.fetch(
        """
        SELECT price, created_at as timestamp
        FROM prices
        WHERE ticker = $1
          AND DATE(created_at AT TIME ZONE $2) = $3
          AND source IN ('SCHWAB', 'THETADATA', 'DATABENTO')
        ORDER BY created_at
        """,
        price_ticker,
        str(tz),
        backtest_date,
    )
    return [(row["timestamp"], float(row["price"])) for row in prices_raw]


async def _load_warmup_prices(
    db_pool: "asyncpg.Pool[asyncpg.Record]",
    ticker: str,
    backtest_date: date,
    tz: "pytz.BaseTzInfo",
) -> list[tuple[datetime, float]]:
    """
    Load downsampled prices from the 7 calendar days before backtest_date for EMA warmup.

    Returns one price per 5-minute interval (the last tick in each interval),
    reducing ~373k raw ticks to ~5k rows while producing identical candle closes
    and EMA values. The 5-minute granularity is sufficient because EMA is computed
    from candle closes (smallest timeframe: 5m).

    Args:
        db_pool: asyncpg connection pool
        ticker: Ticker symbol
        backtest_date: The backtest date (prices loaded from days BEFORE this)
        tz: Timezone

    Returns:
        List of (timestamp, price) tuples sorted chronologically
    """
    from datetime import timedelta

    warmup_start = backtest_date - timedelta(days=7)
    warmup_end = backtest_date - timedelta(days=1)

    rows = await db_pool.fetch(
        """
        SELECT price, timestamp FROM (
            SELECT price, created_at as timestamp,
                   ROW_NUMBER() OVER (
                       PARTITION BY (EXTRACT(EPOCH FROM created_at)::bigint / 300)
                       ORDER BY created_at DESC
                   ) as rn
            FROM prices
            WHERE ticker = $1
              AND DATE(created_at AT TIME ZONE $2) BETWEEN $3 AND $4
              AND source IN ('SCHWAB', 'THETADATA', 'DATABENTO')
        ) sub
        WHERE rn = 1
        ORDER BY timestamp
        """,
        ticker,
        str(tz),
        warmup_start,
        warmup_end,
    )

    warmup = [(row["timestamp"], float(row["price"])) for row in rows]
    if warmup:
        log_debug(
            f"[WARMUP] Loaded {len(warmup)} warmup candle closes for {ticker} "
            f"({warmup_start} to {warmup_end})"
        )
    return warmup
