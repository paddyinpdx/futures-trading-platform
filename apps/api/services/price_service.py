"""
Unified Price Service - Single source of truth for all price operations.

Two modes of operation:
1. start_polling(): Always fetches fresh from IBKR every 5 seconds (no cache/DB fallback)
2. get_price(): Uses fallback chain for one-off lookups (DB → IBKR)

The polling loop intentionally bypasses the cache because we want fresh live data
every 5 seconds. The fallback chain is only useful for one-off lookups where
hitting the broker unnecessarily would be wasteful.

When a price update arrives (from polling or webhook), triggers downstream events:
- Store to database
- Update in-memory cache
- Broadcast to WebSocket clients
- Trigger trade monitoring

This service provides identical behavior for live trading and backtesting.
"""

import asyncio
from datetime import date, tzinfo
from typing import TYPE_CHECKING, Callable, Optional

from constants.market import PT_TZ
from domain.types import (
    PriceTimestampRow,
    PriceUpdateResultDict,
    TradingEngineProtocol,
)

if TYPE_CHECKING:
    import asyncpg

    from brokers.ibkr.client import IBKRClient

from repositories.prices import PriceRepository
from utils.instruments import is_market_hours_for_ticker
from utils.logger import log_debug, log_error, log_info, log_warning

# Polling interval in seconds
PRICE_POLLING_INTERVAL_SECONDS = 5

