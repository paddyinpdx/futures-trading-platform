"""
Price Service - Single source of truth for fetching prices.

This is a pure service that fetches prices:
- Live prices: via IBKR (handled by PriceService in services/price_service.py)
- Historical prices (with timestamp): DB lookup

Usage:
    # Historical price
    price, source = await price_service.get_price("MES1", at=some_datetime)

    # All prices for a date (backtesting)
    prices = await price_service.get_historical_prices("MES1", date(2025, 1, 15))
"""

from datetime import date, datetime, tzinfo
from typing import TYPE_CHECKING, Callable, Optional

from constants.market import PT_TZ
from domain.types import PriceTimestampRow
from repositories.prices import PriceRepository

if TYPE_CHECKING:
    import asyncpg
from utils.logger import log_debug, log_error, log_info, log_warning

# Single source of truth for price polling interval (5 seconds)
PRICE_INTERVAL_SECONDS = 5


class PriceFetcher:
    """
    Pure price fetching service.

    - Live prices: handled by PriceService (IBKR streaming)
    - Historical prices: DB lookup
    """

    def __init__(
        self,
        get_db_pool: Optional[Callable[[], "asyncpg.Pool[asyncpg.Record]"]] = None,
    ):
        """
        Initialize price service.

        Args:
            get_db_pool: Function that returns database connection pool (optional)
        """
        self.get_db_pool = get_db_pool

    async def get_price(
        self,
        ticker: str,
        at: Optional[datetime] = None,
    ) -> tuple[Optional[float], Optional[str]]:
        """
        Get price for ticker.

        Args:
            ticker: Ticker symbol (e.g., "MES1")
            at: None = no live price available from this service
                datetime = historical price (DB)

        Returns:
            Tuple of (price, source) or (None, None) if unavailable
            Source is "DB" for historical prices
        """
        if at is None:
            log_debug(f"Live price not available via PriceFetcher for {ticker}")
            return None, None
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
            ticker: Ticker symbol (e.g., "MES1")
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
) -> PriceFetcher:
    """
    Initialize global PriceFetcher instance.

    Args:
        get_db_pool: Function that returns database connection pool

    Returns:
        Initialized PriceFetcher instance
    """
    global _price_service
    _price_service = PriceFetcher(
        get_db_pool=get_db_pool,
    )
    log_info(f"PriceFetcher initialized (interval={PRICE_INTERVAL_SECONDS}s)")
    return _price_service
