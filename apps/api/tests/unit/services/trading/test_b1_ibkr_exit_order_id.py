"""B1 regression suite: enforce non-NULL ibkr_exit_order_id linkage on
trade_exits rows for IBKR-bound trades.

Two regression cases from plans/ibkr-truth-read-model.md §"Test matrix":

  test_manual_close_writes_ibkr_exit_order_id — Path-4 (manual IBKR-app
  close) now threads the broker orderId through to partial_close_trade.
  Pre-Chunk-5 the trade_exits row stored NULL.

  test_finalize_close_fails_loud_on_missing_exit_leg — Path-3 finalize
  without an order_role='exit' keryx_orders leg refuses to write a
  NULL-oid trade_exits row and bails. Stuck-closing reconciler retries.
"""

from __future__ import annotations

import json
import secrets
from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest

from schemas.system_config import SystemConfig
from services.trading.trade_logger import disable_skip_mode, enable_skip_mode
from services.trading.trade_service import TradeService


@pytest.fixture(autouse=True)
def _skip_trade_logs():
    enable_skip_mode()
    yield
    disable_skip_mode()


def _make_ibkr() -> MagicMock:
    ibkr = MagicMock()
    ibkr.is_connected = MagicMock(return_value=True)
    ibkr.place_market_order = AsyncMock(return_value=999)
    ibkr.modify_order = AsyncMock(return_value=True)
    ibkr.cancel_order = AsyncMock(return_value=True)
    ibkr.get_order_status = AsyncMock(return_value=None)
    ibkr.get_price = MagicMock(return_value=6050.0)
    ibkr.get_positions = AsyncMock(return_value=[])
    ibkr.get_contract_ticker = MagicMock(return_value=None)
    ibkr.find_orders_by_ref = AsyncMock(return_value=[])
    return ibkr


