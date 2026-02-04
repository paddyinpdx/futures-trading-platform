"""
Price Utilities

Helper functions for fetching current and historical prices for SPX and other tickers.
Uses repository layer for database queries with Schwab API fallback.
"""

from datetime import date, datetime
from typing import TYPE_CHECKING, Optional, Protocol

import asyncpg
import pytz

from repositories import Repositories
from utils.logger import log_error, log_info, log_warning

if TYPE_CHECKING:

    class SchwabClient(Protocol):
        """Protocol for Schwab client interface."""

        def get_underlying_price(self, symbol: str) -> Optional[float]: ...
        def get_underlying_open_price(self, symbol: str) -> Optional[float]: ...

    class TradingEngineProtocol(Protocol):
        """Protocol for trading engine with Schwab clients."""

        schwab_clients: dict[str, "SchwabClient"]


# Cache for SPX opening price (fetched once per day)
_spx_open_price_cache: Optional[float] = None
_spx_open_price_date: Optional[date] = None
_spx_open_price_timestamp: Optional[datetime] = None


def get_spx_open_price_timestamp() -> Optional[datetime]:
    """Get the timestamp of when the cached SPX open price was fetched."""
    return _spx_open_price_timestamp


async def get_current_spx_price(
    db_pool: "asyncpg.Pool[asyncpg.Record]", trading_engine: Optional["TradingEngineProtocol"]
) -> float:
    """
    Get most recent SPX price from underlying_prices table.

    Uses PriceRepository for database queries with Schwab API fallback.

    Args:
        db_pool: Database connection pool
        trading_engine: Trading engine (for Schwab API fallback)

    Returns:
        Current SPX price as float

    Raises:
        ValueError: If no price data is available
    """
    repos = Repositories.create(db_pool)
    price = await repos.prices.get_current_spx_price()

    if price is not None:
        return price

    # Final fallback to Schwab API if no database data
    if trading_engine and hasattr(trading_engine, "schwab_clients"):
        schwab_clients = trading_engine.schwab_clients
        if schwab_clients:
            schwab_client = next(iter(schwab_clients.values()))
            try:
                schwab_price: Optional[float] = schwab_client.get_underlying_price("$SPX")
                if schwab_price is not None:
                    return schwab_price
            except Exception as e:  # noqa: BLE001 - schwab-py library exceptions vary
                log_error(f"Failed to get underlying price from Schwab: {e}")

    raise ValueError("No SPX price data available")


def get_spx_open_price(
    trading_engine: Optional["TradingEngineProtocol"],
) -> Optional[float]:
    """
    Get SPX opening price for today (cached, fetched only once per day).

    Args:
        trading_engine: Trading engine for Schwab client access

    Returns:
        Opening price or None if unavailable
    """
    global _spx_open_price_cache, _spx_open_price_date, _spx_open_price_timestamp

    today = datetime.now().date()

    # Return cached value if it's from today
    if _spx_open_price_cache is not None and _spx_open_price_date == today:
        return _spx_open_price_cache

    # Fetch new opening price
    if trading_engine and trading_engine.schwab_clients:
        schwab_client = next(iter(trading_engine.schwab_clients.values()))
        try:
            open_price: Optional[float] = schwab_client.get_underlying_open_price("$SPX")
            if open_price:
                _spx_open_price_cache = open_price
                _spx_open_price_date = today
                _spx_open_price_timestamp = datetime.now(pytz.UTC)
                log_info(f"Fetched SPX opening price: ${open_price:.2f}")
                return open_price
        except Exception as e:  # noqa: BLE001 - schwab-py library exceptions vary
            log_warning(f"Failed to get SPX opening price: {e}")

    return None


async def get_reference_close_price(db_pool: asyncpg.Pool, ticker: str) -> Optional[float]:
    """
    Get most recent previous RTH close price for a ticker from levels table.

    Uses LevelRepository for database queries.

    Uses CAG/KDL sources (Close and Gaps / Key Daily Levels indicators).
    - SPX uses 'prior_close' (from CAG indicator)
    - MES/MNQ use 'prior_rth_close' (from KDL indicator)

    Used for daily % calculation in header.

    Args:
        db_pool: Database connection pool
        ticker: Ticker symbol (e.g., "SPX", "MES1!")

    Returns:
        Close price or None if not found
    """
    # Determine level name based on ticker (business logic)
    ticker_clean = ticker.replace("!", "")
    level_name = "prior_close" if ticker_clean == "SPX" else "prior_rth_close"

    repos = Repositories.create(db_pool)
    return await repos.levels.get_level_price(ticker, level_name)


async def get_ticker_price(db_pool: asyncpg.Pool, ticker: str) -> Optional[float]:
    """
    Get most recent price for any ticker from underlying_prices.

    Uses PriceRepository for database queries.

    Args:
        db_pool: Database connection pool
        ticker: Ticker symbol (e.g., "MES1!", "MNQ1!")

    Returns:
        Price or None if not found
    """
    repos = Repositories.create(db_pool)
    return await repos.prices.get_ticker_price(ticker)
