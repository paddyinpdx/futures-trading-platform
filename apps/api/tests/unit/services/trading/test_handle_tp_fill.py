"""Tests for TradeService.handle_tp_fill (TP limit order fill from IBKR).

These replace test_tp_limit_orders.py's TestHandleTpFill scenarios. handle_tp_fill
is called per-slice by IBKRExecutionService when an OCA TP limit order fills.

In the new bracket architecture (OCA reduce-with-block, ocaType=2):
- TP fill triggers partial_close_trade (Keryx-side accounting)
- The sibling stop's qty is reduced server-side by IBKR (no client-side modify)
- tp_order_ids is cleaned only when is_final=True (all slices of that TP filled)

These tests use the unit-test pool fixture so TradeService can be instantiated
with all its services (TradeLogger needs a pool).
"""

from __future__ import annotations

import json
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest

from schemas.system_config import SystemConfig
from services.trading.trade_logger import disable_skip_mode, enable_skip_mode
from services.trading.trade_service import TradeService


@pytest.fixture(autouse=True)
def _skip_trade_logs():
    """Skip log persistence — pool exists, but log inserts are noisy here."""
    enable_skip_mode()
    yield
    disable_skip_mode()


def _make_ibkr() -> MagicMock:
    ibkr = MagicMock()
    ibkr.is_connected = MagicMock(return_value=True)
    ibkr.place_market_order = AsyncMock(return_value=999)
    ibkr.place_parent_order = AsyncMock(
        return_value={
            "ok": True,
            "entry_order_id": 100,
            "stop_order_id": 150,
            "error": None,
        }
    )
    ibkr.place_oca_exits = AsyncMock(
        return_value={
            "ok": True,
            "stop_order_id": 200,
            "tp_order_ids": {
                "201": {"target_index": 0, "level": "tp1", "quantity": 1},
                "202": {"target_index": 1, "level": "tp2", "quantity": 1},
            },
            "error": None,
        }
    )
    ibkr.place_emergency_stop = AsyncMock(return_value=888)
    ibkr.cancel_order = AsyncMock(return_value=True)
    ibkr.get_order_status = AsyncMock(return_value=None)
    ibkr.get_price = MagicMock(return_value=6050.0)
    ibkr.get_positions = AsyncMock(return_value=[])
    ibkr.get_contract_ticker = MagicMock(return_value=None)
    return ibkr


