"""Unit tests for BracketController (services/trading/bracket_controller.py).

These tests use the real testcontainers PostgreSQL database (via the `db`
fixture), real TradeRepository, and real TradeLogger. Only IBKRClient is
mocked — that's the external boundary.

Per CLAUDE-testing.md: avoid mocking internal services. Mocking the repo
hides DB-level invariants like the bracket_state CHECK constraint and the
expected_state CAS in update_bracket_state. Real DB tests catch these.

Tests deliberately do NOT cover internals of place_oca_exits / place_parent_order
at the broker boundary (those have separate unit tests in test_ibkr_client.py
and live verification via scripts/ibkr_bracket_probe.py).
"""

from __future__ import annotations

import json
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest

from repositories import Repositories
from repositories.trades import TradeRepository
from services.trading.bracket_controller import BracketController
from services.trading.trade_logger import (
    TradeLogger,
    disable_skip_mode,
    enable_skip_mode,
)


@pytest.fixture(autouse=True)
def _skip_trade_logs():
    """TradeLogRepository.insert needs a pool, but unit tests use a connection.

    Skip mode short-circuits TradeLogger.log() to a no-op, matching how backtests
    handle the same constraint. Tests verify state via DB reads, not log entries.
    """
    enable_skip_mode()
    yield
    disable_skip_mode()


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
def mock_ibkr():
    """Mock IBKRClient — the external broker boundary."""
    ibkr = MagicMock()
    ibkr.is_connected = MagicMock(return_value=True)
    ibkr.place_parent_order = AsyncMock()
    ibkr.place_oca_exits = AsyncMock()
    ibkr.place_emergency_stop = AsyncMock()
    ibkr.place_market_order = AsyncMock(return_value=99999)
    ibkr.cancel_order = AsyncMock(return_value=True)
    ibkr.get_order_status = AsyncMock()
    ibkr.get_price = MagicMock(return_value=6005.0)
    return ibkr


@pytest.fixture
async def controller(db, mock_ibkr):
    """BracketController wired with real repo + real logger + mocked IBKR."""
    trade_repo = TradeRepository(db)
    repos = Repositories(db)
    logger = TradeLogger(repos)
    return BracketController(mock_ibkr, trade_repo, logger)


# =============================================================================
# Helpers
# =============================================================================


async def _insert_trade(
    db,
    *,
    bracket_state: str = "pending",
    status: str = "open",
    direction: str = "long",
    entry_price: float = 6000.0,
    quantity: int = 2,
    stop_price: float = 5990.0,
    targets=None,
    entry_order_id: str | None = None,
    stop_order_id: str | None = None,
    tp_order_ids=None,
) -> UUID:
    """Insert a real trade row with bracket fields. Returns the trade_id."""
    if targets is None:
        targets = [
            {
                "level": "tp1",
                "points": 5.0,
                "level_price": entry_price + 5.0,
                "quantity": 1,
                "status": "pending",
            },
            {
                "level": "tp2",
                "points": 10.0,
                "level_price": entry_price + 10.0,
                "quantity": 1,
                "status": "pending",
            },
        ]

    exit_settings = json.dumps({"stop_loss": {"price": stop_price}, "targets": targets})

    trade_id = uuid4()
    await db.execute(
        """
        INSERT INTO trades (
            id, ticker, direction, entry_price, trading_account, status,
            quantity, remaining_quantity, initial_quantity,
            opened_at, exit_settings, bracket_state,
            entry_order_id, stop_order_id, tp_order_ids
        ) VALUES (
            $1, $2, $3, $4, $5, $6, $7, $7, $7,
            NOW(), $8::jsonb, $9, $10, $11, $12::jsonb
        )
        """,
        trade_id,
        "MES",
        direction,
        Decimal(str(entry_price)),
        "Test",
        status,
        quantity,
        exit_settings,
        bracket_state,
        entry_order_id,
        stop_order_id,
        json.dumps(tp_order_ids or {}),
    )
    return trade_id


async def _trade_state(db, trade_id: UUID) -> dict | None:
    """Fetch current trade row as a dict — assertions read this for DB truth."""
    row = await db.fetchrow("SELECT * FROM trades WHERE id = $1", trade_id)
    return dict(row) if row else None


# =============================================================================
# submit_bracket — phase 1 (parent only)
# =============================================================================


