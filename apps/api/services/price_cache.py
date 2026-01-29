"""
Price Cache Utilities

Manages SPX reference price cache (previous close for gap calculations).
This module is a pure cache utility - no database access.
"""

from datetime import date, datetime
from typing import Optional, TypedDict

from utils.logger import log_info


class SpxPriceCache(TypedDict, total=False):
    """SPX reference price cache structure."""

    price: Optional[float]
    date: Optional[date]
    timestamp: Optional[datetime]


class PriceDataInput(TypedDict):
    """Input data for updating price cache."""

    price: float
    created_at: datetime
    source: str


def create_spx_price_cache() -> SpxPriceCache:
    """
    Create the initial SPX reference price cache structure.

    Returns:
        Cache dict with price, date, timestamp
    """
    return {"price": None, "date": None, "timestamp": None}


def update_spx_price_cache(
    spx_price_cache: SpxPriceCache,
    price_data: Optional[PriceDataInput],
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
