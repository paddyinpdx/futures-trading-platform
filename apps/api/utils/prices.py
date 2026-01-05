"""
Price Utilities

Helper functions for fetching current and historical prices for SPX and other tickers.
Uses database lookups with Schwab API fallback.
"""

from datetime import date, datetime
from typing import Optional

import pytz

from utils.logger import log_error, log_info, log_warning

# Cache for SPX opening price (fetched once per day)
_spx_open_price_cache: Optional[float] = None
_spx_open_price_date: Optional[date] = None
_spx_open_price_timestamp: Optional[datetime] = None


def get_spx_open_price_timestamp() -> Optional[datetime]:
    """Get the timestamp of when the cached SPX open price was fetched."""
    return _spx_open_price_timestamp


async def get_current_spx_price(db_pool, trading_engine) -> float:
    """
    Get most recent SPX price from underlying_prices or option_quotes tables.

    Args:
        db_pool: Database connection pool
        trading_engine: Trading engine (for Schwab API fallback)

    Returns:
        Current SPX price as float

    Raises:
        ValueError: If no price data is available
    """
    # Query both tables and get the most recent price
    result = await db_pool.fetchrow("""
        WITH latest_underlying AS (
            SELECT price, created_at as ts, 'underlying_prices' as source
            FROM underlying_prices
            WHERE ticker = 'SPX'
            ORDER BY created_at DESC
            LIMIT 1
        ),
        latest_option AS (
            SELECT underlying_price as price, quote_time as ts, 'option_quotes' as source
            FROM option_quotes
            WHERE symbol LIKE 'SPX%' OR symbol LIKE '$SPX%'
            ORDER BY quote_time DESC
            LIMIT 1
        )
        SELECT price, ts, source
        FROM (
            SELECT * FROM latest_underlying
            UNION ALL
            SELECT * FROM latest_option
        ) combined
        ORDER BY ts DESC
        LIMIT 1
    """)

    if result:
        return float(result["price"])

    # Final fallback to Schwab API if no database data
    if trading_engine and trading_engine.schwab_clients:
        schwab_client = next(iter(trading_engine.schwab_clients.values()))
        try:
            price = schwab_client.get_underlying_price("$SPX")
            if price is not None:
                return price
        except Exception as e:
            log_error(f"Failed to get underlying price from Schwab: {e}")

    raise ValueError("No SPX price data available")


def get_spx_open_price(trading_engine) -> Optional[float]:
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
            open_price = schwab_client.get_underlying_open_price("$SPX")
            if open_price:
                _spx_open_price_cache = open_price
                _spx_open_price_date = today
                _spx_open_price_timestamp = datetime.now(pytz.UTC)
                log_info(f"Fetched SPX opening price: ${open_price:.2f}")
                return open_price
        except Exception as e:
            log_warning(f"Failed to get SPX opening price: {e}")

    return None


async def get_reference_close_price(db_pool, ticker: str) -> Optional[float]:
    """
    Get most recent previous RTH close price for a ticker from levels table.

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
    # Strip "!" from ticker to match database storage
    ticker_clean = ticker.replace("!", "")

    # Determine level name based on ticker
    level_name = "prior_close" if ticker_clean == "SPX" else "prior_rth_close"

    result = await db_pool.fetchrow(
        """
        SELECT price
        FROM levels
        WHERE ticker = $1 AND name = $2
        ORDER BY created_at DESC
        LIMIT 1
    """,
        ticker_clean,
        level_name,
    )

    if result:
        return float(result["price"])
    return None


async def get_ticker_price(db_pool, ticker: str) -> Optional[float]:
    """
    Get most recent price for any ticker from underlying_prices.

    Args:
        db_pool: Database connection pool
        ticker: Ticker symbol (e.g., "MES1!", "MNQ1!")

    Returns:
        Price or None if not found
    """
    # Strip "!" from ticker for consistent storage
    ticker_clean = ticker.replace("!", "")

    result = await db_pool.fetchrow(
        """
        SELECT price
        FROM underlying_prices
        WHERE ticker = $1
        ORDER BY created_at DESC
        LIMIT 1
    """,
        ticker_clean,
    )

    if result:
        return float(result["price"])
    return None
