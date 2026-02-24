"""
IBKR Trade Executions Repository

Stores and queries IBKR fill/execution data.
"""

from datetime import date
from typing import Optional, cast
from uuid import UUID

from constants.market import TIMEZONE_PT
from domain.types import TradeExecutionIBKRInput, TradeExecutionIBKRRow

from .base import BaseRepository


class TradeExecutionIBKRRepository(BaseRepository):
    """Repository for IBKR trade execution/fill records."""

    async def upsert(self, data: TradeExecutionIBKRInput) -> Optional[UUID]:
        """
        Insert or update an execution record.

        Uses exec_id as dedup key. On conflict, updates commission fields
        (which arrive asynchronously via CommissionReport).

        Returns:
            UUID of the upserted row, or None on failure.
        """
        row = await self.fetchrow(
            """
            INSERT INTO trade_executions_ibkr (
                trade_id, exec_id, order_id, perm_id, acct_number,
                ticker, side, quantity, price, avg_price, cum_qty,
                exchange, order_ref, commission, commission_currency,
                realized_pnl, executed_at
            ) VALUES (
                $1, $2, $3, $4, $5,
                $6, $7, $8, $9, $10, $11,
                $12, $13, $14, $15,
                $16, $17
            )
            ON CONFLICT (exec_id) DO UPDATE SET
                commission = COALESCE(EXCLUDED.commission, trade_executions_ibkr.commission),
                commission_currency = COALESCE(EXCLUDED.commission_currency, trade_executions_ibkr.commission_currency),
                realized_pnl = COALESCE(EXCLUDED.realized_pnl, trade_executions_ibkr.realized_pnl),
                trade_id = COALESCE(EXCLUDED.trade_id, trade_executions_ibkr.trade_id)
            RETURNING id
            """,
            data.get("trade_id"),
            data["exec_id"],
            data["order_id"],
            data["perm_id"],
            data["acct_number"],
            data["ticker"],
            data["side"],
            data["quantity"],
            data["price"],
            data["avg_price"],
            data["cum_qty"],
            data["exchange"],
            data.get("order_ref"),
            data.get("commission"),
            data.get("commission_currency"),
            data.get("realized_pnl"),
            data["executed_at"],
        )
        return row["id"] if row else None

    async def update_commission(
        self,
        exec_id: str,
        commission: float,
        commission_currency: str,
        realized_pnl: Optional[float],
    ) -> bool:
        """
        Update commission fields for an execution (arrives async via CommissionReport).

        Returns:
            True if a row was updated.
        """
        result = await self.execute(
            """
            UPDATE trade_executions_ibkr
            SET commission = $2, commission_currency = $3, realized_pnl = $4
            WHERE exec_id = $1
            """,
            exec_id,
            commission,
            commission_currency,
            realized_pnl,
        )
        return result.endswith("1")

    async def get_by_trade_id(self, trade_id: UUID) -> list[TradeExecutionIBKRRow]:
        """Get all executions for a trade, ordered by executed_at."""
        rows = await self.fetch(
            """
            SELECT id, trade_id, exec_id, order_id, perm_id, acct_number,
                   ticker, side, quantity, price, avg_price, cum_qty,
                   exchange, order_ref, commission, commission_currency,
                   realized_pnl, executed_at, created_at
            FROM trade_executions_ibkr
            WHERE trade_id = $1
            ORDER BY executed_at ASC
            """,
            trade_id,
        )
        return cast(list[TradeExecutionIBKRRow], rows)

    async def get_by_date(self, target_date: date, ticker: str) -> list[TradeExecutionIBKRRow]:
        """Get all executions for a date (in PT), filtered by ticker."""
        rows = await self.fetch(
            f"""
            SELECT id, trade_id, exec_id, order_id, perm_id, acct_number,
                   ticker, side, quantity, price, avg_price, cum_qty,
                   exchange, order_ref, commission, commission_currency,
                   realized_pnl, executed_at, created_at
            FROM trade_executions_ibkr
            WHERE DATE(executed_at AT TIME ZONE '{TIMEZONE_PT}') = $1
              AND ticker = $2
            ORDER BY executed_at ASC
            """,
            target_date,
            ticker,
        )
        return cast(list[TradeExecutionIBKRRow], rows)
