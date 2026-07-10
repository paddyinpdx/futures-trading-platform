"""Repository for indicator_values table (precomputed BB %B, SMA, etc.)."""

from __future__ import annotations

from datetime import datetime

from repositories.base import BaseRepository


class IndicatorRepository(BaseRepository):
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
