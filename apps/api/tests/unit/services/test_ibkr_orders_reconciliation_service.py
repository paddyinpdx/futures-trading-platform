"""Unit tests for IBKROrdersReconciliationService.

Covers the three branches of the reconciler:
  - ``_refresh_broker_mirror`` overwrites ``ibkr_orders`` price
    fields with ``ib.get_open_orders()`` truth. Intent in
    ``keryx_orders`` is never touched — the R2 decision
    (2026-05-15) pins intent as unidirectional Keryx→IBKR.
  - ``_surface_stuck_pending`` pages priority-2 when a modify never
    confirms within ``PENDING_TIMEOUT_SECONDS``.
  - ``_process_error_event`` handles ``ib.errorEvent`` — order-scoped
    rejections clear pending, write to ``ibkr_errors``, and page
    priority-2 unless benign.

Tests follow the Phase 4+ paradigm:
  - real testcontainers DB, real repositories
  - real IBKROrdersReconciliationService
  - real BracketController for the modify path
  - only ``IBKRClient`` mocked at the external broker boundary
"""

from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal
from typing import Any, Optional, cast
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest

from domain.types import BrokerOpenOrderDict, TradeRow
from repositories import Repositories
from repositories.ibkr_errors import IbkrErrorRepository
from repositories.trades import TradeRepository
from services.ibkr_orders_reconciliation_service import IBKROrdersReconciliationService
from services.trading.bracket_controller import BracketController
from services.trading.trade_logger import TradeLogger, disable_skip_mode, enable_skip_mode
from tests.unit.conftest import insert_test_trade
from utils.time import now_pt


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
        INSERT INTO keryx_trades (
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
    row = await db.fetchrow("SELECT * FROM keryx_trades WHERE id = $1", trade_id)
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
        exec_repo=repos.ibkr_executions,
        keryx_orders_repo=repos.keryx_orders,
        ibkr_orders_repo=repos.ibkr_orders,
    )

    trade = await _trade_state(db, trade_id)
    assert trade is not None
    await controller.submit_bracket(cast(TradeRow, trade), stop_price=5990.0)

    legs = await db.fetch(
        """
        SELECT b.id AS bracket_id, ko.order_role, ko.ibkr_order_id
        FROM keryx_brackets b
        JOIN keryx_orders ko ON ko.bracket_id = b.id
        WHERE b.trade_id = $1
        ORDER BY b.tp_rank
        """,
        trade_id,
    )
    entry_oids = {int(r["ibkr_order_id"]) for r in legs if r["order_role"] == "entry"}
    stop_oids = {int(r["ibkr_order_id"]) for r in legs if r["order_role"] == "stop_loss"}
    tp_oids = {int(r["ibkr_order_id"]) for r in legs if r["order_role"] == "take_profit"}

    async def _status(oid: int) -> dict | None:
        oid = int(oid)
        if oid in entry_oids:
            return {"status": "Filled", "filled": 1.0, "remaining": 0.0}
        if oid in stop_oids or oid in tp_oids:
            return {"status": "Submitted", "filled": 0.0, "remaining": 1.0}
        return None

    ibkr.get_order_status = AsyncMock(side_effect=_status)

    for entry_oid in sorted(entry_oids):
        await controller.on_entry_fill(trade_id, entry_oid, fill_qty=1, fill_price=6000.0)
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
            keryx_orders_repo=repos.keryx_orders,
            ibkr_orders_repo=repos.ibkr_orders,
            ibkr_errors_repo=IbkrErrorRepository(db),
            trade_repo=repos.trades,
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
            keryx_orders_repo=repos.keryx_orders,
            ibkr_orders_repo=repos.ibkr_orders,
            ibkr_errors_repo=IbkrErrorRepository(db),
            trade_repo=repos.trades,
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
            keryx_orders_repo=repos.keryx_orders,
            ibkr_orders_repo=repos.ibkr_orders,
            ibkr_errors_repo=IbkrErrorRepository(db),
            trade_repo=repos.trades,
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
            keryx_orders_repo=repos.keryx_orders,
            ibkr_orders_repo=repos.ibkr_orders,
            ibkr_errors_repo=IbkrErrorRepository(db),
            trade_repo=repos.trades,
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
    async def test_restart_validation_noise_321_persists_without_push(self, db, monkeypatch):
        """IB Gateway's daily re-auth emits a spurious code-321 "Group name
        cannot be null" for non-FA accounts (witnessed 2026-06-11, reqId 1412).
        This path defers to classify(), so the RESTART_VALIDATION_NOISE policy
        suppresses the push here too — guards against the 058e217d drift where
        only the classifier was patched and this path kept paging."""
        ibkr = _make_minimal_ibkr()
        repos = Repositories(db)
        reconciler = IBKROrdersReconciliationService(
            ibkr_client=ibkr,
            keryx_orders_repo=repos.keryx_orders,
            ibkr_orders_repo=repos.ibkr_orders,
            ibkr_errors_repo=IbkrErrorRepository(db),
            trade_repo=repos.trades,
        )
        push = AsyncMock()
        monkeypatch.setattr("services.ibkr_orders_reconciliation_service.send_push", push)

        msg = "Error validating request.-'bh' : cause - Group name cannot be null"
        await reconciler._process_error_event(req_id=1412, error_code=321, error_string=msg)

        rows = await _read_ibkr_errors(db, ibkr_order_id=1412)
        assert len(rows) == 1
        assert rows[0]["ibkr_error_code"] == 321
        assert rows[0]["ibkr_error_message"] == msg
        push.assert_not_called()

    @pytest.mark.asyncio
    async def test_other_321_cause_still_pushes(self, db, monkeypatch):
        """A 321 whose message is NOT the group-name artifact is a genuine
        validation rejection — classify() routes it to UNKNOWN, so this path
        still fires priority-2."""
        ibkr = _make_minimal_ibkr()
        repos = Repositories(db)
        reconciler = IBKROrdersReconciliationService(
            ibkr_client=ibkr,
            keryx_orders_repo=repos.keryx_orders,
            ibkr_orders_repo=repos.ibkr_orders,
            ibkr_errors_repo=IbkrErrorRepository(db),
            trade_repo=repos.trades,
        )
        push = AsyncMock()
        monkeypatch.setattr("services.ibkr_orders_reconciliation_service.send_push", push)

        await reconciler._process_error_event(
            req_id=1413,
            error_code=321,
            error_string="Error validating request.-'xy' : cause - something real",
        )

        rows = await _read_ibkr_errors(db, ibkr_order_id=1413)
        assert len(rows) == 1
        assert rows[0]["ibkr_error_code"] == 321
        push.assert_called_once()

    @pytest.mark.asyncio
    async def test_real_rejection_persists_and_pushes(self, db, monkeypatch):
        """Code outside the benign / informational sets with an
        order-scoped req_id is a genuine rejection — persists AND fires
        priority-2 push."""
        ibkr = _make_minimal_ibkr()
        repos = Repositories(db)
        reconciler = IBKROrdersReconciliationService(
            ibkr_client=ibkr,
            keryx_orders_repo=repos.keryx_orders,
            ibkr_orders_repo=repos.ibkr_orders,
            ibkr_errors_repo=IbkrErrorRepository(db),
            trade_repo=repos.trades,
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
        ok, err = await controller.request_modify(trade_id, new_stop_price=5985.0)
        assert ok is True, f"unexpected modify error: {err!r}"

        sl_rows = await db.fetch(
            """
            SELECT id, ibkr_order_id, pending_since
            FROM keryx_orders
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
            keryx_orders_repo=repos.keryx_orders,
            ibkr_orders_repo=repos.ibkr_orders,
            ibkr_errors_repo=IbkrErrorRepository(db),
            trade_repo=repos.trades,
        )
        push = AsyncMock()
        monkeypatch.setattr("services.ibkr_orders_reconciliation_service.send_push", push)

        await reconciler._process_error_event(
            req_id=broker_oid, error_code=201, error_string="Order rejected — reason: bad price"
        )

        after = await db.fetchrow("SELECT pending_since FROM keryx_orders WHERE id = $1", leg_id)
        assert after is not None
        assert after["pending_since"] is None, (
            "rejected order must clear pending_since on its bound leg — "
            "otherwise the stuck-pending poller pages the operator forever"
        )

        rows = await _read_ibkr_errors(db, ibkr_order_id=broker_oid)
        assert len(rows) == 1
        assert rows[0]["keryx_orders_id"] == leg_id
        push.assert_called_once()

    @pytest.mark.asyncio
    async def test_push_failure_does_not_lose_audit_row(self, db, monkeypatch):
        """send_push can fail (Pushover outage, transient network).
        Audit row must still land; exception must not propagate."""
        ibkr = _make_minimal_ibkr()
        repos = Repositories(db)
        reconciler = IBKROrdersReconciliationService(
            ibkr_client=ibkr,
            keryx_orders_repo=repos.keryx_orders,
            ibkr_orders_repo=repos.ibkr_orders,
            ibkr_errors_repo=IbkrErrorRepository(db),
            trade_repo=repos.trades,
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
        UPDATE keryx_orders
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
            keryx_orders_repo=repos.keryx_orders,
            ibkr_orders_repo=repos.ibkr_orders,
            ibkr_errors_repo=IbkrErrorRepository(db),
            trade_repo=repos.trades,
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
        ok, err = await controller.request_modify(trade_id, new_stop_price=5985.0)
        assert ok is True, f"unexpected modify error: {err!r}"
        await _backdate_pending_since(db, trade_id)

        sl_rows = await db.fetch(
            "SELECT id FROM keryx_orders WHERE trade_id = $1 AND order_role = 'stop_loss'",
            trade_id,
        )
        stuck_ids = {row["id"] for row in sl_rows}
        assert len(stuck_ids) == 2, "expected two stuck SL legs (one per bracket)"

        repos = Repositories(db)
        reconciler = IBKROrdersReconciliationService(
            ibkr_client=ibkr,
            keryx_orders_repo=repos.keryx_orders,
            ibkr_orders_repo=repos.ibkr_orders,
            ibkr_errors_repo=IbkrErrorRepository(db),
            trade_repo=repos.trades,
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
            keryx_orders_repo=repos.keryx_orders,
            ibkr_orders_repo=repos.ibkr_orders,
            ibkr_errors_repo=IbkrErrorRepository(db),
            trade_repo=repos.trades,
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
            keryx_orders_repo=repos.keryx_orders,
            ibkr_orders_repo=repos.ibkr_orders,
            ibkr_errors_repo=IbkrErrorRepository(db),
            trade_repo=repos.trades,
        )
        push = AsyncMock()
        monkeypatch.setattr("services.ibkr_orders_reconciliation_service.send_push", push)

        await reconciler._surface_stuck_pending()
        assert len(reconciler._stuck_pending_pushed) == 2

        await db.execute(
            "UPDATE keryx_orders SET pending_since = NULL "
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
            keryx_orders_repo=repos.keryx_orders,
            ibkr_orders_repo=repos.ibkr_orders,
            ibkr_errors_repo=IbkrErrorRepository(db),
            trade_repo=repos.trades,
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


async def _seed_mirror_for_oid(
    db,
    *,
    ibkr_order_id: int,
    aux_price: Optional[float] = None,
    limit_price: Optional[float] = None,
    order_type: str = "STP",
    status: str = "Submitted",
    keryx_trade_id: Optional[UUID] = None,
) -> None:
    """Insert a ibkr_orders row keyed by ibkr_order_id.

    The reconciler refreshes broker prices on rows it can match by
    ibkr_order_id. Tests seed the mirror directly so they don't depend on
    the IBKREventService event-handler path, which has its own
    coverage.
    """
    await db.execute(
        """
        INSERT INTO ibkr_orders (
            ibkr_perm_id, ibkr_order_id, keryx_trade_id, ticker, contract_ticker,
            action, order_type, quantity, limit_price, aux_price,
            tif, status, filled_qty, remaining_qty,
            submitted_at, last_status_at
        ) VALUES (
            $1, $2, $3, 'MES', 'MESM6',
            'SELL', $4, 1, $5, $6,
            'GTC', $7, 0, 1,
            NOW(), NOW()
        )
        """,
        ibkr_order_id * 100000 + 1,  # unique perm_id derived from order_id
        ibkr_order_id,
        keryx_trade_id,
        order_type,
        limit_price,
        aux_price,
        status,
    )


class TestRefreshBrokerMirrorEndToEnd:
    """``_refresh_broker_mirror`` overwrites ``ibkr_orders`` price
    fields with ``ib.get_open_orders()`` truth.

    The reconciler is the safety net for missed openOrder events on the
    IBKR→Keryx path. ``keryx_orders`` (Keryx intent) is **never**
    touched here — intent flows unidirectionally Keryx→IBKR. The tests
    pin:
      - SL leg drift updates ``aux_price`` on the mirror
      - TP leg drift updates ``limit_price`` on the mirror
      - Intent in ``keryx_orders`` stays untouched in all cases
      - Identical prices skip the UPDATE (cheap no-op short-circuit)
      - Terminal mirror rows are filtered out by the candidates query
      - Mismatched broker orderIds (mirror has it, broker doesn't) skip
        silently — no exception, no spurious write
    """

    @pytest.mark.asyncio
    async def test_aux_price_refreshed_when_broker_disagrees(self, db):
        """Mirror has aux=5990 cached; broker reports 5985 → mirror
        becomes 5985. Intent (5990) is untouched."""
        ibkr = _make_ibkr_for_modify()
        trade_id, _controller = await _open_trade_with_brackets(db, ibkr)

        sl_legs = await db.fetch(
            "SELECT ibkr_order_id, intended_price FROM keryx_orders "
            "WHERE trade_id = $1 AND order_role = 'stop_loss'",
            trade_id,
        )
        for r in sl_legs:
            await _seed_mirror_for_oid(
                db,
                ibkr_order_id=int(r["ibkr_order_id"]),
                aux_price=5990.0,
                order_type="STP",
                keryx_trade_id=trade_id,
            )

        broker_orders = [
            _broker_open_order_for(int(r["ibkr_order_id"]), aux_price=5985.0) for r in sl_legs
        ]
        ibkr.get_open_orders = AsyncMock(return_value=broker_orders)

        repos = Repositories(db)
        reconciler = IBKROrdersReconciliationService(
            ibkr_client=ibkr,
            keryx_orders_repo=repos.keryx_orders,
            ibkr_orders_repo=repos.ibkr_orders,
            ibkr_errors_repo=IbkrErrorRepository(db),
            trade_repo=repos.trades,
        )

        refreshed = await reconciler._refresh_broker_mirror()

        assert refreshed == 2
        mirror_after = await db.fetch(
            "SELECT aux_price FROM ibkr_orders WHERE ibkr_order_id = ANY($1::bigint[])",
            [int(r["ibkr_order_id"]) for r in sl_legs],
        )
        assert all(float(r["aux_price"]) == 5985.0 for r in mirror_after)

        intent_after = await db.fetch(
            "SELECT intended_price FROM keryx_orders "
            "WHERE trade_id = $1 AND order_role = 'stop_loss'",
            trade_id,
        )
        assert all(float(r["intended_price"]) == 5990.0 for r in intent_after), (
            "Intent must be untouched — unidirectional Keryx→IBKR invariant"
        )

    @pytest.mark.asyncio
    async def test_limit_price_refreshed_on_tp_leg(self, db):
        """TP legs are LMT; broker carries limit_price, not aux. Mirror
        update goes through the same code path with different fields."""
        ibkr = _make_ibkr_for_modify()
        trade_id, _controller = await _open_trade_with_brackets(db, ibkr)

        tp_legs = await db.fetch(
            "SELECT ibkr_order_id, intended_price FROM keryx_orders "
            "WHERE trade_id = $1 AND order_role = 'take_profit' ORDER BY intended_price",
            trade_id,
        )
        for r in tp_legs:
            await _seed_mirror_for_oid(
                db,
                ibkr_order_id=int(r["ibkr_order_id"]),
                limit_price=float(r["intended_price"]),
                order_type="LMT",
                keryx_trade_id=trade_id,
            )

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
            keryx_orders_repo=repos.keryx_orders,
            ibkr_orders_repo=repos.ibkr_orders,
            ibkr_errors_repo=IbkrErrorRepository(db),
            trade_repo=repos.trades,
        )

        refreshed = await reconciler._refresh_broker_mirror()
        assert refreshed == 2

        mirror_after = await db.fetch(
            "SELECT limit_price FROM ibkr_orders "
            "WHERE ibkr_order_id = ANY($1::bigint[]) ORDER BY limit_price",
            [int(r["ibkr_order_id"]) for r in tp_legs],
        )
        assert float(mirror_after[0]["limit_price"]) == 6006.0
        assert float(mirror_after[1]["limit_price"]) == 6011.0

    @pytest.mark.asyncio
    async def test_identical_prices_skip_update(self, db):
        """Broker price equals the cached mirror → no UPDATE. Reconciler
        runs every 30s; constant work on an idle book would burn the pool."""
        ibkr = _make_ibkr_for_modify()
        trade_id, _controller = await _open_trade_with_brackets(db, ibkr)

        sl_legs = await db.fetch(
            "SELECT ibkr_order_id FROM keryx_orders "
            "WHERE trade_id = $1 AND order_role = 'stop_loss'",
            trade_id,
        )
        for r in sl_legs:
            await _seed_mirror_for_oid(
                db,
                ibkr_order_id=int(r["ibkr_order_id"]),
                aux_price=5990.0,
                order_type="STP",
                keryx_trade_id=trade_id,
            )

        broker_orders = [
            _broker_open_order_for(int(r["ibkr_order_id"]), aux_price=5990.0) for r in sl_legs
        ]
        ibkr.get_open_orders = AsyncMock(return_value=broker_orders)

        repos = Repositories(db)
        reconciler = IBKROrdersReconciliationService(
            ibkr_client=ibkr,
            keryx_orders_repo=repos.keryx_orders,
            ibkr_orders_repo=repos.ibkr_orders,
            ibkr_errors_repo=IbkrErrorRepository(db),
            trade_repo=repos.trades,
        )

        refreshed = await reconciler._refresh_broker_mirror()
        assert refreshed == 0

    @pytest.mark.asyncio
    async def test_broker_has_no_matching_order_skipped(self, db):
        """Mirror row exists but broker no longer reports it (filled or
        cancelled between candidates query and get_open_orders) → skip
        silently. Routine bracket cascades would crash the tick otherwise."""
        ibkr = _make_ibkr_for_modify()
        trade_id, _controller = await _open_trade_with_brackets(db, ibkr)

        sl_legs = await db.fetch(
            "SELECT ibkr_order_id FROM keryx_orders "
            "WHERE trade_id = $1 AND order_role = 'stop_loss'",
            trade_id,
        )
        for r in sl_legs:
            await _seed_mirror_for_oid(
                db,
                ibkr_order_id=int(r["ibkr_order_id"]),
                aux_price=5990.0,
                order_type="STP",
                keryx_trade_id=trade_id,
            )

        ibkr.get_open_orders = AsyncMock(
            return_value=[_broker_open_order_for(99999, aux_price=5985.0)]
        )

        repos = Repositories(db)
        reconciler = IBKROrdersReconciliationService(
            ibkr_client=ibkr,
            keryx_orders_repo=repos.keryx_orders,
            ibkr_orders_repo=repos.ibkr_orders,
            ibkr_errors_repo=IbkrErrorRepository(db),
            trade_repo=repos.trades,
        )

        refreshed = await reconciler._refresh_broker_mirror()
        assert refreshed == 0

    @pytest.mark.asyncio
    async def test_terminal_mirror_rows_not_refreshed(self, db):
        """Mirror rows in terminal status (Cancelled, Filled, etc.) are
        excluded from refresh candidates — they're historical truth, not
        live state. A stale broker hit on a terminal row would scribble
        over the original fill price."""
        ibkr = _make_ibkr_for_modify()
        await _seed_mirror_for_oid(
            db,
            ibkr_order_id=8888,
            aux_price=5990.0,
            order_type="STP",
            status="Filled",
        )

        ibkr.get_open_orders = AsyncMock(
            return_value=[_broker_open_order_for(8888, aux_price=5985.0)]
        )

        repos = Repositories(db)
        reconciler = IBKROrdersReconciliationService(
            ibkr_client=ibkr,
            keryx_orders_repo=repos.keryx_orders,
            ibkr_orders_repo=repos.ibkr_orders,
            ibkr_errors_repo=IbkrErrorRepository(db),
            trade_repo=repos.trades,
        )

        refreshed = await reconciler._refresh_broker_mirror()
        assert refreshed == 0
        row = await db.fetchrow("SELECT aux_price FROM ibkr_orders WHERE ibkr_order_id = 8888")
        assert float(row["aux_price"]) == 5990.0, "terminal row must not be touched"


class TestSyncOnce:
    """``sync_once`` is the 30s poll-loop entry point. It short-circuits
    on disconnect and otherwise returns the sum of actions taken by the
    two subroutines (stuck-pending pushes + broker-mirror refresh).
    Tests here pin the orchestration contract without re-testing the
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
            keryx_orders_repo=repos.keryx_orders,
            ibkr_orders_repo=repos.ibkr_orders,
            ibkr_errors_repo=IbkrErrorRepository(db),
            trade_repo=repos.trades,
        )

        surface = AsyncMock(return_value=5)
        refresh = AsyncMock(return_value=7)
        monkeypatch.setattr(reconciler, "_surface_stuck_pending", surface)
        monkeypatch.setattr(reconciler, "_refresh_broker_mirror", refresh)

        actions = await reconciler.sync_once()

        assert actions == 0
        surface.assert_not_called()
        refresh.assert_not_called()

    @pytest.mark.asyncio
    async def test_returns_sum_of_stuck_pending_and_mirror_refresh(self, db, monkeypatch):
        """Connected client → both subroutines run; sync_once returns
        their sum. Stuck-pending runs first because a stuck modify is an
        operator-actionable alarm; mirror refresh is silent housekeeping."""
        ibkr = _make_minimal_ibkr()
        repos = Repositories(db)
        reconciler = IBKROrdersReconciliationService(
            ibkr_client=ibkr,
            keryx_orders_repo=repos.keryx_orders,
            ibkr_orders_repo=repos.ibkr_orders,
            ibkr_errors_repo=IbkrErrorRepository(db),
            trade_repo=repos.trades,
        )

        call_order: list[str] = []

        async def _surface() -> int:
            call_order.append("surface")
            return 3

        async def _refresh() -> int:
            call_order.append("refresh")
            return 4

        monkeypatch.setattr(reconciler, "_surface_stuck_pending", _surface)
        monkeypatch.setattr(reconciler, "_refresh_broker_mirror", _refresh)

        actions = await reconciler.sync_once()

        assert actions == 7
        assert call_order == ["surface", "refresh"]


class TestIntentUnidirectionalInvariant:
    """The unidirectional-intent invariant (R2 decision, 2026-05-15): the
    reconciler never writes ``keryx_orders.intended_price``. Even
    when the broker reports a different price for a leg with a stale
    cached mirror, only the mirror gets overwritten — intent reflects
    the last Keryx-issued modify, full stop.

    Previously, the reconciler's drift correction wrote broker prices
    back to intent, which masked the ``transmit=False`` bug for weeks
    (trade 884fc701) by silently overwriting Keryx's intent with the
    broker's outdated cache."""

    @pytest.mark.asyncio
    async def test_broker_disagreement_never_writes_intent(self, db):
        """Intent=NEW_SL after a Keryx-side modify; broker still reports
        OLD_SL (e.g., modify race or missed event). The reconciler
        refreshes the MIRROR aux_price to OLD_SL but leaves intent at
        NEW_SL — the operator's modify is preserved as the canonical
        Keryx-side fact."""
        ibkr = _make_ibkr_for_modify()
        trade_id, _controller = await _open_trade_with_brackets(db, ibkr)

        OLD_SL = 5990.0
        NEW_SL = 5985.0

        sl_legs = await db.fetch(
            "SELECT id, ibkr_order_id FROM keryx_orders "
            "WHERE trade_id = $1 AND order_role = 'stop_loss'",
            trade_id,
        )
        await db.execute(
            "UPDATE keryx_orders SET intended_price = $2 "
            "WHERE trade_id = $1 AND order_role = 'stop_loss'",
            trade_id,
            NEW_SL,
        )
        for r in sl_legs:
            await _seed_mirror_for_oid(
                db,
                ibkr_order_id=int(r["ibkr_order_id"]),
                aux_price=NEW_SL,
                order_type="STP",
                keryx_trade_id=trade_id,
            )

        broker_orders = [
            _broker_open_order_for(int(r["ibkr_order_id"]), aux_price=OLD_SL) for r in sl_legs
        ]
        ibkr.get_open_orders = AsyncMock(return_value=broker_orders)

        repos = Repositories(db)
        reconciler = IBKROrdersReconciliationService(
            ibkr_client=ibkr,
            keryx_orders_repo=repos.keryx_orders,
            ibkr_orders_repo=repos.ibkr_orders,
            ibkr_errors_repo=IbkrErrorRepository(db),
            trade_repo=repos.trades,
        )

        await reconciler._refresh_broker_mirror()

        intent_after = await db.fetch(
            "SELECT intended_price FROM keryx_orders "
            "WHERE trade_id = $1 AND order_role = 'stop_loss'",
            trade_id,
        )
        assert all(float(r["intended_price"]) == NEW_SL for r in intent_after), (
            f"Intent must stay at NEW_SL ({NEW_SL}); reconciler wrote broker "
            "truth back to intent — that violates the unidirectional invariant."
        )


# ---------------------------------------------------------------------------
# Partial bracket-entry rejection → phantom quantity (incident a2ecf700)
# ---------------------------------------------------------------------------


async def _place_brackets_only(db, ibkr) -> tuple[UUID, list[dict]]:
    """Place a 2-bracket trade (status='pending') WITHOUT filling any entry.

    Mirrors the live shape where IBKR has accepted both bracket parents but
    neither has filled yet. Returns (trade_id, legs) where legs is one dict per
    keryx_orders row: {bracket_id, order_role, ibkr_order_id}.
    """
    trade_id = await _insert_trade(db)
    repos = Repositories(db)
    controller = BracketController(
        ibkr,
        TradeRepository(db),
        TradeLogger(repos),
        exec_repo=repos.ibkr_executions,
        keryx_orders_repo=repos.keryx_orders,
        ibkr_orders_repo=repos.ibkr_orders,
    )
    trade = await _trade_state(db, trade_id)
    assert trade is not None
    await controller.submit_bracket(cast(TradeRow, trade), stop_price=5990.0)

    rows = await db.fetch(
        """
        SELECT b.id AS bracket_id, ko.order_role, ko.ibkr_order_id
        FROM keryx_brackets b
        JOIN keryx_orders ko ON ko.bracket_id = b.id
        WHERE b.trade_id = $1
        ORDER BY b.tp_rank, ko.order_role
        """,
        trade_id,
    )
    return trade_id, [dict(r) for r in rows]


def _entry_oid(legs: list[dict], *, bracket_index: int) -> int:
    """The entry-leg ibkr_order_id for the Nth distinct bracket (0-based)."""
    bracket_ids = sorted({r["bracket_id"] for r in legs}, key=str)
    target_bracket = bracket_ids[bracket_index]
    for r in legs:
        if r["bracket_id"] == target_bracket and r["order_role"] == "entry":
            return int(r["ibkr_order_id"])
    raise AssertionError(f"no entry leg for bracket index {bracket_index}")


class TestRejectedEntryAbandonment:
    """A 201 (margin) rejection on ONE bracket of a multi-bracket trade must
    drop that bracket's quantity — else the trade carries a phantom contract
    that never opened at IBKR (the a2ecf700 ghost)."""

    @pytest.mark.asyncio
    async def test_rejected_entry_drops_trade_quantity(self, db, monkeypatch):
        ibkr = _make_ibkr_for_modify()
        repos = Repositories(db)
        reconciler = IBKROrdersReconciliationService(
            ibkr_client=ibkr,
            keryx_orders_repo=repos.keryx_orders,
            ibkr_orders_repo=repos.ibkr_orders,
            ibkr_errors_repo=IbkrErrorRepository(db),
            trade_repo=repos.trades,
        )
        monkeypatch.setattr("services.ibkr_orders_reconciliation_service.send_push", AsyncMock())
        trade_id, legs = await _place_brackets_only(db, ibkr)
        rejected_oid = _entry_oid(legs, bracket_index=1)

        await reconciler._process_error_event(
            req_id=rejected_oid,
            error_code=201,
            error_string="insufficient margin",
        )

        trade = await _trade_state(db, trade_id)
        assert trade["initial_quantity"] == 1
        assert trade["remaining_quantity"] == 1
        abandoned = await db.fetchval(
            "SELECT entry_abandoned_at FROM keryx_brackets b "
            "JOIN keryx_orders ko ON ko.bracket_id = b.id "
            "WHERE ko.ibkr_order_id = $1",
            rejected_oid,
        )
        assert abandoned is not None

    @pytest.mark.asyncio
    async def test_rejection_is_idempotent(self, db, monkeypatch):
        """A re-fired 201 (or the racing first-fill-wins cancel) must not
        double-decrement — the per-bracket CAS makes the drop exactly-once."""
        ibkr = _make_ibkr_for_modify()
        repos = Repositories(db)
        reconciler = IBKROrdersReconciliationService(
            ibkr_client=ibkr,
            keryx_orders_repo=repos.keryx_orders,
            ibkr_orders_repo=repos.ibkr_orders,
            ibkr_errors_repo=IbkrErrorRepository(db),
            trade_repo=repos.trades,
        )
        monkeypatch.setattr("services.ibkr_orders_reconciliation_service.send_push", AsyncMock())
        trade_id, legs = await _place_brackets_only(db, ibkr)
        rejected_oid = _entry_oid(legs, bracket_index=1)

        for _ in range(3):
            await reconciler._process_error_event(
                req_id=rejected_oid, error_code=201, error_string="insufficient margin"
            )

        trade = await _trade_state(db, trade_id)
        assert trade["initial_quantity"] == 1
        assert trade["remaining_quantity"] == 1

    @pytest.mark.asyncio
    async def test_non_entry_rejection_does_not_drop_quantity(self, db, monkeypatch):
        """A rejection bound to a stop_loss / take_profit leg is not an entry
        and must never resize the trade."""
        ibkr = _make_ibkr_for_modify()
        repos = Repositories(db)
        reconciler = IBKROrdersReconciliationService(
            ibkr_client=ibkr,
            keryx_orders_repo=repos.keryx_orders,
            ibkr_orders_repo=repos.ibkr_orders,
            ibkr_errors_repo=IbkrErrorRepository(db),
            trade_repo=repos.trades,
        )
        monkeypatch.setattr("services.ibkr_orders_reconciliation_service.send_push", AsyncMock())
        trade_id, legs = await _place_brackets_only(db, ibkr)
        stop_oid = next(int(r["ibkr_order_id"]) for r in legs if r["order_role"] == "stop_loss")

        await reconciler._process_error_event(
            req_id=stop_oid, error_code=201, error_string="some stop rejection"
        )

        trade = await _trade_state(db, trade_id)
        assert trade["initial_quantity"] == 2
        assert trade["remaining_quantity"] == 2

    @pytest.mark.asyncio
    async def test_one_rejected_one_filled_opens_at_real_quantity(self, db, monkeypatch):
        """The a2ecf700 shape end-to-end: of a 2-bracket trade, IBKR rejects
        one entry (201 margin) and fills the other. The trade must promote to
        'open' at quantity 1 — no phantom long carried from the rejected leg."""
        ibkr = _make_ibkr_for_modify()
        repos = Repositories(db)
        reconciler = IBKROrdersReconciliationService(
            ibkr_client=ibkr,
            keryx_orders_repo=repos.keryx_orders,
            ibkr_orders_repo=repos.ibkr_orders,
            ibkr_errors_repo=IbkrErrorRepository(db),
            trade_repo=repos.trades,
        )
        monkeypatch.setattr("services.ibkr_orders_reconciliation_service.send_push", AsyncMock())
        trade_id, legs = await _place_brackets_only(db, ibkr)

        bracket_ids = sorted({r["bracket_id"] for r in legs}, key=str)
        filled_bracket, rejected_bracket = bracket_ids[0], bracket_ids[1]
        filled_entry = _entry_oid(legs, bracket_index=0)
        rejected_entry = _entry_oid(legs, bracket_index=1)

        status_by_oid: dict[int, dict] = {}
        for r in legs:
            oid = int(r["ibkr_order_id"])
            if r["bracket_id"] == filled_bracket:
                status_by_oid[oid] = (
                    {"status": "Filled", "filled": 1.0, "remaining": 0.0}
                    if r["order_role"] == "entry"
                    else {"status": "Submitted", "filled": 0.0, "remaining": 1.0}
                )
            else:
                status_by_oid[oid] = (
                    {"status": "Inactive", "filled": 0.0, "remaining": 1.0}
                    if r["order_role"] == "entry"
                    else {"status": "Cancelled", "filled": 0.0, "remaining": 0.0}
                )

        async def _status(oid):
            return status_by_oid.get(int(oid))

        ibkr.get_order_status = AsyncMock(side_effect=_status)

        # 1) Broker rejects the second bracket's entry.
        await reconciler._process_error_event(
            req_id=rejected_entry, error_code=201, error_string="insufficient margin"
        )
        # 2) The first bracket's entry fills → trade promotes.
        controller = BracketController(
            ibkr,
            TradeRepository(db),
            TradeLogger(repos),
            exec_repo=repos.ibkr_executions,
            keryx_orders_repo=repos.keryx_orders,
            ibkr_orders_repo=repos.ibkr_orders,
        )
        await controller.on_entry_fill(trade_id, filled_entry, fill_qty=1, fill_price=6000.0)

        trade = await _trade_state(db, trade_id)
        assert trade["status"] == "open"
        assert trade["initial_quantity"] == 1
        assert trade["remaining_quantity"] == 1
        rejected_abandoned = await db.fetchval(
            "SELECT entry_abandoned_at FROM keryx_brackets WHERE id = $1", rejected_bracket
        )
        assert rejected_abandoned is not None


class TestSurfaceStalePendingOrders:
    """``_surface_stale_pending_orders`` pages priority-2 once for a live LMT
    resting at IBKR for >8h without filling — a forgotten entry. Scope is
    status='pending' WITH a bound entry order id; pending_approval (no broker
    order) is excluded by the query. Dedup by trade_id keeps it to one page."""

    def _reconciler(self, db) -> IBKROrdersReconciliationService:
        repos = Repositories(db)
        return IBKROrdersReconciliationService(
            ibkr_client=_make_minimal_ibkr(),
            keryx_orders_repo=repos.keryx_orders,
            ibkr_orders_repo=repos.ibkr_orders,
            ibkr_errors_repo=IbkrErrorRepository(db),
            trade_repo=repos.trades,
        )

    @pytest.mark.asyncio
    async def test_stale_lmt_pages_priority_two_and_dedupes(self, db, monkeypatch):
        trade_id = await insert_test_trade(
            db,
            status="pending",
            opened_at=now_pt() - timedelta(hours=9),
            limit_price=6000.0,
            ibkr_entry_order_id=777001,
        )
        reconciler = self._reconciler(db)
        push = AsyncMock()
        monkeypatch.setattr("services.ibkr_orders_reconciliation_service.send_push", push)

        pushed = await reconciler._surface_stale_pending_orders()

        assert pushed == 1
        assert push.await_count == 1
        assert push.await_args.kwargs["priority"] == 2
        assert reconciler._stale_pending_pushed == {UUID(trade_id)}

    @pytest.mark.asyncio
    async def test_second_poll_does_not_repage(self, db, monkeypatch):
        await insert_test_trade(
            db,
            status="pending",
            opened_at=now_pt() - timedelta(hours=9),
            limit_price=6000.0,
            ibkr_entry_order_id=777002,
        )
        reconciler = self._reconciler(db)
        monkeypatch.setattr("services.ibkr_orders_reconciliation_service.send_push", AsyncMock())

        first = await reconciler._surface_stale_pending_orders()
        second = await reconciler._surface_stale_pending_orders()

        assert (first, second) == (1, 0)

    @pytest.mark.asyncio
    async def test_recent_pending_not_paged(self, db, monkeypatch):
        """A pending LMT younger than 8h is not surfaced."""
        await insert_test_trade(
            db,
            status="pending",
            opened_at=now_pt() - timedelta(hours=2),
            limit_price=6000.0,
            ibkr_entry_order_id=777003,
        )
        reconciler = self._reconciler(db)
        push = AsyncMock()
        monkeypatch.setattr("services.ibkr_orders_reconciliation_service.send_push", push)

        assert await reconciler._surface_stale_pending_orders() == 0
        push.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_entry_order_not_paged(self, db, monkeypatch):
        """A pending row with no bound entry order id isn't resting at IBKR —
        nothing to forget, so it must not page."""
        await insert_test_trade(
            db,
            status="pending",
            opened_at=now_pt() - timedelta(hours=9),
        )
        reconciler = self._reconciler(db)
        push = AsyncMock()
        monkeypatch.setattr("services.ibkr_orders_reconciliation_service.send_push", push)

        assert await reconciler._surface_stale_pending_orders() == 0
        push.assert_not_called()
