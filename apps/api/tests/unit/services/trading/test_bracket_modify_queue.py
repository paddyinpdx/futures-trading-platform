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
    """IBKR mock with OCA-aware cancel cascade and verify-after-place support.

    State:
    - oca_membership maps each OID to the frozenset of its OCA siblings.
    - cancelled_ids tracks OIDs that have been cancelled (directly or via cascade).

    Behavior:
    - cancel_order(oid) marks oid AND all its OCA siblings as cancelled,
      simulating IBKR's cascade.
    - get_order_status reports Cancelled for any cancelled_ids entry; otherwise
      Submitted with remaining=1 (alive).
    - register_oca(stop, tps) lets tests register OCA groups (the default
      bracket 200/201/202 is registered automatically).
    """
    ibkr = MagicMock()
    ibkr.is_connected = MagicMock(return_value=True)
    cancelled_ids: set[int] = set()
    oca_membership: dict[int, frozenset[int]] = {}

    def register_oca(stop_oid: int, tp_oids: list[int]) -> None:
        members = frozenset({int(stop_oid), *(int(t) for t in tp_oids)})
        for m in members:
            oca_membership[m] = members

    # Default bracket placed by _insert_open_trade.
    register_oca(200, [201, 202])

    async def tracking_cancel(oid):
        oid = int(oid)
        members = oca_membership.get(oid, frozenset({oid}))
        cancelled_ids.update(members)
        return True

    async def status_by_state(order_id):
        if int(order_id) in cancelled_ids:
            return {"status": "Cancelled", "filled": 0, "remaining": 0, "avgFillPrice": 0.0}
        return {"status": "Submitted", "filled": 0, "remaining": 1, "avgFillPrice": 0.0}

    ibkr.cancel_order = AsyncMock(side_effect=tracking_cancel)
    ibkr.get_order_status = AsyncMock(side_effect=status_by_state)
    ibkr.register_oca = register_oca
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
    ibkr.place_emergency_stop = AsyncMock(return_value=999)
    ibkr.place_market_order = AsyncMock(return_value=999)
    ibkr.get_price = MagicMock(return_value=6050.0)
    return ibkr


@pytest.fixture
async def controller(db, mock_ibkr):
    repo = TradeRepository(db)
    repos = Repositories(db)
    logger = TradeLogger(repos)
    return BracketController(mock_ibkr, repo, logger)


async def _insert_open_trade(db) -> UUID:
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
        INSERT INTO trades (
            id, ticker, direction, entry_price, trading_account, status,
            quantity, remaining_quantity, initial_quantity,
            opened_at, exit_settings, bracket_state,
            entry_order_id, stop_order_id, tp_order_ids
        ) VALUES (
            $1, 'MES', 'long', $2, 'Test', 'open',
            2, 2, 2, NOW(), $3::jsonb, 'open',
            '100', '200',
            '{"201": {"target_index": 0, "level": "tp1", "quantity": 1},
              "202": {"target_index": 1, "level": "tp2", "quantity": 1}}'::jsonb
        )
        """,
        trade_id,
        Decimal("6050.0"),
        exit_settings,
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
        """Two parallel request_modify calls produce two sequential broker submissions."""
        trade_id = await _insert_open_trade(db)

        # Track the order in which place_oca_exits sees state changes.
        observed_stops: list[float] = []

        # New orders use the 1000+ range to avoid colliding with old bracket
        # IDs (200/201/202). Each new bracket is registered as its own OCA
        # group so the cancel cascade for the *next* modify can cascade
        # through all its siblings.
        async def capture_stop_price(*, stop_price, **_):
            observed_stops.append(float(stop_price))
            seq = len(observed_stops)
            stop_oid = 1000 + seq
            tp1_oid = 2000 + seq
            tp2_oid = 3000 + seq
            mock_ibkr.register_oca(stop_oid, [tp1_oid, tp2_oid])
            return {
                "ok": True,
                "stop_order_id": stop_oid,
                "tp_order_ids": {
                    str(tp1_oid): {
                        "target_index": 0,
                        "level": "tp1",
                        "quantity": 1,
                    },
                    str(tp2_oid): {
                        "target_index": 1,
                        "level": "tp2",
                        "quantity": 1,
                    },
                },
                "error": None,
            }

        mock_ibkr.place_oca_exits.side_effect = capture_stop_price

        # Fire two concurrent modifies — they should execute sequentially.
        results = await asyncio.gather(
            controller.request_modify(trade_id, new_stop_price=6045.0),
            controller.request_modify(trade_id, new_stop_price=6047.0),
        )

        assert all(results), f"Both modifies should succeed: {results}"
        assert len(observed_stops) == 2, "Each modify should produce one place_oca_exits call"
        # Both stops were processed; the queue serialized them.
        assert sorted(observed_stops) == [6045.0, 6047.0]

    async def test_modify_in_terminal_state_returns_false(self, controller, mock_ibkr, db):
        """request_modify on a closed trade returns False without broker calls."""
        trade_id = await _insert_open_trade(db)
        await db.execute(
            "UPDATE trades SET bracket_state = 'closed', status = 'closed' WHERE id = $1",
            trade_id,
        )

        ok = await controller.request_modify(trade_id, new_stop_price=6045.0)

        assert ok is False
        mock_ibkr.place_oca_exits.assert_not_awaited()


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
