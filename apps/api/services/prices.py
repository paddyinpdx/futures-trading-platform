"""
Price Utilities

Helper functions for fetching current and historical prices for tickers.
Uses repository layer for database queries.
"""

from typing import Optional

import asyncpg

from repositories import Repositories


async def get_ticker_price(db_pool: asyncpg.Pool, ticker: str) -> Optional[float]:
    """
    Get most recent price for any ticker from underlying_prices.

    Uses PriceRepository for database queries.

    Args:
        db_pool: Database connection pool
        ticker: Ticker symbol (e.g., "MES!", "MNQ!")

    Returns:
        Price or None if not found
    """
    repos = Repositories.create(db_pool)
    return await repos.prices.get_ticker_price(ticker)
