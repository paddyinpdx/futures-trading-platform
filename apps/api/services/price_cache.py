"""
Price Cache Utilities

Manages SPX reference price cache (previous close for gap calculations).
This module is a pure cache utility - no database access.
"""

from domain.types import JsonValue
from utils.logger import log_info


def create_spx_price_cache() -> dict[str, JsonValue]:
    """
    Create the initial SPX reference price cache structure.

    Returns:
        Cache dict with price, date, timestamp
    """
    return {"price": None, "date": None, "timestamp": None}


def update_spx_price_cache(
    spx_price_cache: dict[str, JsonValue],
    price_data: dict[str, JsonValue] | None,
) -> None:
    """
    Update SPX reference price cache with data from caller.

    Args:
        spx_price_cache: Cache dict to update
        price_data: Dict with price, created_at, source (or None if no data)
    """
    if not price_data:
        return

    spx_price_cache["price"] = price_data["price"]
    spx_price_cache["date"] = price_data["created_at"].date()
    spx_price_cache["timestamp"] = price_data["created_at"]
    log_info(f"Loaded SPX reference price: ${price_data['price']:.2f} from {price_data['source']}")
