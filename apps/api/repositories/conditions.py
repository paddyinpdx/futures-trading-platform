"""
Conditions Repository

Handles all database operations for market conditions.
"""

from datetime import date, datetime
from typing import Optional, cast

from domain.types import ConditionAtTimeRow, ConditionSummaryRow

from .base import BaseRepository


# Whitelist of valid market_conditions columns that can be queried
VALID_CONDITION_COLUMNS = {
    "momentum_state",
    "opinion_score",
    "overextension",
    "volatility_percentile",
    "price_deviation",
    "volume_surge",
    "price_structure",
    "time_multiplier",
    "session_progress",
    "adx",
    "adx_exhausted",
    "choppiness",
    "bull_conviction_fading",
    "bear_conviction_fading",
}


class ConditionsRepository(BaseRepository):
    """Repository for market conditions data access."""

    async def get_condition(
        self,
        ticker: str,
        condition_name: str,
        as_of_time: Optional[datetime] = None,
    ) -> Optional[str]:
        """
        Get the current or historical value of a market condition.

        This is the SINGLE SOURCE OF TRUTH for condition lookups.
        Uses a column whitelist to prevent SQL injection.

        Args:
            ticker: Ticker symbol (e.g., "SPX")
            condition_name: Condition field name (e.g., "momentum_state")
            as_of_time: For backtesting - get condition as of this time

        Returns:
            Condition value or None if not found or invalid column
        """
        # Validate condition_name against whitelist to prevent SQL injection
        if condition_name not in VALID_CONDITION_COLUMNS:
            return None

        ticker = self.normalize_ticker(ticker)

        if as_of_time:
            # Historical lookup for backtesting
            # Note: Using f-string for column name is safe because we validated against whitelist
            row = await self.fetchrow(
                f"""
                SELECT {condition_name} FROM conditions
                WHERE ticker = $1 AND created_at <= $2
                ORDER BY created_at DESC
                LIMIT 1
                """,
                ticker,
                as_of_time,
            )
        else:
            # Current condition
            row = await self.fetchrow(
                f"""
                SELECT {condition_name} FROM conditions
                WHERE ticker = $1
                ORDER BY created_at DESC
                LIMIT 1
                """,
                ticker,
            )

        if row:
            value = row[condition_name]
            return str(value) if value is not None else None
        return None

    async def get_conditions(self, ticker: str, limit: int = 100) -> list[ConditionSummaryRow]:
        """
        Get market conditions for a ticker.

        Args:
            ticker: Ticker symbol (e.g., "SPX")
            limit: Max number of records to return

        Returns:
            List of condition dicts ordered by created_at DESC
        """
        query = """
            SELECT
                id,
                ticker,
                created_at AS timestamp,
                opinion_score,
                overextension,
                momentum_state,
                volatility_percentile,
                price_deviation,
                volume_surge,
                price_structure,
                time_multiplier,
                session_progress,
                source,
                adx,
                adx_exhausted,
                choppiness,
                bull_conviction_fading,
                bear_conviction_fading
            FROM conditions
            WHERE ticker = $1
            ORDER BY created_at DESC
            LIMIT $2
        """
        return cast(list[ConditionSummaryRow], await self.fetch(query, ticker, limit))

    async def get_at_time(
        self,
        ticker: str,
        as_of_time: datetime,
        max_age_minutes: int = 10,
    ) -> Optional[ConditionAtTimeRow]:
        """
        Get market conditions at a specific timestamp with freshness check.

        For SPX (which has no volume data), falls back to MES1 conditions
        if SPX conditions are stale or missing.

        Args:
            ticker: Ticker symbol
            as_of_time: Get conditions as of this time
            max_age_minutes: Maximum age of conditions to consider fresh

        Returns:
            Condition dict with all fields, or None if no fresh conditions
        """
        from datetime import timedelta

        staleness_cutoff = as_of_time - timedelta(minutes=max_age_minutes)

        # SPX has no volume, so fall back to MES1 (ES futures proxy)
        tickers_to_check = [ticker]
        if ticker == "SPX":
            tickers_to_check = ["SPX", "MES1"]

        for check_ticker in tickers_to_check:
            normalized = self.normalize_ticker(check_ticker)

            row = await self.fetchrow(
                """
                SELECT
                    opinion_score,
                    overextension,
                    momentum_state,
                    volatility_percentile,
                    price_deviation,
                    volume_surge,
                    price_structure,
                    time_multiplier,
                    session_progress,
                    created_at,
                    adx,
                    adx_exhausted,
                    choppiness,
                    bull_conviction_fading,
                    bear_conviction_fading
                FROM conditions
                WHERE ticker = $1 AND created_at <= $2 AND created_at >= $3
                ORDER BY created_at DESC
                LIMIT 1
                """,
                normalized,
                as_of_time,
                staleness_cutoff,
            )

            if row:
                result: ConditionAtTimeRow = {
                    "ticker": check_ticker,
                    "opinion_score": row["opinion_score"],
                    "overextension": row["overextension"],
                    "momentum_state": row["momentum_state"],
                    "volatility_percentile": row["volatility_percentile"],
                    "price_deviation": row["price_deviation"],
                    "volume_surge": row["volume_surge"],
                    "price_structure": row["price_structure"],
                    "time_multiplier": row["time_multiplier"],
                    "session_progress": row["session_progress"],
                    "created_at": row["created_at"],
                    "adx": row["adx"],
                    "adx_exhausted": row["adx_exhausted"],
                    "choppiness": row["choppiness"],
                    "bull_conviction_fading": row["bull_conviction_fading"],
                    "bear_conviction_fading": row["bear_conviction_fading"],
                }
                return result

        return None

    async def get_latest(
        self,
        ticker: str,
        max_age_minutes: int = 10,
    ) -> Optional[ConditionAtTimeRow]:
        """
        Get the most recent market conditions for a ticker.

        For SPX (which has no volume data), falls back to MES1 conditions
        if SPX conditions are stale or missing.

        Args:
            ticker: Ticker symbol
            max_age_minutes: Maximum age of conditions to consider fresh

        Returns:
            Condition dict with all fields, or None if no fresh conditions
        """
        from datetime import timedelta

        import pytz

        now = datetime.now(pytz.UTC)
        staleness_cutoff = now - timedelta(minutes=max_age_minutes)

        # SPX has no volume, so fall back to MES1 (ES futures proxy)
        tickers_to_check = [ticker]
        if ticker == "SPX":
            tickers_to_check = ["SPX", "MES1"]

        for check_ticker in tickers_to_check:
            normalized = self.normalize_ticker(check_ticker)

            row = await self.fetchrow(
                """
                SELECT
                    opinion_score,
                    overextension,
                    momentum_state,
                    volatility_percentile,
                    price_deviation,
                    volume_surge,
                    price_structure,
                    time_multiplier,
                    session_progress,
                    created_at,
                    adx,
                    adx_exhausted,
                    choppiness,
                    bull_conviction_fading,
                    bear_conviction_fading
                FROM conditions
                WHERE ticker = $1 AND created_at >= $2
                ORDER BY created_at DESC
                LIMIT 1
                """,
                normalized,
                staleness_cutoff,
            )

            if row:
                result: ConditionAtTimeRow = {
                    "ticker": check_ticker,
                    "opinion_score": row["opinion_score"],
                    "overextension": row["overextension"],
                    "momentum_state": row["momentum_state"],
                    "volatility_percentile": row["volatility_percentile"],
                    "price_deviation": row["price_deviation"],
                    "volume_surge": row["volume_surge"],
                    "price_structure": row["price_structure"],
                    "time_multiplier": row["time_multiplier"],
                    "session_progress": row["session_progress"],
                    "created_at": row["created_at"],
                    "adx": row["adx"],
                    "adx_exhausted": row["adx_exhausted"],
                    "choppiness": row["choppiness"],
                    "bull_conviction_fading": row["bull_conviction_fading"],
                    "bear_conviction_fading": row["bear_conviction_fading"],
                }
                return result

        return None

    async def insert(
        self,
        ticker: str,
        opinion_score: int,
        overextension: str,
        momentum_state: str,
        volatility_percentile: int,
        price_deviation: float,
        source: str,
        tv_alert_message: str,
        volume_surge: Optional[bool] = None,
        price_structure: Optional[str] = None,
        time_multiplier: Optional[float] = None,
        session_progress: Optional[int] = None,
        adx: Optional[float] = None,
        adx_exhausted: Optional[bool] = None,
        choppiness: Optional[float] = None,
        bull_conviction_fading: Optional[bool] = None,
        bear_conviction_fading: Optional[bool] = None,
    ) -> int:
        """
        Insert a new market conditions record.

        Returns:
            ID of inserted record
        """
        ticker = self.normalize_ticker(ticker)

        row = await self.fetchrow(
            """
            INSERT INTO conditions
            (ticker, opinion_score, overextension, momentum_state, volatility_percentile, price_deviation,
             volume_surge, price_structure, time_multiplier, session_progress, source, tv_alert_message,
             adx, adx_exhausted, choppiness, bull_conviction_fading, bear_conviction_fading)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17)
            RETURNING id
            """,
            ticker,
            opinion_score,
            overextension,
            momentum_state,
            volatility_percentile,
            price_deviation,
            volume_surge,
            price_structure,
            time_multiplier,
            session_progress,
            source,
            tv_alert_message,
            adx,
            adx_exhausted,
            choppiness,
            bull_conviction_fading,
            bear_conviction_fading,
        )

        return row["id"] if row else 0

    async def count_days_with_conditions(
        self, ticker: str, start_date: "date", end_date: "date"
    ) -> int:
        """
        Count distinct days that have conditions data for a ticker.

        Used by data availability checks to verify conditions coverage.

        Args:
            ticker: Ticker symbol
            start_date: Start of date range (inclusive)
            end_date: End of date range (inclusive)

        Returns:
            Number of distinct days with conditions data
        """
        ticker = self.normalize_ticker(ticker)

        # SPX falls back to MES1
        tickers = f"('{ticker}')"
        if ticker == "SPX":
            tickers = "('SPX', 'MES1')"

        # Count distinct days with data
        row = await self.fetchrow(
            f"""
            SELECT COUNT(DISTINCT DATE(created_at AT TIME ZONE 'America/Los_Angeles')) as day_count
            FROM conditions
            WHERE ticker IN {tickers}
              AND DATE(created_at AT TIME ZONE 'America/Los_Angeles') >= $1
              AND DATE(created_at AT TIME ZONE 'America/Los_Angeles') <= $2
            """,
            start_date,
            end_date,
        )

        return row["day_count"] if row else 0

    async def has_conditions_for_date(self, ticker: str, check_date: "date") -> bool:
        """
        Check if conditions data exists for a specific date.

        Used by check_day() for backtest data availability checks.

        Args:
            ticker: Ticker symbol
            check_date: The date to check

        Returns:
            True if conditions exist for that date
        """
        ticker = self.normalize_ticker(ticker)

        # SPX falls back to MES1
        tickers = f"('{ticker}')"
        if ticker == "SPX":
            tickers = "('SPX', 'MES1')"

        row = await self.fetchrow(
            f"""
            SELECT EXISTS (
                SELECT 1 FROM conditions
                WHERE ticker IN {tickers}
                  AND DATE(created_at AT TIME ZONE 'America/Los_Angeles') = $1
            ) as exists
            """,
            check_date,
        )

        return row["exists"] if row else False
