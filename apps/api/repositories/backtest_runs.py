"""
Backtest Run Repository

Provides CRUD operations for backtest_runs table.
Stores run metadata and configuration snapshots.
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
        for field in ("config_snapshot", "data_availability"):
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
            SELECT id, profile_name, config_snapshot,
                   date_range_start, date_range_end,
                   ticker, quantity,
                   status, started_at, completed_at, error_message,
                   data_availability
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
            SELECT id, profile_name, config_snapshot,
                   date_range_start, date_range_end,
                   ticker, quantity,
                   status, started_at, completed_at, error_message,
                   data_availability
            FROM backtest_runs
            WHERE id = $1
        """
        row = await self.fetchrow(query, run_id)
        return self._parse_run(row)

    async def get_latest_for_date(self, target_date: date) -> Optional[dict]:
        """
        Get the most recent completed backtest run that includes a specific date.

        Uses inclusive date range matching: finds runs where the target date
        falls within [date_range_start, date_range_end]. This ensures that
        when viewing trades for a date, only the latest backtest run's trades
        are shown, regardless of whether it was a single-day or multi-day run.

        Args:
            target_date: The date to find runs for

        Returns:
            Latest run dict or None if no runs include that date
        """
        query = """
            SELECT id, profile_name, config_snapshot,
                   date_range_start, date_range_end,
                   ticker, quantity,
                   status, started_at, completed_at, error_message,
                   data_availability
            FROM backtest_runs
            WHERE date_range_start <= $1
              AND date_range_end >= $1
              AND status = 'completed'
            ORDER BY completed_at DESC
            LIMIT 1
        """
        row = await self.fetchrow(query, target_date)
        return self._parse_run(row)

    async def create(
        self,
        config_snapshot: dict,
        date_range_start: date,
        date_range_end: date,
        ticker: str = "MES1",
        quantity: int = 1,
        profile_name: Optional[str] = None,
        data_availability: Optional[dict] = None,
    ) -> dict:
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

        Returns:
            Created run record with status='running'
        """
        query = """
            INSERT INTO backtest_runs (
                config_snapshot,
                date_range_start, date_range_end,
                ticker, quantity,
                profile_name, data_availability
            )
            VALUES ($1, $2, $3, $4, $5, $6, $7)
            RETURNING id, profile_name, config_snapshot,
                      date_range_start, date_range_end,
                      ticker, quantity,
                      status, started_at, completed_at, error_message,
                      data_availability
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
        )
        return self._parse_run(row)

    async def complete(self, run_id: UUID) -> Optional[dict]:
        """
        Mark a run as completed.

        Stats are computed on-the-fly from the trades table.

        Args:
            run_id: Run ID to update

        Returns:
            Updated run record or None if not found
        """
        query = """
            UPDATE backtest_runs
            SET status = 'completed',
                completed_at = NOW()
            WHERE id = $1
            RETURNING id, profile_name, config_snapshot,
                      date_range_start, date_range_end,
                      ticker, quantity,
                      status, started_at, completed_at, error_message,
                      data_availability
        """
        row = await self.fetchrow(query, run_id)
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
            RETURNING id, profile_name, config_snapshot,
                      date_range_start, date_range_end,
                      ticker, quantity,
                      status, started_at, completed_at, error_message,
                      data_availability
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
            RETURNING id, profile_name, config_snapshot,
                      date_range_start, date_range_end,
                      ticker, quantity,
                      status, started_at, completed_at, error_message,
                      data_availability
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
            List of trade records with all fields needed for display
        """
        query = """
            SELECT t.id, t.ticker, t.direction, t.entry_price, t.exit_price,
                   t.pnl_dollars, t.pnl_pct, t.exit_reason,
                   t.opened_at, t.closed_at,
                   t.quantity, t.exit_settings, t.tags, t.trading_account
            FROM trades t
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

    async def count_alerts_by_date_for_run(self, run_id: UUID) -> dict[str, int]:
        """
        Count trade alert qualifications by date for a backtest run.

        Args:
            run_id: Backtest run ID

        Returns:
            Dict mapping date string to alert count
        """
        query = """
            SELECT DATE(ta.created_at AT TIME ZONE 'America/Los_Angeles') as alert_date,
                   COUNT(*) as count
            FROM trade_alert_qualifications taq
            JOIN trade_alerts ta ON taq.trade_alert_id = ta.id
            WHERE taq.backtest_run_id = $1
            GROUP BY DATE(ta.created_at AT TIME ZONE 'America/Los_Angeles')
        """
        rows = await self.fetch(query, run_id)
        return {str(row["alert_date"]): row["count"] for row in rows}
