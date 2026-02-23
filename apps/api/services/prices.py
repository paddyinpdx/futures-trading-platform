"""
Price Utilities

Helper functions for fetching current and historical prices for tickers.
Uses repository layer for database queries.
"""

from typing import Optional

import asyncpg

from repositories import Repositories
from utils.ticker import normalize_ticker


async def get_reference_close_price(db_pool: asyncpg.Pool, ticker: str) -> Optional[float]:
    """
    Get most recent previous RTH close price for a ticker from levels table.

    Uses LevelRepository for database queries.

    Uses KDL source (Key Daily Levels indicator).
    - All tickers use 'prior_rth_close' (from KDL indicator)

    Used for daily % calculation in header.

    Args:
        db_pool: Database connection pool
        ticker: Ticker symbol (e.g., "SPX", "MES!")

    Returns:
        Close price or None if not found
    """
    # Determine level name based on ticker (business logic)
    ticker = normalize_ticker(ticker)
    level_name = "prior_close" if ticker == "SPX" else "prior_rth_close"

    repos = Repositories.create(db_pool)
    return await repos.levels.get_level_price(ticker, level_name)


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
