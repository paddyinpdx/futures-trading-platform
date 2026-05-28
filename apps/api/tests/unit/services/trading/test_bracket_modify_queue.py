"""Tests for BracketController concurrent-modify serialization and kill switch.

Concurrent modifies for the same trade serialize through a per-trade
asyncio.Queue worker. This prevents interleaved cancel-and-replace flows
from racing each other and corrupting bracket state.

Kill switch trips after KILL_SWITCH_THRESHOLD failures within
KILL_SWITCH_WINDOW. New trades are blocked until clear_halt() is called.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
import pytz

from repositories import Repositories
from repositories.trades import TradeRepository
from services.trading.bracket_controller import (
    KILL_SWITCH_THRESHOLD,
    BracketController,
)
from services.trading.trade_logger import (
    TradeLogger,
    disable_skip_mode,
    enable_skip_mode,
)


@pytest.fixture(autouse=True)
def _skip_trade_logs():
    enable_skip_mode()
    yield
    disable_skip_mode()


@pytest.fixture
def mock_ibkr():
    """IBKR mock for the native-bracket modify path.

    request_modify(new_stop_price) → calls modify_order on each bracket's SL.
    Each modify is independently atomic at IBKR; the queue serialization is
    a Keryx-side construct (per-trade asyncio.Queue worker).
    """
    ibkr = MagicMock()
    ibkr.is_connected = MagicMock(return_value=True)
    ibkr.modify_order = AsyncMock(return_value=True)
    ibkr.cancel_order = AsyncMock(return_value=True)

    # Derive 'open' state needs entry Filled + SL/TP Submitted. Entry orderIds
    # are 100/101 (per _insert_open_trade), SL 200/201, TP 300/301.
    def _status_for(oid: int):
        oid = int(oid)
        if oid in (100, 101):
            return {"status": "Filled", "filled": 1, "remaining": 0, "avgFillPrice": 6050.0}
        return {"status": "Submitted", "filled": 0, "remaining": 1, "avgFillPrice": 0.0}

    ibkr.get_order_status = AsyncMock(side_effect=_status_for)
    ibkr.place_market_order = AsyncMock(return_value=999)
    ibkr.find_orders_by_ref = AsyncMock(return_value=[])
    ibkr.get_price = MagicMock(return_value=6050.0)
    return ibkr


@pytest.fixture
async def controller(db, mock_ibkr):
    repo = TradeRepository(db)
    repos = Repositories(db)
    logger = TradeLogger(repos)
    return BracketController(
        mock_ibkr,
        repo,
        logger,
        exec_repo=repos.ibkr_executions,
        keryx_orders_repo=repos.keryx_orders,
        ibkr_orders_repo=repos.ibkr_orders,
    )


async def _insert_open_trade(db) -> UUID:
    """Insert a fully-open trade with 2 keryx_brackets rows in 'open' state.

    Mirrors what submit_bracket + on_entry_fill produce after both parents
    fill. request_modify can then iterate the brackets' SL order IDs.
    """
    trade_id = uuid4()
    targets = [
        {
            "level": "tp1",
            "points": 10.0,
            "level_price": 6060.0,
            "quantity": 1,
            "status": "pending",
        },
        {
            "level": "tp2",
            "points": 25.0,
            "level_price": 6075.0,
            "quantity": 1,
            "status": "pending",
        },
    ]
    exit_settings = json.dumps({"stop_loss": {"price": 6040.0}, "targets": targets})
    await db.execute(
        """
        INSERT INTO keryx_trades (
            id, ticker, direction, entry_price, trading_account, status,
            remaining_quantity, initial_quantity,
            opened_at, exit_settings
        ) VALUES (
            $1, 'MES', 'long', $2, 'Test', 'open',
            2, 2, NOW(), $3::jsonb
        )
        """,
        trade_id,
        Decimal("6050.0"),
        exit_settings,
    )
    # Two brackets, each (parent=100+i, sl=200+i, tp=300+i), open.
    # Post-migration 145: tp_rank is 1-based (CHECK constraint: 1 or 2). Per-bracket
    # state is derived from keryx_orders + broker truth; we insert the intent
    # rows here so derive_state_for_bracket can resolve a non-pending state.
    for i in range(2):
        bracket_id = uuid4()
        entry_oid = 100 + i
        stop_oid = 200 + i
        tp_oid = 300 + i
        await db.execute(
            """
            INSERT INTO keryx_brackets (id, trade_id, tp_rank, quantity)
            VALUES ($1, $2, $3, 1)
            """,
            bracket_id,
            trade_id,
            i + 1,
        )
        for role, oid, otype in [
            ("entry", entry_oid, "MKT"),
            ("stop_loss", stop_oid, "STP"),
            ("take_profit", tp_oid, "LMT"),
        ]:
            await db.execute(
                """
                INSERT INTO keryx_orders (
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


# =============================================================================
# Modify queue (per-trade serialization)
# =============================================================================


class TestModifyQueueSerialization:
    """Concurrent request_modify for the same trade serialize through a worker.

    Without this, two cancel-and-replace flows could interleave and corrupt
    the bracket (e.g., second cancel arrives before first replace completes).
    """

    async def test_concurrent_modifies_run_sequentially_per_trade(self, controller, mock_ibkr, db):
        """Two parallel request_modify calls produce two sequential modify
        rounds (each round modifies all live SLs in parallel via modify_order).
        Capture invocation order to assert serialization.
        """
        trade_id = await _insert_open_trade(db)

        observed_aux: list[float] = []
        order: list[tuple[int, float]] = []

        async def capture_modify(oid, **kwargs):
            aux = kwargs.get("new_aux_price")
            if aux is not None:
                observed_aux.append(float(aux))
                order.append((int(oid), float(aux)))
            return True

        mock_ibkr.modify_order.side_effect = capture_modify

        results = await asyncio.gather(
            controller.request_modify(trade_id, new_stop_price=6045.0),
            controller.request_modify(trade_id, new_stop_price=6047.0),
        )

        # request_modify returns (success, error). Both should succeed.
        assert all(r[0] for r in results), f"Both modifies should succeed: {results}"
        assert all(r[1] is None for r in results), (
            f"Successful modifies should have error=None: {results}"
        )
        # Two brackets × two modify rounds = 4 modify_order calls with new aux.
        assert len(observed_aux) == 4
        # Serialization: all calls for the first round complete before the
        # second round starts. Every consecutive pair of calls in `order`
        # has the same aux for the first 2, then the same aux for the last 2.
        first_round = {observed_aux[0], observed_aux[1]}
        second_round = {observed_aux[2], observed_aux[3]}
        assert first_round == {observed_aux[0]}, (
            "First two modify_order calls must share an aux (parallel within round)"
        )
        assert second_round == {observed_aux[2]}, (
            "Last two modify_order calls must share an aux (parallel within round)"
        )
        assert {observed_aux[0], observed_aux[2]} == {6045.0, 6047.0}

    async def test_modify_in_terminal_state_returns_false(self, controller, mock_ibkr, db):
        """request_modify on a closed trade returns False without broker calls.

        Post-migration 145: bracket_state is gone; the per-trade terminal check
        is now driven by trades.status alone (the bracket-substates fold into
        status, with derive_state_for_bracket reading broker truth for any
        sub-distinctions the gate needs).
        """
        trade_id = await _insert_open_trade(db)
        await db.execute(
            "UPDATE keryx_trades SET status = 'closed' WHERE id = $1",
            trade_id,
        )

        ok, err = await controller.request_modify(trade_id, new_stop_price=6045.0)

        assert ok is False
        assert err and "trade status" in err.lower(), (
            f"terminal-state rejection must surface a state error, got: {err!r}"
        )
        mock_ibkr.modify_order.assert_not_awaited()


# =============================================================================
# Kill switch
# =============================================================================


class TestKillSwitchThreshold:
    """3 broker failures within 5 minutes trips the kill switch."""

    async def test_records_below_threshold_does_not_halt(self, controller):
        """N-1 failures within window → not halted yet."""
        for i in range(KILL_SWITCH_THRESHOLD - 1):
            controller._record_failure(f"test failure {i}")
        # Allow the fire-and-forget tasks (if any) to settle.
        await asyncio.sleep(0)
        assert controller.is_halted() is False

    async def test_threshold_failures_trips_kill_switch(self, controller):
        """Exactly N failures → kill switch trips on the Nth call."""
        for i in range(KILL_SWITCH_THRESHOLD):
            controller._record_failure(f"test failure {i}")
        # _record_failure schedules _trip_kill_switch as a fire-and-forget task.
        await asyncio.sleep(0.05)  # Yield to let the task run.
        assert controller.is_halted() is True
        assert controller.halt_reason() is not None
        assert "bracket failures" in controller.halt_reason()

    async def test_failures_outside_window_do_not_count(self, controller):
        """Old failures expire from the rolling window."""
        # Simulate two failures from 6 minutes ago (outside the 5-min window).
        old_ts = datetime.now(pytz.UTC) - timedelta(minutes=6)
        controller._failure_window.append(old_ts)
        controller._failure_window.append(old_ts)

        # Now record one fresh failure — old ones should be evicted.
        controller._record_failure("fresh failure")
        await asyncio.sleep(0)
        assert controller.is_halted() is False
        # Window now holds just the 1 fresh entry (the 2 old were evicted).
        assert len(controller._failure_window) == 1

    async def test_clear_halt_resets_window(self, controller):
        """Operator ack clears halt + the failure history."""
        for i in range(KILL_SWITCH_THRESHOLD):
            controller._record_failure(f"failure {i}")
        await asyncio.sleep(0.05)
        assert controller.is_halted() is True

        await controller.clear_halt()

        assert controller.is_halted() is False
        assert controller.halt_reason() is None
        assert len(controller._failure_window) == 0

    async def test_subsequent_failures_after_halt_dont_re_trip(self, controller):
        """Once halted, additional failures don't fire another kill-switch task."""
        for i in range(KILL_SWITCH_THRESHOLD):
            controller._record_failure(f"failure {i}")
        await asyncio.sleep(0.05)
        assert controller.is_halted() is True
        first_reason = controller.halt_reason()

        # More failures while halted — reason should not be overwritten.
        for i in range(3):
            controller._record_failure(f"post-halt failure {i}")
        await asyncio.sleep(0.05)
        assert controller.halt_reason() == first_reason
