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
    """Build a get_open_orders entry simulating IBKR's still-stale SL price."""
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


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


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