class TestSubmitBracket:
    """Phase 1: places parent order only. Stop and TPs come later via on_entry_fill."""

    async def test_persists_entry_order_id_and_transitions_to_awaiting_entry(
        self, controller, mock_ibkr, db
    ):
        """Successful parent placement → bracket_state='awaiting_entry', entry_order_id set."""
        trade_id = await _insert_trade(db, bracket_state="pending", quantity=2)
        trade = await _trade_state(db, trade_id)

        mock_ibkr.place_parent_order.return_value = {
            "ok": True,
            "entry_order_id": 12345,
            "error": None,
        }

        result = await controller.submit_bracket(trade, entry_limit_price=6000.0)

        assert result == 12345
        # Phase 1 places parent ONLY — exits come later via on_entry_fill.
        mock_ibkr.place_oca_exits.assert_not_awaited()

        # Verify DB state directly — not just mock assertions.
        after = await _trade_state(db, trade_id)
        assert after["bracket_state"] == "awaiting_entry"
        assert after["entry_order_id"] == "12345"
        # Stop order ID and TP order IDs come from phase 2; not set yet.
        assert after["stop_order_id"] is None
        tp_ids = after["tp_order_ids"]
        if isinstance(tp_ids, str):
            tp_ids = json.loads(tp_ids)
        assert tp_ids == {}

    async def test_parent_failure_marks_trade_cancelled(self, controller, mock_ibkr, db):
        """place_parent_order ok=False → trade row goes to bracket_state='cancelled'.

        Also flips status='cancelled' to keep trade lifecycle consistent.
        """
        trade_id = await _insert_trade(db, bracket_state="pending")
        trade = await _trade_state(db, trade_id)

        mock_ibkr.place_parent_order.return_value = {
            "ok": False,
            "entry_order_id": None,
            "error": "rejected",
        }

        result = await controller.submit_bracket(trade)

        assert result is None
        after = await _trade_state(db, trade_id)
        assert after["bracket_state"] == "cancelled"
        assert after["status"] == "cancelled"

    async def test_invalid_quantity_raises_before_db_write(self, controller, db):
        """quantity=0 → ValueError, no broker call, DB unchanged."""
        trade_id = await _insert_trade(db, bracket_state="pending", quantity=2)
        trade = await _trade_state(db, trade_id)
        # Force qty=0 through the controller's defense check.
        trade["quantity"] = 0

        with pytest.raises(ValueError, match="invalid quantity"):
            await controller.submit_bracket(trade)

        # DB state must not have flipped — caller's quarantine semantics.
        after = await _trade_state(db, trade_id)
        assert after["bracket_state"] == "pending"

    async def test_starts_from_closed_default_state(self, controller, mock_ibkr, db):
        """Regression for trade bdb706db: migration 137 set the column default
        to 'closed', so trade rows inserted by the production INSERT (which
        does not specify bracket_state) start in 'closed', not 'pending'.

        The CAS to 'awaiting_entry' must accept 'closed' as a valid starting
        state. Without this, submit_bracket silently failed the CAS, placed
        the parent anyway, on_entry_fill silently failed its CAS too, and
        the position was left naked with no exits at the broker.
        """
        trade_id = await _insert_trade(db, bracket_state="closed", quantity=2)
        trade = await _trade_state(db, trade_id)

        mock_ibkr.place_parent_order.return_value = {
            "ok": True,
            "entry_order_id": 27,
            "error": None,
        }

        result = await controller.submit_bracket(trade)

        assert result == 27
        after = await _trade_state(db, trade_id)
        assert after["bracket_state"] == "awaiting_entry", (
            "submit_bracket must transition past the 'closed' default state "
            "to 'awaiting_entry' so on_entry_fill's CAS can succeed later"
        )

    async def test_refuses_to_place_parent_from_invalid_state(self, controller, mock_ibkr, db):
        """If state is anything other than pending/closed, refuse to place parent.

        Half the original bug was that submit_bracket placed the parent even
        when its CAS failed — so the broker had a position the state machine
        wasn't tracking. From any non-fresh state the only safe action is
        bail.
        """
        trade_id = await _insert_trade(db, bracket_state="open", quantity=2)
        trade = await _trade_state(db, trade_id)

        result = await controller.submit_bracket(trade)

        assert result is None
        mock_ibkr.place_parent_order.assert_not_awaited()
        after = await _trade_state(db, trade_id)
        assert after["bracket_state"] == "open"  # unchanged


