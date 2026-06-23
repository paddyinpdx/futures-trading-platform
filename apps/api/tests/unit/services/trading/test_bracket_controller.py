"""Unit tests for BracketController under the parallel-native-brackets design.

Each Keryx trade with N TP slots maps to N independent IBKR native brackets
(parent + SL + TP), each sized to its slot. Tests use real testcontainers
PostgreSQL (via the `db` fixture), real TradeRepository, and real TradeLogger.
Only IBKRClient is mocked — that's the external broker boundary.

Per CLAUDE-testing.md: avoid mocking internal services. Real DB tests catch
schema-level invariants like the keryx_brackets state CHECK and CAS guards
that pure-mock tests miss. Tests assert against keryx_brackets and trades
DB rows directly, not just controller return values.

Coverage map:

  TestSubmitBracket
    test_places_n_native_brackets_and_persists_state — happy path: N rows,
        N parallel place_native_bracket calls, order IDs persisted.
    test_partial_placement_failure_cleans_up_succeeded_siblings — 1/2 fails:
        succeeded sibling's parent is cancelled, trade marked cancelled.
    test_invalid_quantity_raises_before_db_write — defensive guard.
    test_invalid_stop_price_raises_before_db_write — defensive guard.
    test_starts_from_closed_default_state — migration-137 default.
    test_refuses_to_place_from_invalid_state — CAS protection.

  TestOnEntryFill
    test_single_bracket_fill_keeps_trade_awaiting_entry — partial bracket fill.
    test_all_brackets_filled_promotes_trade_to_open — full fill aggregation.
    test_manual_pending_promotes_status_pending_to_open — regression guard for
        the 2026-05-10 incident where on_entry_fill advanced bracket_state but
        left status='pending'.
    test_unknown_order_id_logs_and_returns — bracket lookup miss.
    test_double_fill_cas_protection — second fill no-ops.

  TestRequestModify
    test_stop_price_modifies_all_live_sls_in_parallel — happy path.
    test_partial_modify_failure_marks_degraded — operator alert path.
    test_modifies_tp_prices_per_bracket — per-target TP modify.

  TestRequestClose
    test_open_trade_shape_a_close — TP cancel, MKT exit, SL cancel.
    test_awaiting_entry_cancels_parents_only — pre-fill close path.
    test_terminal_state_is_idempotent — already-closed trades.

  TestCancelProtectiveOrders
    test_cancels_sl_and_tp_per_bracket_no_market — used by auto-close-on-flat.

  TestRecoverOnStartup
    test_pending_trade_marked_cancelled — no broker orders to reconcile.
    test_awaiting_entry_with_filled_parent_advances_via_on_entry_fill — drives recovery.
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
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
    """TradeLogRepository.insert needs a pool; unit tests use a connection.

    Skip mode short-circuits TradeLogger.log() to a no-op, matching how
    backtests handle the same constraint. Tests verify state via DB reads,
    not log entries.
    """
    enable_skip_mode()
    yield
    disable_skip_mode()


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
def mock_ibkr():
    """Mock IBKRClient — the external broker boundary.

    Default: every call succeeds with cleanly increasing order IDs so tests
    that don't care about specific IDs still produce realistic data.
    """
    ibkr = MagicMock()
    ibkr.is_connected = MagicMock(return_value=True)

    # place_native_bracket assigns 3 sequential IDs per call. We track a
    # monotonic counter so calls in tests don't collide.
    counter = {"n": 1000}

    async def _place_native_bracket(**kwargs: Any) -> dict[str, Any]:
        n = counter["n"]
        counter["n"] += 10
        return {
            "ok": True,
            "ibkr_entry_order_id": n,
            "ibkr_stop_order_id": n + 1,
            "ibkr_tp_order_id": n + 2,
            "error": None,
        }

    ibkr.place_native_bracket = AsyncMock(side_effect=_place_native_bracket)
    ibkr.modify_order = AsyncMock(return_value=True)
    ibkr.place_market_order = AsyncMock(return_value=99999)
    ibkr.cancel_order = AsyncMock(return_value=True)
    # Default: broker has no record. derive_state_for_bracket treats this
    # as the pre-placement / awaiting-broker state. Tests that need specific
    # broker-reported states reassign get_order_status with a side_effect.
    ibkr.get_order_status = AsyncMock(return_value=None)
    ibkr.find_orders_by_ref = AsyncMock(return_value=[])
    ibkr.get_price = MagicMock(return_value=6005.0)
    # Default: IBKR reports a position large enough to satisfy any close path
    # these tests exercise. Tests for the position guard override this.
    ibkr.get_positions = AsyncMock(return_value=[{"ticker": "MES", "quantity": 10}])
    return ibkr


@pytest.fixture
async def controller(db, mock_ibkr):
    """BracketController wired with real repo + real logger + mocked IBKR."""
    trade_repo = TradeRepository(db)
    repos = Repositories(db)
    logger = TradeLogger(repos)
    return BracketController(
        mock_ibkr,
        trade_repo,
        logger,
        exec_repo=repos.ibkr_executions,
        keryx_orders_repo=repos.keryx_orders,
        ibkr_orders_repo=repos.ibkr_orders,
    )


# =============================================================================
# Helpers
# =============================================================================


async def _insert_trade(
    db,
    *,
    status: str = "pending",
    direction: str = "long",
    entry_price: float = 6000.0,
    quantity: int = 2,
    stop_price: float = 5990.0,
    targets: list[dict[str, Any]] | None = None,
    limit_price: float | None = None,  # noqa: ARG001 — accepted for API stability
) -> UUID:
    """Insert a trade row with two TP slots (the canonical 2-bracket case).

    Post-migration 145: `bracket_state` and `limit_price` columns were
    dropped from `trades`. The lifecycle is folded into `status`. The
    `limit_price` kwarg is accepted for API stability with callers that
    still pass it (tests call submit_bracket with `entry_limit_price=`
    directly for the placement side; no pre-staged intent row is needed
    because submit_bracket creates brackets + intents itself).
    """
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
        INSERT INTO keryx_trades (
            id, ticker, direction, entry_price, trading_account, status,
            remaining_quantity, initial_quantity,
            opened_at, exit_settings
        ) VALUES (
            $1, $2, $3, $4, $5, $6, $7, $7,
            NOW(), $8::jsonb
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
    )
    return trade_id


async def _trade_state(db, trade_id: UUID) -> dict | None:
    row = await db.fetchrow("SELECT * FROM keryx_trades WHERE id = $1", trade_id)
    return dict(row) if row else None


async def _brackets_for_trade(db, trade_id: UUID) -> list[dict]:
    rows = await db.fetch(
        """
        SELECT b.id, b.trade_id, b.tp_rank, b.quantity, b.created_at, b.updated_at,
               oe.ibkr_order_id AS ibkr_entry_order_id,
               os.ibkr_order_id AS ibkr_stop_order_id,
               ot.ibkr_order_id AS ibkr_tp_order_id
        FROM keryx_brackets b
        LEFT JOIN keryx_orders oe ON oe.bracket_id = b.id AND oe.order_role = 'entry'
        LEFT JOIN keryx_orders os ON os.bracket_id = b.id AND os.order_role = 'stop_loss'
        LEFT JOIN keryx_orders ot ON ot.bracket_id = b.id AND ot.order_role = 'take_profit'
        WHERE b.trade_id = $1
        ORDER BY b.tp_rank
        """,
        trade_id,
    )
    return [dict(r) for r in rows]


# =============================================================================
# submit_bracket — places N native brackets in parallel
# =============================================================================


class TestSubmitBracket:
    async def test_places_n_native_brackets_and_persists_state(self, controller, mock_ibkr, db):
        """Submit creates N rows in keryx_brackets, calls place_native_bracket
        N times in parallel, persists order IDs onto each row, and transitions
        each bracket to 'awaiting_entry'."""
        trade_id = await _insert_trade(db, status="pending", quantity=2)
        trade = await _trade_state(db, trade_id)

        result = await controller.submit_bracket(trade, stop_price=5990.0)

        assert result == 1000  # first bracket's parent oid (mock counter starts at 1000)

        # IBKR called once per slot (2 slots → 2 calls).
        assert mock_ibkr.place_native_bracket.await_count == 2
        per_call_qty = [
            c.kwargs["quantity"] for c in mock_ibkr.place_native_bracket.await_args_list
        ]
        assert per_call_qty == [1, 1], "Each native bracket placed at slot quantity"
        sl_prices = [c.kwargs["sl_price"] for c in mock_ibkr.place_native_bracket.await_args_list]
        assert sl_prices == [5990.0, 5990.0], "All brackets share the trade's stop price"

        brackets = await _brackets_for_trade(db, trade_id)
        assert len(brackets) == 2
        # Post-migration 145: tp_rank renumbered 0/1 → 1/2.
        assert [b["tp_rank"] for b in brackets] == [1, 2]
        assert all(b["ibkr_entry_order_id"] is not None for b in brackets)
        assert all(b["ibkr_stop_order_id"] is not None for b in brackets)
        assert all(b["ibkr_tp_order_id"] is not None for b in brackets)
        # Intent rows persisted (replaces the dropped bracket_state='awaiting_entry'
        # column — per-bracket state is derived; see test_bracket_state_derivation).
        intent_rows = await db.fetch(
            "SELECT order_role FROM keryx_orders WHERE trade_id = $1", trade_id
        )
        roles_per_bracket = sorted(r["order_role"] for r in intent_rows)
        assert roles_per_bracket == [
            "entry",
            "entry",
            "stop_loss",
            "stop_loss",
            "take_profit",
            "take_profit",
        ]

        after = await _trade_state(db, trade_id)
        assert after["status"] == "pending"

    async def test_partial_placement_failure_cleans_up_succeeded_siblings(
        self, controller, mock_ibkr, db
    ):
        """When one of N place_native_bracket calls fails, the succeeded
        bracket's ENTIRE order set (SL + TP + parent) must be cancelled,
        and the trade marked cancelled. Children must be cancelled BEFORE
        the parent so a racing parent fill can't activate orphans —
        IBKR's native-bracket cascade does NOT fire for an unfilled LIMIT
        parent.
        """
        trade_id = await _insert_trade(db, status="pending", quantity=2)
        trade = await _trade_state(db, trade_id)

        call_n = {"i": 0}

        async def _flaky_place(**kwargs: Any) -> dict[str, Any]:
            call_n["i"] += 1
            if call_n["i"] == 1:
                return {
                    "ok": True,
                    "ibkr_entry_order_id": 7000,
                    "ibkr_stop_order_id": 7001,
                    "ibkr_tp_order_id": 7002,
                    "error": None,
                }
            return {
                "ok": False,
                "ibkr_entry_order_id": None,
                "ibkr_stop_order_id": None,
                "ibkr_tp_order_id": None,
                "error": "rejected",
            }

        mock_ibkr.place_native_bracket.side_effect = _flaky_place

        result = await controller.submit_bracket(trade, stop_price=5990.0)

        assert result is None

        # All three legs of the succeeded bracket must be cancelled.
        cancelled_oids = [c.args[0] for c in mock_ibkr.cancel_order.await_args_list]
        assert 7001 in cancelled_oids, f"SL not cancelled; saw cancels for {cancelled_oids}"
        assert 7002 in cancelled_oids, f"TP not cancelled; saw cancels for {cancelled_oids}"
        assert 7000 in cancelled_oids, f"parent not cancelled; saw cancels for {cancelled_oids}"

        # Children must be cancelled BEFORE the parent so a racing parent
        # fill can't activate orphan children.
        parent_idx = cancelled_oids.index(7000)
        sl_idx = cancelled_oids.index(7001)
        tp_idx = cancelled_oids.index(7002)
        assert sl_idx < parent_idx, (
            f"SL must be cancelled before parent; order was {cancelled_oids}"
        )
        assert tp_idx < parent_idx, (
            f"TP must be cancelled before parent; order was {cancelled_oids}"
        )

        after = await _trade_state(db, trade_id)
        assert after["status"] == "cancelled"
        assert after["status"] == "cancelled"

    async def test_mkt_entry_resolves_tp_against_trade_entry_price(self, controller, mock_ibkr, db):
        """Regression for trade 3645652c (2026-05-08): a points-only target
        on a MKT entry was placed at the literal `points` value as an
        absolute price (e.g. SELL LMT $100 against a $29137 MNQ market) and
        filled instantly at a loss.

        For MKT entries the bracket must resolve TP absolute price against
        the trade's stored entry_price (alert price), not 0.
        """
        # Points-only targets — no level_price. Mirrors the fixed_twotp profile path.
        targets = [
            {"level": "fallback", "points": 100.0, "quantity": 1, "status": "pending"},
            {"level": "fallback", "points": 140.0, "quantity": 1, "status": "pending"},
        ]
        trade_id = await _insert_trade(
            db,
            status="pending",
            quantity=2,
            entry_price=29139.50,
            stop_price=29079.50,
            targets=targets,
        )
        trade = await _trade_state(db, trade_id)

        # No entry_limit_price → MKT entry path.
        result = await controller.submit_bracket(trade, stop_price=29079.50)
        assert result is not None

        tp_prices = [c.kwargs["tp_price"] for c in mock_ibkr.place_native_bracket.await_args_list]
        # Must be entry-relative, not raw `points` values.
        assert all(tp > 29000 for tp in tp_prices), (
            f"TP prices {tp_prices} are not relative to entry; would be instantly "
            "marketable as SELL LMT against a $29139 long position"
        )
        assert sorted(tp_prices) == [29239.50, 29279.50], (
            f"Expected TPs at entry_price + points, got {tp_prices}"
        )

    async def test_invalid_quantity_raises_before_db_write(self, controller, db):
        """initial_quantity<=0 → ValueError, no broker call, DB row unchanged."""
        trade_id = await _insert_trade(db, status="pending", quantity=2)
        trade = await _trade_state(db, trade_id)
        trade["initial_quantity"] = 0

        with pytest.raises(ValueError, match="invalid quantity"):
            await controller.submit_bracket(trade, stop_price=5990.0)

        after = await _trade_state(db, trade_id)
        assert after["status"] == "pending"

    async def test_invalid_stop_price_raises_before_db_write(self, controller, db):
        """stop_price<=0 → ValueError. The stop is mandatory; no path opens
        a trade without one."""
        trade_id = await _insert_trade(db, status="pending", quantity=2)
        trade = await _trade_state(db, trade_id)

        with pytest.raises(ValueError, match="positive stop_price"):
            await controller.submit_bracket(trade, stop_price=0.0)

        after = await _trade_state(db, trade_id)
        assert after["status"] == "pending"

    async def test_starts_from_closed_state(self, controller, mock_ibkr, db):
        """Re-submit path: submit_bracket must accept 'closed' as a valid
        starting state. Without this, submit silently fails and the trade
        is left mid-state."""
        trade_id = await _insert_trade(db, status="closed", quantity=2)
        trade = await _trade_state(db, trade_id)

        result = await controller.submit_bracket(trade, stop_price=5990.0)

        assert result is not None
        # submit_bracket itself doesn't flip trade.status — placement
        # happens against the existing row. The trade remains 'closed'
        # until on_entry_fill drives the promotion.
        brackets = await _brackets_for_trade(db, trade_id)
        assert len(brackets) == 2
        assert all(b["ibkr_entry_order_id"] is not None for b in brackets)

    async def test_refuses_to_place_from_open_state_cancels_trade(self, controller, mock_ibkr, db):
        """A trade reaching submit_bracket in status='open' is a phantom: the
        row was created at 'open' and the broker call never happened.
        submit_bracket cancels so the operator doesn't see an open trade
        with no IBKR orders behind it. Companion test below guards the
        narrowing — other unexpected statuses don't auto-cancel.
        """
        trade_id = await _insert_trade(db, status="open", quantity=2)
        trade = await _trade_state(db, trade_id)

        result = await controller.submit_bracket(trade, stop_price=5990.0)

        assert result is None
        mock_ibkr.place_native_bracket.assert_not_awaited()
        after = await _trade_state(db, trade_id)
        assert after["status"] == "cancelled"
        assert after["closed_at"] is not None

    async def test_refuses_to_place_from_closing_state_does_not_cancel(
        self, controller, mock_ibkr, db
    ):
        """status='closing' means a concurrent flow is mid-close.
        submit_bracket must refuse AND leave the trade untouched —
        auto-cancelling would race the concurrent close and leave broker
        state inconsistent. Only status='open' auto-cancels.
        """
        trade_id = await _insert_trade(db, status="closing", quantity=2)
        trade = await _trade_state(db, trade_id)
        before = await _trade_state(db, trade_id)

        result = await controller.submit_bracket(trade, stop_price=5990.0)

        assert result is None
        mock_ibkr.place_native_bracket.assert_not_awaited()
        after = await _trade_state(db, trade_id)
        assert after["status"] == "closing"
        assert after["closed_at"] == before["closed_at"]


# =============================================================================
# on_entry_fill — per-bracket entry fill, trade promotes when all brackets open
# =============================================================================


class TestOnEntryFill:
    async def test_single_bracket_fill_keeps_trade_pending(self, controller, mock_ibkr, db):
        """When one of N parents fills, trade stays at status='pending' until
        the sibling fills too — promotion is gated on every bracket being
        settled. Per-bracket derived state is covered in test_bracket_state_derivation."""
        trade_id = await _insert_trade(db, status="pending", quantity=2)
        trade = await _trade_state(db, trade_id)
        await controller.submit_bracket(trade, stop_price=5990.0)

        brackets = await _brackets_for_trade(db, trade_id)
        b0_entry_oid = brackets[0]["ibkr_entry_order_id"]
        await controller.on_entry_fill(trade_id, b0_entry_oid, fill_qty=1, fill_price=6000.0)

        after_trade = await _trade_state(db, trade_id)
        assert after_trade["status"] == "pending"

    async def test_all_brackets_filled_promotes_trade_to_open(self, controller, mock_ibkr, db):
        """When the last bracket has entry filled, the trade aggregates to
        status='open'. The status flip is what tells position_monitor /
        dashboard the position is real."""
        trade_id = await _insert_trade(db, status="pending", quantity=2)
        trade = await _trade_state(db, trade_id)
        await controller.submit_bracket(trade, stop_price=5990.0)

        brackets = await _brackets_for_trade(db, trade_id)
        # Simulate broker reporting all entries Filled so derive_state_for_bracket
        # returns 'open' for every bracket — required for _maybe_promote_trade_to_open.
        entry_oids = {int(b["ibkr_entry_order_id"]) for b in brackets}
        stop_oids = {int(b["ibkr_stop_order_id"]) for b in brackets}
        tp_oids = {int(b["ibkr_tp_order_id"]) for b in brackets}

        async def _status(oid):
            if int(oid) in entry_oids:
                return {"status": "Filled", "filled": 1.0, "remaining": 0.0}
            if int(oid) in stop_oids or int(oid) in tp_oids:
                return {"status": "Submitted", "filled": 0.0, "remaining": 1.0}
            return None

        mock_ibkr.get_order_status = AsyncMock(side_effect=_status)

        for b in brackets:
            await controller.on_entry_fill(
                trade_id, b["ibkr_entry_order_id"], fill_qty=1, fill_price=6000.0
            )

        after = await _trade_state(db, trade_id)
        assert after["status"] == "open"

    async def test_manual_pending_promotes_status_pending_to_open(self, controller, mock_ibkr, db):
        """Manual-pending entry path (status='pending' at row creation): once
        every bracket's parent fills, status must flip to 'open' atomically.
        Regression guard for the 2026-05-10 incident where on_entry_fill
        advanced per-bracket state but left status='pending', causing
        position_monitor to fire false-positive mismatch alerts."""
        trade_id = await _insert_trade(db, status="pending", quantity=2, limit_price=5995.0)
        trade = await _trade_state(db, trade_id)
        await controller.submit_bracket(trade, stop_price=5990.0, entry_limit_price=5995.0)

        brackets = await _brackets_for_trade(db, trade_id)
        entry_oids = {int(b["ibkr_entry_order_id"]) for b in brackets}
        stop_oids = {int(b["ibkr_stop_order_id"]) for b in brackets}
        tp_oids = {int(b["ibkr_tp_order_id"]) for b in brackets}

        async def _status(oid):
            if int(oid) in entry_oids:
                return {"status": "Filled", "filled": 1.0, "remaining": 0.0}
            if int(oid) in stop_oids or int(oid) in tp_oids:
                return {"status": "Submitted", "filled": 0.0, "remaining": 1.0}
            return None

        mock_ibkr.get_order_status = AsyncMock(side_effect=_status)

        for b in brackets:
            await controller.on_entry_fill(
                trade_id, b["ibkr_entry_order_id"], fill_qty=1, fill_price=5995.0
            )

        after = await _trade_state(db, trade_id)
        assert after["status"] == "open", (
            f"status={after['status']!r}, expected 'open' after all parents filled "
            "— activate_pending_to_open did not flip status atomically"
        )

    async def test_pending_to_open_publishes_trade_opened_event_with_truth_price(
        self, controller, mock_ibkr, db
    ):
        """When a pending limit trade transitions to open via the final
        bracket entry fill, TradeOpenedEvent fires exactly once with
        entry_price sourced from the IBKR fill (not the trade-row's
        operator-typed limit). Without this the FE doesn't auto-update and
        TTS doesn't announce until the operator refreshes."""
        # Operator-typed limit at 5995 (what's on keryx_trades.entry_price);
        # actual fill at the broker comes in at 5993.50 — that's the value
        # the event payload must carry, not the typed 5995.
        trade_id = await _insert_trade(
            db, status="pending", quantity=2, entry_price=5995.0, limit_price=5995.0
        )
        trade = await _trade_state(db, trade_id)
        await controller.submit_bracket(trade, stop_price=5985.0, entry_limit_price=5995.0)

        brackets = await _brackets_for_trade(db, trade_id)
        entry_oids = {int(b["ibkr_entry_order_id"]) for b in brackets}
        stop_oids = {int(b["ibkr_stop_order_id"]) for b in brackets}
        tp_oids = {int(b["ibkr_tp_order_id"]) for b in brackets}

        async def _status(oid):
            if int(oid) in entry_oids:
                return {"status": "Filled", "filled": 1.0, "remaining": 0.0}
            if int(oid) in stop_oids or int(oid) in tp_oids:
                return {"status": "Submitted", "filled": 0.0, "remaining": 1.0}
            return None

        mock_ibkr.get_order_status = AsyncMock(side_effect=_status)

        bus = AsyncMock()
        with patch("services.trading.bracket_controller.get_event_bus", return_value=bus):
            for b in brackets:
                await controller.on_entry_fill(
                    trade_id, b["ibkr_entry_order_id"], fill_qty=1, fill_price=5993.50
                )

        # Exactly one publish: the CAS only flips pending → open the first time
        # the closure conditions are met, regardless of how many fill events
        # arrive after.
        opened_publishes = [
            c for c in bus.publish.await_args_list if c.args[0] == "TradeOpenedEvent"
        ]
        assert len(opened_publishes) == 1, (
            f"Expected exactly 1 TradeOpenedEvent publish, got {len(opened_publishes)}"
        )

        event = opened_publishes[0].args[1]
        assert float(event.trade["entry_price"]) == 5993.50, (
            "event payload entry_price must be the IBKR fill (5993.50), "
            f"not the operator-typed limit. Got {event.trade['entry_price']!r}"
        )
        # Post-B8b: DB entry_price is reconciled to the fill at fill time
        # (not just on the check_live_orders poll). The trade card / TTS
        # see truth immediately.
        db_row = await _trade_state(db, trade_id)
        assert float(db_row["entry_price"]) == 5993.50

    async def test_partial_fill_does_not_publish_trade_opened_event(
        self, controller, mock_ibkr, db
    ):
        """Only one of N parents has filled → trade stays pending → no event.
        Guard against a regression where the event fires before the full
        position is real."""
        trade_id = await _insert_trade(db, status="pending", quantity=2)
        trade = await _trade_state(db, trade_id)
        await controller.submit_bracket(trade, stop_price=5990.0)

        brackets = await _brackets_for_trade(db, trade_id)
        bus = AsyncMock()
        with patch("services.trading.bracket_controller.get_event_bus", return_value=bus):
            await controller.on_entry_fill(
                trade_id, brackets[0]["ibkr_entry_order_id"], fill_qty=1, fill_price=6000.0
            )

        opened_publishes = [
            c for c in bus.publish.await_args_list if c.args[0] == "TradeOpenedEvent"
        ]
        assert opened_publishes == [], (
            "TradeOpenedEvent must not fire while siblings are still awaiting entry"
        )

    async def test_mkt_entry_trade_does_not_double_publish_trade_opened_event(
        self, controller, mock_ibkr, db
    ):
        """Alert-driven MKT trades publish TradeOpenedEvent eagerly from
        `_create_trade` (the fill is sub-second). When the IBKR fill later
        promotes the trade pending → open, this code path must NOT publish
        again — that would re-fire TTS, double the push notification, and
        re-trigger FE store updates."""
        trade_id = await _insert_trade(db, status="pending", quantity=2)
        trade = await _trade_state(db, trade_id)
        await controller.submit_bracket(trade, stop_price=5990.0)

        brackets = await _brackets_for_trade(db, trade_id)
        entry_oids = {int(b["ibkr_entry_order_id"]) for b in brackets}
        stop_oids = {int(b["ibkr_stop_order_id"]) for b in brackets}
        tp_oids = {int(b["ibkr_tp_order_id"]) for b in brackets}

        async def _status(oid):
            if int(oid) in entry_oids:
                return {"status": "Filled", "filled": 1.0, "remaining": 0.0}
            if int(oid) in stop_oids or int(oid) in tp_oids:
                return {"status": "Submitted", "filled": 0.0, "remaining": 1.0}
            return None

        mock_ibkr.get_order_status = AsyncMock(side_effect=_status)

        bus = AsyncMock()
        with patch("services.trading.bracket_controller.get_event_bus", return_value=bus):
            for b in brackets:
                await controller.on_entry_fill(
                    trade_id, b["ibkr_entry_order_id"], fill_qty=1, fill_price=6000.0
                )

        after = await _trade_state(db, trade_id)
        assert after["status"] == "open"
        opened_publishes = [
            c for c in bus.publish.await_args_list if c.args[0] == "TradeOpenedEvent"
        ]
        assert opened_publishes == [], (
            "MKT-entry trades already publish TradeOpenedEvent eagerly from "
            "_create_trade; the promotion site must not double-fire."
        )

    async def test_unknown_order_id_logs_and_returns(self, controller, db):
        """Fill for an order_id that doesn't belong to any bracket is a no-op
        (logs error, doesn't raise). This protects against IBKR replay or
        cross-account fills landing in the wrong handler."""
        trade_id = await _insert_trade(db, status="pending", quantity=2)
        trade = await _trade_state(db, trade_id)
        await controller.submit_bracket(trade, stop_price=5990.0)

        await controller.on_entry_fill(trade_id, "999999999", fill_qty=1, fill_price=6000.0)

        # Trade stays pending (no promotion triggered).
        after_trade = await _trade_state(db, trade_id)
        assert after_trade["status"] == "pending"

    async def test_double_fill_cas_protection(self, controller, mock_ibkr, db):
        """A duplicate Filled event for the same bracket is a CAS no-op
        (state already advanced)."""
        trade_id = await _insert_trade(db, status="pending", quantity=2)
        trade = await _trade_state(db, trade_id)
        await controller.submit_bracket(trade, stop_price=5990.0)

        brackets = await _brackets_for_trade(db, trade_id)
        b0_oid = brackets[0]["ibkr_entry_order_id"]
        await controller.on_entry_fill(trade_id, b0_oid, fill_qty=1, fill_price=6000.0)
        # Second fire — must not corrupt state.
        await controller.on_entry_fill(trade_id, b0_oid, fill_qty=1, fill_price=6000.0)

        # Trade.status remains pending (only one of two brackets has been signaled).
        # The CAS-protection contract is "no crash, no double-promote"; per-bracket
        # state derivation is covered in test_bracket_state_derivation.
        after_trade = await _trade_state(db, trade_id)
        assert after_trade["status"] == "pending"


