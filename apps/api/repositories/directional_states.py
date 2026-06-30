"""
Directional State Repository

Latest directional read per (ticker, source) for the native confluence engine's
overlays — RSIDIR (Adaptive RSI) and TRCDIR (Trend Regime Change). Each emits its
current bull/bear/none state per bar; this stores latest-only (one row per
ticker+source, upserted). ``created_at`` lets the engine decay a stale overlay to
neutral so a frozen feed can't skew a grade.
"""

from typing import Optional, cast

from domain.types import DirectionalStateRow

from .base import BaseRepository


class DirectionalStateRepository(BaseRepository):
    """Repository for the directional_states table."""

    async def upsert(
        self,
        ticker: str,
        source: str,
        direction: str,
        timeframe: Optional[str] = None,
    ) -> None:
        await self.execute(
            """
            INSERT INTO directional_states (ticker, source, direction, timeframe, created_at)
            VALUES ($1, $2, $3, $4, NOW())
            ON CONFLICT (ticker, source) DO UPDATE SET
                direction = EXCLUDED.direction,
                timeframe = EXCLUDED.timeframe,
                created_at = NOW()
            """,
            self.normalize_ticker(ticker),
            source.upper(),
            direction,
            timeframe,
        )

    async def get(self, ticker: str, source: str) -> Optional[DirectionalStateRow]:
        row = await self.fetchrow(
            """
            SELECT ticker, source, direction, timeframe, created_at
            FROM directional_states
            WHERE ticker = $1 AND source = $2
            """,
            self.normalize_ticker(ticker),
            source.upper(),
        )
        return cast(DirectionalStateRow, row) if row else None