async def _create_open_trade(
    pool,
    *,
    direction: str = "long",
    entry_price: float = 6050.0,
    quantity: int = 2,
    stop_price: float = 6040.0,
    tp_order_ids: dict | None = None,
) -> UUID:
    """Insert a fully-bracketed open trade. Returns trade_id; caller cleans up."""
    if tp_order_ids is None:
        tp_order_ids = {
            "201": {"target_index": 0, "level": "tp1", "quantity": 1},
            "202": {"target_index": 1, "level": "tp2", "quantity": 1},
        }
    targets = [
        {
            "level": "tp1",
            "points": 10.0,
            "level_price": entry_price + 10.0,
            "quantity": 1,
            "status": "pending",
        },
        {
            "level": "tp2",
            "points": 25.0,
            "level_price": entry_price + 25.0,
            "quantity": 1,
            "status": "pending",
        },
    ]
    exit_settings = json.dumps({"stop_loss": {"price": stop_price}, "targets": targets})

    trade_id = uuid4()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO trades (
                id, ticker, direction, entry_price, trading_account, status,
                quantity, remaining_quantity, initial_quantity,
                opened_at, exit_settings, bracket_state,
                entry_order_id, stop_order_id, tp_order_ids
            ) VALUES (
                $1, 'MES', $2, $3, 'Test', 'open',
                $4, $4, $4, NOW(), $5::jsonb, 'open',
                '100', '200', $6::jsonb
            )
            """,
            trade_id,
            direction,
            Decimal(str(entry_price)),
            quantity,
            exit_settings,
            json.dumps(tp_order_ids),
        )
    return trade_id


async def _cleanup_trade(pool, trade_id: UUID) -> None:
    """Delete a trade and its child rows. Tests using unit_db_pool must clean up."""
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM trade_logs WHERE trade_id = $1", trade_id)
        await conn.execute("DELETE FROM trade_exits WHERE trade_id = $1", trade_id)
        await conn.execute("DELETE FROM trades WHERE id = $1", trade_id)


async def _trade(pool, trade_id: UUID) -> dict | None:
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM trades WHERE id = $1", trade_id)
    return dict(row) if row else None


# =============================================================================
# Tests
# =============================================================================


class TestHandleTpFill:
    """TradeService.handle_tp_fill turns a TP fill slice into a partial close."""

    @pytest.mark.asyncio
    async def test_tp_fill_creates_partial_exit_record(self, unit_db_pool):
        """Single TP slice fill → trade_exits row + remaining_quantity decremented."""
        trade_id = await _create_open_trade(unit_db_pool, quantity=2)
        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            await svc.handle_tp_fill(
                trade_id=trade_id,
                fill_price=6060.0,
                order_id="201",
                slice_qty=1,
                is_final=True,
            )

            after = await _trade(unit_db_pool, trade_id)
            assert after["remaining_quantity"] == 1

            async with unit_db_pool.acquire() as conn:
                exit_row = await conn.fetchrow(
                    "SELECT * FROM trade_exits WHERE trade_id = $1", trade_id
                )
            assert exit_row is not None
            assert exit_row["quantity"] == 1
            assert float(exit_row["exit_price"]) == 6060.0
            assert exit_row["exit_reason"] == "tp:tp1"
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_final_slice_removes_tp_order_id_from_tracking(self, unit_db_pool):
        """is_final=True → tp_order_ids loses that orderId. Other TPs untouched."""
        trade_id = await _create_open_trade(unit_db_pool, quantity=2)
        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            await svc.handle_tp_fill(
                trade_id=trade_id, fill_price=6060.0, order_id="201", slice_qty=1, is_final=True
            )

            after = await _trade(unit_db_pool, trade_id)
            tp_ids = after["tp_order_ids"]
            if isinstance(tp_ids, str):
                tp_ids = json.loads(tp_ids)
            # 201 (TP1) is fully filled and removed; 202 (TP2) still tracked.
            assert "201" not in tp_ids
            assert "202" in tp_ids
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_partial_slice_keeps_tp_order_id(self, unit_db_pool):
        """is_final=False (partial slice of a multi-contract TP) → tp_order_ids retained."""
        trade_id = await _create_open_trade(
            unit_db_pool,
            quantity=4,
            tp_order_ids={"201": {"target_index": 0, "level": "tp1", "quantity": 2}},
        )
        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            # First slice of a 2-contract TP fill — there's another slice coming.
            await svc.handle_tp_fill(
                trade_id=trade_id, fill_price=6060.0, order_id="201", slice_qty=1, is_final=False
            )

            after = await _trade(unit_db_pool, trade_id)
            tp_ids = after["tp_order_ids"]
            if isinstance(tp_ids, str):
                tp_ids = json.loads(tp_ids)
            # 201 is still in tracking — more slices may still arrive.
            assert "201" in tp_ids
            assert after["remaining_quantity"] == 3  # 4 - 1
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_overfill_slice_capped_at_remaining(self, unit_db_pool):
        """slice_qty > remaining_quantity → capped at remaining (no over-close)."""
        trade_id = await _create_open_trade(unit_db_pool, quantity=2)
        # Pre-reduce to 1 — simulate a prior partial close.
        async with unit_db_pool.acquire() as conn:
            await conn.execute("UPDATE trades SET remaining_quantity = 1 WHERE id = $1", trade_id)

        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            # IBKR-reported slice is 5 (impossible), should cap at 1.
            await svc.handle_tp_fill(
                trade_id=trade_id, fill_price=6060.0, order_id="201", slice_qty=5, is_final=True
            )

            async with unit_db_pool.acquire() as conn:
                exit_row = await conn.fetchrow(
                    "SELECT * FROM trade_exits WHERE trade_id = $1", trade_id
                )
            assert exit_row is not None
            assert exit_row["quantity"] == 1  # capped, not 5
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_zero_remaining_overfill_skipped_safely(self, unit_db_pool):
        """remaining_quantity already 0 + new slice arrives → no exit row, no crash."""
        trade_id = await _create_open_trade(unit_db_pool, quantity=2)
        async with unit_db_pool.acquire() as conn:
            await conn.execute("UPDATE trades SET remaining_quantity = 0 WHERE id = $1", trade_id)

        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            await svc.handle_tp_fill(
                trade_id=trade_id, fill_price=6060.0, order_id="201", slice_qty=1, is_final=True
            )

            async with unit_db_pool.acquire() as conn:
                exit_row = await conn.fetchrow(
                    "SELECT * FROM trade_exits WHERE trade_id = $1", trade_id
                )
            assert exit_row is None
            # is_final still cleans tp_order_ids
            after = await _trade(unit_db_pool, trade_id)
            tp_ids = after["tp_order_ids"]
            if isinstance(tp_ids, str):
                tp_ids = json.loads(tp_ids)
            assert "201" not in tp_ids
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_non_open_trade_is_noop(self, unit_db_pool):
        """Trade not in 'open' status → no partial close attempted."""
        trade_id = await _create_open_trade(unit_db_pool)
        async with unit_db_pool.acquire() as conn:
            await conn.execute("UPDATE trades SET status = 'closed' WHERE id = $1", trade_id)

        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            await svc.handle_tp_fill(
                trade_id=trade_id, fill_price=6060.0, order_id="201", slice_qty=1
            )

            async with unit_db_pool.acquire() as conn:
                exit_row = await conn.fetchrow(
                    "SELECT * FROM trade_exits WHERE trade_id = $1", trade_id
                )
            assert exit_row is None
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)
