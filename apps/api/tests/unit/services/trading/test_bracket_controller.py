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
# submit_bracket — places parent + attached guard stop atomically
# =============================================================================


class TestSubmitBracket:
    """Submit places parent + attached guard stop in one IBKR transmit chain.

    The OCA stop+TPs still come later via on_entry_fill — that part is unchanged.
    What changed: the trade is never naked at IBKR, because the guard stop is
    broker-held (parentId chain) until the parent fills and then activates server-side.
    """

    async def test_persists_entry_and_guard_stop_and_transitions_to_awaiting_entry(
        self, controller, mock_ibkr, db
    ):
        """Successful submit → entry_order_id AND stop_order_id (the guard) both persisted.

        Both IDs go to the DB at submit time so the reconciler / close path
        immediately see a live stop reference for the trade. The guard's
        stop_order_id is overwritten by the OCA stop in phase 2.
        """
        trade_id = await _insert_trade(db, bracket_state="pending", quantity=2)
        trade = await _trade_state(db, trade_id)

        mock_ibkr.place_parent_order.return_value = {
            "ok": True,
            "entry_order_id": 12345,
            "stop_order_id": 12346,
            "error": None,
        }

        result = await controller.submit_bracket(trade, stop_price=5990.0, entry_limit_price=6000.0)

        assert result == 12345
        # The OCA exits still come later via on_entry_fill.
        mock_ibkr.place_oca_exits.assert_not_awaited()

        # IBKR client received stop_price; that's the never-naked invariant.
        call_kwargs = mock_ibkr.place_parent_order.await_args.kwargs
        assert call_kwargs["stop_price"] == 5990.0
        assert call_kwargs["quantity"] == 2

        after = await _trade_state(db, trade_id)
        assert after["bracket_state"] == "awaiting_entry"
        assert after["entry_order_id"] == "12345"
        # Guard stop ID is persisted at submit — reconciler will see a live stop ref.
        assert after["stop_order_id"] == "12346"
        # TP order IDs still come from phase 2 (no change).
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
            "stop_order_id": None,
            "error": "rejected",
        }

        result = await controller.submit_bracket(trade, stop_price=5990.0)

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
            await controller.submit_bracket(trade, stop_price=5990.0)

        # DB state must not have flipped — caller's quarantine semantics.
        after = await _trade_state(db, trade_id)
        assert after["bracket_state"] == "pending"

    async def test_invalid_stop_price_raises_before_db_write(self, controller, db):
        """stop_price <= 0 → ValueError. Guard stop is mandatory; no path opens a
        trade without one. The IBKR client also enforces this, but the controller
        rejects earlier so we don't half-transition the DB row before the broker call.
        """
        trade_id = await _insert_trade(db, bracket_state="pending", quantity=2)
        trade = await _trade_state(db, trade_id)

        with pytest.raises(ValueError, match="positive stop_price"):
            await controller.submit_bracket(trade, stop_price=0.0)

        after = await _trade_state(db, trade_id)
        assert after["bracket_state"] == "pending"  # unchanged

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
            "stop_order_id": 28,
            "error": None,
        }

        result = await controller.submit_bracket(trade, stop_price=5990.0)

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

        result = await controller.submit_bracket(trade, stop_price=5990.0)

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

    async def test_places_oca_exits_cancels_guard_and_transitions_to_open(
        self, controller, mock_ibkr, db
    ):
        """awaiting_entry + place_oca_exits ok → guard stop cancelled, OCA IDs persisted.

        The guard stop placed at submit time is cancelled once the OCA stop
        verifies protective; the OCA stop becomes the protective leg from then on.
        Both stops at the same price during the verify→cancel window is acceptable
        — IBKR rejects the second if both fire (position flat), so it's safe.
        """
        trade_id = await _insert_trade(
            db,
            bracket_state="awaiting_entry",
            entry_order_id="100",
            stop_order_id="150",  # guard stop attached at submit time
            quantity=2,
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
        # verify-after-place: new legs report alive with remaining > 0.
        mock_ibkr.get_order_status = AsyncMock(
            return_value={
                "status": "Submitted",
                "filled": 0,
                "remaining": 1,
                "avgFillPrice": 0.0,
            }
        )

        await controller.on_entry_fill(trade_id, 2, 6000.0)

        mock_ibkr.place_oca_exits.assert_awaited_once()
        # Guard stop must be cancelled — the OCA stop is the protective leg now.
        mock_ibkr.cancel_order.assert_awaited_with(150)

        after = await _trade_state(db, trade_id)
        assert after["bracket_state"] == "open"
        # OCA stop ID overwrites the guard ID.
        assert after["stop_order_id"] == "200"
        tp_ids = after["tp_order_ids"]
        if isinstance(tp_ids, str):
            tp_ids = json.loads(tp_ids)
        assert set(tp_ids.keys()) == {"201", "202"}

    async def test_oca_failure_with_guard_stays_degraded_no_emergency_placement(
        self, controller, mock_ibkr, db
    ):
        """OCA TPs fail twice but guard stop is still alive → degraded, no emergency placed.

        The whole point of the attached guard is that we never need an emergency
        stop again — the guard IS the safety net. If TPs fail, the trade goes
        degraded (operator review required) but it's still protected, and the
        guard stays as stop_order_id.
        """
        trade_id = await _insert_trade(
            db,
            bracket_state="awaiting_entry",
            entry_order_id="100",
            stop_order_id="150",  # guard stop from submit
            quantity=2,
        )

        mock_ibkr.place_oca_exits.return_value = {
            "ok": False,
            "stop_order_id": None,
            "tp_order_ids": {},
            "error": "broker_rejected",
        }
        # Guard reports alive at IBKR.
        mock_ibkr.get_order_status = AsyncMock(
            return_value={
                "status": "Submitted",
                "filled": 0,
                "remaining": 2,
                "avgFillPrice": 0.0,
            }
        )

        await controller.on_entry_fill(trade_id, 2, 6000.0)

        assert mock_ibkr.place_oca_exits.await_count == 2  # try + retry
        mock_ibkr.place_emergency_stop.assert_not_awaited()

        after = await _trade_state(db, trade_id)
        assert after["bracket_state"] == "degraded"
        # Guard remains the protective leg.
        assert after["stop_order_id"] == "150"

    async def test_oca_failure_with_no_guard_falls_back_to_emergency_stop(
        self, controller, mock_ibkr, db
    ):
        """Defensive: if no guard was attached at submit, fall back to legacy
        emergency-stop placement. This shouldn't happen in normal flows, but
        the never-naked invariant must hold even if upstream wiring breaks.
        """
        trade_id = await _insert_trade(
            db,
            bracket_state="awaiting_entry",
            entry_order_id="100",
            quantity=2,
            # No stop_order_id — simulates the case where submit_bracket couldn't
            # attach a guard for whatever reason.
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

    async def test_oca_failure_with_dead_guard_at_ibkr_falls_back_to_emergency_stop(
        self, controller, mock_ibkr, db
    ):
        """Guard ID stored on trade but IBKR reports it as Cancelled → emergency stop.

        Covers the case where the guard was cascaded out of existence by IBKR
        (e.g., parent rejected post-submit, connection bounce). Keryx's row still
        references the guard's order_id, but the order is dead at the broker.
        Without this branch, _handle_exits_total_failure would log "guard alive"
        and leave the position naked. The never-naked invariant requires placing
        a fresh emergency stop in this case.
        """
        trade_id = await _insert_trade(
            db,
            bracket_state="awaiting_entry",
            entry_order_id="100",
            stop_order_id="150",  # guard ID was persisted at submit
            quantity=2,
        )

        mock_ibkr.place_oca_exits.return_value = {
            "ok": False,
            "stop_order_id": None,
            "tp_order_ids": {},
            "error": "broker_rejected",
        }
        # IBKR reports the guard is dead — Keryx's row reference is stale.
        mock_ibkr.get_order_status = AsyncMock(
            return_value={
                "status": "Cancelled",
                "filled": 0,
                "remaining": 0,
                "avgFillPrice": 0.0,
            }
        )
        mock_ibkr.place_emergency_stop.return_value = 999

        await controller.on_entry_fill(trade_id, 2, 6000.0)

        assert mock_ibkr.place_oca_exits.await_count == 2
        mock_ibkr.place_emergency_stop.assert_awaited_once()

        after = await _trade_state(db, trade_id)
        assert after["bracket_state"] == "degraded"
        # Stop_order_id swapped from the dead guard to the new emergency stop.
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

    async def test_manual_pending_row_status_flips_to_open(self, controller, mock_ibkr, db):
        """A row that came in via the manual-pending path (status='pending',
        bracket_state='awaiting_entry') has its status flipped to 'open' in the
        same UPDATE that moves bracket_state. No externally-visible window
        where bracket_state has advanced but status is still 'pending'.
        """
        trade_id = await _insert_trade(
            db,
            bracket_state="awaiting_entry",
            status="pending",
            entry_order_id="100",
            quantity=2,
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
        mock_ibkr.get_order_status = AsyncMock(
            return_value={
                "status": "Submitted",
                "filled": 0,
                "remaining": 1,
                "avgFillPrice": 0.0,
            }
        )

        await controller.on_entry_fill(trade_id, 2, 6000.0)

        after = await _trade_state(db, trade_id)
        assert after["status"] == "open"
        assert after["bracket_state"] == "open"

    async def test_direct_alert_row_status_unchanged(self, controller, mock_ibkr, db):
        """A row that came in via the direct-alert path (status='open' from
        creation, bracket_state='awaiting_entry') keeps status='open' through
        the fill — the CASE clause in activate_pending_to_open is a no-op for
        rows that aren't 'pending'.
        """
        trade_id = await _insert_trade(
            db,
            bracket_state="awaiting_entry",
            status="open",
            entry_order_id="100",
            quantity=2,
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
        mock_ibkr.get_order_status = AsyncMock(
            return_value={
                "status": "Submitted",
                "filled": 0,
                "remaining": 1,
                "avgFillPrice": 0.0,
            }
        )

        await controller.on_entry_fill(trade_id, 2, 6000.0)

        after = await _trade_state(db, trade_id)
        assert after["status"] == "open"
        assert after["bracket_state"] == "open"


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

        # Old order IDs report Cancelled (cancel cascade). New order IDs
        # report alive with remaining > 0 (verify-after-place check).
        old_oids = {200, 201, 202}

        async def status_by_oid(order_id):
            if int(order_id) in old_oids:
                return {
                    "status": "Cancelled",
                    "filled": 0,
                    "remaining": 0,
                    "avgFillPrice": 0.0,
                }
            return {
                "status": "Submitted",
                "filled": 0,
                "remaining": 1,
                "avgFillPrice": 0.0,
            }

        mock_ibkr.get_order_status = AsyncMock(side_effect=status_by_oid)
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

    async def test_modify_cancel_cascade_does_not_succeed_on_none_status(
        self, controller, mock_ibkr, db
    ):
        """Regression for c624dcb8 (2026-04-30): if any OCA leg has no status in
        the IBKR cache (returns None), the cancel cascade must NOT declare success.

        Old behavior: `all(s is None or s["status"] in terminal)` accepted None as
        "cancelled", letting the modify proceed while the original orders were
        still alive at IBKR. The original POC TP later filled at its limit price,
        leaving the position unprotected after the modify-placed exits got
        neutered by a separate qty=0 placement bug.
        """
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

        # Stop reports Cancelled, but one TP has no status (cache miss). Cascade
        # must keep waiting and time out — must not return True early.
        async def status_by_oid(order_id):
            oid = int(order_id)
            if oid == 200:
                return {
                    "status": "Cancelled",
                    "filled": 0,
                    "remaining": 0,
                    "avgFillPrice": 0.0,
                }
            if oid == 201:
                return None  # not in IBKR cache yet
            return {
                "status": "Cancelled",
                "filled": 0,
                "remaining": 0,
                "avgFillPrice": 0.0,
            }

        mock_ibkr.get_order_status = AsyncMock(side_effect=status_by_oid)
        mock_ibkr.place_emergency_stop.return_value = 999

        result = await controller.request_modify(trade_id, new_stop_price=5985.0)

        # Cancel cascade times out (1.5s) → modify reports failure → emergency
        # stop placed → trade flipped to degraded.
        assert result is False
        mock_ibkr.place_oca_exits.assert_not_awaited()
        after = await _trade_state(db, trade_id)
        assert after["bracket_state"] == "degraded"

    async def test_modify_falls_to_emergency_stop_when_new_bracket_not_protective(
        self, controller, mock_ibkr, db
    ):
        """Regression for c624dcb8 (2026-04-30): when place_oca_exits returns ok
        but the new bracket isn't protective at IBKR (e.g., REDUCE_WITH_BLOCK
        race zeroes out the new stop's qty), the modify must NOT log success.
        Instead it must cancel the placed-but-neutered legs, place an emergency
        stop, and flip the trade to degraded.
        """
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

        old_oids = {200, 201, 202}

        # New stop (300) reports Cancelled with remaining=0 — the qty=0 failure
        # mode witnessed in IBKR mobile for c624dcb8. New TPs alive but not
        # enough to satisfy the protective check (need stop AND ≥1 TP alive).
        async def status_by_oid(order_id):
            oid = int(order_id)
            if oid in old_oids:
                return {
                    "status": "Cancelled",
                    "filled": 0,
                    "remaining": 0,
                    "avgFillPrice": 0.0,
                }
            if oid == 300:
                return {
                    "status": "Cancelled",
                    "filled": 0,
                    "remaining": 0,
                    "avgFillPrice": 0.0,
                }
            return {
                "status": "Submitted",
                "filled": 0,
                "remaining": 1,
                "avgFillPrice": 0.0,
            }

        mock_ibkr.get_order_status = AsyncMock(side_effect=status_by_oid)
        mock_ibkr.place_oca_exits.return_value = {
            "ok": True,
            "stop_order_id": 300,
            "tp_order_ids": {
                "301": {"target_index": 0, "level": "tp1", "quantity": 1},
                "302": {"target_index": 1, "level": "tp2", "quantity": 1},
            },
            "error": None,
        }
        mock_ibkr.place_emergency_stop.return_value = 999

        result = await controller.request_modify(trade_id, new_stop_price=5985.0)

        # Modify reports failure; emergency stop placed; trade degraded.
        assert result is False
        # No retry on verify_failed — same params would hit the same race.
        assert mock_ibkr.place_oca_exits.await_count == 1
        # The placed-but-neutered new bracket gets cancelled before falling through.
        cancelled_oids = {int(c.args[0]) for c in mock_ibkr.cancel_order.await_args_list}
        assert {300, 301, 302}.issubset(cancelled_oids)
        mock_ibkr.place_emergency_stop.assert_awaited_once()
        after = await _trade_state(db, trade_id)
        assert after["bracket_state"] == "degraded"
        assert after["stop_order_id"] == "999"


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

        # Parent reports Filled (recovery trigger). New bracket legs (200/201/202)
        # report alive with remaining > 0 so verify-after-place passes.
        async def status_by_oid(order_id):
            if int(order_id) == 100:
                return {
                    "status": "Filled",
                    "filled": 2,
                    "remaining": 0,
                    "avgFillPrice": 6000.5,
                }
            return {
                "status": "Submitted",
                "filled": 0,
                "remaining": 1,
                "avgFillPrice": 0.0,
            }

        mock_ibkr.get_order_status = AsyncMock(side_effect=status_by_oid)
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
