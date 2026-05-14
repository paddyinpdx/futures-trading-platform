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
    bracket_a_closed: bool = False,
    bracket_b_closed: bool = False,
) -> UUID:
    """Insert an open trade with two qty=1 brackets at distinct ibkr_stop_order_ids.

    Post-migration 145: trade_brackets.bracket_state is dropped. Per-bracket
    state is derived from trade_orders_keryx (intent) + IBKRClient.get_order_status
    (broker truth). To simulate a "closed" bracket, the caller's get_order_status
    mock returns Cancelled for that bracket's legs (the test orchestrates this
    via the mocked side_effect rather than via a stored column).
    """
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
                remaining_quantity, initial_quantity,
                opened_at, exit_settings
            ) VALUES (
                $1, 'MES', $2, $3, 'Test', 'open',
                $4, $4, NOW(), $5::jsonb
            )
            """,
            trade_id,
            direction,
            Decimal("6050.00"),
            quantity,
            exit_settings,
        )
        for spec in [
            (100, 200, 201, 1, bracket_a_closed),
            (110, 210, 211, 2, bracket_b_closed),
        ]:
            entry_oid, stop_oid, tp_oid, tp_rank, _closed = spec
            bracket_id = uuid4()
            await conn.execute(
                """
                INSERT INTO trade_brackets (
                    id, trade_id, tp_rank, quantity,
                    ibkr_entry_order_id, ibkr_stop_order_id, ibkr_tp_order_id
                ) VALUES ($1, $2, $3, 1, $4, $5, $6)
                """,
                bracket_id,
                trade_id,
                tp_rank,
                entry_oid,
                stop_oid,
                tp_oid,
            )
            # Intent rows so derive_bracket_state has something to join against;
            # without these the controller returns 'pending' (pre-placement) and
            # the safety net's terminal-state gate behaves incorrectly.
            for role, oid, otype in [
                ("entry", entry_oid, "MKT"),
                ("stop_loss", stop_oid, "STP"),
                ("take_profit", tp_oid, "LMT"),
            ]:
                await conn.execute(
                    """
                    INSERT INTO trade_orders_keryx (
                        trade_id, bracket_id, order_role, order_type,
                        intended_quantity, ibkr_order_id
                    ) VALUES ($1, $2, $3, $4, 1, $5)
                    """,
                    trade_id,
                    bracket_id,
                    role,
                    otype,
                    oid,
                )
    return trade_id


async def _cleanup(pool, trade_id: UUID) -> None:
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM trade_logs WHERE trade_id = $1", trade_id)
        await conn.execute("DELETE FROM trade_exits WHERE trade_id = $1", trade_id)
        await conn.execute("DELETE FROM trade_orders_keryx WHERE trade_id = $1", trade_id)
        await conn.execute("DELETE FROM trade_brackets WHERE trade_id = $1", trade_id)
        await conn.execute("DELETE FROM trades WHERE id = $1", trade_id)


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
        """IBKR reports SL Filled → handle_sl_fill called, NOT close_trade.

        Post-migration 145: derive_state_for_bracket reads broker truth from
        get_order_status. For the safety net to fire, the bracket must derive
        as NON-terminal — i.e. the TP leg is still alive at broker (the
        narrow window between SL fill landing and IBKR's OCO cancellation
        of the sibling TP). That's the missed-event scenario the safety net
        catches.
        """
        trade_id = await _create_trade_with_two_brackets(unit_db_pool, quantity=2)
        try:
            ibkr = _make_ibkr()
            # Bracket A: entry Filled, SL Filled (the fill to catch), TP Submitted
            #            (OCO cancel still propagating) → derive='open' → process.
            # Bracket B: entry Filled, SL Submitted (still alive), TP Submitted
            #            → derive='open', but SL not Filled so safety net skips it.
            ibkr.get_order_status = AsyncMock(
                side_effect=lambda oid: {
                    100: {"status": "Filled", "avgFillPrice": 6050.0},
                    110: {"status": "Filled", "avgFillPrice": 6050.0},
                    200: {"status": "Filled", "avgFillPrice": 6040.0},
                    201: {"status": "Submitted"},
                    210: {"status": "Submitted"},
                    211: {"status": "Submitted"},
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

        Both brackets must derive as non-terminal so the safety net processes
        them — sibling TPs are still Submitted (OCO cancel propagating).
        """
        trade_id = await _create_trade_with_two_brackets(unit_db_pool, quantity=2)
        try:
            ibkr = _make_ibkr()
            ibkr.get_order_status = AsyncMock(
                side_effect=lambda oid: {
                    100: {"status": "Filled", "avgFillPrice": 6050.0},
                    110: {"status": "Filled", "avgFillPrice": 6050.0},
                    200: {"status": "Filled", "avgFillPrice": 6040.0},
                    201: {"status": "Submitted"},
                    210: {"status": "Filled", "avgFillPrice": 6040.25},
                    211: {"status": "Submitted"},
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
        """Bracket whose derive_state returns 'closed' → safety net skips (idempotent).

        Post-migration 145: 'closed' is derived from broker truth (entry filled
        + both exits terminal). The pre-check via derive_state_for_bracket is
        an optimization — it short-circuits the safety net when IBKR's OCO has
        already completed (typical happy path: event-then-poll race where the
        event won and the bracket's exits both report terminal at broker by
        the time the poll runs). Per-trade bookkeeping idempotency is enforced
        by partial_close_trade's atomic decrement; this gate just avoids the
        extra round trip.

        Bracket A: SL Filled + TP Cancelled (OCO completed) → derive='closed' → skip.
        Bracket B: SL Filled + TP Submitted (OCO still propagating) → derive='open'
                   → process via handle_sl_fill.
        """
        trade_id = await _create_trade_with_two_brackets(unit_db_pool, quantity=2)
        try:
            ibkr = _make_ibkr()
            ibkr.get_order_status = AsyncMock(
                side_effect=lambda oid: {
                    # Bracket A: derived terminal (closed)
                    100: {"status": "Filled", "avgFillPrice": 6050.0},
                    200: {"status": "Filled", "avgFillPrice": 6040.0},
                    201: {"status": "Cancelled"},
                    # Bracket B: derived open (TP still alive)
                    110: {"status": "Filled", "avgFillPrice": 6050.0},
                    210: {"status": "Filled", "avgFillPrice": 6040.0},
                    211: {"status": "Submitted"},
                }.get(int(oid))
            )

            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            with (
                patch.object(svc, "handle_sl_fill", new_callable=AsyncMock) as mock_sl,
                patch.object(svc, "close_trade", new_callable=AsyncMock) as mock_close,
            ):
                await svc.check_live_orders(ticker="MES")

            mock_close.assert_not_called()
            # Only bracket B's SL (210) routed; bracket A skipped (derived terminal).
            assert mock_sl.await_count == 1
            assert mock_sl.call_args.kwargs["order_id"] == "210"
        finally:
            await _cleanup(unit_db_pool, trade_id)
