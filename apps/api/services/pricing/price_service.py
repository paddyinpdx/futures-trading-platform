"""
Price Service - Single source of truth for fetching prices.

This is a pure service that fetches prices:
- Live prices (no timestamp): Schwab API only
- Historical prices (with timestamp): DB → ThetaData fallback

The service has NO SIDE EFFECTS for live prices. Historical prices
are cached to DB when fetched from ThetaData (lazy loading).

Usage:
    # Live price
    price, source = await price_service.get_price("SPX")

    # Historical price
    price, source = await price_service.get_price("SPX", at=some_datetime)

    # All prices for a date (backtesting)
    prices = await price_service.get_historical_prices("SPX", date(2025, 1, 15))
"""

from datetime import date, datetime
from typing import Any, Callable, Dict, List, Optional

import pytz

from utils.logger import log_debug, log_error, log_info, log_warning

# Single source of truth for price polling interval (5 seconds)
PRICE_INTERVAL_SECONDS = 5


class PriceService:
    """
    Pure price fetching service.

    - Live prices: Schwab API (no DB lookup - that's historical data)
    - Historical prices: DB → ThetaData fallback
    """

    def __init__(
        self,
        get_db_pool: Callable,
        get_schwab_client: Callable = None,
    ):
        """
        Initialize price service.

        Args:
            get_db_pool: Function that returns database connection pool
            get_schwab_client: Function that returns Schwab client (optional)
        """
        self.get_db_pool = get_db_pool
        self.get_schwab_client = get_schwab_client

    async def get_price(
        self,
        ticker: str,
        at: datetime = None,
    ) -> tuple[Optional[float], Optional[str]]:
        """
        Get price for ticker.

        Args:
            ticker: Ticker symbol (e.g., "SPX", "MES1")
            at: None = live price (Schwab API)
                datetime = historical price (DB → ThetaData)

        Returns:
            Tuple of (price, source) or (None, None) if unavailable
            Source is "SCHWAB", "DB", or "THETADATA"
        """
        if at is None:
            return self._get_live_price(ticker)
        else:
            return await self._get_historical_price(ticker, at)

    async def get_historical_prices(
        self,
        ticker: str,
        target_date: date,
        interval_ms: int = None,
    ) -> List[Dict[str, Any]]:
        """
        Get all prices for a date (for backtesting).

        Uses fallback chain:
        1. Database (primary source for historical data)
        2. ThetaData (if not in DB, fetches and stores for future use)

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
            # Store to DB for future use (lazy loading cache)
            await self._store_historical_prices(ticker, prices)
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
        except Exception as e:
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

        Fallback chain: DB → ThetaData
        """
        # Try DB first
        price = await self._get_db_price(ticker, at)
        if price is not None:
            log_debug(f"Historical price for {ticker} at {at}: ${price:.2f} (DB)")
            return price, "DB"

        # Fallback to ThetaData
        price = await self._get_thetadata_price(ticker, at)
        if price is not None:
            log_debug(f"Historical price for {ticker} at {at}: ${price:.2f} (ThetaData)")
            # Store to DB for future lookups
            await self._store_price(ticker, price, at, "THETADATA")
            return price, "THETADATA"

        log_warning(f"No historical price available for {ticker} at {at}")
        return None, None

    async def _get_db_price(self, ticker: str, at: datetime) -> Optional[float]:
        """Get price from database at or near timestamp."""
        db_pool = self.get_db_pool() if self.get_db_pool else None
        if not db_pool:
            return None

        try:
            # Get nearest price within 30 seconds of requested time
            row = await db_pool.fetchrow(
                """
                SELECT price
                FROM prices
                WHERE ticker = $1
                  AND created_at BETWEEN $2 - INTERVAL '30 seconds' AND $2 + INTERVAL '30 seconds'
                ORDER BY ABS(EXTRACT(EPOCH FROM (created_at - $2)))
                LIMIT 1
                """,
                ticker,
                at,
            )
            if row:
                return float(row["price"])
        except Exception as e:
            log_error(f"DB price lookup failed for {ticker} at {at}: {e}")

        return None

    async def _get_thetadata_price(self, ticker: str, at: datetime) -> Optional[float]:
        """Fetch historical price from ThetaData at specific timestamp."""
        try:
            from brokers.thetadata.client import get_theta_client

            theta_client = get_theta_client()
            if not await theta_client.health_check():
                return None

            # Get prices for the date and find nearest to requested time
            target_date = at.date()
            prices = await theta_client.get_historical_index_prices(
                ticker=ticker,
                target_date=target_date,
                interval_ms=PRICE_INTERVAL_SECONDS * 1000,
            )

            if not prices:
                return None

            # Find price nearest to requested timestamp
            nearest = min(prices, key=lambda p: abs((p["timestamp"] - at).total_seconds()))
            return nearest["price"]

        except Exception as e:
            log_error(f"ThetaData price fetch failed for {ticker} at {at}: {e}")

        return None

    async def _store_price(
        self,
        ticker: str,
        price: float,
        timestamp: datetime,
        source: str,
    ) -> None:
        """Store a single price to database."""
        db_pool = self.get_db_pool() if self.get_db_pool else None
        if not db_pool:
            return

        try:
            await db_pool.execute(
                """
                INSERT INTO prices (ticker, price, created_at, source)
                VALUES ($1, $2, $3, $4)
                ON CONFLICT (ticker, created_at, source) DO NOTHING
                """,
                ticker,
                price,
                timestamp,
                source,
            )
        except Exception as e:
            log_error(f"Failed to store price: {e}")

    async def _get_db_historical_prices(
        self,
        ticker: str,
        target_date: date,
        tz,
    ) -> List[Dict[str, Any]]:
        """Load all historical prices for a date from database."""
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
        """Fetch all historical prices for a date from ThetaData."""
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
) -> PriceService:
    """
    Initialize global PriceService instance.

    Args:
        get_db_pool: Function that returns database connection pool
        get_schwab_client: Function that returns Schwab client

    Returns:
        Initialized PriceService instance
    """
    global _price_service
    _price_service = PriceService(
        get_db_pool=get_db_pool,
        get_schwab_client=get_schwab_client,
    )
    log_info(f"PriceService initialized (interval={PRICE_INTERVAL_SECONDS}s)")
    return _price_service
