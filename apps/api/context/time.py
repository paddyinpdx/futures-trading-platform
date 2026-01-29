"""
Time Context for Keryx Trading Operations

Provides time-aware data lookups for both live and historical trading.
This context is the SINGLE SOURCE OF TRUTH for all timestamps when
operating with historical data (backtesting, replay).

For live trading, services can create a minimal TimeContext with just
current_time set. For backtesting, the context is pre-loaded with
historical prices, levels, zones, and market conditions.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

from domain.types import LevelLookupDict


@dataclass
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

    # Ticker for this context (REQUIRED - no defaults per architecture rules)
    ticker: str = ""  # Empty string sentinel - must be set by caller

    # Current time (updated as simulation progresses, or set once for live)
    current_time: Optional[datetime] = None

    # Pre-loaded historical data (empty for live trading, populated for backtesting)
    prices: list[tuple[datetime, float]] = field(default_factory=list)
    levels: list[dict] = field(default_factory=list)
    zones: list[dict] = field(default_factory=list)
    market_conditions: list[dict] = field(default_factory=list)

    def __post_init__(self):
        if not self.ticker:
            raise ValueError("ticker is required for TimeContext")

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
                    display_name=level.get("display_name", level["name"]),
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
                    display_name=level.get("display_name", level["name"]),
                    created_at=level["timestamp"],
                    ticker=ticker,
                )
        return result

    def get_active_zones(self, ticker: str) -> list[dict]:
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

        active = []
        for zone in self.zones:
            created = zone.get("created_at")
            invalidated = zone.get("invalidated_at")

            if created and created <= self.current_time:
                if not invalidated or invalidated > self.current_time:
                    active.append(
                        {
                            "direction": zone.get("direction"),
                            "top": float(zone.get("top", 0)),
                            "bottom": float(zone.get("bottom", 0)),
                        }
                    )
        return active

    def get_active_zones_at(self, ts: datetime, ticker: str) -> list[dict]:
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

        active = []
        for zone in self.zones:
            created = zone.get("created_at")
            invalidated = zone.get("invalidated_at")

            if created and created <= ts:
                if not invalidated or invalidated > ts:
                    active.append(
                        {
                            "direction": zone.get("direction"),
                            "top": float(zone.get("top", 0)),
                            "bottom": float(zone.get("bottom", 0)),
                        }
                    )
        return active

    def get_market_conditions(self, ticker: str) -> Optional[dict]:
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

        conditions = None
        for mc in self.market_conditions:
            if mc.get("timestamp") and mc["timestamp"] <= self.current_time:
                conditions = mc
        return conditions

    def get_market_conditions_at(self, ts: datetime, ticker: str) -> Optional[dict]:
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

        conditions = None
        for mc in self.market_conditions:
            if mc.get("timestamp") and mc["timestamp"] <= ts:
                conditions = mc
        return conditions


async def load_time_context(
    db_pool,
    backtest_date,
    ticker: str,
    tz,
) -> TimeContext:
    """
    Load all historical data for a backtest date into a TimeContext.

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
    from services.price_service import PRICE_INTERVAL_SECONDS, get_price_service

    # Use PriceService if available, otherwise fall back to direct loading
    price_service = get_price_service()

    if price_service:
        # Use unified PriceService (same fallback chain as live trading)
        price_data = await price_service.get_historical_prices(
            ticker=ticker,
            target_date=backtest_date,
            interval_ms=PRICE_INTERVAL_SECONDS * 1000,
        )
        prices = [(p["timestamp"], p["price"]) for p in price_data]
    else:
        # Fallback: Direct DB + ThetaData loading (for when PriceService not initialized)
        prices = await _load_historical_prices_direct(db_pool, ticker, backtest_date, tz)

    # Load levels from database
    levels_raw = await db_pool.fetch(
        """
        SELECT name, price, created_at as timestamp
        FROM levels
        WHERE ticker = $1
          AND DATE(created_at AT TIME ZONE $2) = $3
        ORDER BY created_at
        """,
        ticker,
        str(tz),
        backtest_date,
    )
    levels = [
        {
            "name": row["name"],
            "price": float(row["price"]),
            "timestamp": row["timestamp"],
        }
        for row in levels_raw
    ]

    # Load zones
    zones_raw = await db_pool.fetch(
        """
        SELECT
            CASE
                WHEN name = 'demand' THEN 'bullish'
                WHEN name = 'supply' THEN 'bearish'
                ELSE name
            END as direction,
            top_price as top,
            bottom_price as bottom,
            created_at,
            invalidated_at
        FROM zones
        WHERE ticker = $1
          AND DATE(created_at AT TIME ZONE $2) = $3
        ORDER BY created_at
        """,
        ticker,
        str(tz),
        backtest_date,
    )
    zones = [
        {
            "direction": row["direction"],
            "top": float(row["top"]),
            "bottom": float(row["bottom"]),
            "created_at": row["created_at"],
            "invalidated_at": row["invalidated_at"],
        }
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
                momentum_state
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

    market_conditions = [
        {
            "timestamp": row["timestamp"],
            "ticker": conditions_ticker,
            "volatility_percentile": row["volatility_percentile"],
            "opinion_score": float(row["opinion_score"]) if row["opinion_score"] else None,
            "overextension": float(row["overextension"]) if row["overextension"] else None,
            "momentum_state": row["momentum_state"],
        }
        for row in conditions_raw
    ]

    return TimeContext(
        ticker=ticker,
        prices=prices,
        levels=levels,
        zones=zones,
        market_conditions=market_conditions,
    )


async def _load_historical_prices_direct(
    db_pool,
    price_ticker: str,
    backtest_date,
    tz,
) -> list[tuple]:
    """
    Load historical prices directly (fallback when PriceService not available).

    Uses same fallback chain: DB -> ThetaData.

    Args:
        db_pool: asyncpg connection pool
        price_ticker: Ticker symbol
        backtest_date: Date to load
        tz: Timezone

    Returns:
        List of (timestamp, price) tuples
    """
    from services.price_service import PRICE_INTERVAL_SECONDS
    from utils.logger import log_info, log_warning

    # Load prices from DB (SCHWAB primary, THETADATA backup)
    prices_raw = await db_pool.fetch(
        """
        SELECT price, created_at as timestamp
        FROM prices
        WHERE ticker = $1
          AND DATE(created_at AT TIME ZONE $2) = $3
          AND source IN ('SCHWAB', 'THETADATA')
        ORDER BY created_at
        """,
        price_ticker,
        str(tz),
        backtest_date,
    )
    prices = [(row["timestamp"], float(row["price"])) for row in prices_raw]

    # If no prices in DB, try to fetch from ThetaData on-demand
    if not prices:
        try:
            from brokers.thetadata.client import get_theta_client

            theta_client = get_theta_client()

            # Check if ThetaData terminal is available
            if await theta_client.health_check():
                log_info(
                    f"No DB prices for {price_ticker} on {backtest_date}, fetching from ThetaData..."
                )

                theta_prices = await theta_client.get_historical_index_prices(
                    ticker=price_ticker,
                    target_date=backtest_date,
                    interval_ms=PRICE_INTERVAL_SECONDS * 1000,  # Use unified interval
                )

                if theta_prices:
                    # Store fetched prices to DB for future use
                    log_info(f"Storing {len(theta_prices)} prices from ThetaData to DB...")
                    for price_data in theta_prices:
                        await db_pool.execute(
                            """
                            INSERT INTO prices (ticker, price, created_at, source)
                            VALUES ($1, $2, $3, 'THETADATA')
                            ON CONFLICT (ticker, created_at, source) DO NOTHING
                            """,
                            price_ticker,
                            price_data["price"],
                            price_data["timestamp"],
                        )

                    # Convert to expected format
                    prices = [(p["timestamp"], p["price"]) for p in theta_prices]
                    log_info(f"Loaded {len(prices)} prices from ThetaData for {price_ticker}")
        except Exception as e:  # noqa: BLE001 - ThetaData API failure
            log_warning(f"Failed to fetch prices from ThetaData: {e}")

    return prices


# Backward compatibility alias
HistoricalTimeContext = TimeContext
load_historical_context = load_time_context