# =============================================================================
# on_entry_fill — Option A LMT first-fill-wins
# =============================================================================


@pytest.fixture(autouse=False)
def _fast_lmt_cancel_delay(monkeypatch):
    """Shrink the LMT first-fill cancel-delay constant so tests don't pay
    the production-default 200ms on every assertion path.
    """
    from services.trading import bracket_controller as bc

    monkeypatch.setattr(bc, "LMT_FIRST_FILL_CANCEL_DELAY_MS", 1)


class TestLmtFirstFillCancellation:
    """Manual LMT trades with qty>=2 decompose into N parents at qty=1.
    When the first parent fills, Keryx cancels remaining parents to lock
    the trade at actual fill count. MKT-entry trades skip this entirely.
    """

    async def test_mkt_entry_skips_sibling_cancel(
        self, controller, mock_ibkr, db, _fast_lmt_cancel_delay
    ):
        """No limit_price → MKT entry → cancel-siblings logic is a no-op."""
        trade_id = await _insert_trade(db, status="pending", quantity=2, limit_price=None)
        trade = await _trade_state(db, trade_id)
        await controller.submit_bracket(trade, stop_price=5990.0)

        brackets = await _brackets_for_trade(db, trade_id)
        await controller.on_entry_fill(
            trade_id, brackets[0]["ibkr_entry_order_id"], fill_qty=1, fill_price=6000.0
        )

        mock_ibkr.cancel_order.assert_not_called()

    async def test_lmt_first_fill_cancels_pending_sibling(
        self, controller, mock_ibkr, db, _fast_lmt_cancel_delay
    ):
        """LMT trade, only first parent fills → second parent cancelled,
        trade promotes to open with reduced quantity."""
        trade_id = await _insert_trade(db, status="pending", quantity=2, limit_price=5995.0)
        trade = await _trade_state(db, trade_id)
        await controller.submit_bracket(trade, stop_price=5990.0, entry_limit_price=5995.0)

        brackets = await _brackets_for_trade(db, trade_id)
        sib_oid = int(brackets[1]["ibkr_entry_order_id"])
        b0_entry = int(brackets[0]["ibkr_entry_order_id"])
        b0_stop = int(brackets[0]["ibkr_stop_order_id"])
        b0_tp = int(brackets[0]["ibkr_tp_order_id"])

        # Track whether the sibling entry has been cancelled so the broker
        # response evolves: pre-cancel it reads as Submitted (derive returns
        # 'awaiting_entry' — the trigger condition for the cancel branch);
        # post-cancel it reads as Cancelled (derive returns 'cancelled' —
        # the precondition for trade promotion).
        cancel_state = {"cancelled": False}

        async def _status(oid):
            oid = int(oid)
            if oid == b0_entry:
                return {"status": "Filled", "filled": 1.0, "remaining": 0.0}
            if oid in (b0_stop, b0_tp):
                return {"status": "Submitted", "filled": 0.0, "remaining": 1.0}
            if oid == sib_oid:
                if cancel_state["cancelled"]:
                    return {"status": "Cancelled", "filled": 0.0, "remaining": 1.0}
                return {"status": "Submitted", "filled": 0.0, "remaining": 1.0}
            return {"status": "Submitted", "filled": 0.0, "remaining": 1.0}

        async def _cancel(oid):
            if int(oid) == sib_oid:
                cancel_state["cancelled"] = True
            return True

        mock_ibkr.get_order_status = AsyncMock(side_effect=_status)
        mock_ibkr.cancel_order = AsyncMock(side_effect=_cancel)

        await controller.on_entry_fill(trade_id, b0_entry, fill_qty=1, fill_price=5995.0)

        # Sibling parent cancel was issued.
        mock_ibkr.cancel_order.assert_awaited_once_with(int(sib_oid))

        # Trade promotes to open and quantities shrink to actual fill count.
        after_trade = await _trade_state(db, trade_id)
        assert after_trade["status"] == "open"
        assert after_trade["initial_quantity"] == 1
        assert after_trade["remaining_quantity"] == 1

    async def test_lmt_no_cancel_when_sibling_already_open(
        self, controller, mock_ibkr, db, _fast_lmt_cancel_delay
    ):
        """Same-tick fill case (from the TWS test ``test_lmt_both_fill_normal_case``):
        when both LMT parents fill within the cancel-delay window, both
        entries are reported Filled at the broker by the time A's
        sibling-check runs. Derived state for B is already 'open', not
        'awaiting_entry' — so the cancel path skips B.
        """
        trade_id = await _insert_trade(db, status="pending", quantity=2, limit_price=5995.0)
        trade = await _trade_state(db, trade_id)
        await controller.submit_bracket(trade, stop_price=5990.0, entry_limit_price=5995.0)

        brackets = await _brackets_for_trade(db, trade_id)
        entry_oids = {int(b["ibkr_entry_order_id"]) for b in brackets}
        stop_oids = {int(b["ibkr_stop_order_id"]) for b in brackets}
        tp_oids = {int(b["ibkr_tp_order_id"]) for b in brackets}

        # Broker reports both parents Filled (same-tick co-fill).
        async def _status(oid):
            oid = int(oid)
            if oid in entry_oids:
                return {"status": "Filled", "filled": 1.0, "remaining": 0.0}
            if oid in stop_oids or oid in tp_oids:
                return {"status": "Submitted", "filled": 0.0, "remaining": 1.0}
            return None

        mock_ibkr.get_order_status = AsyncMock(side_effect=_status)

        await controller.on_entry_fill(
            trade_id, brackets[0]["ibkr_entry_order_id"], fill_qty=1, fill_price=5995.0
        )

        mock_ibkr.cancel_order.assert_not_called()
        after_trade = await _trade_state(db, trade_id)
        assert after_trade["status"] == "open"
        assert after_trade["initial_quantity"] == 2
        assert after_trade["remaining_quantity"] == 2

    async def test_lmt_cancel_failure_leaves_sibling_alive(
        self, controller, mock_ibkr, db, _fast_lmt_cancel_delay
    ):
        """If cancel_order returns False (broker rejected, race lost, etc.)
        the sibling stays at awaiting_entry and trade quantities are not
        adjusted. The reconciler will catch any IBKR-side leftovers."""
        mock_ibkr.cancel_order = AsyncMock(return_value=False)

        trade_id = await _insert_trade(db, status="pending", quantity=2, limit_price=5995.0)
        trade = await _trade_state(db, trade_id)
        await controller.submit_bracket(trade, stop_price=5990.0, entry_limit_price=5995.0)

        brackets = await _brackets_for_trade(db, trade_id)
        await controller.on_entry_fill(
            trade_id, brackets[0]["ibkr_entry_order_id"], fill_qty=1, fill_price=5995.0
        )

        # Cancel attempt was made but rejected — sibling untouched at broker.
        # Trade quantities are not adjusted (the test's contract).
        after_trade = await _trade_state(db, trade_id)
        assert after_trade["initial_quantity"] == 2
        assert after_trade["remaining_quantity"] == 2

    async def test_lmt_cancel_exception_isolated_to_one_sibling(
        self, controller, mock_ibkr, db, _fast_lmt_cancel_delay
    ):
        """If cancel_order raises, the helper logs and continues — does not
        propagate up into the entry-fill handler."""
        mock_ibkr.cancel_order = AsyncMock(side_effect=RuntimeError("boom"))

        trade_id = await _insert_trade(db, status="pending", quantity=2, limit_price=5995.0)
        trade = await _trade_state(db, trade_id)
        await controller.submit_bracket(trade, stop_price=5990.0, entry_limit_price=5995.0)

        brackets = await _brackets_for_trade(db, trade_id)
        # Must not raise — the cancel exception is isolated to the helper.
        await controller.on_entry_fill(
            trade_id, brackets[0]["ibkr_entry_order_id"], fill_qty=1, fill_price=5995.0
        )

        # Trade should still be observable in DB; quantities unchanged
        # because the cancel attempt didn't succeed.
        after_trade = await _trade_state(db, trade_id)
        assert after_trade is not None
        assert after_trade["initial_quantity"] == 2
        assert after_trade["remaining_quantity"] == 2