# Tickers to poll for prices (IBKR supports MES1/MNQ1)
PRICE_POLLING_TICKERS = ["MES1", "MNQ1"]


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
        get_db_pool: Optional[Callable[[], "asyncpg.Pool[asyncpg.Record]"]] = None,
        get_ibkr_client: Optional[Callable[[], Optional["IBKRClient"]]] = None,
        get_trading_engine: Optional[Callable[[], TradingEngineProtocol]] = None,
    ):
        self.get_db_pool = get_db_pool
        self.get_ibkr_client = get_ibkr_client
        self.get_trading_engine = get_trading_engine
        self._polling_task: Optional[asyncio.Task[None]] = None

    async def start_polling(self) -> None:
        """
        Start the price polling loop.

        Polls PRICE_POLLING_TICKERS every PRICE_POLLING_INTERVAL_SECONDS during market hours.
        Reads prices from IBKR's cached Ticker objects (updated in background by ib_async).
        Stores to DB, broadcasts to WebSocket, triggers trade monitoring.
        """
        log_info(
            f"Price polling started (interval={PRICE_POLLING_INTERVAL_SECONDS}s, "
            f"tickers={PRICE_POLLING_TICKERS})"
        )

        first_run = True

        while True:
            # Sleep first (except on first run to get prices immediately)
            if not first_run:
                await asyncio.sleep(PRICE_POLLING_INTERVAL_SECONDS)
            first_run = False

            # Attempt IBKR reconnection if disconnected
            ibkr_client = self._get_ibkr_client_instance()
            if ibkr_client and not ibkr_client.is_connected():
                try:
                    log_info("IBKR disconnected, attempting reconnection...")
                    await ibkr_client.connect()
                except Exception as e:  # noqa: BLE001 - IBKR reconnection attempt
                    log_error(f"IBKR reconnection failed: {e}")

            for ticker in PRICE_POLLING_TICKERS:
                try:
                    # Skip if outside market hours for this ticker
                    if not is_market_hours_for_ticker(ticker):
                        continue

                    # Read from IBKR's cached Ticker (non-blocking)
                    price = self._get_ibkr_price(ticker)

                    if price is not None:
                        # Process the price update (store to DB, broadcast, trade monitor)
                        await self.on_price_update(ticker, price, "IBKR")
                    else:
                        log_debug(f"No IBKR price available for {ticker}")

                except Exception as e:  # noqa: BLE001 - IBKR price read failure
                    log_error(f"IBKR price fetch failed for {ticker}: {e}")

    async def _fetch_price_with_source(self, ticker: str) -> tuple[Optional[float], str]:
        """
        Fetch price with source tracking (for one-off lookups, not polling).

        Uses DB → IBKR fallback. No in-memory cache check since:
        1. DB is updated every 5 seconds by polling anyway
        2. Cache adds complexity without benefit for async code

        Returns:
            Tuple of (price, source) where source is "DB", "IBKR", or "NONE"
        """
        # 1. Try database (updated every 5s by polling)
        price = await self._get_db_price(ticker)
        if price is not None:
            return price, "DB"

        # 2. Try IBKR (non-blocking read from cached Ticker)
        price = self._get_ibkr_price(ticker)
        if price is not None:
            return price, "IBKR"

        # 3. No price available
        log_warning(f"No price available for {ticker} from any source")
        return None, "NONE"

    async def get_price(self, ticker: str) -> Optional[float]:
        """
        Get current price with fallback chain (DB → IBKR → None).

        Note: This method only FETCHES the price. It does NOT store or broadcast.
        Use start_polling() for the full fetch-store-broadcast cycle.

        Args:
            ticker: Ticker symbol (e.g., "MES1", "MNQ1")

        Returns:
            Price as float, or None if unavailable from all sources
        """
        price, source = await self._fetch_price_with_source(ticker)
        if price is not None:
            log_debug(f"Price for {ticker}: ${price:.2f} ({source})")
        return price

    async def on_price_update(
        self,
        ticker: str,
        price: float,
        source: str,
        trigger_trade_monitoring: bool = True,
    ) -> PriceUpdateResultDict:
        """
        Handle price update - triggers all downstream events.

        This is the single entry point for all price updates. It handles:
        1. Store to database
        2. Broadcast to WebSocket clients
        3. Trigger trade monitoring (if enabled)

        Args:
            ticker: Ticker symbol
            price: Current price
            source: Price source (e.g., "SCHWAB", "DATABENTO")
            trigger_trade_monitoring: Whether to check trades (default True)

        Returns:
            Dict with processing results
        """
        from services.price_processor import process_price_update

        db_pool = self.get_db_pool() if self.get_db_pool is not None else None
        trading_engine = (
            self.get_trading_engine()
            if self.get_trading_engine and trigger_trade_monitoring
            else None
        )
        return await process_price_update(
            ticker=ticker,
            price=price,
            source=source,
            db_pool=db_pool,
            trading_engine=trading_engine,
        )

    async def get_historical_prices(
        self,
        ticker: str,
        target_date: date,
        interval_ms: Optional[int] = None,
    ) -> list[PriceTimestampRow]:
        """
        Get historical prices for backtesting.

        Loads from database (primary source for historical data).

        Args:
            ticker: Ticker symbol (e.g., "SPX")
            target_date: Date to fetch prices for
            interval_ms: Interval in milliseconds (default: PRICE_POLLING_INTERVAL_SECONDS * 1000)

        Returns:
            List of price dicts: [{"timestamp": datetime, "price": float}, ...]
        """
        if interval_ms is None:
            interval_ms = PRICE_POLLING_INTERVAL_SECONDS * 1000

        tz = PT_TZ

        prices = await self._get_db_historical_prices(ticker, target_date, tz)
        if prices:
            log_debug(f"Loaded {len(prices)} historical prices for {ticker} from DB")
            return prices

        log_warning(f"No historical prices available for {ticker} on {target_date}")
        return []

    # =========================================================================
    # Private methods - Price lookup implementations
    # =========================================================================

    async def _get_db_price(self, ticker: str) -> Optional[float]:
        """Get most recent price from database."""
        db_pool = self.get_db_pool() if self.get_db_pool is not None else None
        if not db_pool:
            return None

        try:
            price_repo = PriceRepository(db_pool)
            result = await price_repo.get_recent_price(ticker, max_age_seconds=10)
            if result:
                return float(result["price"])
        except Exception as e:  # noqa: BLE001 - DB lookup failure
            log_error(f"DB price lookup failed for {ticker}: {e}")

        return None

    def _get_ibkr_client_instance(self) -> Optional["IBKRClient"]:
        """Get the IBKRClient instance (if available)."""
        if not self.get_ibkr_client:
            return None
        return self.get_ibkr_client()

    def _get_ibkr_price(self, ticker: str) -> Optional[float]:
        """Get price from IBKR (non-blocking read from cached Ticker)."""
        ibkr_client = self._get_ibkr_client_instance()
        if not ibkr_client or not ibkr_client.is_connected():
            return None

        return ibkr_client.get_price(ticker)

    async def _get_db_historical_prices(
        self,
        ticker: str,
        target_date: date,
        tz: tzinfo,
    ) -> list[PriceTimestampRow]:
        """Load historical prices from database."""
        db_pool = self.get_db_pool() if self.get_db_pool is not None else None
        if not db_pool:
            return []

        try:
            price_repo = PriceRepository(db_pool)
            return await price_repo.get_prices_for_date(ticker, target_date, str(tz))
        except Exception as e:  # noqa: BLE001 - DB lookup failure
            log_error(f"DB historical price lookup failed for {ticker}: {e}")
            return []


# Singleton instance
_price_service: Optional[PriceService] = None


def get_price_service() -> Optional[PriceService]:
    """Get global PriceService instance."""
    return _price_service


def init_price_service(
    get_db_pool: Callable[[], "asyncpg.Pool[asyncpg.Record]"],
    get_ibkr_client: Optional[Callable[[], Optional["IBKRClient"]]] = None,
    get_trading_engine: Optional[Callable[[], TradingEngineProtocol]] = None,
) -> PriceService:
    """Initialize global PriceService instance."""
    global _price_service
    _price_service = PriceService(
        get_db_pool=get_db_pool,
        get_ibkr_client=get_ibkr_client,
        get_trading_engine=get_trading_engine,
    )
    log_info(f"PriceService initialized (interval={PRICE_POLLING_INTERVAL_SECONDS}s)")
    return _price_service
