"""
Price Cache Utilities

Manages SPX reference price cache (previous close for gap calculations).
"""

from datetime import datetime

from utils.logger import log_error, log_info, log_warning


def create_spx_price_cache() -> dict:
    """
    Create the initial SPX reference price cache structure.

    Returns:
        Cache dict with price, date, timestamp
    """
    return {"price": None, "date": None, "timestamp": None}


async def load_spx_price_from_db(db_pool, spx_price_cache: dict):
    """
    Load SPX reference price from database on startup.

    Args:
        db_pool: Database connection pool
        spx_price_cache: Cache for SPX reference price
    """
    if not db_pool:
        log_warning("Cannot load SPX reference price: database not available")
        return

    try:
        # Load SPX reference price from TV-CAG (prev close) or TV-OAG (legacy) source
        # Only if from today
        today = datetime.now().date()
        ref_row = await db_pool.fetchrow(
            """
            SELECT price, created_at, source
            FROM prices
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
                f"Loaded SPX reference price: ${spx_price_cache['price']:.2f} from {ref_row['source']}"
            )

    except Exception as e:
        log_error(f"Error loading SPX reference price from database: {e}")