class TestPromoteWithCancelledSibling:
    async def test_trade_promotes_when_one_bracket_open_and_one_cancelled(
        self, controller, mock_ibkr, db, _fast_lmt_cancel_delay
    ):
        """The promote rule treats cancelled brackets as settled. A trade with
        one filled and one cancelled bracket aggregates to ``open``."""
        trade_id = await _insert_trade(db, status="pending", quantity=2, limit_price=5995.0)
        trade = await _trade_state(db, trade_id)
        await controller.submit_bracket(trade, stop_price=5990.0, entry_limit_price=5995.0)

        brackets = await _brackets_for_trade(db, trade_id)
        b0_entry = int(brackets[0]["ibkr_entry_order_id"])
        b0_stop = int(brackets[0]["ibkr_stop_order_id"])
        b0_tp = int(brackets[0]["ibkr_tp_order_id"])
        sib_oid = int(brackets[1]["ibkr_entry_order_id"])

        cancel_state = {"cancelled": False}

        async def _status(oid):
            oid = int(oid)
            if oid == b0_entry:
                return {"status": "Filled", "filled": 1.0, "remaining": 0.0}
            if oid in (b0_stop, b0_tp):
                return {"status": "Submitted", "filled": 0.0, "remaining": 1.0}
            if oid == sib_oid:
                if cancel_state["cancelled"]:
                    return {"status": "Cancelled", "filled": 0.0, "remaining": 1.0}
                return {"status": "Submitted", "filled": 0.0, "remaining": 1.0}
            return {"status": "Submitted", "filled": 0.0, "remaining": 1.0}

        async def _cancel(oid):
            if int(oid) == sib_oid:
                cancel_state["cancelled"] = True
            return True

        mock_ibkr.get_order_status = AsyncMock(side_effect=_status)
        mock_ibkr.cancel_order = AsyncMock(side_effect=_cancel)

        await controller.on_entry_fill(trade_id, b0_entry, fill_qty=1, fill_price=5995.0)

        after_trade = await _trade_state(db, trade_id)
        assert after_trade["status"] == "open"


