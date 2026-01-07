"""
Backtest Run Repository

Provides CRUD operations for backtest_runs table.
Stores run metadata, configuration snapshots, and results.
"""

import json
from datetime import date
from typing import Optional
from uuid import UUID

from .base import BaseRepository


class BacktestRunRepository(BaseRepository):
    """Repository for backtest run operations."""

    def _parse_run(self, row: Optional[dict]) -> Optional[dict]:
        """Parse JSONB fields from string to dict."""
        if row is None:
            return None
        for field in ("config_snapshot", "results"):
            if row.get(field) and isinstance(row[field], str):
                row[field] = json.loads(row[field])
        return row

    def _parse_runs(self, rows: list[dict]) -> list[dict]:
        """Parse JSONB fields for multiple rows."""
        return [self._parse_run(row) for row in rows]

    async def get_all(
        self,
        limit: int = 50,
        offset: int = 0,
        status: Optional[str] = None,
    ) -> list[dict]:
        """
        Get backtest runs ordered by most recent first.

        Args:
            limit: Maximum number of runs to return
            offset: Number of runs to skip
            status: Optional status filter ('running', 'completed', 'failed', 'cancelled')
        """
        conditions = []
        params = []
        param_idx = 1

        if status:
            conditions.append(f"status = ${param_idx}")
            params.append(status)
            param_idx += 1

        where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""

        query = f"""
            SELECT id, name, profile_name, config_snapshot,
                   date_range_start, date_range_end,
                   ticker, instrument_type, quantity,
                   status, started_at, completed_at, error_message,
                   results
            FROM backtest_runs
            {where_clause}
            ORDER BY started_at DESC
            LIMIT ${param_idx} OFFSET ${param_idx + 1}
        """
        params.extend([limit, offset])
        rows = await self.fetch(query, *params)
        return self._parse_runs(rows)

    async def get_by_id(self, run_id: UUID) -> Optional[dict]:
        """Get a backtest run by ID."""
        query = """
            SELECT id, name, profile_name, config_snapshot,
                   date_range_start, date_range_end,
                   ticker, instrument_type, quantity,
                   status, started_at, completed_at, error_message,
                   results
            FROM backtest_runs
            WHERE id = $1
        """
        row = await self.fetchrow(query, run_id)
        return self._parse_run(row)

    async def create(
        self,
        config_snapshot: dict,
        date_range_start: date,
        date_range_end: date,
        name: Optional[str] = None,
        profile_name: Optional[str] = None,
        ticker: str = "SPX",
        instrument_type: str = "option",
        quantity: int = 1,
    ) -> dict:
        """
        Create a new backtest run record.

        Args:
            config_snapshot: Full configuration used for this run
            date_range_start: First date of backtest period
            date_range_end: Last date of backtest period
            name: Optional user-friendly name
            profile_name: Reference to trading profile (if used)
            ticker: Ticker symbol
            instrument_type: Type of instrument (option, stock, future)
            quantity: Contracts/shares per trade

        Returns:
            Created run record with status='running'
        """
        query = """
            INSERT INTO backtest_runs (
                name, profile_name, config_snapshot,
                date_range_start, date_range_end,
                ticker, instrument_type, quantity
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
            RETURNING id, name, profile_name, config_snapshot,
                      date_range_start, date_range_end,
                      ticker, instrument_type, quantity,
                      status, started_at, completed_at, error_message,
                      results
        """
        row = await self.fetchrow(
            query,
            name,
            profile_name,
            json.dumps(config_snapshot),
            date_range_start,
            date_range_end,
            ticker,
            instrument_type,
            quantity,
        )
        return self._parse_run(row)

    async def complete(self, run_id: UUID, results: dict) -> Optional[dict]:
        """
        Mark a run as completed with results.

        Args:
            run_id: Run ID to update
            results: Results JSONB containing metrics and analysis

        Returns:
            Updated run record or None if not found
        """
        query = """
            UPDATE backtest_runs
            SET status = 'completed',
                completed_at = NOW(),
                results = $2
            WHERE id = $1
            RETURNING id, name, profile_name, config_snapshot,
                      date_range_start, date_range_end,
                      ticker, instrument_type, quantity,
                      status, started_at, completed_at, error_message,
                      results
        """
        row = await self.fetchrow(query, run_id, json.dumps(results))
        return self._parse_run(row)

    async def fail(self, run_id: UUID, error_message: str) -> Optional[dict]:
        """
        Mark a run as failed with an error message.

        Args:
            run_id: Run ID to update
            error_message: Description of the failure

        Returns:
            Updated run record or None if not found
        """
        query = """
            UPDATE backtest_runs
            SET status = 'failed',
                completed_at = NOW(),
                error_message = $2
            WHERE id = $1
            RETURNING id, name, profile_name, config_snapshot,
                      date_range_start, date_range_end,
                      ticker, instrument_type, quantity,
                      status, started_at, completed_at, error_message,
                      results
        """
        row = await self.fetchrow(query, run_id, error_message)
        return self._parse_run(row)

    async def cancel(self, run_id: UUID) -> Optional[dict]:
        """
        Mark a run as cancelled.

        Args:
            run_id: Run ID to cancel

        Returns:
            Updated run record or None if not found
        """
        query = """
            UPDATE backtest_runs
            SET status = 'cancelled',
                completed_at = NOW()
            WHERE id = $1 AND status = 'running'
            RETURNING id, name, profile_name, config_snapshot,
                      date_range_start, date_range_end,
                      ticker, instrument_type, quantity,
                      status, started_at, completed_at, error_message,
                      results
        """
        row = await self.fetchrow(query, run_id)
        return self._parse_run(row)

    async def delete(self, run_id: UUID) -> bool:
        """
        Delete a backtest run (cascades to linked trades).

        Args:
            run_id: Run ID to delete

        Returns:
            True if deleted, False if not found
        """
        query = "DELETE FROM backtest_runs WHERE id = $1 RETURNING id"
        result = await self.fetchrow(query, run_id)
        return result is not None

    async def get_trades_for_run(self, run_id: UUID) -> list[dict]:
        """
        Get all trades linked to a backtest run.

        Args:
            run_id: Run ID to get trades for

        Returns:
            List of trade records
        """
        query = """
            SELECT t.*, c.raw_score, c.qualified_score, c.qualification_details
            FROM trades t
            LEFT JOIN confidences c ON t.id = c.trade_id
            WHERE t.backtest_run_id = $1
            ORDER BY t.opened_at
        """
        return await self.fetch(query, run_id)

    async def count_by_status(self) -> dict:
        """
        Get counts of runs by status.

        Returns:
            Dict with status keys and count values
        """
        query = """
            SELECT status, COUNT(*) as count
            FROM backtest_runs
            GROUP BY status
        """
        rows = await self.fetch(query)
        return {row["status"]: row["count"] for row in rows}
