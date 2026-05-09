"""Tests for check_live_orders' per-bracket SL safety-net.

The execDetailsEvent → IBKRExecutionService → handle_sl_fill path is the
authoritative path for bracket SL fills. check_live_orders polls IBKR
periodically and catches missed events (reconnect, dropped event, etc.).

CRITICAL: this safety net MUST NOT call close_trade — that was the
2026-05-08 trade 3dc801cd bug (legacy `close_trade(reason='stop_loss')`
fired on the FULL trade quantity on top of IBKR's already-completed
bracket cleanup → naked opposing position).

The new path calls handle_sl_fill per-bracket, which is idempotent via
the bracket_state CAS (event-then-poll race is safe).
"""

from __future__ import annotations

import json
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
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
    ibkr.get_order_status = AsyncMock(return_value=None)
    ibkr.get_price = MagicMock(return_value=6050.0)
    ibkr.get_positions = AsyncMock(return_value=[])
    ibkr.get_contract_ticker = MagicMock(return_value=None)
    ibkr.cancel_order = AsyncMock(return_value=True)
    ibkr.modify_order = AsyncMock(return_value=True)
    ibkr.find_orders_by_ref = AsyncMock(return_value=[])
    return ibkr


async def _create_trade_with_two_brackets(
    pool,
    *,
    quantity: int = 2,
    direction: str = "long",
    stop_price: float = 6040.0,
    bracket_a_state: str = "open",
    bracket_b_state: str = "open",
) -> UUID:
    """Insert an open trade with two qty=1 brackets at distinct stop_order_ids."""
    targets = [
        {"level": "tp1", "points": 10.0, "level_price": 6060.0, "quantity": 1, "status": "pending"},
        {"level": "tp2", "points": 25.0, "level_price": 6075.0, "quantity": 1, "status": "pending"},
    ]
    exit_settings = json.dumps({"stop_loss": {"price": stop_price}, "targets": targets})

    trade_id = uuid4()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO trades (
                id, ticker, direction, entry_price, trading_account, status,
                quantity, remaining_quantity, initial_quantity,
                opened_at, exit_settings, bracket_state
            ) VALUES (
                $1, 'MES', $2, $3, 'Test', 'open',
                $4, $4, $4, NOW(), $5::jsonb, 'open'
            )
            """,
            trade_id,
            direction,
            Decimal("6050.00"),
            quantity,
            exit_settings,
        )
        for spec in [
            ("100", "200", "201", 0, bracket_a_state),
            ("110", "210", "211", 1, bracket_b_state),
        ]:
            entry_oid, stop_oid, tp_oid, target_index, state = spec
            await conn.execute(
                """
                INSERT INTO trade_brackets (
                    trade_id, target_index, quantity,
                    entry_order_id, stop_order_id, tp_order_id, bracket_state
                ) VALUES ($1, $2, 1, $3, $4, $5, $6)
                """,
                trade_id,
                target_index,
                entry_oid,
                stop_oid,
                tp_oid,
                state,
            )
    return trade_id


async def _cleanup(pool, trade_id: UUID) -> None:
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM trade_logs WHERE trade_id = $1", trade_id)
        await conn.execute("DELETE FROM trade_exits WHERE trade_id = $1", trade_id)
        await conn.execute("DELETE FROM trade_brackets WHERE trade_id = $1", trade_id)
        await conn.execute("DELETE FROM trades WHERE id = $1", trade_id)


async def _bracket_states(pool, trade_id: UUID) -> dict[str, str]:
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT stop_order_id, bracket_state FROM trade_brackets WHERE trade_id = $1",
            trade_id,
        )
    return {r["stop_order_id"]: r["bracket_state"] for r in rows}


async def _trade(pool, trade_id: UUID) -> dict | None:
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM trades WHERE id = $1", trade_id)
    return dict(row) if row else None


# =============================================================================
# Tests
# =============================================================================


class TestCheckLiveOrdersSlSafetyNet:
    """Verify the safety net routes to handle_sl_fill (NEVER close_trade)."""

    @pytest.mark.asyncio
    async def test_routes_filled_sl_to_handle_sl_fill(self, unit_db_pool):
        """IBKR reports SL Filled → handle_sl_fill called, NOT close_trade."""
        trade_id = await _create_trade_with_two_brackets(unit_db_pool, quantity=2)
        try:
            ibkr = _make_ibkr()
            # Bracket A's SL (orderId=200) reported Filled at IBKR.
            ibkr.get_order_status = AsyncMock(
                side_effect=lambda oid: {
                    100: {"status": "Filled", "avgFillPrice": 6050.0},
                    110: {"status": "Filled", "avgFillPrice": 6050.0},
                    200: {"status": "Filled", "avgFillPrice": 6040.0},
                    210: {"status": "Submitted"},
                }.get(int(oid))
            )

            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            with (
                patch.object(svc, "handle_sl_fill", new_callable=AsyncMock) as mock_sl,
                patch.object(svc, "close_trade", new_callable=AsyncMock) as mock_close,
            ):
                await svc.check_live_orders(ticker="MES")

            # CRITICAL: close_trade must NEVER be called from this path.
            mock_close.assert_not_called()
            # handle_sl_fill called exactly once for the Filled bracket A SL.
            mock_sl.assert_called_once()
            call_kwargs = mock_sl.call_args.kwargs
            assert call_kwargs["trade_id"] == trade_id
            assert call_kwargs["fill_price"] == 6040.0
            assert call_kwargs["order_id"] == "200"
            assert call_kwargs["slice_qty"] == 1
            assert call_kwargs["is_final"] is True
            # No market order ever sent.
            ibkr.place_market_order.assert_not_called()
        finally:
            await _cleanup(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_processes_all_filled_sls_in_one_pass_no_break(self, unit_db_pool):
        """Both bracket SLs reported Filled in same poll → both routed (no break).

        The legacy implementation had `break  # Only close once per trade`
        which was correct for single-bracket trades but wrong for multi-
        bracket: it skipped the second bracket's SL fill processing.
        """
        trade_id = await _create_trade_with_two_brackets(unit_db_pool, quantity=2)
        try:
            ibkr = _make_ibkr()
            ibkr.get_order_status = AsyncMock(
                side_effect=lambda oid: {
                    100: {"status": "Filled", "avgFillPrice": 6050.0},
                    110: {"status": "Filled", "avgFillPrice": 6050.0},
                    200: {"status": "Filled", "avgFillPrice": 6040.0},
                    210: {"status": "Filled", "avgFillPrice": 6040.25},
                }.get(int(oid))
            )

            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            with (
                patch.object(svc, "handle_sl_fill", new_callable=AsyncMock) as mock_sl,
                patch.object(svc, "close_trade", new_callable=AsyncMock) as mock_close,
            ):
                await svc.check_live_orders(ticker="MES")

            mock_close.assert_not_called()
            assert mock_sl.await_count == 2, (
                f"expected handle_sl_fill called for BOTH filled SLs; got {mock_sl.await_count}"
            )
            order_ids = sorted(c.kwargs["order_id"] for c in mock_sl.call_args_list)
            assert order_ids == ["200", "210"]
            ibkr.place_market_order.assert_not_called()
        finally:
            await _cleanup(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_skips_brackets_already_in_terminal_state(self, unit_db_pool):
        """Bracket already in 'closed' state → safety net skips (idempotent)."""
        trade_id = await _create_trade_with_two_brackets(
            unit_db_pool,
            quantity=2,
            bracket_a_state="closed",  # already processed
            bracket_b_state="open",
        )
        try:
            ibkr = _make_ibkr()
            # Both still report Filled at IBKR (slow status update / event already
            # processed). We must skip the closed one and only process the open one.
            ibkr.get_order_status = AsyncMock(
                side_effect=lambda oid: {
                    100: {"status": "Filled", "avgFillPrice": 6050.0},
                    110: {"status": "Filled", "avgFillPrice": 6050.0},
                    200: {"status": "Filled", "avgFillPrice": 6040.0},
                    210: {"status": "Filled", "avgFillPrice": 6040.0},
                }.get(int(oid))
            )

            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            with (
                patch.object(svc, "handle_sl_fill", new_callable=AsyncMock) as mock_sl,
                patch.object(svc, "close_trade", new_callable=AsyncMock) as mock_close,
            ):
                await svc.check_live_orders(ticker="MES")

            mock_close.assert_not_called()
            # Only bracket B's SL (210) routed; bracket A skipped because closed.
            assert mock_sl.await_count == 1
            assert mock_sl.call_args.kwargs["order_id"] == "210"
        finally:
            await _cleanup(unit_db_pool, trade_id)