# =============================================================================
# request_modify — parallel atomic SL/TP modifies
# =============================================================================


async def _open_trade_with_brackets(controller, mock_ibkr, db) -> UUID:
    """Place + simulate full entry fill so the trade reaches status='open'.

    Wires the IBKR mock so derive_state_for_bracket reads Filled entries and
    live SL/TP — that is what _maybe_promote_trade_to_open needs to see for
    the trade-level CAS to fire. ``cancel_order`` flips the order's status
    to ``Cancelled`` so ``_await_orders_terminal`` (called by
    ``request_close``) observes the broker ack and returns promptly.
    """
    trade_id = await _insert_trade(db, status="pending", quantity=2)
    trade = await _trade_state(db, trade_id)
    await controller.submit_bracket(trade, stop_price=5990.0)
    brackets = await _brackets_for_trade(db, trade_id)

    entry_oids = {int(b["ibkr_entry_order_id"]) for b in brackets}
    stop_oids = {int(b["ibkr_stop_order_id"]) for b in brackets}
    tp_oids = {int(b["ibkr_tp_order_id"]) for b in brackets}
    cancelled_oids: set[int] = set()

    async def _status(oid):
        oid = int(oid)
        if oid in cancelled_oids:
            return {"status": "Cancelled", "filled": 0.0, "remaining": 1.0}
        if oid in entry_oids:
            return {"status": "Filled", "filled": 1.0, "remaining": 0.0}
        if oid in stop_oids or oid in tp_oids:
            return {"status": "Submitted", "filled": 0.0, "remaining": 1.0}
        return None

    async def _cancel_order(oid):
        cancelled_oids.add(int(oid))
        return True

    mock_ibkr.get_order_status = AsyncMock(side_effect=_status)
    mock_ibkr.cancel_order = AsyncMock(side_effect=_cancel_order)

    for b in brackets:
        await controller.on_entry_fill(
            trade_id, b["ibkr_entry_order_id"], fill_qty=1, fill_price=6000.0
        )
    return trade_id


