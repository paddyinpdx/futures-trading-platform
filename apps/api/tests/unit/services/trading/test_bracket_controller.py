"""Unit tests for BracketController under the parallel-native-brackets design.

Each Keryx trade with N TP slots maps to N independent IBKR native brackets
(parent + SL + TP), each sized to its slot. Tests use real testcontainers
PostgreSQL (via the `db` fixture), real TradeRepository, and real TradeLogger.
Only IBKRClient is mocked — that's the external broker boundary.

Per CLAUDE-testing.md: avoid mocking internal services. Real DB tests catch
schema-level invariants like the trade_brackets state CHECK and CAS guards
that pure-mock tests miss. Tests assert against trade_brackets and trades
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
            "entry_order_id": n,
            "stop_order_id": n + 1,
            "tp_order_id": n + 2,
            "error": None,
        }

    ibkr.place_native_bracket = AsyncMock(side_effect=_place_native_bracket)
    ibkr.modify_order = AsyncMock(return_value=True)
    ibkr.place_market_order = AsyncMock(return_value=99999)
    ibkr.cancel_order = AsyncMock(return_value=True)
    ibkr.get_order_status = AsyncMock()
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
    return BracketController(mock_ibkr, trade_repo, logger, exec_repo=repos.trade_executions_ibkr)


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
    targets: list[dict[str, Any]] | None = None,
    limit_price: float | None = None,
) -> UUID:
    """Insert a trade row with two TP slots (the canonical 2-bracket case)."""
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
            opened_at, exit_settings, bracket_state, limit_price
        ) VALUES (
            $1, $2, $3, $4, $5, $6, $7, $7, $7,
            NOW(), $8::jsonb, $9, $10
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
        Decimal(str(limit_price)) if limit_price is not None else None,
    )
    return trade_id


async def _trade_state(db, trade_id: UUID) -> dict | None:
    row = await db.fetchrow("SELECT * FROM trades WHERE id = $1", trade_id)
    return dict(row) if row else None


async def _brackets_for_trade(db, trade_id: UUID) -> list[dict]:
    rows = await db.fetch(
        "SELECT * FROM trade_brackets WHERE trade_id = $1 ORDER BY target_index",
        trade_id,
    )
    return [dict(r) for r in rows]


# =============================================================================
# submit_bracket — places N native brackets in parallel
# =============================================================================


class TestSubmitBracket:
    async def test_places_n_native_brackets_and_persists_state(self, controller, mock_ibkr, db):
        """Submit creates N rows in trade_brackets, calls place_native_bracket
        N times in parallel, persists order IDs onto each row, and transitions
        each bracket to 'awaiting_entry'."""
        trade_id = await _insert_trade(db, bracket_state="pending", quantity=2)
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
        assert [b["target_index"] for b in brackets] == [0, 1]
        assert all(b["bracket_state"] == "awaiting_entry" for b in brackets)
        assert all(b["entry_order_id"] is not None for b in brackets)
        assert all(b["stop_order_id"] is not None for b in brackets)
        assert all(b["tp_order_id"] is not None for b in brackets)

        after = await _trade_state(db, trade_id)
        assert after["bracket_state"] == "awaiting_entry"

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
        trade_id = await _insert_trade(db, bracket_state="pending", quantity=2)
        trade = await _trade_state(db, trade_id)

        call_n = {"i": 0}

        async def _flaky_place(**kwargs: Any) -> dict[str, Any]:
            call_n["i"] += 1
            if call_n["i"] == 1:
                return {
                    "ok": True,
                    "entry_order_id": 7000,
                    "stop_order_id": 7001,
                    "tp_order_id": 7002,
                    "error": None,
                }
            return {
                "ok": False,
                "entry_order_id": None,
                "stop_order_id": None,
                "tp_order_id": None,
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
        assert after["bracket_state"] == "cancelled"
        assert after["status"] == "cancelled"

    async def test_mkt_entry_resolves_tp_against_trade_entry_price(self, controller, mock_ibkr, db):
        """Regression for trade 3645652c (2026-05-08): a points-only target
        on a MKT entry was placed at the literal `points` value as an
        absolute price (e.g. SELL LMT $100 against a $29137 MNQ market) and
        filled instantly at a loss.

        For MKT entries the bracket must resolve TP absolute price against
        the trade's stored entry_price (alert price), not 0.
        """
        # Points-only targets — no level_price. Mirrors fallback_pts profile path.
        targets = [
            {"level": "fallback", "points": 100.0, "quantity": 1, "status": "pending"},
            {"level": "fallback", "points": 140.0, "quantity": 1, "status": "pending"},
        ]
        trade_id = await _insert_trade(
            db,
            bracket_state="pending",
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
        """quantity<=0 → ValueError, no broker call, DB row unchanged."""
        trade_id = await _insert_trade(db, bracket_state="pending", quantity=2)
        trade = await _trade_state(db, trade_id)
        trade["quantity"] = 0

        with pytest.raises(ValueError, match="invalid quantity"):
            await controller.submit_bracket(trade, stop_price=5990.0)

        after = await _trade_state(db, trade_id)
        assert after["bracket_state"] == "pending"

    async def test_invalid_stop_price_raises_before_db_write(self, controller, db):
        """stop_price<=0 → ValueError. The stop is mandatory; no path opens
        a trade without one."""
        trade_id = await _insert_trade(db, bracket_state="pending", quantity=2)
        trade = await _trade_state(db, trade_id)

        with pytest.raises(ValueError, match="positive stop_price"):
            await controller.submit_bracket(trade, stop_price=0.0)

        after = await _trade_state(db, trade_id)
        assert after["bracket_state"] == "pending"

    async def test_starts_from_closed_default_state(self, controller, mock_ibkr, db):
        """Migration-137 default. The CAS to 'awaiting_entry' must accept
        'closed' as a valid starting state. Without this, submit_bracket
        silently fails and the trade is left mid-state."""
        trade_id = await _insert_trade(db, bracket_state="closed", quantity=2)
        trade = await _trade_state(db, trade_id)

        result = await controller.submit_bracket(trade, stop_price=5990.0)

        assert result is not None
        after = await _trade_state(db, trade_id)
        assert after["bracket_state"] == "awaiting_entry"

    async def test_refuses_to_place_from_invalid_state(self, controller, mock_ibkr, db):
        """If state is anything other than pending/closed, refuse. Half the
        bdb706db root cause was placing the parent even when the CAS failed —
        broker had a position the state machine wasn't tracking."""
        trade_id = await _insert_trade(db, bracket_state="open", quantity=2)
        trade = await _trade_state(db, trade_id)

        result = await controller.submit_bracket(trade, stop_price=5990.0)

        assert result is None
        mock_ibkr.place_native_bracket.assert_not_awaited()
        after = await _trade_state(db, trade_id)
        assert after["bracket_state"] == "open"


