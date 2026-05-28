"""Test for the F8 quantity > 0 early return inside BracketController.request_close.

When a router calls request_close directly (pending-cancel paths from
routers/trading.py:819, 1153) the upstream _cancel_broker_orders_for_trade
guard is bypassed. The early-return inside request_close mirrors that guard
so a flat trade can never reach _send_market_exit.

Real-DB style — F8 is a trade-state assertion. CLAUDE-testing.md guideline:
"Repositories — use testcontainers + real DB instead" of mocks.

See plans/naked-position-structural-fix.md F8.
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import cast
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest

from domain.types import TradeRow
from repositories import Repositories
from repositories.trades import TradeRepository
from services.trading.bracket_controller import BracketController
from services.trading.trade_logger import TradeLogger, disable_skip_mode, enable_skip_mode


@pytest.fixture(autouse=True)
def _skip_trade_logs():
    enable_skip_mode()
    yield
    disable_skip_mode()


async def _insert_trade(pool, *, remaining_quantity: int | None) -> UUID:
    """Insert an open trade with two qty=1 brackets (orderIds 100/200/201, 110/210/211).

    Post-migration 145: trades.quantity / bracket_state / keryx_brackets.bracket_state
    were dropped. tp_rank values renumbered to 1/2.
    """
    targets = [
        {"level": "tp1", "points": 10.0, "level_price": 6060.0, "quantity": 1, "status": "pending"},
        {"level": "tp2", "points": 25.0, "level_price": 6075.0, "quantity": 1, "status": "pending"},
    ]
    exit_settings = json.dumps({"stop_loss": {"price": 6040.0}, "targets": targets})
    trade_id = uuid4()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO keryx_trades (
                id, ticker, direction, entry_price, trading_account, status,
                remaining_quantity, initial_quantity, opened_at, exit_settings
            ) VALUES (
                $1, 'MES', 'long', $2, 'Test', 'open',
                $3, 2, NOW(), $4::jsonb
            )
            """,
            trade_id,
            Decimal("6050.00"),
            remaining_quantity,
            exit_settings,
        )
        for spec in [(100, 200, 201, 1), (110, 210, 211, 2)]:
            entry, stop, tp, tp_rank = spec
            bracket_row = await conn.fetchrow(
                """
                INSERT INTO keryx_brackets (trade_id, tp_rank, quantity)
                VALUES ($1, $2, 1)
                RETURNING id
                """,
                trade_id,
                tp_rank,
            )
            bracket_id = bracket_row["id"]
            for role, oid, otype in (
                ("entry", entry, "MKT"),
                ("stop_loss", stop, "STP"),
                ("take_profit", tp, "LMT"),
            ):
                await conn.execute(
                    """
                    INSERT INTO keryx_orders (
                        trade_id, bracket_id, order_role, order_type,
                        intended_quantity, tif, ibkr_order_id
                    ) VALUES ($1, $2, $3, $4, 1, 'GTC', $5)
                    """,
                    trade_id,
                    bracket_id,
                    role,
                    otype,
                    oid,
                )
    return trade_id


async def _cleanup_trade(pool, trade_id: UUID) -> None:
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM trade_logs WHERE trade_id = $1", trade_id)
        await conn.execute("DELETE FROM keryx_brackets WHERE trade_id = $1", trade_id)
        await conn.execute("DELETE FROM keryx_trades WHERE id = $1", trade_id)


def _make_ibkr() -> MagicMock:
    ibkr = MagicMock()
    ibkr.is_connected = MagicMock(return_value=True)
    ibkr.place_market_order = AsyncMock(return_value=42)
    ibkr.cancel_order = AsyncMock(return_value=True)
    ibkr.find_orders_by_ref = AsyncMock(return_value=[])
    return ibkr


def _make_controller(pool, ibkr) -> BracketController:
    repos = Repositories(pool)
    return BracketController(
        ibkr,
        TradeRepository(pool),
        TradeLogger(repos),
        exec_repo=repos.ibkr_executions,
        keryx_orders_repo=repos.keryx_orders,
        ibkr_orders_repo=repos.ibkr_orders,
    )


@pytest.mark.asyncio
async def test_request_close_short_circuits_when_remaining_zero(unit_db_pool):
    """Trade with remaining_quantity=0 must NOT reach _send_market_exit.
    Returns True to indicate "nothing to do, position is flat in our view."
    """
    trade_id = await _insert_trade(unit_db_pool, remaining_quantity=0)
    try:
        ibkr = _make_ibkr()
        ctrl = _make_controller(unit_db_pool, ibkr)
        # Snapshot reflects the DB state — what request_close's caller would
        # have passed in.
        snapshot = {
            "id": trade_id,
            "ticker": "MES",
            "direction": "long",
            "initial_quantity": 2,
            "remaining_quantity": 0,
        }

        result = await ctrl.request_close(cast(TradeRow, snapshot), exit_reason="test_close")

        assert result is True
        ibkr.place_market_order.assert_not_called()
        ibkr.cancel_order.assert_not_called()
    finally:
        await _cleanup_trade(unit_db_pool, trade_id)


@pytest.mark.asyncio
async def test_request_close_short_circuits_when_remaining_none():
    """Defensive: remaining_quantity could be None on a malformed input dict
    (the DB schema enforces NOT NULL, but transient/test paths could pass a
    sparse dict). Treat as zero — safer to no-op than to fall back to
    original quantity.

    Mock-only: the schema's NOT NULL constraint prevents a real DB row from
    having None here, so the SUT's None branch can only be exercised by
    feeding a sparse dict directly. This is a pure input-validation test.
    """
    ibkr = _make_ibkr()
    trade_repo = MagicMock()
    trade_repo.get_brackets_for_trade = AsyncMock(return_value=[])
    logger = MagicMock()
    ctrl = BracketController(
        ibkr,
        trade_repo,
        logger,
        exec_repo=MagicMock(),
        keryx_orders_repo=MagicMock(),
        ibkr_orders_repo=MagicMock(),
    )
    snapshot = {
        "id": uuid4(),
        "ticker": "MES",
        "direction": "long",
        "initial_quantity": 2,
        "remaining_quantity": None,
    }

    result = await ctrl.request_close(cast(TradeRow, snapshot), exit_reason="test_close")

    assert result is True
    ibkr.place_market_order.assert_not_called()