async def _seed_open_trade(pool, *, quantity: int = 2) -> tuple[UUID, dict[str, int]]:
    """Insert a single-bracket open trade with mirror rows in pre-close state.

    Returns (trade_id, {"entry": <oid>, "stop_loss": <oid>, "take_profit": <oid>}).
    """
    targets = [
        {
            "level": "tp1",
            "points": 10.0,
            "level_price": 6060.0,
            "quantity": quantity,
            "status": "pending",
        }
    ]
    exit_settings = json.dumps({"stop_loss": {"price": 6040.0}, "targets": targets})

    trade_id = uuid4()
    base_oid = secrets.randbits(20) | 0x100000  # keep small for log readability
    order_ids = {
        "entry": base_oid,
        "stop_loss": base_oid + 1,
        "take_profit": base_oid + 2,
    }
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO keryx_trades (
                id, ticker, direction, entry_price, trading_account, status,
                remaining_quantity, initial_quantity, opened_at, exit_settings
            ) VALUES ($1, 'MES', 'long', $2, 'Test', 'open', $3, $3, NOW(), $4::jsonb)
            """,
            trade_id,
            Decimal("6050.0"),
            quantity,
            exit_settings,
        )
        bracket_id = await conn.fetchval(
            "INSERT INTO keryx_brackets (trade_id, tp_rank, quantity) "
            "VALUES ($1, 1, $2) RETURNING id",
            trade_id,
            quantity,
        )
        for role, otype in (("entry", "MKT"), ("stop_loss", "STP"), ("take_profit", "LMT")):
            oid = order_ids[role]
            await conn.execute(
                """
                INSERT INTO keryx_orders (
                    trade_id, bracket_id, order_role, order_type,
                    intended_quantity, tif, ibkr_order_id
                ) VALUES ($1, $2, $3, $4, $5, 'GTC', $6)
                """,
                trade_id,
                bracket_id,
                role,
                otype,
                quantity,
                oid,
            )
            await conn.execute(
                """
                INSERT INTO ibkr_orders (
                    ibkr_perm_id, ibkr_order_id, keryx_trade_id, ticker,
                    action, order_type, quantity, status,
                    filled_qty, remaining_qty, submitted_at, last_status_at
                ) VALUES ($1, $2, $3, 'MES', 'BUY', $4, $5, 'Submitted', 0, 0, NOW(), NOW())
                """,
                secrets.randbits(62),
                oid,
                trade_id,
                otype,
                quantity,
            )
    return trade_id, order_ids


async def _cleanup(pool, trade_id: UUID) -> None:
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM trade_logs WHERE trade_id = $1", trade_id)
        await conn.execute("DELETE FROM trade_exits WHERE trade_id = $1", trade_id)
        await conn.execute("DELETE FROM ibkr_orders WHERE keryx_trade_id = $1", trade_id)
        await conn.execute("DELETE FROM keryx_brackets WHERE trade_id = $1", trade_id)
        await conn.execute("DELETE FROM keryx_trades WHERE id = $1", trade_id)


class TestManualCloseWritesIbkrExitOrderId:
    @pytest.mark.asyncio
    async def test_handle_manual_close_fill_writes_orderid_to_trade_exits(self, unit_db_pool):
        """B1 regression #1: Path-4 (manual IBKR-app close) records the
        broker orderId on the trade_exits row (NULL pre-Chunk-5)."""
        trade_id, _ = await _seed_open_trade(unit_db_pool, quantity=2)
        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            manual_close_oid = 999_888_777

            await svc.handle_manual_close_fill(
                trade_id=trade_id,
                fill_price=6055.0,
                slice_qty=2,
                ibkr_order_id=manual_close_oid,
            )

            async with unit_db_pool.acquire() as conn:
                row = await conn.fetchrow(
                    "SELECT exit_reason, ibkr_exit_order_id FROM trade_exits WHERE trade_id = $1",
                    trade_id,
                )
            assert row is not None
            assert row["exit_reason"] == "manual_ibkr_app"
            assert row["ibkr_exit_order_id"] == manual_close_oid, (
                f"B1 regression: handle_manual_close_fill wrote NULL/wrong oid "
                f"({row['ibkr_exit_order_id']}) instead of {manual_close_oid}"
            )
        finally:
            await _cleanup(unit_db_pool, trade_id)


class TestFinalizeCloseFailsLoudOnMissingExitLeg:
    @pytest.mark.asyncio
    async def test_path3_finalize_without_exit_leg_returns_none(self, unit_db_pool):
        """B1 regression #2: finalize_close on an IBKR-bound trade with
        remaining>0 but no order_role='exit' leg refuses to write a
        NULL-oid trade_exits row and returns None."""
        trade_id, _ = await _seed_open_trade(unit_db_pool, quantity=2)
        try:
            async with unit_db_pool.acquire() as conn:
                await conn.execute(
                    "UPDATE keryx_trades SET status = 'closing' WHERE id = $1",
                    trade_id,
                )

            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            result = await svc.finalize_close(trade_id, 6055.0)
            assert result is None

            async with unit_db_pool.acquire() as conn:
                trade_row = await conn.fetchrow(
                    "SELECT status FROM keryx_trades WHERE id = $1", trade_id
                )
                exits_count = await conn.fetchval(
                    "SELECT count(*) FROM trade_exits WHERE trade_id = $1", trade_id
                )
            # Status stayed in 'closing' (stuck-closing reconciler will retry).
            assert trade_row["status"] == "closing"
            # No phantom row written.
            assert exits_count == 0
        finally:
            await _cleanup(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_backtest_trade_bypasses_guard(self, unit_db_pool):
        """Backtest trades have no broker side — the guard does not apply.
        Path-3 finalize succeeds even without an exit-role leg."""
        trade_id, _ = await _seed_open_trade(unit_db_pool, quantity=2)
        try:
            async with unit_db_pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO backtest_runs (
                        id, status, config_snapshot, started_at,
                        date_range_start, date_range_end
                    ) VALUES ($1, 'completed', '{}'::jsonb, NOW(),
                              '2026-01-01', '2026-01-02')
                    """,
                    trade_id,
                )
                await conn.execute(
                    "UPDATE keryx_trades SET status = 'closing', backtest_run_id = $2 "
                    "WHERE id = $1",
                    trade_id,
                    trade_id,
                )

            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            # Backtest closes carry the simulation clock (real callers thread it
            # via _finalize_if_ready); _execute_close asserts it's present for
            # backtest trades so a wall-clock now() can't leak into closed_at.
            sim_close = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
            result = await svc.finalize_close(trade_id, 6055.0, closed_at=sim_close)
            assert result is not None
            assert result["status"] == "closed"

            async with unit_db_pool.acquire() as conn:
                await conn.execute("DELETE FROM backtest_runs WHERE id = $1", trade_id)
        finally:
            await _cleanup(unit_db_pool, trade_id)
