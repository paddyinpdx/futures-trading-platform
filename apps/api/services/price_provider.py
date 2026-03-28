"""
Price Provider Interface

Provides an abstraction for accessing prices from the database.
All price lookups are async since they hit the DB (batch-written by polling loop).

For trade decisions, always use get_price(ticker, time_context) — this is the
single authoritative price function. Backtest passes time_context, live/SIM
passes None. When no time_context, the DB is queried with a max-age threshold;
stale prices return None and the trade is blocked.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime
from typing import TYPE_CHECKING, Optional

import asyncpg

from repositories.prices import PriceRepository

if TYPE_CHECKING:
    from context.time import TimeContext

# Maximum age (seconds) for a live/SIM price to be considered valid.
PRICE_MAX_AGE_SECONDS = 30


class PriceProvider(ABC):
    """Abstract interface for accessing prices."""

    @abstractmethod
    async def get_price(
        self, ticker: str, time_context: Optional[TimeContext] = None
    ) -> Optional[float]:
        """
        Get the authoritative price for a ticker.

        Args:
            ticker: Ticker symbol (e.g., "MES", "SPX")
            time_context: If provided (backtest), use historical price from
                time_context. If None (live/SIM), query DB with freshness check.

        Returns:
            Current price or None if not available / stale
        """
        pass


class DbPriceProvider(PriceProvider):
    """
    Price provider backed by in-memory latest prices with DB fallback.

    Checks IBKRPriceIngestPubService's in-memory latest_prices dict first (updated
    every 1s from IBKR polling), falling back to DB only when nothing in memory.
    """

    def __init__(
        self,
        db_pool: Optional[asyncpg.Pool],
        latest_prices: Optional[dict[str, tuple[float, datetime]]] = None,
    ) -> None:
        """
        Initialize with a database connection pool and optional in-memory prices.

        Args:
            db_pool: asyncpg connection pool
            latest_prices: Shared dict from IBKRPriceIngestPubService, updated every poll tick.
                           Keys are tickers, values are (price, timestamp) tuples.
        """
        self._db_pool = db_pool
        self._price_repo = PriceRepository(db_pool) if db_pool else None
        self._latest_prices = latest_prices

    async def get_price(
        self, ticker: str, time_context: Optional[TimeContext] = None
    ) -> Optional[float]:
        """Get authoritative price — backtest via TimeContext, live via memory/DB."""
        if time_context and time_context.current_time and time_context.prices:
            return time_context.get_price_at(time_context.current_time)

        # Live/SIM path: check in-memory latest prices first
        if self._latest_prices:
            entry = self._latest_prices.get(ticker)
            if entry is not None:
                price, ts = entry
                age = (datetime.now(ts.tzinfo) - ts).total_seconds()
                if age <= PRICE_MAX_AGE_SECONDS:
                    return price

        # Fallback: query DB with freshness check
        if not self._price_repo:
            return None

        recent = await self._price_repo.get_recent_price(
            ticker, max_age_seconds=PRICE_MAX_AGE_SECONDS
        )
        return recent["price"] if recent else None