# =============================================================================
# on_entry_fill — per-bracket entry fill, trade promotes when all brackets open
# =============================================================================


class TestOnEntryFill:
    async def test_single_bracket_fill_keeps_trade_awaiting_entry(self, controller, mock_ibkr, db):
        """When one of N parents fills, that bracket → 'open'; trade stays
        at 'awaiting_entry' until the sibling fills too."""
        trade_id = await _insert_trade(db, bracket_state="pending", quantity=2)
        trade = await _trade_state(db, trade_id)
        await controller.submit_bracket(trade, stop_price=5990.0)

        brackets = await _brackets_for_trade(db, trade_id)
        b0_entry_oid = brackets[0]["entry_order_id"]
        await controller.on_entry_fill(trade_id, b0_entry_oid, fill_qty=1, fill_price=6000.0)

        after_brackets = await _brackets_for_trade(db, trade_id)
        assert after_brackets[0]["bracket_state"] == "open"
        assert after_brackets[1]["bracket_state"] == "awaiting_entry"
        after_trade = await _trade_state(db, trade_id)
        assert after_trade["bracket_state"] == "awaiting_entry"

    async def test_all_brackets_filled_promotes_trade_to_open(self, controller, mock_ibkr, db):
        """When the last bracket reaches 'open', the trade aggregates to 'open'
        on BOTH bracket_state and status. The status flip is what tells
        position_monitor / dashboard the position is real."""
        trade_id = await _insert_trade(db, bracket_state="pending", quantity=2)
        trade = await _trade_state(db, trade_id)
        await controller.submit_bracket(trade, stop_price=5990.0)

        brackets = await _brackets_for_trade(db, trade_id)
        for b in brackets:
            await controller.on_entry_fill(
                trade_id, b["entry_order_id"], fill_qty=1, fill_price=6000.0
            )

        after = await _trade_state(db, trade_id)
        assert after["bracket_state"] == "open"
        # Direct-alert rows start at status='open'; the CASE in
        # activate_pending_to_open is a no-op for them.
        assert after["status"] == "open"

    async def test_manual_pending_promotes_status_pending_to_open(self, controller, mock_ibkr, db):
        """Manual-pending entry path (status='pending' at row creation): once
        every bracket's parent fills, both bracket_state AND status must flip
        to 'open' atomically. Regression guard for the 2026-05-10 incident
        where on_entry_fill advanced bracket_state but left status='pending',
        causing position_monitor to fire false-positive mismatch alerts."""
        trade_id = await _insert_trade(
            db, bracket_state="pending", status="pending", quantity=2, limit_price=5995.0
        )
        trade = await _trade_state(db, trade_id)
        await controller.submit_bracket(trade, stop_price=5990.0, entry_limit_price=5995.0)

        brackets = await _brackets_for_trade(db, trade_id)
        for b in brackets:
            await controller.on_entry_fill(
                trade_id, b["entry_order_id"], fill_qty=1, fill_price=5995.0
            )

        after = await _trade_state(db, trade_id)
        assert after["bracket_state"] == "open"
        assert after["status"] == "open", (
            f"status={after['status']!r}, expected 'open' after all parents filled "
            "— activate_pending_to_open did not flip status atomically"
        )

    async def test_unknown_order_id_logs_and_returns(self, controller, db):
        """Fill for an order_id that doesn't belong to any bracket is a no-op
        (logs error, doesn't raise). This protects against IBKR replay or
        cross-account fills landing in the wrong handler."""
        trade_id = await _insert_trade(db, bracket_state="pending", quantity=2)
        trade = await _trade_state(db, trade_id)
        await controller.submit_bracket(trade, stop_price=5990.0)

        await controller.on_entry_fill(trade_id, "999999999", fill_qty=1, fill_price=6000.0)

        # No bracket transitions; trade stays awaiting_entry.
        after_trade = await _trade_state(db, trade_id)
        assert after_trade["bracket_state"] == "awaiting_entry"
        after_brackets = await _brackets_for_trade(db, trade_id)
        assert all(b["bracket_state"] == "awaiting_entry" for b in after_brackets)

    async def test_double_fill_cas_protection(self, controller, mock_ibkr, db):
        """A duplicate Filled event for the same bracket is a CAS no-op
        (state already advanced)."""
        trade_id = await _insert_trade(db, bracket_state="pending", quantity=2)
        trade = await _trade_state(db, trade_id)
        await controller.submit_bracket(trade, stop_price=5990.0)

        brackets = await _brackets_for_trade(db, trade_id)
        b0_oid = brackets[0]["entry_order_id"]
        await controller.on_entry_fill(trade_id, b0_oid, fill_qty=1, fill_price=6000.0)
        # Second fire — must not corrupt state.
        await controller.on_entry_fill(trade_id, b0_oid, fill_qty=1, fill_price=6000.0)

        after = await _brackets_for_trade(db, trade_id)
        assert after[0]["bracket_state"] == "open"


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
        trade_id = await _insert_trade(db, bracket_state="pending", quantity=2, limit_price=None)
        trade = await _trade_state(db, trade_id)
        await controller.submit_bracket(trade, stop_price=5990.0)

        brackets = await _brackets_for_trade(db, trade_id)
        await controller.on_entry_fill(
            trade_id, brackets[0]["entry_order_id"], fill_qty=1, fill_price=6000.0
        )

        mock_ibkr.cancel_order.assert_not_called()
        after = await _brackets_for_trade(db, trade_id)
        assert after[1]["bracket_state"] == "awaiting_entry"

    async def test_lmt_first_fill_cancels_pending_sibling(
        self, controller, mock_ibkr, db, _fast_lmt_cancel_delay
    ):
        """LMT trade, only first parent fills → second parent cancelled,
        trade promotes to open with reduced quantity."""
        trade_id = await _insert_trade(db, bracket_state="pending", quantity=2, limit_price=5995.0)
        trade = await _trade_state(db, trade_id)
        await controller.submit_bracket(trade, stop_price=5990.0, entry_limit_price=5995.0)

        brackets = await _brackets_for_trade(db, trade_id)
        sib_oid = brackets[1]["entry_order_id"]

        await controller.on_entry_fill(
            trade_id, brackets[0]["entry_order_id"], fill_qty=1, fill_price=5995.0
        )

        # Sibling parent cancel was issued.
        mock_ibkr.cancel_order.assert_awaited_once_with(int(sib_oid))

        after = await _brackets_for_trade(db, trade_id)
        assert after[0]["bracket_state"] == "open"
        assert after[1]["bracket_state"] == "cancelled"

        # Trade promotes to open and quantities shrink to actual fill count.
        after_trade = await _trade_state(db, trade_id)
        assert after_trade["bracket_state"] == "open"
        assert after_trade["initial_quantity"] == 1
        assert after_trade["remaining_quantity"] == 1

    async def test_lmt_no_cancel_when_sibling_already_open(
        self, controller, mock_ibkr, db, _fast_lmt_cancel_delay
    ):
        """Same-tick fill case (from the TWS test ``test_lmt_both_fill_normal_case``):
        when both LMT parents fill within the cancel-delay window, both
        on_entry_fill calls promote their bracket to ``open`` before either
        helper runs — by the time A's helper checks B's state, B is already
        ``open`` rather than ``awaiting_entry``. We simulate that ordering
        by promoting B in the DB before triggering A's fill handler.
        """
        trade_id = await _insert_trade(db, bracket_state="pending", quantity=2, limit_price=5995.0)
        trade = await _trade_state(db, trade_id)
        await controller.submit_bracket(trade, stop_price=5990.0, entry_limit_price=5995.0)

        brackets = await _brackets_for_trade(db, trade_id)
        # Simulate B's on_entry_fill having already CAS'd B → open before
        # A's helper checks siblings (the production same-tick case).
        await db.execute(
            "UPDATE trade_brackets SET bracket_state = 'open' WHERE id = $1",
            brackets[1]["id"],
        )

        await controller.on_entry_fill(
            trade_id, brackets[0]["entry_order_id"], fill_qty=1, fill_price=5995.0
        )

        mock_ibkr.cancel_order.assert_not_called()
        after = await _brackets_for_trade(db, trade_id)
        assert all(b["bracket_state"] == "open" for b in after)
        after_trade = await _trade_state(db, trade_id)
        assert after_trade["bracket_state"] == "open"
        assert after_trade["initial_quantity"] == 2
        assert after_trade["remaining_quantity"] == 2

    async def test_lmt_cancel_failure_leaves_sibling_alive(
        self, controller, mock_ibkr, db, _fast_lmt_cancel_delay
    ):
        """If cancel_order returns False (broker rejected, race lost, etc.)
        the sibling stays at awaiting_entry and trade quantities are not
        adjusted. The reconciler will catch any IBKR-side leftovers."""
        mock_ibkr.cancel_order = AsyncMock(return_value=False)

        trade_id = await _insert_trade(db, bracket_state="pending", quantity=2, limit_price=5995.0)
        trade = await _trade_state(db, trade_id)
        await controller.submit_bracket(trade, stop_price=5990.0, entry_limit_price=5995.0)

        brackets = await _brackets_for_trade(db, trade_id)
        await controller.on_entry_fill(
            trade_id, brackets[0]["entry_order_id"], fill_qty=1, fill_price=5995.0
        )

        after = await _brackets_for_trade(db, trade_id)
        assert after[1]["bracket_state"] == "awaiting_entry"
        after_trade = await _trade_state(db, trade_id)
        assert after_trade["initial_quantity"] == 2  # unchanged
        assert after_trade["remaining_quantity"] == 2

    async def test_lmt_cancel_exception_isolated_to_one_sibling(
        self, controller, mock_ibkr, db, _fast_lmt_cancel_delay
    ):
        """If cancel_order raises, the helper logs and continues — does not
        propagate up into the entry-fill handler."""
        mock_ibkr.cancel_order = AsyncMock(side_effect=RuntimeError("boom"))

        trade_id = await _insert_trade(db, bracket_state="pending", quantity=2, limit_price=5995.0)
        trade = await _trade_state(db, trade_id)
        await controller.submit_bracket(trade, stop_price=5990.0, entry_limit_price=5995.0)

        brackets = await _brackets_for_trade(db, trade_id)
        # Must not raise.
        await controller.on_entry_fill(
            trade_id, brackets[0]["entry_order_id"], fill_qty=1, fill_price=5995.0
        )

        after = await _brackets_for_trade(db, trade_id)
        assert after[0]["bracket_state"] == "open"
        # Sibling untouched — exception path skips the CAS to cancelled.
        assert after[1]["bracket_state"] == "awaiting_entry"