# =============================================================================
# on_entry_fill — phase 2 (place exits with defense)
# =============================================================================


class TestOnEntryFill:
    """Phase 2: trigger from fill listener; places OCA exits with 3-tier defense."""

    async def test_ignores_when_not_awaiting_entry(self, controller, mock_ibkr, db):
        """on_entry_fill on a trade that isn't in awaiting_entry is a no-op."""
        trade_id = await _insert_trade(db, bracket_state="open", entry_order_id="100")

        await controller.on_entry_fill(trade_id, 2, 6000.0)

        mock_ibkr.place_oca_exits.assert_not_awaited()
        after = await _trade_state(db, trade_id)
        assert after["bracket_state"] == "open"  # unchanged

    async def test_places_oca_exits_and_transitions_to_open(self, controller, mock_ibkr, db):
        """awaiting_entry + place_oca_exits ok → bracket_state='open' + IDs persisted."""
        trade_id = await _insert_trade(
            db, bracket_state="awaiting_entry", entry_order_id="100", quantity=2
        )

        mock_ibkr.place_oca_exits.return_value = {
            "ok": True,
            "stop_order_id": 200,
            "tp_order_ids": {
                "201": {"target_index": 0, "level": "tp1", "quantity": 1},
                "202": {"target_index": 1, "level": "tp2", "quantity": 1},
            },
            "error": None,
        }

        await controller.on_entry_fill(trade_id, 2, 6000.0)

        mock_ibkr.place_oca_exits.assert_awaited_once()
        after = await _trade_state(db, trade_id)
        assert after["bracket_state"] == "open"
        assert after["stop_order_id"] == "200"
        tp_ids = after["tp_order_ids"]
        if isinstance(tp_ids, str):
            tp_ids = json.loads(tp_ids)
        assert set(tp_ids.keys()) == {"201", "202"}

    async def test_oca_failure_twice_falls_back_to_emergency_stop(self, controller, mock_ibkr, db):
        """Both OCA placement attempts fail → emergency stop placed → degraded.

        This is the 3-tier defense from plans/bracket-redesign.md: try → retry
        → emergency stop. On failure of all 3 the kill switch trips.
        """
        trade_id = await _insert_trade(
            db, bracket_state="awaiting_entry", entry_order_id="100", quantity=2
        )

        mock_ibkr.place_oca_exits.return_value = {
            "ok": False,
            "stop_order_id": None,
            "tp_order_ids": {},
            "error": "broker_rejected",
        }
        mock_ibkr.place_emergency_stop.return_value = 999

        await controller.on_entry_fill(trade_id, 2, 6000.0)

        assert mock_ibkr.place_oca_exits.await_count == 2  # try + retry
        mock_ibkr.place_emergency_stop.assert_awaited_once()

        after = await _trade_state(db, trade_id)
        assert after["bracket_state"] == "degraded"
        assert after["stop_order_id"] == "999"

    async def test_emergency_stop_failure_trips_kill_switch(self, controller, mock_ibkr, db):
        """OCA fails twice + emergency stop fails → kill switch tripped, no new trades."""
        trade_id = await _insert_trade(
            db, bracket_state="awaiting_entry", entry_order_id="100", quantity=2
        )

        mock_ibkr.place_oca_exits.return_value = {
            "ok": False,
            "stop_order_id": None,
            "tp_order_ids": {},
            "error": "broker_rejected",
        }
        mock_ibkr.place_emergency_stop.return_value = None

        assert controller.is_halted() is False
        await controller.on_entry_fill(trade_id, 2, 6000.0)

        assert controller.is_halted() is True


# =============================================================================
# request_modify — cancel-and-replace pattern
# =============================================================================


