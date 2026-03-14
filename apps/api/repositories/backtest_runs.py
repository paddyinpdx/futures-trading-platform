"""
Backtest Run Repository

Provides CRUD operations for backtest_runs table.
Stores run metadata and configuration snapshots.
"""

import json
from datetime import date
from typing import Any, Optional, cast
from uuid import UUID

from domain.types import BacktestRunRow, JsonValue
from .base import BaseRepository


class BacktestRunRepository(BaseRepository):
    """Repository for backtest run operations."""

    def _parse_run(self, row: Optional[BacktestRunRow]) -> Optional[BacktestRunRow]:
        """Parse JSONB fields from string to dict."""
        if row is None:
            return None
        row_dict = dict(row)
        for field in ("config_snapshot", "data_availability", "equity_metrics", "summary"):
            value = row_dict.get(field)
            if value and isinstance(value, str):
                row_dict[field] = json.loads(value)
        return cast(BacktestRunRow, row_dict)

    def _parse_runs(self, rows: list[BacktestRunRow]) -> list[BacktestRunRow]:
        """Parse JSONB fields for multiple rows."""
        return [r for r in (self._parse_run(row) for row in rows) if r is not None]

    async def get_all(
        self,
        limit: int = 50,
        offset: int = 0,
        status: Optional[str] = None,
        lightweight: bool = False,
        group_id: Optional[UUID] = None,
    ) -> list[BacktestRunRow]:
        """
        Get backtest runs ordered by most recent first.

        Args:
            limit: Maximum number of runs to return
            offset: Number of runs to skip
            status: Optional status filter ('running', 'completed', 'failed', 'cancelled')
            lightweight: If True, skip large JSONB columns (data_availability, equity_metrics)
                and extract only summary.total_points + config_snapshot.qualification.alert_types
                for fast dropdown rendering.
            group_id: Optional filter to return only runs in a specific group.
        """
        conditions: list[str] = []
        params: list[str | int | UUID] = []
        param_idx = 1

        if status:
            conditions.append(f"status = ${param_idx}")
            params.append(status)
            param_idx += 1

        if group_id:
            conditions.append(f"group_id = ${param_idx}")
            params.append(group_id)
            param_idx += 1

        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""

        if lightweight:
            # Subquery selects the limited rows first using scalar columns,
            # then outer query does JSONB extraction on only those rows.
            # Without this, PG extracts JSONB from ALL matching rows before LIMIT.
            query = f"""
                SELECT id, profile_name,
                       jsonb_build_object('qualification', jsonb_build_object(
                           'alert_types', config_snapshot->'qualification'->'alert_types'
                       )) AS config_snapshot,
                       date_range_start, date_range_end,
                       ticker, quantity,
                       status, started_at, completed_at, error_message,
                       NULL::jsonb AS data_availability,
                       NULL::jsonb AS equity_metrics,
                       jsonb_build_object('total_points',
                           COALESCE(summary->'total_points',
                                    equity_metrics->'_aggregate'->'final_pnl')
                       ) AS summary,
                       group_id
                FROM (
                    SELECT *
                    FROM backtest_runs
                    {where_clause}
                    ORDER BY started_at DESC
                    LIMIT ${param_idx} OFFSET ${param_idx + 1}
                ) AS sub
            """
        else:
            query = f"""
                SELECT id, profile_name, config_snapshot,
                       date_range_start, date_range_end,
                       ticker, quantity,
                       status, started_at, completed_at, error_message,
                       data_availability, equity_metrics, summary,
                       group_id
                FROM backtest_runs
                {where_clause}
                ORDER BY started_at DESC
                LIMIT ${param_idx} OFFSET ${param_idx + 1}
            """
        params.extend([limit, offset])
        rows = await self.fetch(query, *params)
        return self._parse_runs(cast(list[BacktestRunRow], rows))

    async def get_by_id(self, run_id: UUID, lightweight: bool = False) -> Optional[BacktestRunRow]:
        """Get a backtest run by ID.

        Args:
            run_id: The run UUID.
            lightweight: If True, skip data_availability and equity_metrics
                (large JSONB blobs) for faster loading.
        """
        if lightweight:
            query = """
                SELECT id, profile_name, config_snapshot,
                       date_range_start, date_range_end,
                       ticker, quantity,
                       status, started_at, completed_at, error_message,
                       NULL::jsonb AS data_availability,
                       NULL::jsonb AS equity_metrics,
                       summary,
                       group_id
                FROM backtest_runs
                WHERE id = $1
            """
        else:
            query = """
                SELECT id, profile_name, config_snapshot,
                       date_range_start, date_range_end,
                       ticker, quantity,
                       status, started_at, completed_at, error_message,
                       data_availability, equity_metrics, summary,
                       group_id
                FROM backtest_runs
                WHERE id = $1
            """
        row = await self.fetchrow(query, run_id)
        return self._parse_run(cast(BacktestRunRow, row) if row else None)

    async def get_by_id_prefix(
        self, prefix: str, lightweight: bool = False
    ) -> Optional[BacktestRunRow]:
        """Get a backtest run by ID prefix (8+ characters)."""
        like_pattern = prefix + "%"
        if lightweight:
            query = """
                SELECT id, profile_name, config_snapshot,
                       date_range_start, date_range_end,
                       ticker, quantity,
                       status, started_at, completed_at, error_message,
                       NULL::jsonb AS data_availability,
                       NULL::jsonb AS equity_metrics,
                       summary,
                       group_id
                FROM backtest_runs
                WHERE id::text LIKE $1
                LIMIT 1
            """
        else:
            query = """
                SELECT id, profile_name, config_snapshot,
                       date_range_start, date_range_end,
                       ticker, quantity,
                       status, started_at, completed_at, error_message,
                       data_availability, equity_metrics, summary,
                       group_id
                FROM backtest_runs
                WHERE id::text LIKE $1
                LIMIT 1
            """
        row = await self.fetchrow(query, like_pattern)
        return self._parse_run(cast(BacktestRunRow, row) if row else None)

    async def get_details(self, run_id: UUID) -> Optional[dict[str, JsonValue]]:
        """Get only the heavy JSONB fields (data_availability, equity_metrics) for a run."""
        query = """
            SELECT data_availability, equity_metrics
            FROM backtest_runs
            WHERE id = $1
        """
        row = await self.fetchrow(query, run_id)
        if row is None:
            return None
        result: dict[str, JsonValue] = dict(row)
        for field in ("data_availability", "equity_metrics"):
            value = result.get(field)
            if value and isinstance(value, str):
                result[field] = json.loads(value)
        return result

    async def get_latest_for_date(self, target_date: date) -> Optional[BacktestRunRow]:
        """
        Get the most recent completed backtest run that includes a specific date.

        Uses inclusive date range matching: finds runs where the target date
        falls within [date_range_start, date_range_end]. This ensures that
        when viewing trades for a date, only the latest backtest run's trades
        are shown, regardless of whether it was a single-day or multi-day run.

        Args:
            target_date: The date to find runs for

        Returns:
            Latest BacktestRunRow or None if no runs include that date
        """
        query = """
            SELECT id, profile_name, config_snapshot,
                   date_range_start, date_range_end,
                   ticker, quantity,
                   status, started_at, completed_at, error_message,
                   data_availability, equity_metrics, summary,
                   group_id
            FROM backtest_runs
            WHERE date_range_start <= $1
              AND date_range_end >= $1
              AND status = 'completed'
            ORDER BY completed_at DESC
            LIMIT 1
        """
        row = await self.fetchrow(query, target_date)
        return self._parse_run(cast(BacktestRunRow, row) if row else None)

    async def create(  # type: ignore[explicit-any]  # JSONB config input
        self,
        config_snapshot: dict[str, Any],
        date_range_start: date,
        date_range_end: date,
        ticker: str,
        quantity: int = 1,
        profile_name: Optional[str] = None,
        data_availability: Optional[dict[str, JsonValue]] = None,
        group_id: Optional[UUID] = None,
    ) -> BacktestRunRow:
        """
        Create a new backtest run record.

        Args:
            config_snapshot: Full configuration used for this run
            date_range_start: First date of backtest period
            date_range_end: Last date of backtest period
            ticker: Ticker symbol
            quantity: Contracts/shares per trade
            profile_name: Name of the trading profile used
            data_availability: DA check results for frontend rehydration
            group_id: UUID to group parallel runs launched together

        Returns:
            Created run record with status='running'
        """
        query = """
            INSERT INTO backtest_runs (
                config_snapshot,
                date_range_start, date_range_end,
                ticker, quantity,
                profile_name, data_availability,
                group_id
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
            RETURNING id, profile_name, config_snapshot,
                      date_range_start, date_range_end,
                      ticker, quantity,
                      status, started_at, completed_at, error_message,
                      data_availability, equity_metrics, summary,
                      group_id
        """
        row = await self.fetchrow(
            query,
            json.dumps(config_snapshot),
            date_range_start,
            date_range_end,
            ticker,
            quantity,
            profile_name,
            json.dumps(data_availability) if data_availability else None,
            group_id,
        )
        parsed = self._parse_run(cast(BacktestRunRow, row) if row else None)
        assert parsed is not None  # INSERT RETURNING always returns a row
        return parsed

    async def complete(
        self,
        run_id: UUID,
        data_availability: Optional[dict[str, JsonValue]] = None,
        equity_metrics: Optional[dict[str, JsonValue]] = None,
        summary: Optional[dict[str, JsonValue]] = None,
    ) -> Optional[BacktestRunRow]:
        """
        Mark a run as completed.

        Args:
            run_id: Run ID to update
            data_availability: Optional data quality info (price coverage) to persist
            equity_metrics: Optional per-day equity curve and summary metrics
            summary: Optional computed summary (daily_results, stats, breakdowns)

        Returns:
            Updated BacktestRunRow or None if not found
        """
        query = """
            UPDATE backtest_runs
            SET status = 'completed',
                completed_at = NOW(),
                data_availability = $2,
                equity_metrics = $3,
                summary = $4
            WHERE id = $1
            RETURNING id, profile_name, config_snapshot,
                      date_range_start, date_range_end,
                      ticker, quantity,
                      status, started_at, completed_at, error_message,
                      data_availability, equity_metrics, summary,
                      group_id
        """
        da_json = json.dumps(data_availability) if data_availability else None
        em_json = json.dumps(equity_metrics) if equity_metrics else None
        sm_json = json.dumps(summary) if summary else None
        row = await self.fetchrow(query, run_id, da_json, em_json, sm_json)
        return self._parse_run(cast(BacktestRunRow, row) if row else None)

    async def fail(self, run_id: UUID, error_message: str) -> Optional[BacktestRunRow]:
        """
        Mark a run as failed with an error message.

        Args:
            run_id: Run ID to update
            error_message: Description of the failure

        Returns:
            Updated BacktestRunRow or None if not found
        """
        query = """
            UPDATE backtest_runs
            SET status = 'failed',
                completed_at = NOW(),
                error_message = $2
            WHERE id = $1
            RETURNING id, profile_name, config_snapshot,
                      date_range_start, date_range_end,
                      ticker, quantity,
                      status, started_at, completed_at, error_message,
                      data_availability, equity_metrics, summary,
                      group_id
        """
        row = await self.fetchrow(query, run_id, error_message)
        return self._parse_run(cast(BacktestRunRow, row) if row else None)

    async def cancel(self, run_id: UUID) -> Optional[BacktestRunRow]:
        """
        Mark a run as cancelled.

        Args:
            run_id: Run ID to cancel

        Returns:
            Updated BacktestRunRow or None if not found
        """
        query = """
            UPDATE backtest_runs
            SET status = 'cancelled',
                completed_at = NOW()
            WHERE id = $1 AND status = 'running'
            RETURNING id, profile_name, config_snapshot,
                      date_range_start, date_range_end,
                      ticker, quantity,
                      status, started_at, completed_at, error_message,
                      data_availability, equity_metrics, summary,
                      group_id
        """
        row = await self.fetchrow(query, run_id)
        return self._parse_run(cast(BacktestRunRow, row) if row else None)
