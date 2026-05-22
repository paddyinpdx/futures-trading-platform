"""B2 regression suite: closure_ready-gated finalize.

Test matrix in plans/ibkr-truth-read-model.md §"Test matrix" (Phase 3).
"""

from __future__ import annotations

import asyncio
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
    ibkr.modify_order = AsyncMock(return_value=True)
    ibkr.cancel_order = AsyncMock(return_value=True)
    ibkr.get_order_status = AsyncMock(return_value=None)
    ibkr.get_price = MagicMock(return_value=6050.0)
    ibkr.get_positions = AsyncMock(return_value=[])
    ibkr.get_contract_ticker = MagicMock(return_value=None)
    ibkr.find_orders_by_ref = AsyncMock(return_value=[])
    return ibkr


async def _seed_trade(
    pool,
    *,
    quantity: int = 2,
    mirror_terminal: bool = True,
) -> tuple[UUID, dict[str, int]]:
    """Insert a 2-bracket open trade. Returns (trade_id, order_id_map).

    order_id_map: {"entry_1": <oid>, "stop_loss_1": ..., "take_profit_1": ...,
                   "entry_2": ..., "stop_loss_2": ..., "take_profit_2": ...}

    mirror_terminal=True: ibkr_orders rows are inserted in the natural
    post-close state (entry+TP=Filled, SL=Cancelled) so closure_ready=True.
    mirror_terminal=False: SL/TP=Submitted so closure_ready=False until the
    test UPSERTs them to terminal.
    """
    bracket_specs = [
        {
            "tp_rank": 1,
            "ibkr_entry_order_id": 1100,
            "ibkr_stop_order_id": 1200,
            "ibkr_tp_order_id": 1300,
        },
        {
            "tp_rank": 2,
            "ibkr_entry_order_id": 1110,
            "ibkr_stop_order_id": 1210,
            "ibkr_tp_order_id": 1310,
        },
    ]
    targets = [
        {
            "level": f"tp{spec['tp_rank']}",
            "points": 10.0,
            "level_price": 6060.0,
            "quantity": 1,
            "status": "pending",
        }
        for spec in bracket_specs
    ]
    exit_settings = json.dumps({"stop_loss": {"price": 6040.0}, "targets": targets})

    trade_id = uuid4()
    order_id_map: dict[str, int] = {}
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO keryx_trades (
                id, ticker, direction, entry_price, trading_account, status,
                remaining_quantity, initial_quantity,
                opened_at, exit_settings
            ) VALUES ($1, 'MES', 'long', $2, 'Test', 'open', $3, $3, NOW(), $4::jsonb)
            """,
            trade_id,
            Decimal("6050.0"),
            quantity,
            exit_settings,
        )
        for spec in bracket_specs:
            bracket_id = await conn.fetchval(
                "INSERT INTO keryx_brackets (trade_id, tp_rank, quantity) VALUES ($1, $2, 1) RETURNING id",
                trade_id,
                spec["tp_rank"],
            )
            for role, oid, otype in (
                ("entry", spec["ibkr_entry_order_id"], "MKT"),
                ("stop_loss", spec["ibkr_stop_order_id"], "STP"),
                ("take_profit", spec["ibkr_tp_order_id"], "LMT"),
            ):
                exit_reason_val: str | None
                if role == "take_profit":
                    exit_reason_val = f"tp:tp{spec['tp_rank']}"
                elif role == "stop_loss":
                    exit_reason_val = "stop_loss"
                else:
                    exit_reason_val = None
                await conn.execute(
                    """
                    INSERT INTO keryx_orders (
                        trade_id, bracket_id, order_role, order_type,
                        intended_quantity, tif, ibkr_order_id, exit_reason
                    ) VALUES ($1, $2, $3, $4, 1, 'GTC', $5, $6)
                    """,
                    trade_id,
                    bracket_id,
                    role,
                    otype,
                    oid,
                    exit_reason_val,
                )
                order_id_map[f"{role}_{spec['tp_rank']}"] = oid
                if mirror_terminal:
                    mirror_status = "Cancelled" if role == "stop_loss" else "Filled"
                else:
                    mirror_status = "Filled" if role == "entry" else "Submitted"
                await conn.execute(
                    """
                    INSERT INTO ibkr_orders (
                        ibkr_perm_id, ibkr_order_id, keryx_trade_id, ticker,
                        action, order_type, quantity, status,
                        filled_qty, remaining_qty, submitted_at, last_status_at
                    ) VALUES ($1, $2, $3, 'MES', 'BUY', $4, 1, $5, 0, 0, NOW(), NOW())
                    """,
                    secrets.randbits(62),
                    oid,
                    trade_id,
                    otype,
                    mirror_status,
                )
    return trade_id, order_id_map


async def _cleanup(pool, trade_id: UUID) -> None:
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM trade_logs WHERE trade_id = $1", trade_id)
        await conn.execute("DELETE FROM trade_exits WHERE trade_id = $1", trade_id)
        await conn.execute("DELETE FROM ibkr_executions WHERE keryx_trade_id = $1", trade_id)
        await conn.execute("DELETE FROM ibkr_orders WHERE keryx_trade_id = $1", trade_id)
        await conn.execute("DELETE FROM keryx_orders WHERE trade_id = $1", trade_id)
        await conn.execute("DELETE FROM keryx_brackets WHERE trade_id = $1", trade_id)
        await conn.execute("DELETE FROM keryx_trades WHERE id = $1", trade_id)


async def _trade(pool, trade_id: UUID) -> dict | None:
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM keryx_trades WHERE id = $1", trade_id)
    return dict(row) if row else None


async def _set_mirror_status(pool, order_id: int, status: str) -> None:
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE ibkr_orders SET status = $2, last_status_at = NOW() WHERE ibkr_order_id = $1",
            order_id,
            status,
        )


# =============================================================================
# B2 regression: partial_close_trade no longer flips status='closed' inline
# =============================================================================


class TestPartialCloseTradeNoInlineClose:
    @pytest.mark.asyncio
    async def test_drain_with_mirror_still_submitted_keeps_trade_open(self, unit_db_pool):
        """eaa55acf-style regression: bracket fills drain remaining=0 but
        sibling SL bracket-2 hasn't been cancelled at IBKR yet. closure_ready
        returns False → _finalize_if_ready no-ops → status stays 'open'.
        Then UPSERT the SL mirror to 'Cancelled' and re-invoke
        _finalize_if_ready: status flips to 'closed'.
        """
        trade_id, oids = await _seed_trade(unit_db_pool, quantity=2, mirror_terminal=False)
        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            await svc.partial_close_trade(
                trade_id=trade_id,
                quantity=1,
                exit_price=6060.0,
                exit_reason="tp:tp1",
                ibkr_exit_order_id=oids["take_profit_1"],
            )
            after_first = await _trade(unit_db_pool, trade_id)
            assert after_first["remaining_quantity"] == 1
            assert after_first["status"] == "open"

            await svc.partial_close_trade(
                trade_id=trade_id,
                quantity=1,
                exit_price=6062.0,
                exit_reason="tp:tp2",
                ibkr_exit_order_id=oids["take_profit_2"],
            )
            after_second = await _trade(unit_db_pool, trade_id)
            assert after_second["remaining_quantity"] == 0
            # B2 fix: status MUST stay 'open' because the SL mirror rows are
            # still Submitted. Pre-refactor this was 'closed'.
            assert after_second["status"] == "open", (
                "B2 regression: partial_close_trade flipped status='closed' without closure_ready"
            )

            await _set_mirror_status(unit_db_pool, oids["stop_loss_1"], "Cancelled")
            await _set_mirror_status(unit_db_pool, oids["stop_loss_2"], "Cancelled")
            await _set_mirror_status(unit_db_pool, oids["take_profit_1"], "Filled")
            await _set_mirror_status(unit_db_pool, oids["take_profit_2"], "Filled")

            result = await svc._finalize_if_ready(trade_id, 6062.0)
            assert result is not None

            after_terminal = await _trade(unit_db_pool, trade_id)
            assert after_terminal["status"] == "closed"
        finally:
            await _cleanup(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_drain_with_mirror_terminal_finalizes(self, unit_db_pool):
        """Happy path: both bracket fills drain remaining=0 AND all mirror
        rows are terminal → status flips to 'closed' on the second partial.
        """
        trade_id, oids = await _seed_trade(unit_db_pool, quantity=2, mirror_terminal=True)
        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            await svc.partial_close_trade(
                trade_id=trade_id,
                quantity=1,
                exit_price=6060.0,
                exit_reason="tp:tp1",
                ibkr_exit_order_id=oids["take_profit_1"],
            )
            await svc.partial_close_trade(
                trade_id=trade_id,
                quantity=1,
                exit_price=6062.0,
                exit_reason="tp:tp2",
                ibkr_exit_order_id=oids["take_profit_2"],
            )

            after = await _trade(unit_db_pool, trade_id)
            assert after["status"] == "closed"
            assert after["remaining_quantity"] == 0
            # VWAP across the two trade_exits (6060*1 + 6062*1) / 2 = 6061.0
            assert float(after["exit_price"]) == 6061.0
        finally:
            await _cleanup(unit_db_pool, trade_id)


# =============================================================================
# Idempotency of _finalize_if_ready
# =============================================================================


class TestFinalizeIfReadyIdempotent:
    @pytest.mark.asyncio
    async def test_second_call_after_close_is_noop(self, unit_db_pool):
        trade_id, oids = await _seed_trade(unit_db_pool, quantity=2, mirror_terminal=True)
        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            await svc.partial_close_trade(
                trade_id=trade_id,
                quantity=2,
                exit_price=6060.0,
                exit_reason="tp:tp1",
                ibkr_exit_order_id=oids["take_profit_1"],
            )
            row_after_close = await _trade(unit_db_pool, trade_id)
            assert row_after_close["status"] == "closed"
            closed_at_first = row_after_close["closed_at"]

            result = await svc._finalize_if_ready(trade_id, 6060.0)
            assert result is None, "second call must return None"

            row_after_second = await _trade(unit_db_pool, trade_id)
            assert row_after_second["status"] == "closed"
            # closed_at MUST NOT change on re-invocation
            assert row_after_second["closed_at"] == closed_at_first

            # Exactly one trade_exits row (no duplicate written on second call)
            async with unit_db_pool.acquire() as conn:
                count = await conn.fetchval(
                    "SELECT count(*) FROM trade_exits WHERE trade_id = $1", trade_id
                )
            assert count == 1
        finally:
            await _cleanup(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_call_on_cancelled_trade_is_noop(self, unit_db_pool):
        trade_id, _ = await _seed_trade(unit_db_pool, quantity=2, mirror_terminal=True)
        try:
            async with unit_db_pool.acquire() as conn:
                await conn.execute(
                    "UPDATE keryx_trades SET status = 'cancelled' WHERE id = $1", trade_id
                )
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")
            result = await svc._finalize_if_ready(trade_id, 6060.0)
            assert result is None
            row = await _trade(unit_db_pool, trade_id)
            assert row["status"] == "cancelled"
        finally:
            await _cleanup(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_call_when_closure_not_ready_is_noop(self, unit_db_pool):
        trade_id, _ = await _seed_trade(unit_db_pool, quantity=2, mirror_terminal=False)
        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")
            result = await svc._finalize_if_ready(trade_id, 6060.0)
            assert result is None
            row = await _trade(unit_db_pool, trade_id)
            assert row["status"] == "open"
        finally:
            await _cleanup(unit_db_pool, trade_id)


# =============================================================================
# Reactive hook in IBKREventService._store_order_event
# =============================================================================


def _build_ib_trade(*, order_id: int, perm_id: int, status: str, avg_fill_price: float):
    """Plain SimpleNamespace mock — matches the shape _store_order_event reads."""
    from types import SimpleNamespace

    return SimpleNamespace(
        order=SimpleNamespace(
            permId=perm_id,
            orderId=order_id,
            action="SELL",
            orderType="STP",
            totalQuantity=1.0,
            lmtPrice=0.0,
            auxPrice=6040.0,
            tif="GTC",
            ocaGroup="",
            ocaType=0,
            parentId=0,
            transmit=True,
            outsideRth=False,
            clientId=7,
        ),
        contract=SimpleNamespace(symbol="MES", localSymbol="MESM6"),
        orderStatus=SimpleNamespace(
            status=status,
            filled=1.0 if status == "Filled" else 0.0,
            remaining=0.0 if status == "Filled" else 1.0,
            avgFillPrice=avg_fill_price,
        ),
        fills=[],
        log=[],
    )


class TestStoreOrderEventTerminalHookFiresClosure:
    @pytest.mark.asyncio
    async def test_terminal_status_invokes_callback(self, unit_db_pool):
        """When _store_order_event UPSERTs a terminal-status ibkr_orders row
        for a trade-linked order, the new terminal_status_callback fires
        with (trade_id, fallback_price)."""
        from services.ibkr_event_service import IBKREventService

        trade_id, oids = await _seed_trade(unit_db_pool, quantity=2, mirror_terminal=False)
        try:
            service = IBKREventService(unit_db_pool)
            callback = AsyncMock()
            service.set_terminal_status_callback(callback)

            ib_trade = _build_ib_trade(
                order_id=oids["stop_loss_1"],
                perm_id=secrets.randbits(62),
                status="Filled",
                avg_fill_price=6039.5,
            )

            await service._store_order_event(ib_trade)

            assert callback.await_count == 1
            args = callback.await_args.args
            assert args[0] == trade_id
            assert float(args[1]) == pytest.approx(6039.5)
        finally:
            await _cleanup(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_non_terminal_status_does_not_invoke_callback(self, unit_db_pool):
        from services.ibkr_event_service import IBKREventService

        trade_id, oids = await _seed_trade(unit_db_pool, quantity=2, mirror_terminal=False)
        try:
            service = IBKREventService(unit_db_pool)
            callback = AsyncMock()
            service.set_terminal_status_callback(callback)

            ib_trade = _build_ib_trade(
                order_id=oids["take_profit_1"],
                perm_id=secrets.randbits(62),
                status="Submitted",
                avg_fill_price=0.0,
            )

            await service._store_order_event(ib_trade)
            assert callback.await_count == 0
        finally:
            await _cleanup(unit_db_pool, trade_id)


# =============================================================================
# Reconciler stuck-closing recovery uses closure_ready
# =============================================================================


class TestStuckClosingRecoveryUsesClosureReady:
    @pytest.mark.asyncio
    async def test_recovery_finalizes_when_closure_ready(self, unit_db_pool):
        """Trade stuck in 'closing' with all bracket legs terminal in the
        mirror → reconciler invokes closure_ready (true), reads exit fills
        from ibkr_executions, calls finalize_close."""
        from repositories.ibkr_executions import IbkrExecutionsRepository
        from repositories.trades import TradeRepository
        from services.ibkr_positions_reconciliation_service import (
            IBKRPositionsReconciliationService,
        )

        trade_id, oids = await _seed_trade(unit_db_pool, quantity=2, mirror_terminal=True)
        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            async with unit_db_pool.acquire() as conn:
                await conn.execute(
                    "UPDATE keryx_trades SET status = 'closing', remaining_quantity = 2 "
                    "WHERE id = $1",
                    trade_id,
                )
                # Path-3 stuck-recovery shape: an order_role='exit' leg
                # was placed by _send_market_exit, the MKT exit filled at
                # IBKR (ibkr_executions row below), but _execute_close got
                # stuck before flipping status='closed'. The recovery path
                # gates on closure_ready, computes VWAP from executions,
                # calls finalize_close (which now also checks the exit-leg
                # invariant). Use a fresh oid for the exit leg.
                exit_oid = secrets.randbits(20) | 0x200000
                bracket_id = await conn.fetchval(
                    "SELECT id FROM keryx_brackets WHERE trade_id = $1 LIMIT 1",
                    trade_id,
                )
                await conn.execute(
                    """
                    INSERT INTO keryx_orders (
                        trade_id, bracket_id, order_role, order_type,
                        intended_quantity, tif, ibkr_order_id, exit_reason
                    ) VALUES ($1, $2, 'exit', 'MKT', 2, 'GTC', $3, 'eod_close')
                    """,
                    trade_id,
                    bracket_id,
                    exit_oid,
                )
                await conn.execute(
                    """
                    INSERT INTO ibkr_orders (
                        ibkr_perm_id, ibkr_order_id, keryx_trade_id, ticker,
                        action, order_type, quantity, status,
                        filled_qty, remaining_qty, submitted_at, last_status_at
                    ) VALUES ($1, $2, $3, 'MES', 'SELL', 'MKT', 2, 'Filled', 2, 0,
                              NOW(), NOW())
                    """,
                    secrets.randbits(62),
                    exit_oid,
                    trade_id,
                )
                await conn.execute(
                    """
                    INSERT INTO ibkr_executions (
                        keryx_trade_id, ibkr_exec_id, ibkr_order_id, ibkr_perm_id,
                        acct_number, ticker, side, quantity, price, avg_price, cum_qty,
                        exchange, executed_at
                    ) VALUES ($1, $2, $3, $4, 'TEST', 'MES', 'SLD', 2, 6060.0, 6060.0, 2,
                              'GLOBEX', NOW())
                    """,
                    trade_id,
                    f"test-exec-{trade_id}",
                    exit_oid,
                    secrets.randbits(62),
                )

            reconciler = IBKRPositionsReconciliationService(
                ibkr,
                TradeRepository(unit_db_pool),
                executions_repo=IbkrExecutionsRepository(unit_db_pool),
                trade_service=svc,
            )
            recovered = await reconciler._recover_stuck_closing_trade(
                {"id": trade_id, "remaining_quantity": 2, "ticker": "MES", "direction": "long"}
            )
            assert recovered is True

            row = await _trade(unit_db_pool, trade_id)
            assert row["status"] == "closed"
            assert float(row["exit_price"]) == 6060.0
        finally:
            await _cleanup(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_recovery_skips_when_closure_not_ready(self, unit_db_pool):
        from repositories.ibkr_executions import IbkrExecutionsRepository
        from repositories.trades import TradeRepository
        from services.ibkr_positions_reconciliation_service import (
            IBKRPositionsReconciliationService,
        )

        trade_id, _ = await _seed_trade(unit_db_pool, quantity=2, mirror_terminal=False)
        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            async with unit_db_pool.acquire() as conn:
                await conn.execute(
                    "UPDATE keryx_trades SET status = 'closing', remaining_quantity = 2 "
                    "WHERE id = $1",
                    trade_id,
                )

            reconciler = IBKRPositionsReconciliationService(
                ibkr,
                TradeRepository(unit_db_pool),
                executions_repo=IbkrExecutionsRepository(unit_db_pool),
                trade_service=svc,
            )
            recovered = await reconciler._recover_stuck_closing_trade(
                {"id": trade_id, "remaining_quantity": 2, "ticker": "MES", "direction": "long"}
            )
            assert recovered is False

            row = await _trade(unit_db_pool, trade_id)
            assert row["status"] == "closing"
        finally:
            await _cleanup(unit_db_pool, trade_id)


# =============================================================================
# Path-3 finalize fan-out: per-trade serialization + cancelled-leg 0.0 defer
# Regression for trade d4c5bc3e (2026-05-22).
# =============================================================================


async def _seed_closing_with_exit_leg(
    pool, *, exit_price_fill: float, qty: int = 2
) -> tuple[UUID, int]:
    """Seed the d4c5bc3e shape: a 'closing' trade whose bracket children are
    all terminal at IBKR and whose Path-3 MKT exit leg has filled. closure_ready
    is true and a real exit execution exists at exit_price_fill.

    Returns (trade_id, exit_order_id).
    """
    trade_id, _ = await _seed_trade(pool, quantity=qty, mirror_terminal=True)
    exit_oid = secrets.randbits(20) | 0x400000
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE keryx_trades SET status = 'closing', remaining_quantity = $2 WHERE id = $1",
            trade_id,
            qty,
        )
        bracket_id = await conn.fetchval(
            "SELECT id FROM keryx_brackets WHERE trade_id = $1 LIMIT 1", trade_id
        )
        await conn.execute(
            """
            INSERT INTO keryx_orders (
                trade_id, bracket_id, order_role, order_type,
                intended_quantity, tif, ibkr_order_id, exit_reason
            ) VALUES ($1, $2, 'exit', 'MKT', $3, 'GTC', $4, 'stale_trade_be')
            """,
            trade_id,
            bracket_id,
            qty,
            exit_oid,
        )
        await conn.execute(
            """
            INSERT INTO ibkr_orders (
                ibkr_perm_id, ibkr_order_id, keryx_trade_id, ticker,
                action, order_type, quantity, status, filled_qty, remaining_qty,
                avg_fill_price, submitted_at, last_status_at
            ) VALUES ($1, $2, $3, 'MES', 'SELL', 'MKT', $4, 'Filled', $4, 0, $5, NOW(), NOW())
            """,
            secrets.randbits(62),
            exit_oid,
            trade_id,
            qty,
            Decimal(str(exit_price_fill)),
        )
        await conn.execute(
            """
            INSERT INTO ibkr_executions (
                keryx_trade_id, ibkr_exec_id, ibkr_order_id, ibkr_perm_id,
                acct_number, ticker, side, quantity, price, avg_price, cum_qty,
                exchange, executed_at
            ) VALUES ($1, $2, $3, $4, 'TEST', 'MES', 'SLD', $5, $6, $6, $5, 'GLOBEX', NOW())
            """,
            trade_id,
            f"test-exec-{trade_id}",
            exit_oid,
            secrets.randbits(62),
            qty,
            Decimal(str(exit_price_fill)),
        )
    return trade_id, exit_oid


class TestFinalizeFanOutSerialized:
    @pytest.mark.asyncio
    async def test_concurrent_finalize_triggers_write_one_priced_exit(self, unit_db_pool):
        """Regression for trade d4c5bc3e (2026-05-22).

        A single Path-3 MKT exit fill triggered finalize from several
        concurrent asyncio tasks: the fill-side callback, the exit order's
        own terminal hook, and the four cancelled-bracket terminal hooks
        (each passing fallback price 0.0 because cancelled legs report
        avg_fill_price=NULL). Without per-trade serialization plus the
        0.0-fallback defer, this fanned a 2-contract exit into 10 trade_exits
        rows — four of them at $0.00 (-29581 pts). Fire all six triggers
        concurrently and assert exactly one correctly-priced row.
        """
        trade_id, exit_oid = await _seed_closing_with_exit_leg(unit_db_pool, exit_price_fill=6045.5)
        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            await asyncio.gather(
                svc.finalize_close(trade_id, 6045.5),
                svc._finalize_if_ready(trade_id, 6045.5),
                svc._finalize_if_ready(trade_id, 0.0),
                svc._finalize_if_ready(trade_id, 0.0),
                svc._finalize_if_ready(trade_id, 0.0),
                svc._finalize_if_ready(trade_id, 0.0),
            )

            async with unit_db_pool.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT quantity, exit_price, ibkr_exit_order_id, pnl_points "
                    "FROM trade_exits WHERE trade_id = $1",
                    trade_id,
                )
            assert len(rows) == 1, f"expected exactly 1 exit row, got {len(rows)}"
            assert float(rows[0]["exit_price"]) == 6045.5
            assert int(rows[0]["quantity"]) == 2
            assert rows[0]["ibkr_exit_order_id"] == exit_oid
            assert float(rows[0]["pnl_points"]) == pytest.approx(-4.5)

            row = await _trade(unit_db_pool, trade_id)
            assert row["status"] == "closed"
            assert row["remaining_quantity"] == 0
            assert float(row["exit_price"]) == 6045.5
            # Trade-level P&L must not double. The fan-out's last _execute_close
            # summed the already-written duplicate rows into the total — trade
            # 828bcd70 (2026-05-22) closed showing pnl_points=-47.50 instead of
            # -23.75. Serialized finalize runs _execute_close once with zero
            # prior exits, so the per-contract pnl is computed clean.
            assert float(row["pnl_points"]) == pytest.approx(-4.5)
        finally:
            await _cleanup(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_finalize_if_ready_zero_fallback_defers_no_exit_row(self, unit_db_pool):
        """A lone cancelled-bracket closure hook (fallback 0.0, no priced exit
        rows yet) must defer: no trade_exits row, trade stays 'closing'. The
        fill-side finalize prices it later."""
        trade_id, _ = await _seed_closing_with_exit_leg(unit_db_pool, exit_price_fill=6045.5)
        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            result = await svc._finalize_if_ready(trade_id, 0.0)
            assert result is None

            async with unit_db_pool.acquire() as conn:
                count = await conn.fetchval(
                    "SELECT count(*) FROM trade_exits WHERE trade_id = $1", trade_id
                )
            assert count == 0, "cancelled-leg 0.0 fallback must not write an exit row"

            row = await _trade(unit_db_pool, trade_id)
            assert row["status"] == "closing"
        finally:
            await _cleanup(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_finalize_if_ready_positive_fallback_finalizes(self, unit_db_pool):
        """The exit order's own terminal hook carries a real avg_fill_price.
        With no priced exit rows yet, that positive fallback IS used to
        finalize — confirming the defer guard only suppresses non-positive
        fallbacks, never a genuine fill price."""
        trade_id, exit_oid = await _seed_closing_with_exit_leg(unit_db_pool, exit_price_fill=6045.5)
        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            result = await svc._finalize_if_ready(trade_id, 6045.5)
            assert result is not None

            async with unit_db_pool.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT exit_price, ibkr_exit_order_id FROM trade_exits WHERE trade_id = $1",
                    trade_id,
                )
            assert len(rows) == 1
            assert float(rows[0]["exit_price"]) == 6045.5
            assert rows[0]["ibkr_exit_order_id"] == exit_oid

            row = await _trade(unit_db_pool, trade_id)
            assert row["status"] == "closed"
        finally:
            await _cleanup(unit_db_pool, trade_id)
