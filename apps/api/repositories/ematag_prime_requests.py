"""EMATAG prime-request (breadcrumb) repository.

The backtest guard writes one row here on every blocked run, recording the exact
window the run wanted. The blocked run itself is never persisted (it's rejected at
validation), so this is the only record of that window — it's what lets the
/backfill-ematag skill infer the window instead of guessing from prior runs.

Only an actual prime resolves a request (force-running does NOT). See
plans/ematag-backtest-prime-guard.md.
"""

from __future__ import annotations

from datetime import date
from typing import Optional

from repositories.base import BaseRepository


class EmatagPrimeRequestRepository(BaseRepository):
    """Repository for the ematag_prime_requests breadcrumb table."""

    async def insert_if_absent(
        self,
        ticker: str,
        window_start: date,
        window_end: date,
        profile_name: Optional[str],
    ) -> None:
        """Record a blocked run's window. No-op if an open (unresolved) request for
        the same ticker+window already exists, so repeat clicks don't pile up rows."""
        await self.execute(
            """
            INSERT INTO ematag_prime_requests (ticker, window_start, window_end, profile_name)
            SELECT $1, $2, $3, $4
            WHERE NOT EXISTS (
                SELECT 1 FROM ematag_prime_requests
                WHERE resolved_at IS NULL
                  AND ticker = $1 AND window_start = $2 AND window_end = $3
            )
            """,
            ticker,
            window_start,
            window_end,
            profile_name,
        )

    async def get_latest_open(self, ticker: Optional[str] = None) -> Optional[dict[str, object]]:
        """The most recent unresolved request (optionally for a specific ticker).
        This is what the skill reads to find the window the guard just blocked."""
        if ticker is not None:
            return await self.fetchrow(
                """
                SELECT * FROM ematag_prime_requests
                WHERE resolved_at IS NULL AND ticker = $1
                ORDER BY requested_at DESC
                LIMIT 1
                """,
                ticker,
            )
        return await self.fetchrow(
            """
            SELECT * FROM ematag_prime_requests
            WHERE resolved_at IS NULL
            ORDER BY requested_at DESC
            LIMIT 1
            """,
        )

    async def resolve_covered(self, ticker: str, window_start: date, window_end: date) -> int:
        """Mark resolved every open request the just-primed window now covers
        (request window ⊆ primed window). Returns the number resolved."""
        result = await self.fetchval(
            """
            WITH upd AS (
                UPDATE ematag_prime_requests
                SET resolved_at = now()
                WHERE resolved_at IS NULL
                  AND ticker = $1
                  AND window_start >= $2 AND window_end <= $3
                RETURNING 1
            )
            SELECT count(*) FROM upd
            """,
            ticker,
            window_start,
            window_end,
        )
        return int(result or 0)