class TestRequestModify:
    """Modify path: cancel OCA group + place fresh OCA at new prices/qtys.

    Modify-in-place is forbidden by IBKR (Error 10326 on OCA children),
    so the controller always cancel-and-replaces. See plans/bracket-redesign.md.
    """

    async def test_stop_modify_rebuilds_oca_group(self, controller, mock_ibkr, db):
        """request_modify(new_stop_price) → cancel + new OCA with updated stop."""
        trade_id = await _insert_trade(
            db,
            bracket_state="open",
            entry_order_id="100",
            stop_order_id="200",
            tp_order_ids={
                "201": {"target_index": 0, "level": "tp1", "quantity": 1},
                "202": {"target_index": 1, "level": "tp2", "quantity": 1},
            },
            quantity=2,
        )

        # Cancel cascade: any cancel attempt reports already cancelled.
        mock_ibkr.get_order_status.return_value = {
            "status": "Cancelled",
            "filled": 0,
            "remaining": 0,
            "avgFillPrice": 0.0,
        }
        mock_ibkr.place_oca_exits.return_value = {
            "ok": True,
            "stop_order_id": 300,
            "tp_order_ids": {
                "301": {"target_index": 0, "level": "tp1", "quantity": 1},
                "302": {"target_index": 1, "level": "tp2", "quantity": 1},
            },
            "error": None,
        }

        result = await controller.request_modify(trade_id, new_stop_price=5985.0)

        assert result is True
        # Cancel-and-replace: original stop cancelled, new OCA placed.
        mock_ibkr.cancel_order.assert_awaited()
        mock_ibkr.place_oca_exits.assert_awaited_once()

        after = await _trade_state(db, trade_id)
        assert after["bracket_state"] == "open"
        assert after["stop_order_id"] == "300"  # new orderId from new OCA group
        # Updated stop price is persisted in exit_settings.
        es = after["exit_settings"]
        if isinstance(es, str):
            es = json.loads(es)
        assert es["stop_loss"]["price"] == 5985.0

    async def test_modify_disallowed_in_non_open_state(self, controller, mock_ibkr, db):
        """request_modify on a closed/closing trade → returns False, no broker call."""
        trade_id = await _insert_trade(
            db,
            bracket_state="closing",
            status="closing",
            entry_order_id="100",
            stop_order_id="200",
        )

        result = await controller.request_modify(trade_id, new_stop_price=5985.0)

        assert result is False
        mock_ibkr.place_oca_exits.assert_not_awaited()

    async def test_no_modify_args_raises(self, controller, db):
        """Caller bug: must pass at least one of new_stop_price or new_tp_prices."""
        trade_id = await _insert_trade(db, bracket_state="open", entry_order_id="100")
        with pytest.raises(ValueError, match="must provide new_stop_price or new_tp_prices"):
            await controller.request_modify(trade_id)


# =============================================================================
# request_close
# =============================================================================


class TestRequestClose:
    async def test_awaiting_entry_cancels_parent_only(self, controller, mock_ibkr, db):
        """Trade with parent live but unfilled → cancel parent, no market exit."""
        trade_id = await _insert_trade(db, bracket_state="awaiting_entry", entry_order_id="100")
        trade = await _trade_state(db, trade_id)

        ok = await controller.request_close(trade)

        assert ok is True
        mock_ibkr.cancel_order.assert_awaited_with(100)
        mock_ibkr.place_market_order.assert_not_awaited()

        after = await _trade_state(db, trade_id)
        assert after["bracket_state"] == "cancelled"

    async def test_terminal_state_is_no_op(self, controller, mock_ibkr, db):
        """Already-closed trade → no broker calls, returns True."""
        trade_id = await _insert_trade(
            db, bracket_state="closed", status="closed", entry_order_id="100"
        )
        trade = await _trade_state(db, trade_id)

        ok = await controller.request_close(trade)

        assert ok is True
        mock_ibkr.cancel_order.assert_not_awaited()
        mock_ibkr.place_market_order.assert_not_awaited()

    async def test_open_trade_cancels_oca_and_sends_market_exit(self, controller, mock_ibkr, db):
        """Open trade → cancel OCA group → send market exit → state='closing'."""
        trade_id = await _insert_trade(
            db,
            bracket_state="open",
            entry_order_id="100",
            stop_order_id="200",
            tp_order_ids={
                "201": {"target_index": 0, "level": "tp1", "quantity": 1},
                "202": {"target_index": 1, "level": "tp2", "quantity": 1},
            },
            quantity=2,
        )
        trade = await _trade_state(db, trade_id)

        # Cancel cascade reports cancelled immediately.
        mock_ibkr.get_order_status.return_value = {
            "status": "Cancelled",
            "filled": 0,
            "remaining": 0,
            "avgFillPrice": 0.0,
        }
        mock_ibkr.place_market_order.return_value = 999

        ok = await controller.request_close(trade)

        assert ok is True
        mock_ibkr.cancel_order.assert_awaited()
        mock_ibkr.place_market_order.assert_awaited_once_with("MES", "SELL", 2)

        after = await _trade_state(db, trade_id)
        assert after["bracket_state"] == "closing"