class TestDeriveStateFallsBackToMirror:
    """Post-reconnect cache misses fall back to the ibkr_orders DB mirror."""

    async def test_filled_entry_in_mirror_with_alive_children_derives_open(
        self, controller, mock_ibkr, db
    ):
        trade_id = await _insert_trade(db, status="pending", quantity=2)
        trade = await _trade_state(db, trade_id)
        await controller.submit_bracket(trade, stop_price=5990.0)
        brackets = await _brackets_for_trade(db, trade_id)
        bracket = brackets[0]
        entry_oid = int(bracket["ibkr_entry_order_id"])
        stop_oid = int(bracket["ibkr_stop_order_id"])
        tp_oid = int(bracket["ibkr_tp_order_id"])

        async def _status(oid):
            oid = int(oid)
            if oid == entry_oid:
                return None  # cache miss — filled entry evicted post-reconnect
            if oid in (stop_oid, tp_oid):
                return {"status": "Submitted", "filled": 0.0, "remaining": 1.0}
            return None

        mock_ibkr.get_order_status = AsyncMock(side_effect=_status)

        await db.execute(
            """
            INSERT INTO ibkr_orders (
                ibkr_perm_id, ibkr_order_id, ticker, action, order_type,
                quantity, status, filled_qty, remaining_qty,
                submitted_at, last_status_at
            ) VALUES ($1, $2, 'MES', 'BUY', 'MKT', 1,
                      'Filled', 1, 0, NOW(), NOW())
            """,
            entry_oid * 100,
            entry_oid,
        )

        state = await controller.derive_state_for_bracket(bracket)
        assert state == "open", state

    async def test_no_mirror_row_for_missing_entry_still_pending(self, controller, mock_ibkr, db):
        """Mirror has no row either → truly unknown → 'pending' (unchanged
        behavior). The fallback is non-destructive."""
        trade_id = await _insert_trade(db, status="pending", quantity=2)
        trade = await _trade_state(db, trade_id)
        await controller.submit_bracket(trade, stop_price=5990.0)
        bracket = (await _brackets_for_trade(db, trade_id))[0]

        mock_ibkr.get_order_status = AsyncMock(return_value=None)

        state = await controller.derive_state_for_bracket(bracket)
        assert state == "pending", state


