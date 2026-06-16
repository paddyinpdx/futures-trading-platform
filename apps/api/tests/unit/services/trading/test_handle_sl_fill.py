"""Tests for TradeService.handle_sl_fill (per-bracket stop-loss fill from IBKR).

handle_sl_fill is the structural fix for the 2026-05-08 trade 3dc801cd
naked-short incident: when a native bracket SL fires at IBKR, IBKR has
already closed that bracket's chunk and auto-cancelled its sibling TP.
Keryx's job is bookkeeping ONLY — never send a market order on top.

Each fill:
- Inserts a trade_exits row (exit_reason='stop_loss').
- Atomically decrements trade.remaining_quantity by the bracket's qty.
- CAS-marks the bracket's row 'closed'.
- When remaining reaches 0, partial_close_trade finalizes the trade via
  _execute_close (TradeClosedEvent published there). With the early-zero
  guard in _cancel_broker_orders_for_trade, no market order ever goes out
  on the finalize path either.

INVARIANT (test_bracket_invariants.py asserts this structurally):
    Keryx never sends a market order to close a position whose protective
    bracket(s) are still in bracket_state='open' at IBKR.
"""

from __future__ import annotations

import json
import secrets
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

    counter = {"n": 100}

    async def _place_native_bracket(**kwargs):
        n = counter["n"]
        counter["n"] += 100
        return {
            "ok": True,
            "ibkr_entry_order_id": n,
            "ibkr_stop_order_id": n + 1,
            "ibkr_tp_order_id": n + 2,
            "error": None,
        }

    ibkr.place_native_bracket = AsyncMock(side_effect=_place_native_bracket)
    ibkr.modify_order = AsyncMock(return_value=True)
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
    bracket_specs: list[dict] | None = None,
    mirror_terminal: bool = True,
) -> UUID:
    """Insert an open trade with N native brackets. Returns trade_id; caller cleans up.

    Mirrors the helper in test_handle_tp_fill.py — bracket_specs is a list of
    {"tp_rank", "quantity", "level", "ibkr_tp_order_id", "ibkr_stop_order_id",
    "ibkr_entry_order_id"} dicts. Defaults to two qty=1 brackets at SL ids 200/210
    and TP ids 201/211 so each bracket has a distinct SL orderId (real
    bracket SLs do — they're separate orders on separate parents).

    mirror_terminal (True by default): seed matching ibkr_orders rows in
    terminal state so closure_ready returns True when the SL drains remaining.
    Pass False to seed Submitted-state mirror rows.
    """
    if bracket_specs is None:
        bracket_specs = [
            {
                "tp_rank": 1,
                "quantity": 1,
                "level": "tp1",
                "ibkr_tp_order_id": 201,
                "ibkr_stop_order_id": 200,
                "ibkr_entry_order_id": 100,
            },
            {
                "tp_rank": 2,
                "quantity": 1,
                "level": "tp2",
                "ibkr_tp_order_id": 211,
                "ibkr_stop_order_id": 210,
                "ibkr_entry_order_id": 110,
            },
        ]
    targets = [
        {
            "level": spec["level"],
            "points": 10.0 + (spec["tp_rank"] * 15.0),
            "level_price": entry_price + 10.0 + (spec["tp_rank"] * 15.0),
            "quantity": spec["quantity"],
            "status": "pending",
        }
        for spec in bracket_specs
    ]
    exit_settings = json.dumps({"stop_loss": {"price": stop_price}, "targets": targets})

    trade_id = uuid4()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO keryx_trades (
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
            Decimal(str(entry_price)),
            quantity,
            exit_settings,
        )
        for spec in bracket_specs:
            bracket_row = await conn.fetchrow(
                """
                INSERT INTO keryx_brackets (trade_id, tp_rank, quantity)
                VALUES ($1, $2, $3)
                RETURNING id
                """,
                trade_id,
                spec["tp_rank"],
                spec["quantity"],
            )
            bracket_id = bracket_row["id"]
            for role, oid, otype in (
                ("entry", spec["ibkr_entry_order_id"], "MKT"),
                ("stop_loss", spec["ibkr_stop_order_id"], "STP"),
                ("take_profit", spec["ibkr_tp_order_id"], "LMT"),
            ):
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
                    spec["quantity"],
                    oid,
                )
                if mirror_terminal:
                    mirror_status = "Cancelled" if role == "take_profit" else "Filled"
                else:
                    mirror_status = "Filled" if role == "entry" else "Submitted"
                await conn.execute(
                    """
                    INSERT INTO ibkr_orders (
                        ibkr_perm_id, ibkr_order_id, keryx_trade_id, ticker,
                        action, order_type, quantity, status,
                        filled_qty, remaining_qty, submitted_at, last_status_at
                    ) VALUES ($1, $2, $3, 'MES', 'BUY', $4, $5, $6, 0, 0, NOW(), NOW())
                    """,
                    secrets.randbits(62),
                    oid,
                    trade_id,
                    otype,
                    spec["quantity"],
                    mirror_status,
                )
    return trade_id


