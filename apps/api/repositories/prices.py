"""
Price Repository

Handles all database operations for underlying prices.
"""

from datetime import datetime
from typing import Optional

from .base import BaseRepository


class PriceRepository(BaseRepository):
    """Repository for underlying price data access."""

    async def get_current_spx_price(self) -> Optional[float]:
        """
        Get most recent SPX price from underlying_prices or option_quotes tables.

        This is the SINGLE SOURCE OF TRUTH for current SPX price from database.
        It queries both underlying_prices and option_quotes, returning the most
        recent price from either source.

        Note: This does NOT include Schwab API fallback - that's handled by
        the calling code in utils/prices.py.

        Returns:
            Current SPX price or None if no price data available
        """
        result = await self.fetchrow("""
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

        if result and result["price"] is not None:
            return float(result["price"])
        return None

    async def get_ticker_price(
        self,
        ticker: str,
        as_of_time: Optional[datetime] = None,
    ) -> Optional[float]:
        """
        Get most recent price for any ticker from underlying_prices.

        This is the SINGLE SOURCE OF TRUTH for ticker price lookups.
        Supports both current lookups and historical lookups for backtesting.

        Args:
            ticker: Ticker symbol (e.g., "MES1!", "MNQ1!", "SPX")
            as_of_time: For backtesting - get price as of this time

        Returns:
            Price or None if not found
        """
        ticker = self.normalize_ticker(ticker)

        if as_of_time:
            # Historical lookup for backtesting
            row = await self.fetchrow(
                """
                SELECT price FROM underlying_prices
                WHERE ticker = $1 AND created_at <= $2
                ORDER BY created_at DESC
                LIMIT 1
                """,
                ticker,
                as_of_time,
            )
        else:
            # Current price
            row = await self.fetchrow(
                """
                SELECT price FROM underlying_prices
                WHERE ticker = $1
                ORDER BY created_at DESC
                LIMIT 1
                """,
                ticker,
            )

        if row and row["price"] is not None:
            return float(row["price"])
        return None

    async def get_prices_for_tickers(
        self,
        tickers: list[str],
    ) -> dict[str, float]:
        """
        Get current prices for multiple tickers at once.

        More efficient than calling get_ticker_price multiple times.

        Args:
            tickers: List of ticker symbols

        Returns:
            Dict mapping ticker -> price (missing tickers not included)
        """
        if not tickers:
            return {}

        # Normalize all tickers
        normalized = [self.normalize_ticker(t) for t in tickers]

        rows = await self.fetch(
            """
            SELECT DISTINCT ON (ticker) ticker, price
            FROM underlying_prices
            WHERE ticker = ANY($1)
            ORDER BY ticker, created_at DESC
            """,
            normalized,
        )

        return {row["ticker"]: float(row["price"]) for row in rows if row["price"] is not None}

    async def insert_underlying_price(
        self,
        ticker: str,
        price: float,
        source: str,
        timeframe: Optional[str] = None,
    ) -> bool:
        """
        Insert a price update into underlying_prices table.

        Args:
            ticker: Ticker symbol
            price: Current price
            source: Price source identifier (e.g., "SCHWAB", "TV-PRICE")
            timeframe: Optional timeframe for TV-sourced prices

        Returns:
            True if insert succeeded
        """
        ticker = self.normalize_ticker(ticker)

        try:
            await self.execute(
                """
                INSERT INTO underlying_prices (created_at, ticker, price, timeframe, source)
                VALUES (NOW(), $1, $2, $3, $4)
                """,
                ticker,
                price,
                timeframe,
                source,
            )
            return True
        except Exception:
            return False
