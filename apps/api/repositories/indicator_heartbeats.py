"""Indicator heartbeats repo — UPSERT and freshness queries.

Each row tracks the most recent HEARTBEAT webhook from one
(indicator, ticker) chart pair. The health endpoint diffs ``last_seen_at``
against the current time to detect TV alerts that have gone silent.
"""

from datetime import datetime

from repositories.base import BaseRepository


class IndicatorHeartbeatsRepository(BaseRepository):
    """One row per (indicator_name, ticker); UPSERTed on every heartbeat."""

    async def record(
        self,
        indicator_name: str,
        ticker: str,
        seen_at: datetime,
        timeframe: str | None = None,
    ) -> None:
        await self.execute(
            """
            INSERT INTO indicator_heartbeats (indicator_name, ticker, last_seen_at, timeframe)
            VALUES ($1, $2, $3, $4)
            ON CONFLICT (indicator_name, ticker)
            DO UPDATE SET last_seen_at = EXCLUDED.last_seen_at,
                          timeframe    = COALESCE(EXCLUDED.timeframe, indicator_heartbeats.timeframe)
            WHERE indicator_heartbeats.last_seen_at < EXCLUDED.last_seen_at
            """,
            indicator_name,
            ticker,
            seen_at,
            timeframe,
        )

    async def all_recent(self) -> list[dict[str, object]]:
        """Return every heartbeat row, ordered by last_seen_at desc."""
        return await self.fetch(
            """
            SELECT indicator_name, ticker, last_seen_at, timeframe
            FROM indicator_heartbeats
            ORDER BY last_seen_at DESC
            """,
        )
