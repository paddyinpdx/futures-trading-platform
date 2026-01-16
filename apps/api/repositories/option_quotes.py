"""
Option Quotes Repository

Handles all database operations for option quotes.
"""

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Optional

from .base import BaseRepository


class OptionQuotesRepository(BaseRepository):
    """Repository for option quote data access."""

    @staticmethod
    def _normalize_option_type(option_type: str) -> str:
        """
        Normalize option_type to single-char lowercase for database queries.

        The option_quotes table stores 'c' or 'p' (enforced by constraint).
        This normalizes any input format ('call', 'PUT', etc.) to 'c' or 'p'.
        """
        return option_type.lower()[0]  # 'call' -> 'c', 'PUT' -> 'p'

    async def get_quote_near_time(
        self,
        strike: Decimal,
        option_type: str,
        timestamp: datetime,
        time_window_minutes: int = 2,
        strike_tolerance: Decimal = Decimal("2.5"),
    ) -> Optional[dict]:
        """
        Get historical option quote near a given timestamp.

        This is the SINGLE SOURCE OF TRUTH for historical quote lookups.

        Args:
            strike: Option strike price
            option_type: "call" or "put"
            timestamp: Timestamp to query around
            time_window_minutes: Time window in minutes to search
            strike_tolerance: Strike tolerance in points

        Returns:
            Quote dict or None if not found
        """
        time_window = timedelta(minutes=time_window_minutes)

        return await self.fetchrow(
            """
            SELECT
                strike, option_type, bid, ask, mid, last,
                delta, gamma, theta, vega, iv, quote_time as timestamp
            FROM option_quotes
            WHERE quote_time >= $1
            AND quote_time <= $2
            AND strike >= $3
            AND strike <= $4
            AND option_type = $5
            ORDER BY
                ABS(EXTRACT(EPOCH FROM (quote_time - $6))) ASC,
                ABS(strike - $7) ASC
            LIMIT 1
            """,
            timestamp - time_window,
            timestamp + time_window,
            strike - strike_tolerance,
            strike + strike_tolerance,
            self._normalize_option_type(option_type),
            timestamp,
            strike,
        )

    async def get_estimated_iv(
        self,
        option_type: str,
        timestamp: datetime,
        time_window_hours: int = 1,
    ) -> Optional[float]:
        """
        Get estimated IV from recent ATM option quotes.

        Looks for quotes with delta between 0.4 and 0.6 (near ATM).

        Args:
            option_type: "call" or "put"
            timestamp: Center timestamp for search window
            time_window_hours: Hours to search around timestamp

        Returns:
            Average IV or None if not found
        """
        time_window = timedelta(hours=time_window_hours)

        result = await self.fetchrow(
            """
            SELECT AVG(iv) as avg_iv
            FROM option_quotes
            WHERE option_type = $1
            AND quote_time >= $2
            AND quote_time <= $3
            AND iv IS NOT NULL
            AND iv > 0
            AND ABS(delta) BETWEEN 0.4 AND 0.6
            """,
            self._normalize_option_type(option_type),
            timestamp - time_window,
            timestamp + time_window,
        )

        if result and result["avg_iv"]:
            return float(result["avg_iv"])
        return None

    async def insert_quote(
        self,
        symbol: str,
        strike: float,
        option_type: str,
        quote_time: datetime,
        underlying_price: float,
        bid: Optional[float] = None,
        ask: Optional[float] = None,
        mid: Optional[float] = None,
        last: Optional[float] = None,
        delta: Optional[float] = None,
        gamma: Optional[float] = None,
        theta: Optional[float] = None,
        vega: Optional[float] = None,
        iv: Optional[float] = None,
        source: str = "unknown",
    ) -> bool:
        """
        Insert an option quote into the database.

        Args:
            symbol: Option symbol (e.g., "SPX   250115C06050000")
            strike: Strike price
            option_type: "call" or "put"
            quote_time: Quote timestamp
            underlying_price: Underlying price at quote time
            bid, ask, mid, last: Price fields
            delta, gamma, theta, vega, iv: Greeks
            source: Quote source (e.g., "schwab", "thetadata")

        Returns:
            True if insert succeeded
        """
        try:
            await self.execute(
                """
                INSERT INTO option_quotes (
                    symbol, strike, option_type, quote_time, underlying_price,
                    bid, ask, mid, last, delta, gamma, theta, vega, iv, source
                )
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15)
                ON CONFLICT (symbol, quote_time) DO UPDATE SET
                    bid = EXCLUDED.bid,
                    ask = EXCLUDED.ask,
                    mid = EXCLUDED.mid,
                    last = EXCLUDED.last,
                    delta = EXCLUDED.delta,
                    gamma = EXCLUDED.gamma,
                    theta = EXCLUDED.theta,
                    vega = EXCLUDED.vega,
                    iv = EXCLUDED.iv
                """,
                symbol,
                strike,
                self._normalize_option_type(option_type),
                quote_time,
                underlying_price,
                bid,
                ask,
                mid,
                last,
                delta,
                gamma,
                theta,
                vega,
                iv,
                source,
            )
            return True
        except Exception:
            return False