class TestPromoteWithCancelledSibling:
    async def test_trade_promotes_when_one_bracket_open_and_one_cancelled(
        self, controller, mock_ibkr, db, _fast_lmt_cancel_delay
    ):
        """The promote rule treats cancelled brackets as settled. A trade with
        one filled and one cancelled bracket aggregates to ``open``."""
        trade_id = await _insert_trade(db, bracket_state="pending", quantity=2, limit_price=5995.0)
        trade = await _trade_state(db, trade_id)
        await controller.submit_bracket(trade, stop_price=5990.0, entry_limit_price=5995.0)

        brackets = await _brackets_for_trade(db, trade_id)
        await controller.on_entry_fill(
            trade_id, brackets[0]["entry_order_id"], fill_qty=1, fill_price=5995.0
        )

        after_trade = await _trade_state(db, trade_id)
        assert after_trade["bracket_state"] == "open"


# =============================================================================
# request_modify — parallel atomic SL/TP modifies
# =============================================================================


async def _open_trade_with_brackets(controller, mock_ibkr, db) -> UUID:
    """Place + simulate full entry fill so the trade reaches bracket_state=open."""
    trade_id = await _insert_trade(db, bracket_state="pending", quantity=2)
    trade = await _trade_state(db, trade_id)
    await controller.submit_bracket(trade, stop_price=5990.0)
    brackets = await _brackets_for_trade(db, trade_id)
    for b in brackets:
        await controller.on_entry_fill(trade_id, b["entry_order_id"], fill_qty=1, fill_price=6000.0)
    return trade_id