class TestRequestModify:
    async def test_stop_price_modifies_all_live_sls_in_parallel(self, controller, mock_ibkr, db):
        """new_stop_price → modify_order on each bracket's SL with the new aux."""
        trade_id = await _open_trade_with_brackets(controller, mock_ibkr, db)
        brackets = await _brackets_for_trade(db, trade_id)
        sl_oids = sorted(int(b["ibkr_stop_order_id"]) for b in brackets)

        ok, err = await controller.request_modify(trade_id, new_stop_price=5985.0)

        assert ok is True
        assert err is None
        # Each bracket's SL was modified with the new aux price.
        modified_sl_oids = sorted(
            c.args[0]
            for c in mock_ibkr.modify_order.await_args_list
            if c.kwargs.get("new_aux_price") == 5985.0
        )
        assert modified_sl_oids == sl_oids

        after = await _trade_state(db, trade_id)
        assert after["status"] == "open"

    async def test_partial_modify_failure_returns_false_for_operator_alert(
        self, controller, mock_ibkr, db
    ):
        """One bracket's modify fails → request_modify returns False so the
        caller can surface the inconsistency to the operator. (Post-migration
        145, the former bracket_state='degraded' is derived from recent
        ibkr_errors rows; see test_bracket_state_derivation.)"""
        trade_id = await _open_trade_with_brackets(controller, mock_ibkr, db)

        call_n: dict[str, int] = {"i": 0}

        async def _flaky_modify(*args: Any, **kwargs: Any) -> bool:
            call_n["i"] += 1
            return bool(call_n["i"] != 2)  # Second modify fails

        mock_ibkr.modify_order.side_effect = _flaky_modify

        ok, err = await controller.request_modify(trade_id, new_stop_price=5985.0)

        assert ok is False
        assert err and "modifies failed" in err, (
            f"partial-failure must surface 'X of Y modifies failed', got: {err!r}"
        )
        # The first modify did succeed at IBKR; the modify_order mock was
        # awaited for every live SL across brackets.
        assert mock_ibkr.modify_order.await_count >= 2

    async def test_modifies_tp_prices_per_bracket(self, controller, mock_ibkr, db):
        """new_tp_prices → each bracket's TP gets its own new limit price."""
        trade_id = await _open_trade_with_brackets(controller, mock_ibkr, db)
        brackets = await _brackets_for_trade(db, trade_id)
        tp_oids = [int(b["ibkr_tp_order_id"]) for b in brackets]

        ok, err = await controller.request_modify(trade_id, new_tp_prices=[6020.0, 6030.0])

        assert ok is True
        assert err is None
        # Each bracket's TP got the corresponding new limit. Order matters: we
        # match tp_rank → list index.
        per_oid_lmt: dict[int, float] = {}
        for c in mock_ibkr.modify_order.await_args_list:
            if "new_limit_price" in c.kwargs and c.args[0] in tp_oids:
                per_oid_lmt[c.args[0]] = c.kwargs["new_limit_price"]
        assert per_oid_lmt[tp_oids[0]] == 6020.0
        assert per_oid_lmt[tp_oids[1]] == 6030.0

    async def test_pending_since_remains_set_after_modify_until_confirmation(
        self, controller, mock_ibkr, db
    ):
        """IBKR's accept of a modify is not its apply. If pending_since were
        cleared right after modify_order returns True, the orders reconciler
        could observe the broker's still-stale price on the next tick and
        revert intent back to it. pending_since must stay set until an
        orderStatus event arrives with the new price (the actual
        broker-side confirmation).
        """
        trade_id = await _open_trade_with_brackets(controller, mock_ibkr, db)

        ok, err = await controller.request_modify(trade_id, new_stop_price=5985.0)
        assert ok is True
        assert err is None

        sl_intents = await db.fetch(
            """
            SELECT id, intended_price, pending_since
            FROM keryx_orders
            WHERE trade_id = $1 AND order_role = 'stop_loss'
            """,
            trade_id,
        )
        assert len(sl_intents) == 2
        for row in sl_intents:
            assert float(row["intended_price"]) == 5985.0, (
                f"intended_price should be NEW (5985.0) on every SL leg, got {row['intended_price']}"
            )
            assert row["pending_since"] is not None, (
                "pending_since must stay set until IBKR orderStatus confirms the modify — "
                "optimistic clear is the Bug 13.1 race"
            )


