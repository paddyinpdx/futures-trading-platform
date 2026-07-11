"""
Level Repository

Handles all database operations for levels (static and dynamic price levels).
"""

from datetime import date, datetime, timedelta
from typing import List, NamedTuple, Optional, cast

from constants.levels import PRIOR_DAY_LEVELS
from domain.types import (
    BackfillLevelRow,
    LevelAtTimeRow,
    LevelLookupDict,
    LevelNearPriceRow,
    LevelRow,
    LevelSummaryRow,
)
from utils.instruments import get_most_recent_trading_day
from utils.time import session_range_utc

from .base import BaseRepository


class CoverageProbe(NamedTuple):
    """One CSV level row asking "does the live feed already cover me?".

    `row_idx` is the row's position in the caller's list, echoed back so the caller
    can map hits without re-deriving them. `tolerance_s` is per-series, not global.
    """

    row_idx: int
    ticker: str
    source: str
    name: str
    created_at: datetime
    tolerance_s: float


class LevelRepository(BaseRepository):
    """Repository for level data access."""

    async def get_level_price(
        self,
        ticker: str,
        level_name: str,
        as_of_time: Optional[datetime] = None,
    ) -> Optional[float]:
        """
        Get the price of a level from the database.

        This is the SINGLE SOURCE OF TRUTH for level price lookups.
        Supports both current lookups and historical lookups for backtesting.

        Args:
            ticker: Ticker symbol (e.g., "MES", "SPX")
            level_name: Level name (e.g., "2d_vwap", "ONL", "5m21EMA")
            as_of_time: For backtesting - get level as of this time

        Returns:
            Level price or None if not found
        """
        ticker = self.normalize_ticker(ticker)

        if as_of_time:
            row = await self.fetchrow(
                """
                SELECT price FROM levels
                WHERE ticker = $1 AND name = $2 AND created_at <= $3
                  AND replaced_by_backfill_id IS NULL
                ORDER BY created_at DESC
                LIMIT 1
                """,
                ticker,
                level_name,
                as_of_time,
            )
        else:
            row = await self.fetchrow(
                """
                SELECT price FROM levels
                WHERE ticker = $1 AND name = $2
                  AND replaced_by_backfill_id IS NULL
                ORDER BY created_at DESC
                LIMIT 1
                """,
                ticker,
                level_name,
            )

        if row and row["price"] is not None:
            return float(row["price"])
        return None

    async def get_current_levels(
        self,
        ticker: str,
        target_date: Optional[date] = None,
        before: Optional[datetime] = None,
    ) -> List[LevelSummaryRow]:
        """
        Get the most recent value for each level for a given ticker.
        Returns one row per level name with the latest timestamp.

        Args:
            ticker: The ticker symbol (e.g., "SPX", "MES!")
            target_date: Optional date to filter levels. If provided, returns the
                         most recent value for each level on that specific date.
                         If None, returns the overall most recent values.
            before: Optional timestamp cutoff — only include levels created before this time.

        Returns:
            List of LevelSummaryRow with name, display_name, price, source, timestamp
        """
        ticker = self.normalize_ticker(ticker)

        if target_date:
            prev_trading_day = get_most_recent_trading_day(
                ticker, target_date - timedelta(days=1), include_extended=True
            )
            prior_day_level_names = list(PRIOR_DAY_LEVELS)
            session_start, session_end = session_range_utc(target_date)
            prev_session_start, prev_session_end = session_range_utc(prev_trading_day)
            params: list[object] = [
                ticker,
                session_start,
                session_end,
                prev_session_start,
                prev_session_end,
                prior_day_level_names,
            ]
            if before:
                params.append(before)
                before_clause = f"AND created_at < ${len(params)}"
            else:
                before_clause = ""
            query = f"""
                SELECT DISTINCT ON (name)
                    name,
                    display_name,
                    price,
                    source,
                    created_at AS timestamp
                FROM levels
                WHERE ticker = $1
                  AND replaced_by_backfill_id IS NULL
                  AND (
                    (created_at >= $2 AND created_at < $3)
                    OR (created_at >= $4 AND created_at < $5 AND name = ANY($6))
                  )
                  {before_clause}
                ORDER BY name, created_at DESC
            """
            return cast(
                List[LevelSummaryRow],
                await self.fetch(query, *params),
            )
        else:
            if before:
                query = """
                    SELECT DISTINCT ON (name)
                        name,
                        display_name,
                        price,
                        source,
                        created_at AS timestamp
                    FROM levels
                    WHERE ticker = $1
                      AND replaced_by_backfill_id IS NULL
                      AND created_at < $2
                    ORDER BY name, created_at DESC
                """
                return cast(List[LevelSummaryRow], await self.fetch(query, ticker, before))
            else:
                query = """
                    SELECT DISTINCT ON (name)
                        name,
                        display_name,
                        price,
                        source,
                        created_at AS timestamp
                    FROM levels
                    WHERE ticker = $1
                      AND replaced_by_backfill_id IS NULL
                    ORDER BY name, created_at DESC
                """
                return cast(List[LevelSummaryRow], await self.fetch(query, ticker))

    async def get_level_by_name(self, ticker: str, name: str) -> Optional[LevelRow]:
        """
        Get the most recent level with a specific name.

        Args:
            ticker: The ticker symbol
            name: The level name (e.g., "PrevHigh", "5m8EMA")

        Returns:
            Level dict or None if not found
        """
        ticker = self.normalize_ticker(ticker)

        query = """
            SELECT id, created_at, ticker, name, price, source, display_name, tv_alert_message
            FROM levels
            WHERE ticker = $1 AND name = $2
              AND replaced_by_backfill_id IS NULL
            ORDER BY created_at DESC
            LIMIT 1
        """
        row = await self.fetchrow(query, ticker, name)
        if row is None:
            return None
        return cast(LevelRow, row)

    async def get_levels_near_price(
        self, ticker: str, price: float, threshold: float = 5.0
    ) -> List[LevelNearPriceRow]:
        """
        Get levels within a threshold distance from a given price.
        Useful for trade alert qualification.

        Args:
            ticker: The ticker symbol
            price: The reference price
            threshold: Maximum distance in points

        Returns:
            List of LevelNearPriceRow with distance included
        """
        ticker = self.normalize_ticker(ticker)

        query = """
            WITH latest_levels AS (
                SELECT DISTINCT ON (name)
                    name,
                    display_name,
                    price,
                    source,
                    created_at AS timestamp
                FROM levels
                WHERE ticker = $1
                  AND replaced_by_backfill_id IS NULL
                ORDER BY name, created_at DESC
            )
            SELECT
                *,
                ABS(price - $2) as distance
            FROM latest_levels
            WHERE ABS(price - $2) <= $3
            ORDER BY distance ASC
        """
        return cast(List[LevelNearPriceRow], await self.fetch(query, ticker, price, threshold))

    async def get_at_time(
        self,
        ticker: str,
        level_name: str,
        as_of_time: datetime,
        window_start: Optional[datetime] = None,
    ) -> Optional[LevelAtTimeRow]:
        """
        Get level at a specific time with optional window constraint.

        Args:
            ticker: Ticker symbol
            level_name: Level name (e.g., "5m8EMA")
            as_of_time: Get level as of this time
            window_start: Optional minimum timestamp (for freshness constraint)

        Returns:
            LevelAtTimeRow with name, price, created_at, or None if not found
        """
        ticker = self.normalize_ticker(ticker)

        if window_start:
            row = await self.fetchrow(
                """
                SELECT name, price, created_at
                FROM levels
                WHERE ticker = $1 AND name = $2
                  AND created_at <= $3
                  AND created_at >= $4
                  AND replaced_by_backfill_id IS NULL
                ORDER BY created_at DESC
                LIMIT 1
                """,
                ticker,
                level_name,
                as_of_time,
                window_start,
            )
        else:
            row = await self.fetchrow(
                """
                SELECT name, price, created_at
                FROM levels
                WHERE ticker = $1 AND name = $2 AND created_at <= $3
                  AND replaced_by_backfill_id IS NULL
                ORDER BY created_at DESC
                LIMIT 1
                """,
                ticker,
                level_name,
                as_of_time,
            )

        return cast(LevelAtTimeRow, row) if row else None

    async def get_levels_at_time(self, ticker: str, as_of_time: datetime) -> list[LevelAtTimeRow]:
        """
        Get all levels as they existed at a specific timestamp.

        Returns the most recent value for each level name before or at the timestamp.
        Used for backtesting to see level state at a point in time.

        Args:
            ticker: Ticker symbol (e.g., "MES", "SPX")
            as_of_time: Get levels as of this time

        Returns:
            List of LevelAtTimeRow with name, price, display_name
        """
        ticker = self.normalize_ticker(ticker)

        rows = await self.fetch(
            """
            SELECT DISTINCT ON (name) name, price, display_name, source, created_at
            FROM levels
            WHERE ticker = $1 AND created_at <= $2
              AND replaced_by_backfill_id IS NULL
            ORDER BY name, created_at DESC
            """,
            ticker,
            as_of_time,
        )
        return [cast(LevelAtTimeRow, row) for row in rows]

    async def get_levels_as_dict(
        self, ticker: str, as_of_time: Optional[datetime] = None
    ) -> dict[str, LevelLookupDict]:
        """
        Get levels as a dictionary keyed by level name.

        Convenience method for callers that need dict-based lookup.

        Args:
            ticker: Ticker symbol
            as_of_time: Optional timestamp for historical lookup

        Returns:
            Dict mapping level name to LevelLookupDict
        """
        ticker = self.normalize_ticker(ticker)

        if as_of_time:
            rows = await self.fetch(
                """
                SELECT DISTINCT ON (name) name, price, display_name, created_at
                FROM levels
                WHERE ticker = $1 AND created_at <= $2
                  AND replaced_by_backfill_id IS NULL
                ORDER BY name, created_at DESC
                """,
                ticker,
                as_of_time,
            )
        else:
            rows = await self.fetch(
                """
                SELECT DISTINCT ON (name) name, price, display_name, created_at
                FROM levels
                WHERE ticker = $1
                  AND replaced_by_backfill_id IS NULL
                ORDER BY name, created_at DESC
                """,
                ticker,
            )

        return {
            row["name"]: LevelLookupDict(
                price=float(row["price"]),
                display_name=row["display_name"] or row["name"],
                created_at=row["created_at"],
                ticker=ticker,
            )
            for row in rows
        }

    # ── Backfill methods ─────────────────────────────────────────────

    async def insert_backfill_levels(self, rows: list[BackfillLevelRow]) -> int:
        """Insert a chunk of backfill levels in one statement. Returns rows inserted.

        A batched indicator payload fans one CSV line out into every level it carries —
        an RVW line becomes 18 rows — so a 10,000-line export is 180,000 inserts. One
        round trip each puts the request behind the reverse proxy's timeout; the
        operator sees an HTML error page while the write quietly completes.

        Additive backfill inserts without clearing the range first, so a collision
        against idx_levels_backfill_unique is routine rather than a bug — the count
        of RETURNING rows is the number that actually landed.
        """
        if not rows:
            return 0
        returned = await self.fetch(
            """
            INSERT INTO levels (created_at, ticker, name, price, source, display_name, tv_alert_message)
            SELECT * FROM unnest(
                $1::timestamptz[], $2::text[], $3::text[], $4::numeric[],
                $5::text[], $6::text[], $7::text[]
            )
            ON CONFLICT DO NOTHING
            RETURNING 1
            """,
            [r["created_at"] for r in rows],
            [r["ticker"] for r in rows],
            [r["name"] for r in rows],
            [r["price"] for r in rows],
            [r["source"] for r in rows],
            [r["display_name"] for r in rows],
            [r["tv_alert_message"] for r in rows],
        )
        return len(returned)

    async def find_rows_covered_by_live_data(self, probes: list[CoverageProbe]) -> set[int]:
        """Return the `row_idx` of every probe the live feed already covers.

        A backfill fills holes; it must not lay a coarse CSV row on top of a denser
        live one. Each probe carries its own tolerance — half its series' row spacing —
        so a 10-minute CSV row yields to a live 5-minute row while a row in a genuine
        hole finds nothing.

        Every series goes in ONE statement. Carrying the tolerance as a column rather
        than a parameter is what lets series of different cadence share it. The caller
        sits behind an HTTP timeout (a 180,000-row RVW export already tripped the proxy
        once), and `BaseRepository.db` may be a bare connection, so asyncio.gather over
        a per-series loop is not an option.
        """
        if not probes:
            return set()
        rows = await self.fetch(
            """
            SELECT c.row_idx
            FROM unnest($1::int[], $2::text[], $3::text[], $4::text[],
                        $5::timestamptz[], $6::float8[])
                 AS c(row_idx, ticker, source, name, ts, tol)
            WHERE EXISTS (
                SELECT 1 FROM levels l
                WHERE l.ticker = c.ticker AND l.source = c.source AND l.name = c.name
                  AND l.replaced_by_backfill_id IS NULL
                  AND l.created_at BETWEEN c.ts - make_interval(secs => c.tol)
                                       AND c.ts + make_interval(secs => c.tol)
            )
            """,
            [p.row_idx for p in probes],
            [p.ticker for p in probes],
            [p.source for p in probes],
            [p.name for p in probes],
            [p.created_at for p in probes],
            [p.tolerance_s for p in probes],
        )
        return {int(r["row_idx"]) for r in rows}

    async def count_live_rows_by_name(
        self,
        ticker: str,
        source: str,
        names: list[str],
        start: datetime,
        end: datetime,
    ) -> dict[str, int]:
        """Count unreplaced live rows per name that a backfill would sit on top of.

        Preview only. One statement for the whole source rather than one per name.
        """
        if not names:
            return {}
        rows = await self.fetch(
            """
            SELECT name, count(*) AS n FROM levels
            WHERE ticker = $1 AND source = $2 AND name = ANY($3)
              AND replaced_by_backfill_id IS NULL
              AND created_at >= $4 AND created_at <= $5
            GROUP BY name
            """,
            ticker,
            source,
            names,
            start,
            end,
        )
        return {str(r["name"]): int(r["n"]) for r in rows}

    async def soft_replace_by_source_ticker_daterange(
        self,
        sources: list[str],
        tickers: list[str],
        start: datetime,
        end: datetime,
        backfill_history_id: int,
        names: list[str] | None = None,
    ) -> int:
        """Soft-replace levels matching sources, tickers, and date range. Returns count replaced.

        When ``names`` is provided and non-empty, the replace is further scoped to rows whose
        ``name`` is in that list. This lets a backfill CSV that only contains a subset of a
        source's level names (e.g. RVW Daily with ±2σ bands but without W/M/Q/Y, or vice
        versa) replace only the names it actually covers, leaving unrelated names intact.
        """
        if not sources or not tickers:
            return 0
        result = await self.execute(
            """
            UPDATE levels SET replaced_by_backfill_id = $5
            WHERE source = ANY($1)
            AND ticker = ANY($2)
            AND created_at >= $3
            AND created_at <= $4
            AND replaced_by_backfill_id IS NULL
            AND (CARDINALITY($6::text[]) = 0 OR name = ANY($6))
            """,
            sources,
            tickers,
            start,
            end,
            backfill_history_id,
            names or [],
        )
        return self.parse_row_count(result)

    async def count_days_with_level(
        self, ticker: str, level_name: str, start_date: date, end_date: date
    ) -> int:
        """
        Count distinct days with level data.

        Args:
            ticker: Ticker symbol
            level_name: Level name (e.g., "5m8EMA")
            start_date: Start of date range
            end_date: End of date range

        Returns:
            Number of distinct days with level data
        """
        ticker = self.normalize_ticker(ticker)

        session_start, _ = session_range_utc(start_date)
        _, session_end = session_range_utc(end_date)
        count = await self.fetchval(
            """
            SELECT COUNT(DISTINCT DATE(created_at AT TIME ZONE 'America/Los_Angeles'))
            FROM levels
            WHERE ticker = $1
              AND name = $2
              AND created_at >= $3
              AND created_at < $4
              AND replaced_by_backfill_id IS NULL
            """,
            ticker,
            level_name,
            session_start,
            session_end,
        )
        return count or 0

    async def count_levels_by_names(
        self, ticker: str, level_names: list[str], start_date: date, end_date: date
    ) -> dict[str, int]:
        """
        Count distinct days with level data for each level name.

        Used by backtest availability to check multiple levels at once.

        Args:
            ticker: Ticker symbol
            level_names: List of level names to check
            start_date: Start of date range
            end_date: End of date range

        Returns:
            Dict mapping level name to number of distinct days with data
        """
        if not level_names:
            return {}

        ticker = self.normalize_ticker(ticker)

        session_start, _ = session_range_utc(start_date)
        _, session_end = session_range_utc(end_date)
        rows = await self.fetch(
            """
            SELECT name, COUNT(DISTINCT DATE(created_at AT TIME ZONE 'America/Los_Angeles')) as day_count
            FROM levels
            WHERE ticker = $1
              AND name = ANY($2)
              AND created_at >= $3
              AND created_at < $4
              AND replaced_by_backfill_id IS NULL
            GROUP BY name
            """,
            ticker,
            level_names,
            session_start,
            session_end,
        )
        return {row["name"]: row["day_count"] for row in rows}

    async def get_level_time_series(
        self, ticker: str, names: list[str], target_date: date
    ) -> list[dict[str, object]]:
        """Get all data points for specific level names on a date (session boundaries)."""
        if not names:
            return []
        ticker = self.normalize_ticker(ticker)
        session_start, session_end = session_range_utc(target_date)
        placeholders = ", ".join(f"${i + 4}" for i in range(len(names)))
        query = f"""
            SELECT
                name,
                price,
                created_at AT TIME ZONE 'America/Los_Angeles' as time
            FROM levels
            WHERE ticker = $1
              AND created_at >= $2 AND created_at < $3
              AND name IN ({placeholders})
              AND replaced_by_backfill_id IS NULL
            ORDER BY name, created_at
        """
        return await self.fetch(query, ticker, session_start, session_end, *names)

    async def get_levels_for_date(
        self, ticker: str, check_date: date
    ) -> dict[str, LevelLookupDict]:
        """
        Get levels that existed on a specific historical date.

        Returns the most recent value for each level name on that date,
        plus prior-day levels (stored on day N, relevant for day N+1).
        Used by check_day() for backtest data availability checks.

        Args:
            ticker: Ticker symbol
            check_date: The date to check

        Returns:
            Dict mapping level name to LevelLookupDict
        """
        ticker = self.normalize_ticker(ticker)

        prev_trading_day = get_most_recent_trading_day(
            ticker, check_date - timedelta(days=1), include_extended=True
        )
        prior_day_level_names = list(PRIOR_DAY_LEVELS)
        session_start, session_end = session_range_utc(check_date)
        prev_session_start, prev_session_end = session_range_utc(prev_trading_day)

        rows = await self.fetch(
            """
            SELECT DISTINCT ON (name) name, price, display_name, created_at
            FROM levels
            WHERE ticker = $1
              AND replaced_by_backfill_id IS NULL
              AND (
                (created_at >= $2 AND created_at < $3)
                OR (
                  created_at >= $4 AND created_at < $5
                  AND name = ANY($6)
                )
              )
            ORDER BY name, created_at DESC
            """,
            ticker,
            session_start,
            session_end,
            prev_session_start,
            prev_session_end,
            prior_day_level_names,
        )

        return {
            row["name"]: LevelLookupDict(
                price=float(row["price"]),
                display_name=row["display_name"] or row["name"],
                created_at=row["created_at"],
                ticker=ticker,
            )
            for row in rows
        }

    async def get_on_range(
        self, ticker: str, trading_date: date
    ) -> tuple[Optional[float], Optional[float]]:
        """Get ON high/low from KDL levels for a trading date.

        Returns (on_high, on_low) or (None, None) if not available.
        """
        session_start, session_end = session_range_utc(trading_date)
        rows = await self.fetch(
            """
            SELECT name, price FROM levels
            WHERE ticker = $1 AND name IN ('on_high', 'on_low')
              AND created_at >= $2 AND created_at < $3
              AND replaced_by_backfill_id IS NULL
            """,
            ticker,
            session_start,
            session_end,
        )
        high = low = None
        for r in rows:
            if r["name"] == "on_high":
                high = float(r["price"])
            elif r["name"] == "on_low":
                low = float(r["price"])
        return high, low
