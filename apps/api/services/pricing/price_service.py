"""
Price Service - Single source of truth for fetching prices.

This is a pure service that fetches prices:
- Live prices (no timestamp): Schwab API only
- Historical prices (with timestamp): DB lookup

Usage:
    # Live price
    price, source = await price_service.get_price("SPX")

    # Historical price
    price, source = await price_service.get_price("SPX", at=some_datetime)

    # All prices for a date (backtesting)
    prices = await price_service.get_historical_prices("SPX", date(2025, 1, 15))
"""

from datetime import date, datetime, tzinfo
from typing import TYPE_CHECKING, Callable, Optional

from constants.market import PT_TZ
from domain.types import PriceTimestampRow, SchwabClientProtocol
from repositories.prices import PriceRepository

if TYPE_CHECKING:
    import asyncpg
from utils.logger import log_debug, log_error, log_info, log_warning

# Single source of truth for price polling interval (5 seconds)
PRICE_INTERVAL_SECONDS = 5


class PriceFetcher:
    """
    Pure price fetching service.

    - Live prices: Schwab API (no DB lookup - that's historical data)
    - Historical prices: DB lookup
    """

    def __init__(
        self,
        get_db_pool: Optional[Callable[[], "asyncpg.Pool[asyncpg.Record]"]] = None,
        get_schwab_client: Optional[
            Callable[[], SchwabClientProtocol]
        ] = None,  # External Schwab lib
    ):
        """
        Initialize price service.

        Args:
            get_db_pool: Function that returns database connection pool (optional)
            get_schwab_client: Function that returns Schwab client (optional)
        """
        self.get_db_pool = get_db_pool
        self.get_schwab_client = get_schwab_client

    async def get_price(
        self,
        ticker: str,
        at: Optional[datetime] = None,
    ) -> tuple[Optional[float], Optional[str]]:
        """
        Get price for ticker.

        Args:
            ticker: Ticker symbol (e.g., "SPX", "MES1")
            at: None = live price (Schwab API)
                datetime = historical price (DB)

        Returns:
            Tuple of (price, source) or (None, None) if unavailable
            Source is "SCHWAB" or "DB"
        """
        if at is None:
            return self._get_live_price(ticker)
        else:
            return await self._get_historical_price(ticker, at)

    async def get_historical_prices(
        self,
        ticker: str,
        target_date: date,
        interval_ms: Optional[int] = None,
    ) -> list[PriceTimestampRow]:
        """
        Get all prices for a date (for backtesting).

        Loads from database (primary source for historical data).

        Args:
            ticker: Ticker symbol (e.g., "SPX")
            target_date: Date to fetch prices for
            interval_ms: Interval in milliseconds (default: PRICE_INTERVAL_SECONDS * 1000)

        Returns:
            List of price dicts: [{"timestamp": datetime, "price": float}, ...]
        """
        if interval_ms is None:
            interval_ms = PRICE_INTERVAL_SECONDS * 1000

        tz = PT_TZ

        prices = await self._get_db_historical_prices(ticker, target_date, tz)
        if prices:
            log_debug(f"Loaded {len(prices)} historical prices for {ticker} from DB")
            return prices

        log_warning(f"No historical prices available for {ticker} on {target_date}")
        return []

    # =========================================================================
    # Private methods - Live prices
    # =========================================================================

    def _get_live_price(self, ticker: str) -> tuple[Optional[float], Optional[str]]:
        """
        Get live price from Schwab API.

        No DB lookup - DB contains historical data, not live prices.
        """
        if not self.get_schwab_client:
            log_warning(f"No Schwab client configured for live price: {ticker}")
            return None, None

        schwab_client = self.get_schwab_client()
        if not schwab_client:
            log_warning(f"Schwab client not available for live price: {ticker}")
            return None, None

        schwab_symbol = self._get_schwab_symbol(ticker)
        if not schwab_symbol:
            log_warning(f"No Schwab symbol mapping for ticker: {ticker}")
            return None, None

        try:
            price = schwab_client.get_underlying_price(schwab_symbol)
            if price is not None:
                log_debug(f"Live price for {ticker}: ${price:.2f} (Schwab)")
                return price, "SCHWAB"
        except Exception as e:  # noqa: BLE001 - Schwab API failure
            log_error(f"Schwab price fetch failed for {ticker}: {e}")

        return None, None

    def _get_schwab_symbol(self, ticker: str) -> Optional[str]:
        """Map internal ticker to Schwab symbol."""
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

    # =========================================================================
    # Private methods - Historical prices
    # =========================================================================

    async def _get_historical_price(
        self,
        ticker: str,
        at: datetime,
    ) -> tuple[Optional[float], Optional[str]]:
        """
        Get historical price at specific timestamp.

        Looks up price in DB.
        """
        # Try DB first
        price = await self._get_db_price(ticker, at)
        if price is not None:
            log_debug(f"Historical price for {ticker} at {at}: ${price:.2f} (DB)")
            return price, "DB"

        log_warning(f"No historical price available for {ticker} at {at}")
        return None, None

    async def _get_db_price(self, ticker: str, at: datetime) -> Optional[float]:
        """Get price from database at or near timestamp."""
        db_pool = self.get_db_pool() if self.get_db_pool is not None else None
        if not db_pool:
            return None

        try:
            price_repo = PriceRepository(db_pool)
            return await price_repo.get_price_near_time(ticker, at)
        except Exception as e:  # noqa: BLE001 - DB lookup failure
            log_error(f"DB price lookup failed for {ticker} at {at}: {e}")

        return None

    async def _get_db_historical_prices(
        self,
        ticker: str,
        target_date: date,
        tz: tzinfo,
    ) -> list[PriceTimestampRow]:
        """Load all historical prices for a date from database."""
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
_price_service: Optional[PriceFetcher] = None


def get_price_service() -> Optional[PriceFetcher]:
    """Get global PriceFetcher instance."""
    return _price_service


def init_price_service(
    get_db_pool: Callable[[], "asyncpg.Pool[asyncpg.Record]"],
    get_schwab_client: Optional[Callable[[], SchwabClientProtocol]] = None,  # External Schwab lib
) -> PriceFetcher:
    """
    Initialize global PriceFetcher instance.

    Args:
        get_db_pool: Function that returns database connection pool
        get_schwab_client: Function that returns Schwab client

    Returns:
        Initialized PriceFetcher instance
    """
    global _price_service
    _price_service = PriceFetcher(
        get_db_pool=get_db_pool,
        get_schwab_client=get_schwab_client,
    )
    log_info(f"PriceFetcher initialized (interval={PRICE_INTERVAL_SECONDS}s)")
    return _price_service
