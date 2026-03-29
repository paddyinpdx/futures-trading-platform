"""
Candle Repository

Aggregates price ticks into OHLC candle data.
"""

from datetime import date

from utils.time import session_range_utc

from .base import BaseRepository


class CandleRepository(BaseRepository):
    """Repository for candle (OHLC) data access."""

    async def get_candles(
        self, ticker: str, target_date: date, interval: int = 5
    ) -> list[dict[str, object]]:
        """
        Get OHLC candles for a ticker on a trading session date.

        Session boundary: prev day 15:00 PT → trading date 15:00 PT.
        Aggregates price ticks into candles at the specified interval.
        """
        ticker = self.normalize_ticker(ticker)
        session_start, session_end = session_range_utc(target_date)

        # Use IBKR prices when available, fall back to Databento.
        source_query = """
            SELECT CASE
                WHEN EXISTS (
                    SELECT 1 FROM prices
                    WHERE ticker = $1 AND source = 'IBKR'
                      AND created_at >= $2 AND created_at < $3
                    LIMIT 1
                ) THEN 'IBKR'
                ELSE 'DATABENTO'
            END AS preferred_source
        """
        source_row = await self.fetchrow(source_query, ticker, session_start, session_end)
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
              AND created_at >= $2 AND created_at < $3
              AND source = $4
            GROUP BY 1
            ORDER BY 1
        """
        return await self.fetch(query, ticker, session_start, session_end, preferred_source)
