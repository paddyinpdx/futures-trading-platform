"""
Price Cache Utilities

Manages in-memory price caches for underlying assets (SPX, MES, MNQ).
"""

from datetime import datetime

from utils.logger import log_error, log_info, log_warning

# Ticker mapping: TradingView -> Schwab
# Used to map level tickers to Schwab API symbols
# NOTE: Keys must match normalized format (no trailing !) from alert_parser
# Using continuous contract symbols - Schwab auto-resolves to front month
TICKER_MAP = {
    "MES1": "/MES",  # Continuous contract - Schwab returns as /MESH26 etc.
    "MNQ1": "/NQ",  # Continuous contract - Schwab returns as /NQH26 etc. (NQ not MNQ)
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
        "MES1": {"price": None, "schwab_symbol": "/MES", "last_update": None},
        "MNQ1": {"price": None, "schwab_symbol": "/NQ", "last_update": None},
        "SPX": {"price": None, "schwab_symbol": "$SPX", "last_update": None},
    }


def create_option_quotes_cache() -> dict:
    """
    Create the initial option quotes cache structure.

    Returns:
        Cache dict with ticker -> direction -> {strikes, last_update}
        Also includes _status for tracking fetch errors
    """
    return {
        "SPX": {
            "bullish": {"strikes": [], "last_update": None},
            "bearish": {"strikes": [], "last_update": None},
        },
        "_status": {
            "last_error": None,  # e.g., "schwab_unavailable", "outside_rth", "no_price"
            "last_error_time": None,
            "last_success_time": None,
        },
    }


def create_spx_price_cache() -> dict:
    """
    Create the initial SPX reference price cache structure.

    Returns:
        Cache dict with price, date, timestamp
    """
    return {"price": None, "date": None, "timestamp": None}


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