# =============================================================================
# request_close — shape (a): cancel TPs, MKT exit, cancel SLs
# =============================================================================


class TestRequestClose:
    async def test_open_trade_shape_a_close(self, controller, mock_ibkr, db):
        """Open trade close path:
        1. Cancel all TPs across brackets.
        2. Send a single MKT exit for the remaining trade quantity.
        3. Cancel all SLs across brackets.
        """
        trade_id = await _open_trade_with_brackets(controller, mock_ibkr, db)
        trade = await _trade_state(db, trade_id)
        brackets = await _brackets_for_trade(db, trade_id)
        tp_oids = {int(b["ibkr_tp_order_id"]) for b in brackets}
        sl_oids = {int(b["ibkr_stop_order_id"]) for b in brackets}

        ok = await controller.request_close(trade, exit_reason="test_close")

        assert ok is True
        # Single MKT exit for the full remaining qty.
        mock_ibkr.place_market_order.assert_awaited_once()
        mkt_args = mock_ibkr.place_market_order.await_args
        assert mkt_args.args[1] == "SELL"  # long position → SELL exit
        assert mkt_args.args[2] == 2  # remaining quantity

        # Both TPs and both SLs cancelled (4 cancel_order calls covering all 4 children).
        cancelled_oids = {c.args[0] for c in mock_ibkr.cancel_order.await_args_list}
        assert tp_oids <= cancelled_oids
        assert sl_oids <= cancelled_oids

        after = await _trade_state(db, trade_id)
        assert after["status"] == "closing"

    async def test_awaiting_entry_cancels_parents_only(self, controller, mock_ibkr, db):
        """Pre-fill close: parents alive, no position. Cancel parents only,
        no MKT exit. IBKR cascades children server-side."""
        trade_id = await _insert_trade(db, status="pending", quantity=2)
        trade = await _trade_state(db, trade_id)
        await controller.submit_bracket(trade, stop_price=5990.0)
        trade = await _trade_state(db, trade_id)
        brackets = await _brackets_for_trade(db, trade_id)
        parent_oids = {int(b["ibkr_entry_order_id"]) for b in brackets}

        ok = await controller.request_close(trade, exit_reason="test_close")

        assert ok is True
        mock_ibkr.place_market_order.assert_not_awaited()
        cancelled = {c.args[0] for c in mock_ibkr.cancel_order.await_args_list}
        assert parent_oids <= cancelled

        after = await _trade_state(db, trade_id)
        assert after["status"] == "cancelled"

    async def test_terminal_state_is_idempotent(self, controller, mock_ibkr, db):
        """Already-closed trade → no broker calls, returns True."""
        trade_id = await _insert_trade(db, status="closed", quantity=2)
        trade = await _trade_state(db, trade_id)

        ok = await controller.request_close(trade, exit_reason="test_close")

        assert ok is True
        mock_ibkr.place_market_order.assert_not_awaited()
        mock_ibkr.cancel_order.assert_not_awaited()