class TestRequestModify:
    async def test_stop_price_modifies_all_live_sls_in_parallel(self, controller, mock_ibkr, db):
        """new_stop_price → modify_order on each bracket's SL with the new aux."""
        trade_id = await _open_trade_with_brackets(controller, mock_ibkr, db)
        brackets = await _brackets_for_trade(db, trade_id)
        sl_oids = sorted(int(b["stop_order_id"]) for b in brackets)

        ok = await controller.request_modify(trade_id, new_stop_price=5985.0)

        assert ok is True
        # Each bracket's SL was modified with the new aux price.
        modified_sl_oids = sorted(
            c.args[0]
            for c in mock_ibkr.modify_order.await_args_list
            if c.kwargs.get("new_aux_price") == 5985.0
        )
        assert modified_sl_oids == sl_oids

        after = await _trade_state(db, trade_id)
        assert after["bracket_state"] == "open"

    async def test_partial_modify_failure_marks_degraded(self, controller, mock_ibkr, db):
        """One bracket's modify fails → trade goes to 'degraded' for operator
        review. The other modify still succeeded; both sides are at IBKR but
        with inconsistent SL prices, which is exactly what 'degraded' is for."""
        trade_id = await _open_trade_with_brackets(controller, mock_ibkr, db)

        call_n: dict[str, int] = {"i": 0}

        async def _flaky_modify(*args: Any, **kwargs: Any) -> bool:
            call_n["i"] += 1
            return bool(call_n["i"] != 2)  # Second modify fails

        mock_ibkr.modify_order.side_effect = _flaky_modify

        ok = await controller.request_modify(trade_id, new_stop_price=5985.0)

        assert ok is False
        after = await _trade_state(db, trade_id)
        assert after["bracket_state"] == "degraded"

    async def test_modifies_tp_prices_per_bracket(self, controller, mock_ibkr, db):
        """new_tp_prices → each bracket's TP gets its own new limit price."""
        trade_id = await _open_trade_with_brackets(controller, mock_ibkr, db)
        brackets = await _brackets_for_trade(db, trade_id)
        tp_oids = [int(b["tp_order_id"]) for b in brackets]

        ok = await controller.request_modify(trade_id, new_tp_prices=[6020.0, 6030.0])

        assert ok is True
        # Each bracket's TP got the corresponding new limit. Order matters: we
        # match target_index → list index.
        per_oid_lmt: dict[int, float] = {}
        for c in mock_ibkr.modify_order.await_args_list:
            if "new_limit_price" in c.kwargs and c.args[0] in tp_oids:
                per_oid_lmt[c.args[0]] = c.kwargs["new_limit_price"]
        assert per_oid_lmt[tp_oids[0]] == 6020.0
        assert per_oid_lmt[tp_oids[1]] == 6030.0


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
        tp_oids = {int(b["tp_order_id"]) for b in brackets}
        sl_oids = {int(b["stop_order_id"]) for b in brackets}

        ok = await controller.request_close(trade)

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
        assert after["bracket_state"] == "closing"

    async def test_awaiting_entry_cancels_parents_only(self, controller, mock_ibkr, db):
        """Pre-fill close: parents alive, no position. Cancel parents only,
        no MKT exit. IBKR cascades children server-side."""
        trade_id = await _insert_trade(db, bracket_state="pending", quantity=2)
        trade = await _trade_state(db, trade_id)
        await controller.submit_bracket(trade, stop_price=5990.0)
        trade = await _trade_state(db, trade_id)
        brackets = await _brackets_for_trade(db, trade_id)
        parent_oids = {int(b["entry_order_id"]) for b in brackets}

        ok = await controller.request_close(trade)

        assert ok is True
        mock_ibkr.place_market_order.assert_not_awaited()
        cancelled = {c.args[0] for c in mock_ibkr.cancel_order.await_args_list}
        assert parent_oids <= cancelled

        after = await _trade_state(db, trade_id)
        assert after["bracket_state"] == "cancelled"

    async def test_terminal_state_is_idempotent(self, controller, mock_ibkr, db):
        """Already-closed trade → no broker calls, returns True."""
        trade_id = await _insert_trade(db, bracket_state="closed", status="closed", quantity=2)
        trade = await _trade_state(db, trade_id)

        ok = await controller.request_close(trade)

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
        expected_cancel_oids = {int(b["stop_order_id"]) for b in brackets} | {
            int(b["tp_order_id"]) for b in brackets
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
        trade_id = await _insert_trade(db, bracket_state="pending", quantity=2)

        await controller.recover_on_startup()

        after = await _trade_state(db, trade_id)
        assert after["bracket_state"] == "cancelled"

    async def test_awaiting_entry_with_filled_parent_advances_via_on_entry_fill(
        self, controller, mock_ibkr, db
    ):
        """If the broker reports a parent as Filled, recovery drives that
        bracket through on_entry_fill so its state catches up."""
        trade_id = await _insert_trade(db, bracket_state="pending", quantity=2)
        trade = await _trade_state(db, trade_id)
        await controller.submit_bracket(trade, stop_price=5990.0)

        brackets_before = await _brackets_for_trade(db, trade_id)
        parent_oids = [int(b["entry_order_id"]) for b in brackets_before]

        # Mock IBKR: both parents are Filled.
        async def _status(oid: int) -> dict:
            if oid in parent_oids:
                return {"status": "Filled", "filled": 1.0, "remaining": 0.0, "avgFillPrice": 6000.0}
            return {"status": "Submitted", "filled": 0.0, "remaining": 1.0, "avgFillPrice": 0.0}

        mock_ibkr.get_order_status = AsyncMock(side_effect=_status)

        await controller.recover_on_startup()

        after_brackets = await _brackets_for_trade(db, trade_id)
        assert all(b["bracket_state"] == "open" for b in after_brackets)
        after_trade = await _trade_state(db, trade_id)
        assert after_trade["bracket_state"] == "open"
