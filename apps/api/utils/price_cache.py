"""
Price Cache Utilities

Manages in-memory price caches for underlying assets (SPX, MES, MNQ).
"""

from datetime import datetime
from typing import Optional

from utils.logger import log_info, log_warning, log_error


# Ticker mapping: TradingView -> Schwab
# Used to map level tickers to Schwab API symbols
# NOTE: Keys must match normalized format (no trailing !) from alert_parser
TICKER_MAP = {
    "MES1": "/MESH25",  # March 2025 - update on contract roll
    "MNQ1": "/NQH25",  # March 2025 - update on contract roll (NQ not MNQ)
    "SPX": "$SPX",
    "$SPX": "$SPX",
}


def create_underlying_prices_cache() -> dict:
    """
    Create the initial underlying prices cache structure.

    Returns:
        Cache dict with ticker -> {price, schwab_symbol, last_update}
    """
    return {
        "MES1": {"price": None, "schwab_symbol": "/MESH25", "last_update": None},  # March 2025
        "MNQ1": {
            "price": None,
            "schwab_symbol": "/NQH25",
            "last_update": None,
        },  # March 2025 (NQ not MNQ)
        "SPX": {"price": None, "schwab_symbol": "$SPX", "last_update": None},
    }


def create_option_quotes_cache() -> dict:
    """
    Create the initial option quotes cache structure.

    Returns:
        Cache dict with ticker -> direction -> {strikes, last_update}
    """
    return {
        "SPX": {
            "bullish": {"strikes": [], "last_update": None},
            "bearish": {"strikes": [], "last_update": None},
        }
    }


def create_spx_price_cache() -> dict:
    """
    Create the initial SPX reference price cache structure.

    Returns:
        Cache dict with price, date, timestamp
    """
    return {"price": None, "date": None, "timestamp": None}


def get_cached_price(ticker: str, underlying_prices_cache: dict) -> Optional[float]:
    """
    Get the cached price for a ticker.

    Handles ticker mapping (e.g., "MES1" -> "MES1!") and returns
    the most recent polled price from the cache.

    Args:
        ticker: Ticker symbol (e.g., "MES1!", "MES1", "SPX")
        underlying_prices_cache: The underlying prices cache dict

    Returns:
        Current price or None if not available
    """
    # Normalize ticker (handle variations like MES1 vs MES1!)
    normalized = ticker
    if ticker in TICKER_MAP:
        # Map to canonical form used in cache
        for cache_ticker in underlying_prices_cache.keys():
            if TICKER_MAP.get(ticker) == TICKER_MAP.get(cache_ticker):
                normalized = cache_ticker
                break

    # Get from cache
    if normalized in underlying_prices_cache:
        return underlying_prices_cache[normalized]["price"]

    return None


async def load_latest_prices_from_db(db_pool, underlying_prices_cache: dict, spx_price_cache: dict):
    """
    Load the latest prices from the database into the in-memory cache.
    Called on startup and can be called manually to refresh.

    Args:
        db_pool: Database connection pool
        underlying_prices_cache: Cache for underlying prices
        spx_price_cache: Cache for SPX reference price
    """
    if not db_pool:
        log_warning("Cannot load prices: database not available")
        return

    try:
        # Get latest price for each ticker
        for ticker in underlying_prices_cache.keys():
            # Get most recent price for this ticker from any source
            row = await db_pool.fetchrow(
                """
                SELECT price, source, created_at
                FROM underlying_prices
                WHERE ticker = $1
                ORDER BY created_at DESC
                LIMIT 1
            """,
                ticker,
            )

            if row:
                underlying_prices_cache[ticker]["price"] = float(row["price"])
                underlying_prices_cache[ticker]["last_update"] = row["created_at"]
                log_info(
                    f"Loaded price from DB: {ticker} = ${row['price']:.2f} (source: {row['source']})"
                )

        # Load SPX reference price from TV-CAG (prev close) or TV-OAG (legacy) source (only if from today)
        today = datetime.now().date()
        ref_row = await db_pool.fetchrow(
            """
            SELECT price, created_at, source
            FROM underlying_prices
            WHERE ticker = 'SPX' AND source IN ('TV-CAG', 'TV-OAG')
                AND DATE(created_at) = $1
            ORDER BY created_at DESC
            LIMIT 1
        """,
            today,
        )

        if ref_row:
            spx_price_cache["price"] = float(ref_row["price"])
            spx_price_cache["date"] = ref_row["created_at"].date()
            spx_price_cache["timestamp"] = ref_row["created_at"]
            log_info(
                f"Loaded SPX reference price cache: ${spx_price_cache['price']:.2f} from {ref_row['source']}"
            )

    except Exception as e:
        log_error(f"Error loading prices from database: {e}")
