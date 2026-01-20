"""
Unified Price Service - Single source of truth for all price operations.

Fetches prices every 5 seconds with fallback chain:
Memory cache → DB → Schwab API → graceful failure

IMPORTANT: ThetaData is for HISTORICAL data only (past dates). It never has
today's prices. Do not use ThetaData as a fallback for live/intraday prices.

When price arrives, triggers downstream events:
- Store to database
- Update in-memory cache
- Broadcast to WebSocket clients
- Trigger trade monitoring

This service provides identical behavior for live trading and backtesting.
"""

from datetime import date, datetime
from typing import Any, Callable, Dict, List, Optional

import pytz

from utils.logger import log_debug, log_error, log_info, log_warning

# Single source of truth for price polling interval (5 seconds)
PRICE_INTERVAL_SECONDS = 5

# Cache staleness threshold (prices older than this are considered stale)
PRICE_CACHE_TTL_SECONDS = 10


class PriceService:
    """
    Unified price service for all price operations.

    Provides:
    - get_price(): Get current price with fallback chain
    - on_price_update(): Handle price update events
    - get_historical_prices(): Get historical prices for backtesting
    """

    def __init__(
        self,
        get_db_pool: Callable,
        get_schwab_client: Callable = None,
        underlying_prices_cache: Dict[str, dict] = None,
        get_trading_engine: Callable = None,
        get_kokoro_tts: Callable = None,
    ):
        """
        Initialize price service.

        Args:
            get_db_pool: Function that returns database connection pool
            get_schwab_client: Function that returns Schwab client (optional)
            underlying_prices_cache: In-memory cache dict (optional)
            get_trading_engine: Function that returns trading engine (optional)
            get_kokoro_tts: Function that returns TTS instance (optional)
        """
        self.get_db_pool = get_db_pool
        self.get_schwab_client = get_schwab_client
        self.underlying_prices_cache = underlying_prices_cache or {}
        self.get_trading_engine = get_trading_engine
        self.get_kokoro_tts = get_kokoro_tts

    async def get_price(self, ticker: str) -> Optional[float]:
        """
        Get current price with fallback chain.

        Fallback order:
        1. Memory cache (if fresh, < PRICE_CACHE_TTL_SECONDS old)
        2. Database (most recent price from last minute)
        3. Schwab API
        4. None (graceful failure)

        Note: ThetaData is NOT used for live prices - it only has historical data.

        Args:
            ticker: Ticker symbol (e.g., "SPX", "MES1")

        Returns:
            Price as float, or None if unavailable from all sources
        """
        # 1. Check memory cache (if fresh)
        price = self._get_cached_price(ticker)
        if price is not None:
            log_debug(f"Price for {ticker}: ${price:.2f} (cache)")
            return price

        # 2. Try database
        price = await self._get_db_price(ticker)
        if price is not None:
            log_debug(f"Price for {ticker}: ${price:.2f} (DB)")
            return price

        # 3. Try Schwab API
        price = self._get_schwab_price(ticker)
        if price is not None:
            log_debug(f"Price for {ticker}: ${price:.2f} (Schwab)")
            # Store to DB and cache
            await self.on_price_update(ticker, price, "SCHWAB")
            return price

        # 4. Try ThetaData (last resort for live data)
        price = await self._get_thetadata_price(ticker)
        if price is not None:
            log_debug(f"Price for {ticker}: ${price:.2f} (ThetaData)")
            await self.on_price_update(ticker, price, "THETADATA")
            return price

        # 5. Graceful failure
        log_warning(f"No price available for {ticker} from any source")
        return None

    async def on_price_update(
        self,
        ticker: str,
        price: float,
        source: str,
        timeframe: Optional[str] = None,
        trigger_trade_monitoring: bool = True,
    ) -> dict:
        """
        Handle price update - triggers all downstream events.

        This is the single entry point for all price updates. It handles:
        1. Store to database
        2. Update in-memory cache
        3. Broadcast to WebSocket clients
        4. Trigger trade monitoring (if enabled)

        Args:
            ticker: Ticker symbol
            price: Current price
            source: Price source (e.g., "SCHWAB", "THETADATA")
            timeframe: Optional timeframe (e.g., "1m", "5m")
            trigger_trade_monitoring: Whether to check trades (default True)

        Returns:
            Dict with processing results
        """
        # Delegate to existing price_processor for now
        # This keeps the downstream logic intact while we consolidate
        from services.price_processor import process_price_update

        db_pool = self.get_db_pool() if self.get_db_pool else None
        trading_engine = (
            self.get_trading_engine()
            if self.get_trading_engine and trigger_trade_monitoring
            else None
        )
        kokoro_tts = self.get_kokoro_tts() if self.get_kokoro_tts else None

        return await process_price_update(
            ticker=ticker,
            price=price,
            source=source,
            db_pool=db_pool,
            underlying_prices_cache=self.underlying_prices_cache,
            trading_engine=trading_engine,
            kokoro_tts=kokoro_tts,
            timeframe=timeframe,
        )

    async def get_historical_prices(
        self,
        ticker: str,
        target_date: date,
        interval_ms: int = None,
    ) -> List[Dict[str, Any]]:
        """
        Get historical prices for backtesting.

        Uses same fallback chain as live data:
        1. Database (primary source for historical data)
        2. ThetaData (if not in DB)

        Args:
            ticker: Ticker symbol (e.g., "SPX")
            target_date: Date to fetch prices for
            interval_ms: Interval in milliseconds (default: PRICE_INTERVAL_SECONDS * 1000)

        Returns:
            List of price dicts: [{"timestamp": datetime, "price": float}, ...]
        """
        if interval_ms is None:
            interval_ms = PRICE_INTERVAL_SECONDS * 1000

        tz = pytz.timezone("America/Los_Angeles")

        # 1. Try database first
        prices = await self._get_db_historical_prices(ticker, target_date, tz)
        if prices:
            log_info(f"Loaded {len(prices)} historical prices for {ticker} from DB")
            return prices

        # 2. Fallback to ThetaData
        prices = await self._get_thetadata_historical_prices(ticker, target_date, interval_ms)
        if prices:
            log_info(f"Loaded {len(prices)} historical prices for {ticker} from ThetaData")
            # Store to DB for future use
            await self._store_historical_prices(ticker, prices)
            return prices

        log_warning(f"No historical prices available for {ticker} on {target_date}")
        return []

    # =========================================================================
    # Private methods - Fallback chain implementations
    # =========================================================================

    def _get_cached_price(self, ticker: str) -> Optional[float]:
        """Get price from memory cache if fresh."""
        if ticker not in self.underlying_prices_cache:
            return None

        cache_entry = self.underlying_prices_cache[ticker]
        price = cache_entry.get("price")
        last_update = cache_entry.get("last_update")

        if price is None or last_update is None:
            return None

        # Check if cache is stale
        age = (datetime.now(pytz.UTC) - last_update).total_seconds()
        if age > PRICE_CACHE_TTL_SECONDS:
            return None

        return price

    async def _get_db_price(self, ticker: str) -> Optional[float]:
        """Get most recent price from database."""
        db_pool = self.get_db_pool() if self.get_db_pool else None
        if not db_pool:
            return None

        try:
            # Get most recent price within last minute
            row = await db_pool.fetchrow(
                """
                SELECT price, created_at
                FROM prices
                WHERE ticker = $1
                  AND created_at > NOW() - INTERVAL '1 minute'
                ORDER BY created_at DESC
                LIMIT 1
                """,
                ticker,
            )
            if row:
                return float(row["price"])
        except Exception as e:
            log_error(f"DB price lookup failed for {ticker}: {e}")

        return None

    def _get_schwab_price(self, ticker: str) -> Optional[float]:
        """Get price from Schwab API."""
        if not self.get_schwab_client:
            return None

        schwab_client = self.get_schwab_client()
        if not schwab_client:
            return None

        # Map ticker to Schwab symbol
        schwab_symbol = self._get_schwab_symbol(ticker)
        if not schwab_symbol:
            return None

        try:
            return schwab_client.get_underlying_price(schwab_symbol)
        except Exception as e:
            log_error(f"Schwab price fetch failed for {ticker}: {e}")
            return None

    async def _get_thetadata_price(self, ticker: str) -> Optional[float]:
        """
        Get price from ThetaData.

        IMPORTANT: ThetaData only has HISTORICAL data - it never has today's prices.
        This method should NOT be called for live/intraday prices. It's only useful
        for fetching yesterday's closing price or earlier historical data.

        For live prices, use Schwab API instead.
        """
        # ThetaData never has today's prices - don't even try during market hours
        # This prevents spamming the API with requests that will always fail
        log_debug(f"Skipping ThetaData for {ticker} - ThetaData has no live/today data")
        return None

    def _get_schwab_symbol(self, ticker: str) -> Optional[str]:
        """Map internal ticker to Schwab symbol."""
        # Check cache for mapping
        if ticker in self.underlying_prices_cache:
            return self.underlying_prices_cache[ticker].get("schwab_symbol")

        # Standard mappings
        mappings = {
            "SPX": "$SPX",
            "SPY": "SPY",
            "QQQ": "QQQ",
            "MES1": "/MES",
            "MNQ1": "/MNQ",
            "ES1": "/ES",
            "NQ1": "/NQ",
        }
        return mappings.get(ticker)

    async def _get_db_historical_prices(
        self,
        ticker: str,
        target_date: date,
        tz,
    ) -> List[Dict[str, Any]]:
        """Load historical prices from database."""
        db_pool = self.get_db_pool() if self.get_db_pool else None
        if not db_pool:
            return []

        try:
            rows = await db_pool.fetch(
                """
                SELECT price, created_at as timestamp
                FROM prices
                WHERE ticker = $1
                  AND DATE(created_at AT TIME ZONE $2) = $3
                  AND source IN ('SCHWAB', 'THETADATA')
                ORDER BY created_at
                """,
                ticker,
                str(tz),
                target_date,
            )
            return [{"timestamp": row["timestamp"], "price": float(row["price"])} for row in rows]
        except Exception as e:
            log_error(f"DB historical price lookup failed for {ticker}: {e}")
            return []

    async def _get_thetadata_historical_prices(
        self,
        ticker: str,
        target_date: date,
        interval_ms: int,
    ) -> List[Dict[str, Any]]:
        """Fetch historical prices from ThetaData."""
        try:
            from brokers.thetadata.client import get_theta_client

            theta_client = get_theta_client()
            if not await theta_client.health_check():
                log_warning("ThetaData terminal not available for historical prices")
                return []

            log_info(f"Fetching historical prices for {ticker} on {target_date} from ThetaData...")
            return await theta_client.get_historical_index_prices(
                ticker=ticker,
                target_date=target_date,
                interval_ms=interval_ms,
            )
        except Exception as e:
            log_error(f"ThetaData historical price fetch failed: {e}")
            return []

    async def _store_historical_prices(
        self,
        ticker: str,
        prices: List[Dict[str, Any]],
    ) -> None:
        """Store fetched historical prices to database for future use."""
        db_pool = self.get_db_pool() if self.get_db_pool else None
        if not db_pool or not prices:
            return

        log_info(f"Storing {len(prices)} historical prices to DB for {ticker}...")

        try:
            for price_data in prices:
                await db_pool.execute(
                    """
                    INSERT INTO prices (ticker, price, created_at, source)
                    VALUES ($1, $2, $3, 'THETADATA')
                    ON CONFLICT (ticker, created_at, source) DO NOTHING
                    """,
                    ticker,
                    price_data["price"],
                    price_data["timestamp"],
                )
        except Exception as e:
            log_error(f"Failed to store historical prices: {e}")


# Singleton instance
_price_service: Optional[PriceService] = None


def get_price_service() -> Optional[PriceService]:
    """Get global PriceService instance."""
    return _price_service


def init_price_service(
    get_db_pool: Callable,
    get_schwab_client: Callable = None,
    underlying_prices_cache: Dict[str, dict] = None,
    get_trading_engine: Callable = None,
    get_kokoro_tts: Callable = None,
) -> PriceService:
    """
    Initialize global PriceService instance.

    Args:
        get_db_pool: Function that returns database connection pool
        get_schwab_client: Function that returns Schwab client
        underlying_prices_cache: In-memory cache dict
        get_trading_engine: Function that returns trading engine
        get_kokoro_tts: Function that returns TTS instance

    Returns:
        Initialized PriceService instance
    """
    global _price_service
    _price_service = PriceService(
        get_db_pool=get_db_pool,
        get_schwab_client=get_schwab_client,
        underlying_prices_cache=underlying_prices_cache,
        get_trading_engine=get_trading_engine,
        get_kokoro_tts=get_kokoro_tts,
    )
    log_info(f"PriceService initialized (interval={PRICE_INTERVAL_SECONDS}s)")
    return _price_service