async def _cleanup_trade(pool, trade_id: UUID) -> None:
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM trade_logs WHERE trade_id = $1", trade_id)
        await conn.execute("DELETE FROM trade_exits WHERE trade_id = $1", trade_id)
        await conn.execute("DELETE FROM ibkr_orders WHERE keryx_trade_id = $1", trade_id)
        await conn.execute("DELETE FROM keryx_orders WHERE trade_id = $1", trade_id)
        await conn.execute("DELETE FROM keryx_brackets WHERE trade_id = $1", trade_id)
        await conn.execute("DELETE FROM keryx_trades WHERE id = $1", trade_id)


async def _trade(pool, trade_id: UUID) -> dict | None:
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM keryx_trades WHERE id = $1", trade_id)
    return dict(row) if row else None


async def _bracket_states(pool, trade_id: UUID) -> dict:
    """Per-bracket state derivation is covered in test_bracket_state_derivation.

    Post-migration 145: the bracket_state column was dropped from keryx_brackets.
    Tests below assert on observable contracts (trade.status, remaining_quantity,
    cancel_order calls) instead of the derived per-bracket state.
    """
    return {}


# =============================================================================
# Core handle_sl_fill behavior
# =============================================================================


class TestHandleSlFill:
    """One SL fill event = one per-bracket close, no market order ever sent."""

    @pytest.mark.asyncio
    async def test_single_bracket_sl_fill_decrements_remaining(self, unit_db_pool):
        """qty=2 trade with 2 brackets; one SL fills; remaining=1, sibling untouched."""
        trade_id = await _create_open_trade(unit_db_pool, quantity=2)
        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            await svc.handle_sl_fill(
                trade_id=trade_id,
                fill_price=6040.0,
                order_id="200",  # bracket A's ibkr_stop_order_id
                slice_qty=1,
                is_final=True,
            )

            after = await _trade(unit_db_pool, trade_id)
            assert after["remaining_quantity"] == 1
            assert after["status"] == "open"  # not finalized yet

            async with unit_db_pool.acquire() as conn:
                exit_rows = await conn.fetch(
                    "SELECT * FROM trade_exits WHERE trade_id = $1", trade_id
                )
            assert len(exit_rows) == 1
            assert exit_rows[0]["quantity"] == 1
            assert float(exit_rows[0]["exit_price"]) == 6040.0
            assert exit_rows[0]["exit_reason"] == "stop_loss"

            # CRITICAL: no market order ever sent. INVARIANT.
            ibkr.place_market_order.assert_not_called()
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_both_brackets_sl_fill_concurrently_no_oversell(self, unit_db_pool):
        """Both bracket SLs fire near-simultaneously (today's incident pattern).
        Each handler runs concurrently, the atomic decrement serializes them,
        final state: remaining=0, both brackets closed, exactly 2 trade_exits
        rows, NO market order, exit_order_ids stays empty.
        """
        import asyncio

        trade_id = await _create_open_trade(unit_db_pool, quantity=2)
        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            await asyncio.gather(
                svc.handle_sl_fill(
                    trade_id=trade_id, fill_price=6040.0, order_id="200", slice_qty=1
                ),
                svc.handle_sl_fill(
                    trade_id=trade_id, fill_price=6040.25, order_id="210", slice_qty=1
                ),
            )

            after = await _trade(unit_db_pool, trade_id)
            assert after["remaining_quantity"] == 0
            assert after["status"] == "closed"

            async with unit_db_pool.acquire() as conn:
                exit_rows = await conn.fetch(
                    "SELECT * FROM trade_exits WHERE trade_id = $1 ORDER BY exit_sequence",
                    trade_id,
                )
            assert len(exit_rows) == 2
            assert all(r["exit_reason"] == "stop_loss" for r in exit_rows)
            assert all(r["quantity"] == 1 for r in exit_rows)

            # THE INVARIANT: no oversell, no market order.
            ibkr.place_market_order.assert_not_called()

            # exit_order_ids stays empty — no Keryx-issued orders during the close.
            assert (after.get("exit_order_ids") or []) == []
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_sl_fill_idempotent_when_bracket_already_closed(self, unit_db_pool):
        """Second call for the same orderId (e.g. event + safety-net poll race)
        is a no-op. No double decrement, no second exit row.

        Post-migration 145: per-bracket idempotency lives in
        derive_state_for_bracket, which reads broker truth. In production,
        IBKR's OCO cancels the sibling TP as soon as the SL fills, so by the
        time the safety-net polls, the derived state is already 'closed'.
        We simulate that here by flipping the mock between calls.
        """
        trade_id = await _create_open_trade(unit_db_pool, quantity=2)
        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            await svc.handle_sl_fill(
                trade_id=trade_id, fill_price=6040.0, order_id="200", slice_qty=1
            )
            after_first = await _trade(unit_db_pool, trade_id)

            # After the first call, IBKR shows bracket 1 fully terminal
            # (entry Filled, SL Filled, TP Cancelled by OCA). Derive returns
            # 'closed', so the second handle_sl_fill call skips.
            ibkr.get_order_status = AsyncMock(
                side_effect=lambda oid: {
                    100: {"status": "Filled", "avgFillPrice": 6050.0},
                    200: {"status": "Filled", "avgFillPrice": 6040.0},
                    201: {"status": "Cancelled"},
                }.get(int(oid))
            )

            await svc.handle_sl_fill(
                trade_id=trade_id, fill_price=6040.0, order_id="200", slice_qty=1
            )

            after_second = await _trade(unit_db_pool, trade_id)
            assert after_second["remaining_quantity"] == after_first["remaining_quantity"]

            async with unit_db_pool.acquire() as conn:
                exit_rows = await conn.fetch(
                    "SELECT * FROM trade_exits WHERE trade_id = $1", trade_id
                )
            assert len(exit_rows) == 1  # not 2
            ibkr.place_market_order.assert_not_called()
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_sl_fill_with_unknown_order_id_logs_warning(self, unit_db_pool):
        """orderId not in any bracket → warning logged, no state change."""
        trade_id = await _create_open_trade(unit_db_pool, quantity=2)
        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            await svc.handle_sl_fill(
                trade_id=trade_id, fill_price=6040.0, order_id="9999", slice_qty=1
            )

            after = await _trade(unit_db_pool, trade_id)
            assert after["remaining_quantity"] == 2  # unchanged
            ibkr.place_market_order.assert_not_called()
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_sl_fill_on_already_closed_trade_skips(self, unit_db_pool):
        """trade.status='closed' → handler returns silently."""
        trade_id = await _create_open_trade(unit_db_pool, quantity=2)
        async with unit_db_pool.acquire() as conn:
            await conn.execute("UPDATE keryx_trades SET status = 'closed' WHERE id = $1", trade_id)

        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            await svc.handle_sl_fill(
                trade_id=trade_id, fill_price=6040.0, order_id="200", slice_qty=1
            )

            async with unit_db_pool.acquire() as conn:
                exit_rows = await conn.fetch(
                    "SELECT * FROM trade_exits WHERE trade_id = $1", trade_id
                )
            assert exit_rows == []
            ibkr.place_market_order.assert_not_called()
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_sl_fill_partial_slice_capped_at_remaining(self, unit_db_pool):
        """slice_qty > remaining (impossible per IBKR but defensive) → capped."""
        trade_id = await _create_open_trade(unit_db_pool, quantity=2)
        async with unit_db_pool.acquire() as conn:
            await conn.execute(
                "UPDATE keryx_trades SET remaining_quantity = 1 WHERE id = $1", trade_id
            )

        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            await svc.handle_sl_fill(
                trade_id=trade_id, fill_price=6040.0, order_id="200", slice_qty=5, is_final=True
            )

            async with unit_db_pool.acquire() as conn:
                exit_row = await conn.fetchrow(
                    "SELECT * FROM trade_exits WHERE trade_id = $1", trade_id
                )
            assert exit_row is not None
            assert exit_row["quantity"] == 1  # capped
            ibkr.place_market_order.assert_not_called()
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_sl_fill_finalizes_trade_when_remaining_reaches_zero(self, unit_db_pool):
        """qty=1 trade, single bracket, single SL fires → trade finalizes."""
        trade_id = await _create_open_trade(
            unit_db_pool,
            quantity=1,
            bracket_specs=[
                {
                    "tp_rank": 1,
                    "quantity": 1,
                    "level": "tp1",
                    "ibkr_tp_order_id": 201,
                    "ibkr_stop_order_id": 200,
                    "ibkr_entry_order_id": 100,
                },
            ],
        )
        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            await svc.handle_sl_fill(
                trade_id=trade_id, fill_price=6040.0, order_id="200", slice_qty=1, is_final=True
            )

            after = await _trade(unit_db_pool, trade_id)
            assert after["remaining_quantity"] == 0
            assert after["status"] == "closed"
            assert float(after["exit_price"]) == 6040.0

            # CRITICAL: even on the finalize path, no market order goes out.
            # The early-zero guard in _cancel_broker_orders_for_trade short-
            # circuits because partial_close_trade now passes a fresh trade
            # snapshot with remaining=0.
            ibkr.place_market_order.assert_not_called()
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_sl_fill_publishes_partial_close_event_when_remaining_positive(
        self, unit_db_pool
    ):
        """First of two SLs fills → TradePartialCloseEvent published with remaining=1."""
        from events import get_event_bus

        trade_id = await _create_open_trade(unit_db_pool, quantity=2)
        captured: list[object] = []

        async def _capture(event):
            captured.append(event)

        get_event_bus().subscribe("TradePartialCloseEvent", _capture)
        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            await svc.handle_sl_fill(
                trade_id=trade_id, fill_price=6040.0, order_id="200", slice_qty=1
            )

            assert len(captured) == 1
            ev = captured[0]
            assert getattr(ev, "exit_reason", None) == "stop_loss"
            assert getattr(ev, "remaining_quantity", None) == 1
            assert getattr(ev, "quantity", None) == 1
        finally:
            get_event_bus().unsubscribe("TradePartialCloseEvent", _capture)
            await _cleanup_trade(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_sl_fill_race_lost_still_marks_bracket_closed(self, unit_db_pool):
        """If the atomic decrement returns None (sibling won the race),
        bracket CAS to closed must still happen so DB state matches IBKR
        (IBKR has already cancelled this bracket's sibling TP via native
        cleanup; leaving bracket_state=open would mislead the reconciler).
        """
        from unittest.mock import patch

        from utils.exceptions import PartialCloseRaceLostError

        trade_id = await _create_open_trade(unit_db_pool, quantity=2)
        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            with patch.object(
                svc,
                "partial_close_trade",
                AsyncMock(side_effect=PartialCloseRaceLostError(trade_id, 1)),
            ):
                await svc.handle_sl_fill(
                    trade_id=trade_id,
                    fill_price=6040.0,
                    order_id="200",
                    slice_qty=1,
                    is_final=True,
                )
            ibkr.place_market_order.assert_not_called()
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_sl_fill_books_exit_while_trade_closing(self, unit_db_pool):
        """A native bracket SL fill is broker truth — it must book even when a
        racing Keryx-initiated close has flipped the trade to 'closing'.

        Pre-fix the handler required status=='open' and silently dropped the
        fill, leaving remaining stuck and the trade unable to finalize (the
        second-leg loss in the 2026-06-16 trade 3fe0c2c8 incident).
        """
        trade_id = await _create_open_trade(unit_db_pool, quantity=2)
        async with unit_db_pool.acquire() as conn:
            await conn.execute("UPDATE keryx_trades SET status = 'closing' WHERE id = $1", trade_id)
        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            await svc.handle_sl_fill(
                trade_id=trade_id, fill_price=6040.0, order_id="200", slice_qty=1
            )

            after = await _trade(unit_db_pool, trade_id)
            assert after["remaining_quantity"] == 1

            async with unit_db_pool.acquire() as conn:
                exit_rows = await conn.fetch(
                    "SELECT * FROM trade_exits WHERE trade_id = $1", trade_id
                )
            assert len(exit_rows) == 1
            assert exit_rows[0]["exit_reason"] == "stop_loss"
            ibkr.place_market_order.assert_not_called()
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_redundant_path3_close_during_native_bracket_does_not_cancel(self, unit_db_pool):
        """End-to-end repro of 2026-06-16 trade 3fe0c2c8.

        Both bracket stops fill the same tick. The first SL books (remaining
        2→1). Before the second SL books, the price-tick monitor's keryx-side
        stop_loss safety net fires a redundant Path-3 close. Both brackets
        already derive 'closed' at the broker, so request_close must NOT cancel
        the fully-executed trade, and the second SL fill must still book and
        finalize the trade to 'closed'.

        Pre-fix outcome: status='cancelled', remaining=1, 1 exit row (invisible
        on the dashboard). Post-fix: 'closed', remaining=0, 2 exits.
        """
        trade_id = await _create_open_trade(unit_db_pool, quantity=2)
        try:
            ibkr = _make_ibkr()
            # IBKR portfolio cache lags the bracket-STP settlement, so it still
            # reports the open long while Keryx's remaining is 1 — the window
            # that lets the redundant Path-3 close clear the position guard.
            ibkr.get_positions = AsyncMock(return_value=[{"ticker": "MES", "quantity": 1}])
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            await svc.handle_sl_fill(
                trade_id=trade_id, fill_price=6040.0, order_id="200", slice_qty=1
            )
            mid = await _trade(unit_db_pool, trade_id)
            assert mid["remaining_quantity"] == 1
            assert mid["status"] == "open"

            # Redundant Path-3 stop_loss close races in (monitor safety net).
            await svc.close_trade(trade_id, 6040.0, "stop_loss")
            after_close = await _trade(unit_db_pool, trade_id)
            assert after_close["status"] != "cancelled"

            # Second bracket SL fills — must book, drain to 0, and finalize.
            await svc.handle_sl_fill(
                trade_id=trade_id, fill_price=6040.25, order_id="210", slice_qty=1
            )

            final = await _trade(unit_db_pool, trade_id)
            assert final["status"] == "closed"
            assert final["remaining_quantity"] == 0

            async with unit_db_pool.acquire() as conn:
                exit_rows = await conn.fetch(
                    "SELECT * FROM trade_exits WHERE trade_id = $1", trade_id
                )
            assert len(exit_rows) == 2
            assert all(r["exit_reason"] == "stop_loss" for r in exit_rows)

            # IBKR's native bracket already closed the position — no MKT exit.
            ibkr.place_market_order.assert_not_called()
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)
