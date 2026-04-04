"""Repository for indicator_values table (precomputed BB %B, SMA, etc.)."""

from __future__ import annotations

from datetime import datetime

from repositories.base import BaseRepository
from utils.logger import log_error


class IndicatorRepository(BaseRepository):
    async def upsert(self, ticker: str, indicator: str, ts: datetime, value: float) -> None:
        """Insert or update an indicator value."""
        try:
            await self.db.execute(
                """
                INSERT INTO indicator_values (ticker, indicator, ts, value)
                VALUES ($1, $2, $3, $4)
                ON CONFLICT (ticker, indicator, ts) DO UPDATE SET value = $4
                """,
                ticker,
                indicator,
                ts,
                round(value, 4),
            )
        except Exception as e:
            log_error(f"Failed to store indicator {indicator} for {ticker}: {e}")

    async def get_recent(
        self, ticker: str, indicator: str, before: datetime, limit: int = 30
    ) -> list[tuple[datetime, float]]:
        """Get recent indicator values before a timestamp, newest first."""
        rows = await self.fetch(
            "SELECT ts, value FROM indicator_values"
            " WHERE ticker = $1 AND indicator = $2"
            " AND ts <= $3 ORDER BY ts DESC LIMIT $4",
            ticker,
            indicator,
            before,
            limit,
        )
        return [(row["ts"], float(row["value"])) for row in rows]