# =============================================================================
# cancel_protective_orders — auto-close-on-flat path (no MKT exit)
# =============================================================================


class TestCancelProtectiveOrders:
    async def test_cancels_sl_and_tp_per_bracket_no_market(self, controller, mock_ibkr, db):
        """When IBKR is already flat (manual close from TWS), Keryx cancels
        the orphan SL+TP per bracket. No MKT exit — the position is gone."""
        trade_id = await _open_trade_with_brackets(controller, mock_ibkr, db)
        trade = await _trade_state(db, trade_id)
        brackets = await _brackets_for_trade(db, trade_id)
        expected_cancel_oids = {int(b["ibkr_stop_order_id"]) for b in brackets} | {
            int(b["ibkr_tp_order_id"]) for b in brackets
        }

        ok = await controller.cancel_protective_orders(trade)

        assert ok is True
        mock_ibkr.place_market_order.assert_not_awaited()
        cancelled = {c.args[0] for c in mock_ibkr.cancel_order.await_args_list}
        assert expected_cancel_oids <= cancelled


# =============================================================================
# recover_on_startup — per-bracket reconciliation
# =============================================================================


class TestRecoverOnStartup:
    async def test_pending_trade_marked_cancelled(self, controller, mock_ibkr, db):
        """A trade in bracket_state='pending' has no broker orders to
        reconcile against. Recovery marks it cancelled."""
        trade_id = await _insert_trade(db, status="pending", quantity=2)

        await controller.recover_on_startup()

        after = await _trade_state(db, trade_id)
        assert after["status"] == "cancelled"

    async def test_awaiting_entry_with_filled_parent_advances_via_on_entry_fill(
        self, controller, mock_ibkr, db
    ):
        """If the broker reports a parent as Filled, recovery drives that
        bracket through on_entry_fill so its state catches up."""
        trade_id = await _insert_trade(db, status="pending", quantity=2)
        trade = await _trade_state(db, trade_id)
        await controller.submit_bracket(trade, stop_price=5990.0)

        brackets_before = await _brackets_for_trade(db, trade_id)
        parent_oids = [int(b["ibkr_entry_order_id"]) for b in brackets_before]

        # Mock IBKR: both parents are Filled.
        async def _status(oid: int) -> dict:
            if oid in parent_oids:
                return {"status": "Filled", "filled": 1.0, "remaining": 0.0, "avgFillPrice": 6000.0}
            return {"status": "Submitted", "filled": 0.0, "remaining": 1.0, "avgFillPrice": 0.0}

        mock_ibkr.get_order_status = AsyncMock(side_effect=_status)

        await controller.recover_on_startup()

        after_trade = await _trade_state(db, trade_id)
        assert after_trade["status"] == "open"


class TestReconcileEntryFill:
    """B8b: reconcile_entry_fill rebuilds DB entry/stop/targets from the
    actual IBKR fill price. Idempotent when fill == stored entry, and
    fires Pushover when slippage exceeds the per-instrument threshold.

    The real flow is pending → submit_bracket → activate_pending_to_open
    → reconcile_entry_fill. Tests mirror this: create as pending, submit,
    flip status to open, then reconcile. SL modify goes through
    request_modify with mocked IBKR — those calls are covered separately
    in TestRequestModify.
    """

    async def _open_trade_with_brackets(
        self, controller, db, *, entry_price=6000.0, stop_price=5995.0
    ):
        trade_id = await _insert_trade(
            db,
            status="pending",
            direction="long",
            entry_price=entry_price,
            stop_price=stop_price,
        )
        trade = await _trade_state(db, trade_id)
        await controller.submit_bracket(trade, stop_price=stop_price)
        await db.execute("UPDATE keryx_trades SET status = 'open' WHERE id = $1", trade_id)
        return trade_id

    @pytest.mark.asyncio
    async def test_corrects_entry_price_and_stop(self, controller, db):
        trade_id = await self._open_trade_with_brackets(controller, db)

        await controller.reconcile_entry_fill(trade_id, fill_price=6002.0)

        after = await _trade_state(db, trade_id)
        assert float(after["entry_price"]) == 6002.0
        es = (
            json.loads(after["exit_settings"])
            if isinstance(after["exit_settings"], str)
            else after["exit_settings"]
        )
        # Stop delta-shifted: 5995.0 + (6002.0 - 6000.0) = 5997.0
        assert es["stop_loss"]["price"] == 5997.0

    @pytest.mark.asyncio
    async def test_idempotent_when_no_drift(self, controller, db):
        trade_id = await self._open_trade_with_brackets(controller, db)

        await controller.reconcile_entry_fill(trade_id, fill_price=6000.0)

        after = await _trade_state(db, trade_id)
        assert float(after["entry_price"]) == 6000.0

    @pytest.mark.asyncio
    async def test_skips_non_open_trade(self, controller, db):
        trade_id = await _insert_trade(db, status="cancelled", direction="long", entry_price=6000.0)
        await controller.reconcile_entry_fill(trade_id, fill_price=6010.0)
        after = await _trade_state(db, trade_id)
        assert float(after["entry_price"]) == 6000.0

    @pytest.mark.asyncio
    async def test_excessive_slippage_fires_pushover(self, controller, db):
        trade_id = await self._open_trade_with_brackets(controller, db)

        # MES threshold is 5.0pt. 50pt slippage triggers the alert.
        with patch("services.trading.bracket_controller.send_push") as mock_push:
            mock_push.return_value = None
            await controller.reconcile_entry_fill(trade_id, fill_price=6050.0)

        assert mock_push.await_count == 1, "Pushover must fire on excessive slippage"
        assert "Excessive entry slippage" in mock_push.await_args.kwargs["title"]
        # DB still got corrected — pushover is informational, doesn't block.
        after = await _trade_state(db, trade_id)
        assert float(after["entry_price"]) == 6050.0

    @pytest.mark.asyncio
    async def test_within_threshold_no_pushover(self, controller, db):
        trade_id = await self._open_trade_with_brackets(controller, db)

        # MES threshold is 5.0pt; 2pt is well within.
        with patch("services.trading.bracket_controller.send_push") as mock_push:
            mock_push.return_value = None
            await controller.reconcile_entry_fill(trade_id, fill_price=6002.0)

        assert mock_push.await_count == 0
