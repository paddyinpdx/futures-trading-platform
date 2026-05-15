"""Unit tests for IBKROrdersReconciliationService.

This file fills the coverage gap noted in the Phase 1-3 plan (no existing
tests). The visible failure-mode of Bug 13.1 surfaces here: when
``_apply_drift_corrections`` runs after an optimistic ``clear_pending``,
the broker's still-stale price gets written back to the Keryx intent row
and the operator's edit is silently reverted.

Tests follow the Phase 4+ paradigm:
  - real testcontainers DB, real TradeOrderKeryxRepository
  - real IBKROrdersReconciliationService
  - real BracketController for the modify path (T2.4)
  - only ``IBKRClient`` mocked at the external broker boundary
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest

from constants.ibkr import DRIFT_TOLERANCE
from domain.types import BrokerOpenOrderDict, TradeRow
from repositories import Repositories
from repositories.ibkr_errors import IbkrErrorRepository
from repositories.trades import TradeRepository
from services.ibkr_orders_reconciliation_service import IBKROrdersReconciliationService
from services.trading.bracket_controller import BracketController
from services.trading.trade_logger import TradeLogger, disable_skip_mode, enable_skip_mode


@pytest.fixture(autouse=True)
def _skip_trade_logs():
    """TradeLogRepository.insert needs a pool; unit tests use a connection."""
    enable_skip_mode()
    yield
    disable_skip_mode()


# ---------------------------------------------------------------------------
# Mock IBKR client (external boundary)
# ---------------------------------------------------------------------------


def _make_ibkr_for_modify() -> MagicMock:
    """IBKR mock wired for an open-trade-with-brackets flow + a modify pass."""
    ibkr = MagicMock()
    ibkr.is_connected = MagicMock(return_value=True)
    ibkr.find_orders_by_ref = AsyncMock(return_value=[])
    ibkr.cancel_order = AsyncMock(return_value=True)
    ibkr.modify_order = AsyncMock(return_value=True)
    # set_error_event_callback is invoked by the reconciler constructor.
    ibkr.set_error_event_callback = MagicMock()

    counter = {"n": 1000}

    async def _place(**kwargs: Any) -> dict[str, Any]:
        n = counter["n"]
        counter["n"] += 10
        return {
            "ok": True,
            "ibkr_entry_order_id": n,
            "ibkr_stop_order_id": n + 1,
            "ibkr_tp_order_id": n + 2,
            "error": None,
        }

    ibkr.place_native_bracket = AsyncMock(side_effect=_place)
    return ibkr


# ---------------------------------------------------------------------------
# DB helpers (mirror the in-house bracket controller test helpers)
# ---------------------------------------------------------------------------


async def _insert_trade(db) -> UUID:
    targets = [
        {
            "level": "tp1",
            "points": 5.0,
            "level_price": 6005.0,
            "quantity": 1,
            "status": "pending",
        },
        {
            "level": "tp2",
            "points": 10.0,
            "level_price": 6010.0,
            "quantity": 1,
            "status": "pending",
        },
    ]
    exit_settings = json.dumps({"stop_loss": {"price": 5990.0}, "targets": targets})

    trade_id = uuid4()
    await db.execute(
        """
        INSERT INTO trades (
            id, ticker, direction, entry_price, trading_account, status,
            remaining_quantity, initial_quantity,
            opened_at, exit_settings
        ) VALUES (
            $1, $2, $3, $4, $5, 'pending', $6, $6,
            NOW(), $7::jsonb
        )
        """,
        trade_id,
        "MES",
        "long",
        Decimal("6000.0"),
        "Test",
        2,
        exit_settings,
    )
    return trade_id


async def _trade_state(db, trade_id: UUID) -> dict | None:
    row = await db.fetchrow("SELECT * FROM trades WHERE id = $1", trade_id)
    return dict(row) if row else None


async def _open_trade_with_brackets(db, ibkr) -> tuple[UUID, BracketController]:
    """Place + simulate full entry fill so the trade reaches status='open'.

    Returns (trade_id, controller) so the caller can issue modifies.
    """
    trade_id = await _insert_trade(db)
    trade_repo = TradeRepository(db)
    repos = Repositories(db)
    logger = TradeLogger(repos)
    controller = BracketController(
        ibkr,
        trade_repo,
        logger,
        exec_repo=repos.trade_executions_ibkr,
        keryx_orders_repo=repos.trade_orders_keryx,
    )

    trade = await _trade_state(db, trade_id)
    assert trade is not None
    await controller.submit_bracket(cast(TradeRow, trade), stop_price=5990.0)

    brackets = await db.fetch(
        "SELECT * FROM trade_brackets WHERE trade_id = $1 ORDER BY tp_rank", trade_id
    )
    entry_oids = {int(b["ibkr_entry_order_id"]) for b in brackets}
    stop_oids = {int(b["ibkr_stop_order_id"]) for b in brackets}
    tp_oids = {int(b["ibkr_tp_order_id"]) for b in brackets}

    async def _status(oid: int) -> dict | None:
        oid = int(oid)
        if oid in entry_oids:
            return {"status": "Filled", "filled": 1.0, "remaining": 0.0}
        if oid in stop_oids or oid in tp_oids:
            return {"status": "Submitted", "filled": 0.0, "remaining": 1.0}
        return None

    ibkr.get_order_status = AsyncMock(side_effect=_status)

    for b in brackets:
        await controller.on_entry_fill(
            trade_id, b["ibkr_entry_order_id"], fill_qty=1, fill_price=6000.0
        )
    return trade_id, controller


def _broker_open_order_for(
    ibkr_oid: int,
    *,
    aux_price: float,
    action: str = "SELL",
) -> BrokerOpenOrderDict:
    """STP get_open_orders entry — SL leg shape (broker price in aux_price)."""
    return {
        "order_id": int(ibkr_oid),
        "client_id": 1,
        "status": "Submitted",
        "action": action,
        "quantity": 1.0,
        "ticker": "MES",
        "contract_ticker": "MESM6",
        "order_type": "STP",
        "limit_price": None,
        "aux_price": float(aux_price),
    }


def _broker_open_order_for_tp(
    ibkr_oid: int,
    *,
    limit_price: float,
    action: str = "SELL",
) -> BrokerOpenOrderDict:
    """LMT get_open_orders entry — TP leg shape (broker price in limit_price)."""
    return {
        "order_id": int(ibkr_oid),
        "client_id": 1,
        "status": "Submitted",
        "action": action,
        "quantity": 1.0,
        "ticker": "MES",
        "contract_ticker": "MESM6",
        "order_type": "LMT",
        "limit_price": float(limit_price),
        "aux_price": None,
    }


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def _make_minimal_ibkr() -> MagicMock:
    """IBKR mock for errorEvent tests that don't exercise the modify flow.

    Only the boundary methods the reconciler hits during ``_process_error_event``
    construction need stubs: ``set_error_event_callback`` is called in
    ``IBKROrdersReconciliationService.__init__``. No order placement needed.
    """
    ibkr = MagicMock()
    ibkr.is_connected = MagicMock(return_value=True)
    ibkr.set_error_event_callback = MagicMock()
    return ibkr


async def _read_ibkr_errors(db, *, ibkr_order_id: int | None = None) -> list[dict]:
    """Read every ibkr_errors row written for a given orderId (or all rows)."""
    if ibkr_order_id is not None:
        rows = await db.fetch(
            "SELECT * FROM ibkr_errors WHERE ibkr_order_id = $1 ORDER BY occurred_at",
            ibkr_order_id,
        )
    else:
        rows = await db.fetch("SELECT * FROM ibkr_errors ORDER BY occurred_at")
    return [dict(r) for r in rows]


class TestProcessErrorEventBranches:
    """``_process_error_event`` is the only consumer of ``ib.errorEvent``.

    Each test pins one branch of the handler's policy decision tree:
      - session-scoped events (req_id <= 0) and informational codes
        (>= 2000) return silently, no DB write, no push.
      - Order-scoped events persist to ``ibkr_errors``.
      - Benign lifecycle codes (202) and any message prefixed
        ``Warning:`` persist but suppress the priority-2 push (the
        operator's phone alarm).
      - Real rejections persist AND push. When the rejected order has a
        pending modify in flight, the corresponding leg's
        ``pending_since`` is cleared.
      - Push delivery failure is swallowed; the audit row still lands.

    The handler is the central pinch point for IBKR-side broker noise vs
    Keryx-side bug surfaces — every recent push misclassification
    (code 202 spam, 399 warnings firing as rejections) was in this code.
    """

    @pytest.mark.asyncio
    async def test_session_scoped_event_skips_db_and_push(self, db, monkeypatch):
        """req_id <= 0 means session-scoped (connectivity, market-data) —
        handler returns before any persistence or paging."""
        ibkr = _make_minimal_ibkr()
        repos = Repositories(db)
        reconciler = IBKROrdersReconciliationService(
            ibkr_client=ibkr,
            keryx_orders_repo=repos.trade_orders_keryx,
            ibkr_errors_repo=IbkrErrorRepository(db),
        )

        push = AsyncMock()
        monkeypatch.setattr("services.ibkr_orders_reconciliation_service.send_push", push)

        await reconciler._process_error_event(
            req_id=-1, error_code=1100, error_string="Connectivity lost"
        )

        assert await _read_ibkr_errors(db) == []
        push.assert_not_called()

    @pytest.mark.asyncio
    async def test_informational_code_skips_db_and_push(self, db, monkeypatch):
        """error_code >= 2000 is the heartbeat / farm-status range —
        bursts at multiple events/sec; persisting them would burn the
        DB pool. Handler short-circuits before persistence."""
        ibkr = _make_minimal_ibkr()
        repos = Repositories(db)
        reconciler = IBKROrdersReconciliationService(
            ibkr_client=ibkr,
            keryx_orders_repo=repos.trade_orders_keryx,
            ibkr_errors_repo=IbkrErrorRepository(db),
        )
        push = AsyncMock()
        monkeypatch.setattr("services.ibkr_orders_reconciliation_service.send_push", push)

        await reconciler._process_error_event(
            req_id=42, error_code=2158, error_string="Sec-def data farm connection is OK"
        )

        assert await _read_ibkr_errors(db) == []
        push.assert_not_called()

    @pytest.mark.asyncio
    async def test_benign_lifecycle_code_persists_without_push(self, db, monkeypatch):
        """Code 202 (Order Canceled - reason: ...) fires on every routine
        bracket-cascade cancel, every operator cancel via TWS, every
        session-end cleanup. Persist for audit, suppress the push."""
        ibkr = _make_minimal_ibkr()
        repos = Repositories(db)
        reconciler = IBKROrdersReconciliationService(
            ibkr_client=ibkr,
            keryx_orders_repo=repos.trade_orders_keryx,
            ibkr_errors_repo=IbkrErrorRepository(db),
        )
        push = AsyncMock()
        monkeypatch.setattr("services.ibkr_orders_reconciliation_service.send_push", push)

        await reconciler._process_error_event(
            req_id=12345, error_code=202, error_string="Order Canceled - reason: bracket cascade"
        )

        rows = await _read_ibkr_errors(db, ibkr_order_id=12345)
        assert len(rows) == 1
        assert rows[0]["ibkr_error_code"] == 202
        push.assert_not_called()

    @pytest.mark.asyncio
    async def test_warning_prefixed_message_persists_without_push(self, db, monkeypatch):
        """IBKR code 399 (Order Message) and similar advisory notices
        carry a ``Warning:`` prefix in the message body. They're not
        rejections — IBKR auto-adjusted routing/venue/order attributes.
        Audit row only; push suppressed."""
        ibkr = _make_minimal_ibkr()
        repos = Repositories(db)
        reconciler = IBKROrdersReconciliationService(
            ibkr_client=ibkr,
            keryx_orders_repo=repos.trade_orders_keryx,
            ibkr_errors_repo=IbkrErrorRepository(db),
        )
        push = AsyncMock()
        monkeypatch.setattr("services.ibkr_orders_reconciliation_service.send_push", push)

        msg = "Order Message: Warning: Your order was repriced to avoid crossing..."
        await reconciler._process_error_event(req_id=12346, error_code=399, error_string=msg)

        rows = await _read_ibkr_errors(db, ibkr_order_id=12346)
        assert len(rows) == 1
        assert rows[0]["ibkr_error_code"] == 399
        assert rows[0]["ibkr_error_message"] == msg
        push.assert_not_called()

    @pytest.mark.asyncio
    async def test_real_rejection_persists_and_pushes(self, db, monkeypatch):
        """Code outside the benign / informational sets with an
        order-scoped req_id is a genuine rejection — persists AND fires
        priority-2 push."""
        ibkr = _make_minimal_ibkr()
        repos = Repositories(db)
        reconciler = IBKROrdersReconciliationService(
            ibkr_client=ibkr,
            keryx_orders_repo=repos.trade_orders_keryx,
            ibkr_errors_repo=IbkrErrorRepository(db),
        )
        push = AsyncMock()
        monkeypatch.setattr("services.ibkr_orders_reconciliation_service.send_push", push)

        await reconciler._process_error_event(
            req_id=12347, error_code=201, error_string="Order rejected — reason: invalid contract"
        )

        rows = await _read_ibkr_errors(db, ibkr_order_id=12347)
        assert len(rows) == 1
        assert rows[0]["ibkr_error_code"] == 201

        push.assert_called_once()
        kwargs = push.await_args.kwargs
        assert kwargs["priority"] == 2

    @pytest.mark.asyncio
    async def test_rejection_with_matching_pending_leg_clears_pending(self, db, monkeypatch):
        """When the rejected order matches a Keryx-intent row whose
        pending_since is set (modify in flight at IBKR), the handler
        must clear the pending flag — otherwise the stuck-pending
        poller surfaces the leg forever even though IBKR already
        rejected the modify."""
        ibkr = _make_ibkr_for_modify()
        trade_id, controller = await _open_trade_with_brackets(db, ibkr)
        ok = await controller.request_modify(trade_id, new_stop_price=5985.0)
        assert ok is True

        sl_rows = await db.fetch(
            """
            SELECT id, ibkr_order_id, pending_since
            FROM trade_orders_keryx
            WHERE trade_id = $1 AND order_role = 'stop_loss'
            """,
            trade_id,
        )
        assert sl_rows, "request_modify should have written a pending SL intent row"
        assert all(r["pending_since"] is not None for r in sl_rows)
        target = sl_rows[0]
        leg_id: UUID = target["id"]
        broker_oid: int = int(target["ibkr_order_id"])

        repos = Repositories(db)
        reconciler = IBKROrdersReconciliationService(
            ibkr_client=ibkr,
            keryx_orders_repo=repos.trade_orders_keryx,
            ibkr_errors_repo=IbkrErrorRepository(db),
        )
        push = AsyncMock()
        monkeypatch.setattr("services.ibkr_orders_reconciliation_service.send_push", push)

        await reconciler._process_error_event(
            req_id=broker_oid, error_code=201, error_string="Order rejected — reason: bad price"
        )

        after = await db.fetchrow(
            "SELECT pending_since FROM trade_orders_keryx WHERE id = $1", leg_id
        )
        assert after is not None
        assert after["pending_since"] is None, (
            "rejected order must clear pending_since on its bound leg — "
            "otherwise the stuck-pending poller pages the operator forever"
        )

        rows = await _read_ibkr_errors(db, ibkr_order_id=broker_oid)
        assert len(rows) == 1
        assert rows[0]["trade_orders_keryx_id"] == leg_id
        push.assert_called_once()

    @pytest.mark.asyncio
    async def test_push_failure_does_not_lose_audit_row(self, db, monkeypatch):
        """send_push can fail (Pushover outage, transient network).
        Audit row must still land; exception must not propagate."""
        ibkr = _make_minimal_ibkr()
        repos = Repositories(db)
        reconciler = IBKROrdersReconciliationService(
            ibkr_client=ibkr,
            keryx_orders_repo=repos.trade_orders_keryx,
            ibkr_errors_repo=IbkrErrorRepository(db),
        )

        async def _raise(**_kwargs):
            raise RuntimeError("Pushover unreachable")

        push = AsyncMock(side_effect=_raise)
        monkeypatch.setattr("services.ibkr_orders_reconciliation_service.send_push", push)

        await reconciler._process_error_event(
            req_id=12348, error_code=201, error_string="Order rejected"
        )

        rows = await _read_ibkr_errors(db, ibkr_order_id=12348)
        assert len(rows) == 1
        push.assert_called_once()


async def _backdate_pending_since(db, trade_id: UUID, *, seconds: int = 60) -> None:
    """Age every pending_since on this trade's legs past the threshold.

    PENDING_TIMEOUT_SECONDS = 30; we backdate by 60 so the legs reliably
    pass the `pending_since < NOW() - INTERVAL` predicate.
    """
    await db.execute(
        """
        UPDATE trade_orders_keryx
        SET pending_since = NOW() - make_interval(secs => $2)
        WHERE trade_id = $1 AND pending_since IS NOT NULL
        """,
        trade_id,
        seconds,
    )


class TestSurfaceStuckPending:
    """``_surface_stuck_pending`` polls every 30s for legs whose pending
    modify hasn't confirmed. Each new stuck leg gets a priority-2 push;
    in-process dedupe via ``_stuck_pending_pushed`` keeps the alarm from
    re-firing on every tick. When a leg clears (confirm or rejection),
    the dedupe entry is pruned so a future re-stuck of the SAME leg id
    fires the push again.

    The dedupe is in-process today — a process restart loses it and the
    same stuck legs page again. Phase 1 Step B will replace this set
    with the DB-backed ``recent_push_for_dedupe_key`` query; tests here
    pin the current contract so the migration target is clear.
    """

    @pytest.mark.asyncio
    async def test_no_stuck_legs_no_push(self, db, monkeypatch):
        """Empty pending set → handler returns 0, no push, dedupe untouched."""
        ibkr = _make_minimal_ibkr()
        repos = Repositories(db)
        reconciler = IBKROrdersReconciliationService(
            ibkr_client=ibkr,
            keryx_orders_repo=repos.trade_orders_keryx,
            ibkr_errors_repo=IbkrErrorRepository(db),
        )
        push = AsyncMock()
        monkeypatch.setattr("services.ibkr_orders_reconciliation_service.send_push", push)

        pushed = await reconciler._surface_stuck_pending()

        assert pushed == 0
        push.assert_not_called()
        assert reconciler._stuck_pending_pushed == set()

    @pytest.mark.asyncio
    async def test_stuck_leg_pushes_priority_two_and_adds_dedupe(self, db, monkeypatch):
        """Leg older than PENDING_TIMEOUT_SECONDS → priority-2 push fires,
        leg id added to ``_stuck_pending_pushed``."""
        ibkr = _make_ibkr_for_modify()
        trade_id, controller = await _open_trade_with_brackets(db, ibkr)
        ok = await controller.request_modify(trade_id, new_stop_price=5985.0)
        assert ok is True
        await _backdate_pending_since(db, trade_id)

        sl_rows = await db.fetch(
            "SELECT id FROM trade_orders_keryx WHERE trade_id = $1 AND order_role = 'stop_loss'",
            trade_id,
        )
        stuck_ids = {row["id"] for row in sl_rows}
        assert len(stuck_ids) == 2, "expected two stuck SL legs (one per bracket)"

        repos = Repositories(db)
        reconciler = IBKROrdersReconciliationService(
            ibkr_client=ibkr,
            keryx_orders_repo=repos.trade_orders_keryx,
            ibkr_errors_repo=IbkrErrorRepository(db),
        )
        push = AsyncMock()
        monkeypatch.setattr("services.ibkr_orders_reconciliation_service.send_push", push)

        pushed = await reconciler._surface_stuck_pending()

        assert pushed == 2
        assert push.await_count == 2
        for call in push.await_args_list:
            assert call.kwargs["priority"] == 2
        assert reconciler._stuck_pending_pushed == stuck_ids

    @pytest.mark.asyncio
    async def test_second_poll_skips_already_pushed_leg(self, db, monkeypatch):
        """Dedup guard: re-polling within the dedupe window must NOT
        re-fire push. The leg is still stuck, but ``_stuck_pending_pushed``
        already has its id."""
        ibkr = _make_ibkr_for_modify()
        trade_id, controller = await _open_trade_with_brackets(db, ibkr)
        await controller.request_modify(trade_id, new_stop_price=5985.0)
        await _backdate_pending_since(db, trade_id)

        repos = Repositories(db)
        reconciler = IBKROrdersReconciliationService(
            ibkr_client=ibkr,
            keryx_orders_repo=repos.trade_orders_keryx,
            ibkr_errors_repo=IbkrErrorRepository(db),
        )
        push = AsyncMock()
        monkeypatch.setattr("services.ibkr_orders_reconciliation_service.send_push", push)

        first = await reconciler._surface_stuck_pending()
        second = await reconciler._surface_stuck_pending()

        assert first == 2
        assert second == 0
        assert push.await_count == 2, "second poll must not re-fire push on already-pushed legs"

    @pytest.mark.asyncio
    async def test_cleared_leg_pruned_from_dedupe_set(self, db, monkeypatch):
        """When a leg clears pending (confirm or rejection), the next
        poll's intersect must remove its id from ``_stuck_pending_pushed``
        so a future re-stuck of the same leg id fires push again."""
        ibkr = _make_ibkr_for_modify()
        trade_id, controller = await _open_trade_with_brackets(db, ibkr)
        await controller.request_modify(trade_id, new_stop_price=5985.0)
        await _backdate_pending_since(db, trade_id)

        repos = Repositories(db)
        reconciler = IBKROrdersReconciliationService(
            ibkr_client=ibkr,
            keryx_orders_repo=repos.trade_orders_keryx,
            ibkr_errors_repo=IbkrErrorRepository(db),
        )
        push = AsyncMock()
        monkeypatch.setattr("services.ibkr_orders_reconciliation_service.send_push", push)

        await reconciler._surface_stuck_pending()
        assert len(reconciler._stuck_pending_pushed) == 2

        await db.execute(
            "UPDATE trade_orders_keryx SET pending_since = NULL "
            "WHERE trade_id = $1 AND order_role = 'stop_loss'",
            trade_id,
        )

        await reconciler._surface_stuck_pending()

        assert reconciler._stuck_pending_pushed == set(), (
            "after legs clear pending, the dedupe set must be pruned so a "
            "future re-stuck pages the operator again"
        )

    @pytest.mark.asyncio
    async def test_push_failure_keeps_leg_outside_dedupe_for_retry(self, db, monkeypatch):
        """``send_push`` failure is swallowed but the leg id is NOT added
        to dedupe — next poll retries the push. Otherwise a Pushover
        outage during the first stuck-window silently drops the alarm
        forever."""
        ibkr = _make_ibkr_for_modify()
        trade_id, controller = await _open_trade_with_brackets(db, ibkr)
        await controller.request_modify(trade_id, new_stop_price=5985.0)
        await _backdate_pending_since(db, trade_id)

        repos = Repositories(db)
        reconciler = IBKROrdersReconciliationService(
            ibkr_client=ibkr,
            keryx_orders_repo=repos.trade_orders_keryx,
            ibkr_errors_repo=IbkrErrorRepository(db),
        )

        async def _raise(**_kwargs):
            raise RuntimeError("pushover unreachable")

        push = AsyncMock(side_effect=_raise)
        monkeypatch.setattr("services.ibkr_orders_reconciliation_service.send_push", push)

        pushed = await reconciler._surface_stuck_pending()

        assert pushed == 0
        assert push.await_count == 2, "both legs attempted; both failed at send_push"
        assert reconciler._stuck_pending_pushed == set(), (
            "send_push failure must NOT mark the leg as pushed — otherwise "
            "a transient Pushover outage permanently silences the alarm"
        )


class TestApplyDriftCorrectionsEndToEnd:
    """``_apply_drift_corrections`` is the IBKR→Keryx price authority pass.

    Non-pending legs whose broker price disagrees with Keryx-side
    ``intended_price`` get rewritten to broker truth. These tests cover
    the realistic end-to-end loop:
      - SL leg drift uses ``aux_price`` (STP order field)
      - TP leg drift uses ``limit_price`` (LMT order field)
      - Differences within ``DRIFT_TOLERANCE`` are no-ops (avoids
        ping-ponging on float rounding noise)
      - Legs whose broker order has disappeared (filled / cancelled
        between the candidate query and the open-orders query) skip
        silently — no exception, no spurious write
      - A pending leg next to a non-pending leg on the same trade
        proves the pending guard is per-leg, not whole-trade
    """

    @pytest.mark.asyncio
    async def test_drift_on_sl_leg_writes_broker_price_back_to_intent(self, db):
        """Intent 5990 vs broker 5985 (drift > DRIFT_TOLERANCE) →
        ``update_intent`` writes 5985 to both SL legs."""
        ibkr = _make_ibkr_for_modify()
        trade_id, _controller = await _open_trade_with_brackets(db, ibkr)

        sl_legs = await db.fetch(
            "SELECT id, intended_price, ibkr_order_id "
            "FROM trade_orders_keryx WHERE trade_id = $1 AND order_role = 'stop_loss'",
            trade_id,
        )
        assert len(sl_legs) == 2
        assert all(float(r["intended_price"]) == 5990.0 for r in sl_legs)

        broker_orders = [
            _broker_open_order_for(int(r["ibkr_order_id"]), aux_price=5985.0) for r in sl_legs
        ]
        ibkr.get_open_orders = AsyncMock(return_value=broker_orders)

        repos = Repositories(db)
        reconciler = IBKROrdersReconciliationService(
            ibkr_client=ibkr,
            keryx_orders_repo=repos.trade_orders_keryx,
            ibkr_errors_repo=IbkrErrorRepository(db),
        )

        corrections = await reconciler._apply_drift_corrections()

        assert corrections == 2
        after = await db.fetch(
            "SELECT intended_price FROM trade_orders_keryx "
            "WHERE trade_id = $1 AND order_role = 'stop_loss'",
            trade_id,
        )
        assert all(float(r["intended_price"]) == 5985.0 for r in after)

    @pytest.mark.asyncio
    async def test_drift_on_tp_leg_uses_limit_price_field(self, db):
        """TP legs are LMT orders — broker price lives in ``limit_price``,
        not ``aux_price``. This pins the role→field dispatch in
        ``_broker_price_for_role``."""
        ibkr = _make_ibkr_for_modify()
        trade_id, _controller = await _open_trade_with_brackets(db, ibkr)

        tp_legs = await db.fetch(
            "SELECT id, intended_price, ibkr_order_id "
            "FROM trade_orders_keryx WHERE trade_id = $1 AND order_role = 'take_profit' "
            "ORDER BY intended_price",
            trade_id,
        )
        assert len(tp_legs) == 2
        broker_orders = [
            _broker_open_order_for_tp(
                int(r["ibkr_order_id"]), limit_price=float(r["intended_price"]) + 1.0
            )
            for r in tp_legs
        ]
        ibkr.get_open_orders = AsyncMock(return_value=broker_orders)

        repos = Repositories(db)
        reconciler = IBKROrdersReconciliationService(
            ibkr_client=ibkr,
            keryx_orders_repo=repos.trade_orders_keryx,
            ibkr_errors_repo=IbkrErrorRepository(db),
        )

        corrections = await reconciler._apply_drift_corrections()
        assert corrections == 2

        after = await db.fetch(
            "SELECT intended_price FROM trade_orders_keryx "
            "WHERE trade_id = $1 AND order_role = 'take_profit' ORDER BY intended_price",
            trade_id,
        )
        assert float(after[0]["intended_price"]) == 6006.0
        assert float(after[1]["intended_price"]) == 6011.0

    @pytest.mark.asyncio
    async def test_within_tolerance_no_correction(self, db):
        """Diff ≤ DRIFT_TOLERANCE is float-rounding noise and must not
        trigger a write — otherwise the reconciler would ping-pong on
        identical-looking prices forever."""
        ibkr = _make_ibkr_for_modify()
        trade_id, _controller = await _open_trade_with_brackets(db, ibkr)

        sl_legs = await db.fetch(
            "SELECT id, intended_price, ibkr_order_id "
            "FROM trade_orders_keryx WHERE trade_id = $1 AND order_role = 'stop_loss'",
            trade_id,
        )
        broker_orders = [
            _broker_open_order_for(
                int(r["ibkr_order_id"]), aux_price=5990.0 + DRIFT_TOLERANCE * 0.6
            )
            for r in sl_legs
        ]
        ibkr.get_open_orders = AsyncMock(return_value=broker_orders)

        repos = Repositories(db)
        reconciler = IBKROrdersReconciliationService(
            ibkr_client=ibkr,
            keryx_orders_repo=repos.trade_orders_keryx,
            ibkr_errors_repo=IbkrErrorRepository(db),
        )

        corrections = await reconciler._apply_drift_corrections()
        assert corrections == 0
        after = await db.fetch(
            "SELECT intended_price FROM trade_orders_keryx "
            "WHERE trade_id = $1 AND order_role = 'stop_loss'",
            trade_id,
        )
        assert all(float(r["intended_price"]) == 5990.0 for r in after)

    @pytest.mark.asyncio
    async def test_leg_missing_from_broker_skipped_silently(self, db):
        """If the broker no longer reports a leg (filled or cancelled
        between ``get_drift_candidates`` and ``get_open_orders``), the
        loop must continue, not raise. Otherwise a routine TP-fill
        cancelling its SL sibling would crash the next reconciler tick."""
        ibkr = _make_ibkr_for_modify()
        trade_id, _controller = await _open_trade_with_brackets(db, ibkr)

        ibkr.get_open_orders = AsyncMock(
            return_value=[_broker_open_order_for(99999, aux_price=5985.0)]
        )

        repos = Repositories(db)
        reconciler = IBKROrdersReconciliationService(
            ibkr_client=ibkr,
            keryx_orders_repo=repos.trade_orders_keryx,
            ibkr_errors_repo=IbkrErrorRepository(db),
        )

        corrections = await reconciler._apply_drift_corrections()
        assert corrections == 0
        after = await db.fetch(
            "SELECT intended_price FROM trade_orders_keryx "
            "WHERE trade_id = $1 AND order_role IN ('stop_loss', 'take_profit')",
            trade_id,
        )
        assert all(float(r["intended_price"]) in (5990.0, 6005.0, 6010.0) for r in after)

    @pytest.mark.asyncio
    async def test_pending_leg_alongside_clean_leg_corrects_only_clean(self, db):
        """Pending guard is per-leg via ``get_drift_candidates`` SQL filter,
        not whole-trade. A trade with one pending SL and one non-pending
        TP must correct the TP and leave the SL alone."""
        ibkr = _make_ibkr_for_modify()
        trade_id, _controller = await _open_trade_with_brackets(db, ibkr)

        sl_legs = await db.fetch(
            "SELECT id, ibkr_order_id FROM trade_orders_keryx "
            "WHERE trade_id = $1 AND order_role = 'stop_loss'",
            trade_id,
        )
        await db.execute(
            "UPDATE trade_orders_keryx SET pending_since = NOW() "
            "WHERE trade_id = $1 AND order_role = 'stop_loss'",
            trade_id,
        )

        tp_legs = await db.fetch(
            "SELECT id, intended_price, ibkr_order_id FROM trade_orders_keryx "
            "WHERE trade_id = $1 AND order_role = 'take_profit'",
            trade_id,
        )
        broker_orders: list[BrokerOpenOrderDict] = [
            _broker_open_order_for(int(r["ibkr_order_id"]), aux_price=5985.0) for r in sl_legs
        ] + [
            _broker_open_order_for_tp(
                int(r["ibkr_order_id"]), limit_price=float(r["intended_price"]) + 2.0
            )
            for r in tp_legs
        ]
        ibkr.get_open_orders = AsyncMock(return_value=broker_orders)

        repos = Repositories(db)
        reconciler = IBKROrdersReconciliationService(
            ibkr_client=ibkr,
            keryx_orders_repo=repos.trade_orders_keryx,
            ibkr_errors_repo=IbkrErrorRepository(db),
        )

        corrections = await reconciler._apply_drift_corrections()
        assert corrections == 2, "TPs should correct; SLs must be skipped (pending)"

        sl_after = await db.fetch(
            "SELECT intended_price FROM trade_orders_keryx "
            "WHERE trade_id = $1 AND order_role = 'stop_loss'",
            trade_id,
        )
        assert all(float(r["intended_price"]) == 5990.0 for r in sl_after), (
            "pending SL legs must retain their original intent"
        )
        tp_after = await db.fetch(
            "SELECT intended_price FROM trade_orders_keryx "
            "WHERE trade_id = $1 AND order_role = 'take_profit' ORDER BY intended_price",
            trade_id,
        )
        assert float(tp_after[0]["intended_price"]) == 6007.0
        assert float(tp_after[1]["intended_price"]) == 6012.0


class TestSyncOnce:
    """``sync_once`` is the 30s poll-loop entry point. It short-circuits
    on disconnect and otherwise returns the sum of actions taken by the
    two subroutines (stuck-pending pushes + drift corrections). Tests
    here pin the orchestration contract without re-testing the
    subroutines' internals."""

    @pytest.mark.asyncio
    async def test_disconnected_client_returns_zero_without_db_work(self, db, monkeypatch):
        """Disconnected IBKR client → return 0 immediately. Do NOT call
        either subroutine — both would hit the DB pool needlessly and
        the broker mirror would be stale anyway."""
        ibkr = _make_minimal_ibkr()
        ibkr.is_connected = MagicMock(return_value=False)

        repos = Repositories(db)
        reconciler = IBKROrdersReconciliationService(
            ibkr_client=ibkr,
            keryx_orders_repo=repos.trade_orders_keryx,
            ibkr_errors_repo=IbkrErrorRepository(db),
        )

        surface = AsyncMock(return_value=5)
        drift = AsyncMock(return_value=7)
        monkeypatch.setattr(reconciler, "_surface_stuck_pending", surface)
        monkeypatch.setattr(reconciler, "_apply_drift_corrections", drift)

        actions = await reconciler.sync_once()

        assert actions == 0
        surface.assert_not_called()
        drift.assert_not_called()

    @pytest.mark.asyncio
    async def test_returns_sum_of_stuck_pending_and_drift_actions(self, db, monkeypatch):
        """Connected client → both subroutines run; sync_once returns
        their sum. Stuck-pending runs first because a stuck modify is an
        operator-actionable alarm; drift correction is silent housekeeping."""
        ibkr = _make_minimal_ibkr()
        repos = Repositories(db)
        reconciler = IBKROrdersReconciliationService(
            ibkr_client=ibkr,
            keryx_orders_repo=repos.trade_orders_keryx,
            ibkr_errors_repo=IbkrErrorRepository(db),
        )

        call_order: list[str] = []

        async def _surface() -> int:
            call_order.append("surface")
            return 3

        async def _drift() -> int:
            call_order.append("drift")
            return 4

        monkeypatch.setattr(reconciler, "_surface_stuck_pending", _surface)
        monkeypatch.setattr(reconciler, "_apply_drift_corrections", _drift)

        actions = await reconciler.sync_once()

        assert actions == 7
        assert call_order == ["surface", "drift"]


class TestApplyDriftCorrectionsWithPending:
    """T2.4 (Bug 13.1): reconciler must skip pending legs, not revert them."""

    @pytest.mark.asyncio
    async def test_modify_then_reconciler_tick_does_not_revert_intent(self, db):
        """End-to-end Bug 13.1 guard: open trade, modify SL, run one
        reconciler pass while IBKR still reports the OLD price. Intent
        must stay at NEW because pending_since blocks the drift correction.

        Today this fails: BracketController._perform_modify optimistically
        clears pending_since after modify_order returns True. The reconciler
        then sees no pending flag, queries IBKR (mocked to return OLD), and
        rewrites intent NEW → OLD.

        The fix (B1) removes that optimistic clear. pending_since stays set
        until a confirming orderStatus event lands (B2). The reconciler's
        ``get_drift_candidates`` excludes pending legs, so the broker's
        still-stale price is ignored on this tick.
        """
        ibkr = _make_ibkr_for_modify()
        trade_id, controller = await _open_trade_with_brackets(db, ibkr)

        OLD_SL = 5990.0
        NEW_SL = 5985.0

        ok = await controller.request_modify(trade_id, new_stop_price=NEW_SL)
        assert ok is True

        sl_intents = await db.fetch(
            """
            SELECT id, intended_price, pending_since, ibkr_order_id
            FROM trade_orders_keryx
            WHERE trade_id = $1 AND order_role = 'stop_loss'
            """,
            trade_id,
        )
        assert len(sl_intents) == 2
        # Every SL leg should be marked pending (the controller invariant).
        assert all(row["pending_since"] is not None for row in sl_intents), (
            "BracketController._perform_modify must leave pending_since SET "
            "after the modify — without that the reconciler reverts intent."
        )

        # IBKR still reports the OLD stop price (modify in flight, not yet
        # observed broker-side). This is the exact race that produces the
        # silent revert in prod.
        broker_open_orders = [
            _broker_open_order_for(int(row["ibkr_order_id"]), aux_price=OLD_SL)
            for row in sl_intents
        ]
        ibkr.get_open_orders = AsyncMock(return_value=broker_open_orders)

        repos = Repositories(db)
        reconciler = IBKROrdersReconciliationService(
            ibkr_client=ibkr,
            keryx_orders_repo=repos.trade_orders_keryx,
            ibkr_errors_repo=IbkrErrorRepository(db),
        )

        corrections = await reconciler._apply_drift_corrections()
        assert corrections == 0, (
            f"Reconciler ran {corrections} drift corrections — pending legs "
            "must be skipped to avoid reverting the operator's modify."
        )

        sl_intents_after = await db.fetch(
            """
            SELECT intended_price, pending_since
            FROM trade_orders_keryx
            WHERE trade_id = $1 AND order_role = 'stop_loss'
            """,
            trade_id,
        )
        for row in sl_intents_after:
            assert float(row["intended_price"]) == NEW_SL, (
                f"intent must stay at NEW ({NEW_SL}); reconciler reverted to "
                f"{row['intended_price']} (broker truth) — that is the Bug 13.1 race."
            )
            assert row["pending_since"] is not None