# =============================================================================
# recover_on_startup — bracket_state-driven recovery
# =============================================================================


class TestRecoverOnStartup:
    """recover_on_startup scans transient bracket_states and reconciles.

    Idempotent — called from app lifespan after IBKR reconnects.
    """

    async def test_no_transient_trades_is_noop(self, controller, mock_ibkr, db):
        """No trades in transient states → controller does nothing."""
        # Insert only terminal-state trades.
        await _insert_trade(db, bracket_state="closed", status="closed")
        await _insert_trade(db, bracket_state="cancelled", status="cancelled")

        await controller.recover_on_startup()

        mock_ibkr.get_order_status.assert_not_awaited()

    async def test_pending_state_marked_cancelled(self, controller, mock_ibkr, db):
        """bracket_state='pending' (no broker placement yet) → cancel it.

        The Keryx-side trade exists but the broker has no record. Resubmitting
        is the responsibility of upstream code; recovery just clears the slot.
        """
        trade_id = await _insert_trade(db, bracket_state="pending")

        await controller.recover_on_startup()

        after = await _trade_state(db, trade_id)
        assert after["bracket_state"] == "cancelled"

    async def test_awaiting_entry_filled_at_broker_triggers_phase_2(
        self, controller, mock_ibkr, db
    ):
        """Parent fill happened during downtime → recovery places exits."""
        trade_id = await _insert_trade(
            db, bracket_state="awaiting_entry", entry_order_id="100", quantity=2
        )
        # Broker reports the parent already filled while we were down.
        mock_ibkr.get_order_status.return_value = {
            "status": "Filled",
            "filled": 2,
            "remaining": 0,
            "avgFillPrice": 6000.5,
        }
        mock_ibkr.place_oca_exits.return_value = {
            "ok": True,
            "stop_order_id": 200,
            "tp_order_ids": {
                "201": {"target_index": 0, "level": "tp1", "quantity": 1},
                "202": {"target_index": 1, "level": "tp2", "quantity": 1},
            },
            "error": None,
        }

        await controller.recover_on_startup()

        # Recovery flowed through to phase 2 placement.
        mock_ibkr.place_oca_exits.assert_awaited_once()
        after = await _trade_state(db, trade_id)
        assert after["bracket_state"] == "open"

    async def test_awaiting_entry_cancelled_at_broker_marked_cancelled(
        self, controller, mock_ibkr, db
    ):
        """Parent was cancelled at broker → recovery flips Keryx to cancelled."""
        trade_id = await _insert_trade(db, bracket_state="awaiting_entry", entry_order_id="100")
        mock_ibkr.get_order_status.return_value = {
            "status": "Cancelled",
            "filled": 0,
            "remaining": 0,
            "avgFillPrice": 0.0,
        }

        await controller.recover_on_startup()

        after = await _trade_state(db, trade_id)
        assert after["bracket_state"] == "cancelled"
        # Should not have tried to place exits when parent was cancelled.
        mock_ibkr.place_oca_exits.assert_not_awaited()

    async def test_degraded_state_is_left_alone(self, controller, mock_ibkr, db):
        """Degraded → operator action required; recovery does not auto-promote."""
        trade_id = await _insert_trade(
            db,
            bracket_state="degraded",
            entry_order_id="100",
            stop_order_id="200",
        )

        await controller.recover_on_startup()

        after = await _trade_state(db, trade_id)
        assert after["bracket_state"] == "degraded"
        mock_ibkr.place_oca_exits.assert_not_awaited()


# =============================================================================
# Kill switch
# =============================================================================


class TestKillSwitch:
    """3 broker failures within 5 minutes trips the kill switch, blocking new trades.

    The threshold is intentionally low: IBKR-side issues (gateway flap, exchange
    halt) tend to cluster, and one degraded trade is already a serious incident.
    """

    async def test_starts_unhalted(self, controller):
        assert controller.is_halted() is False
        assert controller.halt_reason() is None

    async def test_clear_halt_resets_state(self, controller):
        controller._halted = True
        controller._halted_reason = "test"
        await controller.clear_halt()
        assert controller.is_halted() is False
        assert controller.halt_reason() is None
