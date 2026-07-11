"""
Price Repository

Handles all database operations for underlying prices.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Optional, cast

import asyncpg
import pytz

from constants.market import TIMEZONE_PT, date_to_utc_range
from utils.time import day_range_utc
from domain.types import PriceTimestampRow, RecentPriceRow, ReferencePriceRow
from .base import BaseRepository


class PriceRepository(BaseRepository):
    """Repository for underlying price data access."""

    async def get_current_price(self, ticker: str) -> Optional[float]:
        """
        Get most recent price for a ticker from the prices table.

        This is the SINGLE SOURCE OF TRUTH for current price from database.

        Note: This does NOT include broker API fallback - that's handled by
        the calling code in services/prices.py.

        Args:
            ticker: Ticker symbol (e.g., "SPX", "MES!", "MNQ!")

        Returns:
            Current price or None if no price data available
        """
        result = await self.fetchrow(
            """
            SELECT price
            FROM prices
            WHERE ticker = $1
            ORDER BY created_at DESC
            LIMIT 1
        """,
            ticker,
        )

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
            ticker: Ticker symbol (e.g., "MES!", "MNQ!", "SPX")
            as_of_time: For backtesting - get price as of this time

        Returns:
            Price or None if not found
        """
        ticker = self.normalize_ticker(ticker)

        if as_of_time:
            row = await self.fetchrow(
                """
                SELECT price FROM prices
                WHERE ticker = $1 AND created_at <= $2
                ORDER BY created_at DESC
                LIMIT 1
                """,
                ticker,
                as_of_time,
            )
        else:
            row = await self.fetchrow(
                """
                SELECT price FROM prices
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

        normalized = [self.normalize_ticker(t) for t in tickers]

        rows = await self.fetch(
            """
            SELECT DISTINCT ON (ticker) ticker, price
            FROM prices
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
    ) -> bool:
        """
        Insert a price update into prices table.

        Args:
            ticker: Ticker symbol
            price: Current price
            source: Price source identifier (e.g., "IBKR", "DATABENTO")

        Returns:
            True if insert succeeded
        """
        ticker = self.normalize_ticker(ticker)

        try:
            await self.execute(
                """
                INSERT INTO prices (created_at, ticker, price, source)
                VALUES (NOW(), $1, $2, $3)
                """,
                ticker,
                price,
                source,
            )
            return True
        except asyncpg.PostgresError as e:
            from utils.logger import log_error

            log_error(f"Failed to insert price into DB: {ticker} @ {price} - {e}")
            return False

    async def get_recent_price(
        self, ticker: str, max_age_seconds: int = 60
    ) -> Optional[RecentPriceRow]:
        """
        Get most recent price within time window.

        Args:
            ticker: Ticker symbol
            max_age_seconds: Maximum age in seconds (default 60)

        Returns:
            RecentPriceRow with price and created_at, or None if none within window
        """
        ticker = self.normalize_ticker(ticker)

        row = await self.fetchrow(
            f"""
            SELECT price, created_at
            FROM prices
            WHERE ticker = $1
              AND created_at > NOW() - INTERVAL '{max_age_seconds} seconds'
            ORDER BY created_at DESC
            LIMIT 1
            """,
            ticker,
        )

        if row:
            return RecentPriceRow(price=float(row["price"]), created_at=row["created_at"])
        return None

    async def get_prices_for_date(
        self, ticker: str, target_date: date, timezone: str = TIMEZONE_PT
    ) -> list[PriceTimestampRow]:
        """
        Get all prices for a specific date.

        Used for backtesting to load historical price data.

        Args:
            ticker: Ticker symbol
            target_date: Date to fetch prices for
            timezone: Timezone for date comparison

        Returns:
            List of PriceTimestampRow with timestamp and price
        """
        ticker = self.normalize_ticker(ticker)

        # Use UTC range instead of DATE(AT TIME ZONE) for index usage
        tz = pytz.timezone(timezone)
        day_start, day_end = date_to_utc_range(target_date, tz)
        rows = await self.fetch(
            """
            SELECT price, created_at as timestamp, volume, contract_ticker
            FROM prices
            WHERE ticker = $1
              AND created_at >= $2 AND created_at < $3
              AND source IN ('IBKR', 'SCHWAB', 'DATABENTO')
            ORDER BY created_at
            """,
            ticker,
            day_start,
            day_end,
        )

        return [
            PriceTimestampRow(
                timestamp=row["timestamp"],
                price=float(row["price"]),
                volume=row["volume"],
                contract_ticker=row["contract_ticker"],
            )
            for row in rows
        ]

    async def get_hourly_closes(
        self, ticker: str, start_utc: datetime, end_utc: datetime
    ) -> list[dict[str, object]]:
        """Last price per UTC hour over [start_utc, end_utc), one query.

        For building SLOW higher-timeframe indicators (e.g. the 4H-200-SMA regime
        filter) without loading every tick — the bar close from hourly closes equals
        the bar close from ticks (both are the last price in the bar). Returns
        (hour, close, contract_ticker); the caller applies the continuous offset.
        Only valid for indicators on timeframes >= 1h."""
        ticker = self.normalize_ticker(ticker)
        return await self.fetch(
            """
            SELECT date_trunc('hour', created_at) AS hour,
                   (array_agg(price ORDER BY created_at DESC))[1] AS close,
                   (array_agg(contract_ticker ORDER BY created_at DESC))[1] AS contract_ticker
            FROM prices
            WHERE ticker = $1
              AND created_at >= $2 AND created_at < $3
              AND source IN ('IBKR', 'SCHWAB', 'DATABENTO')
            GROUP BY 1
            ORDER BY 1
            """,
            ticker,
            start_utc,
            end_utc,
        )

    async def get_last_price_for_date(
        self, ticker: str, target_date: date, timezone: str = TIMEZONE_PT
    ) -> Optional[float]:
        """Get the last recorded price for a ticker on a specific date."""
        ticker = self.normalize_ticker(ticker)
        tz = pytz.timezone(timezone)
        day_start, day_end = date_to_utc_range(target_date, tz)
        row = await self.fetchrow(
            """
            SELECT price FROM prices
            WHERE ticker = $1
              AND created_at >= $2 AND created_at < $3
              AND source IN ('IBKR', 'SCHWAB', 'DATABENTO')
            ORDER BY created_at DESC
            LIMIT 1
            """,
            ticker,
            day_start,
            day_end,
        )
        if row:
            return float(row["price"])
        return None

    async def insert_bulk_prices(
        self,
        ticker: str,
        prices: list[PriceTimestampRow],
        source: str = "DATABENTO",
    ) -> int:
        """
        Batch insert prices for a single ticker using executemany.

        Args:
            ticker: Ticker symbol
            prices: List of dicts with timestamp and price
            source: Price source identifier

        Returns:
            Count of prices inserted (len of input; ON CONFLICT skips are silent)
        """
        ticker = self.normalize_ticker(ticker)

        if not prices:
            return 0

        args = [(ticker, p["price"], p["timestamp"], source, p.get("volume")) for p in prices]
        await self.db.executemany(
            """
            INSERT INTO prices (ticker, price, created_at, source, volume)
            VALUES ($1, $2, $3, $4, $5)
            ON CONFLICT (ticker, created_at, source) DO NOTHING
            """,
            args,
        )
        return len(prices)

    async def insert_prices_batch(
        self,
        prices: list[tuple[str, float, str, datetime, Optional[int]]],
        contract_tickers: Optional[dict[str, str]] = None,
    ) -> int:
        """
        Batch insert prices from mixed tickers using executemany.

        Used by IBKRPriceIngestPubService's flush loop to write buffered prices.

        Args:
            prices: List of (ticker, price, source, timestamp, volume) tuples
            contract_tickers: Optional mapping of ticker → contract ticker
                (e.g., {"MNQ": "MNQM6"}). If provided, stores the resolved
                IBKR contract symbol on each price row.

        Returns:
            Count of prices inserted (len of input; ON CONFLICT skips are silent)
        """
        if not prices:
            return 0

        ct = contract_tickers or {}
        args = [
            (self.normalize_ticker(ticker), price, ts, source, volume, ct.get(ticker))
            for ticker, price, source, ts, volume in prices
        ]
        await self.db.executemany(
            """
            INSERT INTO prices (ticker, price, created_at, source, volume, contract_ticker)
            VALUES ($1, $2, $3, $4, $5, $6)
            ON CONFLICT (ticker, created_at, source) DO NOTHING
            """,
            args,
        )
        return len(prices)

    async def get_previous_close(self, ticker: str, as_of_date: date) -> Optional[float]:
        """
        Get the previous trading day's close price (last price before 1300 PST).

        For displaying daily change percentages in the header.

        Args:
            ticker: Ticker symbol
            as_of_date: The current date (will get close from day before)

        Returns:
            Previous close price or None if not found
        """
        ticker = self.normalize_ticker(ticker)

        # Use UTC range for index usage
        day_start, _ = day_range_utc(as_of_date)
        row = await self.fetchrow(
            """
            SELECT price
            FROM prices
            WHERE ticker = $1
              AND created_at < $2
              AND source IN ('IBKR', 'SCHWAB', 'DATABENTO')
            ORDER BY created_at DESC
            LIMIT 1
            """,
            ticker,
            day_start,
        )

        if row and row["price"] is not None:
            return float(row["price"])
        return None

    async def get_reference_price_for_date(
        self, ticker: str, source: str, target_date: date
    ) -> Optional[ReferencePriceRow]:
        """
        Get reference price (e.g., previous close) for a specific date.

        Used for gap calculations and other reference-based logic.

        Args:
            ticker: Ticker symbol
            source: Price source (e.g., "TV-KDL" for TradingView prev close)
            target_date: Date to check for reference price

        Returns:
            ReferencePriceRow with price, created_at, source, or None if not found
        """
        ticker = self.normalize_ticker(ticker)

        row = await self.fetchrow(
            """
            SELECT price, created_at, source
            FROM prices
            WHERE ticker = $1 AND source = $2
                AND DATE(created_at) = $3
            ORDER BY created_at DESC
            LIMIT 1
            """,
            ticker,
            source,
            target_date,
        )

        if row:
            return ReferencePriceRow(
                price=float(row["price"]),
                created_at=row["created_at"],
                source=row["source"],
            )
        return None

    async def get_prices_for_date_with_source(
        self, ticker: str, target_date: date
    ) -> list[tuple[datetime, float, str]]:
        """
        Get all prices for a specific date including source.

        Used by historical_prices service for gap analysis.

        Args:
            ticker: Ticker symbol
            target_date: Date to fetch prices for

        Returns:
            List of (timestamp, price, source) tuples
        """
        ticker = self.normalize_ticker(ticker)

        day_start, day_end = day_range_utc(target_date)
        rows = await self.fetch(
            """
            SELECT price, created_at, source
            FROM prices
            WHERE ticker = $1
              AND created_at >= $2 AND created_at < $3
            ORDER BY created_at
            """,
            ticker,
            day_start,
            day_end,
        )

        return [(row["created_at"], float(row["price"]), row["source"]) for row in rows]

    async def get_contract_ticker_for_date(self, ticker: str, target_date: date) -> Optional[str]:
        """Get the contract_ticker for prices on a given date.

        Used to determine the rollover offset needed for display alignment.
        Returns None if no prices or no contract_ticker on that date.
        """
        ticker = self.normalize_ticker(ticker)
        row = await self.fetchrow(
            """
            SELECT contract_ticker FROM prices
            WHERE ticker = $1
              AND DATE(created_at AT TIME ZONE 'America/Los_Angeles') = $2
              AND contract_ticker IS NOT NULL
            LIMIT 1
            """,
            ticker,
            target_date,
        )
        return row["contract_ticker"] if row else None

    async def get_price_near_time(
        self, ticker: str, at: datetime, window_seconds: int = 30
    ) -> Optional[float]:
        """
        Get price nearest to a specific timestamp within a window.

        Args:
            ticker: Ticker symbol
            at: Target timestamp
            window_seconds: Window in seconds to search (default 30)

        Returns:
            Price or None if no price found within window
        """
        ticker = self.normalize_ticker(ticker)

        row = await self.fetchrow(
            f"""
            SELECT price
            FROM prices
            WHERE ticker = $1
              AND created_at BETWEEN $2 - INTERVAL '{window_seconds} seconds' AND $2 + INTERVAL '{window_seconds} seconds'
            ORDER BY ABS(EXTRACT(EPOCH FROM (created_at - $2)))
            LIMIT 1
            """,
            ticker,
            at,
        )

        if row:
            return float(row["price"])
        return None

    async def insert_price(
        self, ticker: str, price: float, timestamp: datetime, source: str
    ) -> bool:
        """
        Insert a single price record.

        Args:
            ticker: Ticker symbol
            price: Price value
            timestamp: Price timestamp
            source: Price source (e.g., "DATABENTO")

        Returns:
            True if insert succeeded
        """
        ticker = self.normalize_ticker(ticker)

        try:
            await self.execute(
                """
                INSERT INTO prices (ticker, price, created_at, source)
                VALUES ($1, $2, $3, $4)
                ON CONFLICT (ticker, created_at, source) DO NOTHING
                """,
                ticker,
                price,
                timestamp,
                source,
            )
            return True
        except asyncpg.PostgresError:
            return False

    async def upsert_daily_close(self, ticker: str, trading_date: date, close_price: float) -> None:
        """Upsert a daily close price into the daily_closes table.

        Used by IBKRPriceIngestPubService to keep the table current after market close.
        """
        await self.execute(
            """
            INSERT INTO daily_closes (ticker, trading_date, close_price)
            VALUES ($1, $2, $3)
            ON CONFLICT (ticker, trading_date)
            DO UPDATE SET close_price = EXCLUDED.close_price
            """,
            ticker,
            trading_date,
            close_price,
        )

    async def get_prices_from(
        self, ticker: str, start: datetime
    ) -> list[tuple[datetime, float, Optional[str]]]:
        """Raw contract prices from `start` onwards, with the contract that produced each.

        Anything replaying history and comparing against TV-sourced prices (levels, zone
        boundaries, gap fill levels) MUST convert into the continuous frame first — call
        `PriceFetchService.get_continuous_prices_from` rather than this directly.

        Returns (timestamp, raw price, contract_ticker) ordered by time.
        """
        ticker = self.normalize_ticker(ticker)
        rows = await self.fetch(
            """
            SELECT created_at, price, contract_ticker FROM prices
            WHERE ticker = $1 AND created_at >= $2
            ORDER BY created_at
            """,
            ticker,
            start,
        )
        return [(r["created_at"], float(r["price"]), r["contract_ticker"]) for r in rows]

    async def get_prices_between(
        self, ticker: str, start: datetime, end: datetime
    ) -> list[tuple[datetime, float, Optional[str]]]:
        """Raw contract prices in [start, end], with the contract that produced each. Bounded
        BOTH ends — for a historical window ending at a chosen moment with no look-ahead past
        `end`. Convert to the continuous frame via PriceFetchService.get_continuous_prices_between.

        Returns (timestamp, raw price, contract_ticker) ordered by time.
        """
        ticker = self.normalize_ticker(ticker)
        rows = await self.fetch(
            """
            SELECT created_at, price, contract_ticker FROM prices
            WHERE ticker = $1 AND created_at >= $2 AND created_at <= $3
            ORDER BY created_at
            """,
            ticker,
            start,
            end,
        )
        return [(r["created_at"], float(r["price"]), r["contract_ticker"]) for r in rows]

    async def find_first_price_cross(
        self,
        ticker: str,
        contract_ticker: Optional[str],
        start: datetime,
        end: Optional[datetime],
        direction: str,
        threshold: Decimal,
    ) -> Optional[datetime]:
        """First tick in [start, end) that reaches `threshold` in the raw contract frame.

        `contract_ticker` pins the frame. Without it a window running past a rollover
        would test a back-adjusted threshold against the new contract's prices — the
        June 2026 MES roll alone is 64.5 points, enough to invent a crossing.

        Gap semantics: an 'up' gap fills when price falls to the level, 'down' when it
        rises to it. `end=None` searches to the present.
        """
        ticker = self.normalize_ticker(ticker)
        row = await self.fetchrow(
            """
            SELECT created_at FROM prices
            WHERE ticker = $1
              AND created_at >= $2
              AND ($3::timestamptz IS NULL OR created_at < $3)
              AND ($4::text IS NULL OR contract_ticker = $4)
              AND CASE WHEN $5 = 'up' THEN price <= $6 ELSE price >= $6 END
            ORDER BY created_at
            LIMIT 1
            """,
            ticker,
            start,
            end,
            contract_ticker,
            direction,
            threshold,
        )
        return cast(Optional[datetime], row["created_at"]) if row else None

    async def get_on_session_stats(
        self, ticker: str, on_start: datetime, on_end: datetime
    ) -> tuple[Optional[float], Optional[float], int]:
        """Get MIN/MAX price and count for an ON session window.

        Returns (high, low, count) or (None, None, 0) if insufficient data.
        """
        row = await self.fetchrow(
            """
            SELECT MIN(price) AS low, MAX(price) AS high, COUNT(*) AS cnt
            FROM prices
            WHERE ticker = $1 AND created_at >= $2 AND created_at < $3
            """,
            ticker,
            on_start,
            on_end,
        )
        if not row or row["cnt"] < 10:
            return None, None, 0
        return float(row["high"]), float(row["low"]), int(row["cnt"])

    async def get_5min_closes(self, ticker: str, start: datetime, end: datetime) -> list[float]:
        """Get 5-minute candle closes for a time range.

        Returns list of close prices in chronological order.
        """
        rows = await self.fetch(
            """
            SELECT (array_agg(price ORDER BY created_at DESC))[1] AS close
            FROM prices
            WHERE ticker = $1 AND created_at >= $2 AND created_at < $3
            GROUP BY DATE_TRUNC('minute', created_at) -
                     (EXTRACT(MINUTE FROM created_at)::int % 5) * interval '1 minute'
            ORDER BY MIN(created_at)
            """,
            ticker,
            start,
            end,
        )
        return [float(r["close"]) for r in rows]
