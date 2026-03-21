"""
Candle Repository

Aggregates price ticks into OHLC candle data.
"""

from datetime import date

from .base import BaseRepository


class CandleRepository(BaseRepository):
    """Repository for candle (OHLC) data access."""

    async def get_candles(
        self, ticker: str, target_date: date, interval: int = 5
    ) -> list[dict[str, object]]:
        """
        Get OHLC candles for a ticker on a given date.

        Aggregates price ticks from the prices table into candles
        at the specified interval (in minutes).

        Args:
            ticker: The ticker symbol (e.g., MES, MNQ)
            target_date: The trading date
            interval: Candle interval in minutes (default: 5)

        Returns:
            List of candle dicts with time, open, high, low, close, volume
        """
        ticker = self.normalize_ticker(ticker)

        # Use IBKR prices when available, fall back to Databento.
        # Mixing sources on rollover dates creates price discontinuities.
        source_query = """
            SELECT CASE
                WHEN EXISTS (
                    SELECT 1 FROM prices
                    WHERE ticker = $1 AND source = 'IBKR'
                      AND DATE(created_at AT TIME ZONE 'America/Los_Angeles') = $2
                    LIMIT 1
                ) THEN 'IBKR'
                ELSE 'DATABENTO'
            END AS preferred_source
        """
        source_row = await self.fetchrow(source_query, ticker, target_date)
        preferred_source = str(source_row["preferred_source"]) if source_row else "IBKR"

        query = f"""
            SELECT
                date_trunc('hour', created_at)
                    + (EXTRACT(minute FROM created_at)::int / {interval})
                    * interval '{interval} min' as time,
                (array_agg(price ORDER BY created_at))[1] as open,
                max(price) as high,
                min(price) as low,
                (array_agg(price ORDER BY created_at DESC))[1] as close,
                coalesce(sum(volume), 0)::bigint as volume
            FROM prices
            WHERE ticker = $1
              AND DATE(created_at AT TIME ZONE 'America/Los_Angeles') = $2
              AND source = $3
            GROUP BY 1
            ORDER BY 1
        """
        return await self.fetch(query, ticker, target_date, preferred_source)
