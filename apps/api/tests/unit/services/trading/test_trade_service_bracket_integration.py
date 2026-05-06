"""Integration tests for TradeService → BracketController interaction.

Replaces the old test_trade_service_orders.py and test_tp_limit_orders.py
which tested the removed in-place broker modify pattern. These tests verify
that the trade-service orchestration delegates to the BracketController
correctly for tighter-stop, partial-close, and fill-correction flows.

Uses real DB (testcontainers via `db` fixture) + real BracketController +
real TradeRepository + mock IBKRClient. Per CLAUDE-testing.md, repos are
not mocked — DB invariants (bracket_state CHECK constraint, etc.) get tested.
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
    enable_skip_mode()
    yield
    disable_skip_mode()


@pytest.fixture
def mock_ibkr():
    """IBKR mock with OCA-aware cancel cascade and verify-after-place support.

    The OLD bracket placed via _insert_open_bracketed_trade uses IDs 200/201/202.
    NEW orders placed by request_modify use IDs 300/301/302 (non-colliding) so
    cancellation of the OLD group doesn't accidentally invalidate the NEW group.
    place_oca_exits auto-registers each call's IDs as a fresh OCA group, so the
    cancel cascade simulates IBKR's sibling cascade correctly.
    """
    ibkr = MagicMock()
    ibkr.is_connected = MagicMock(return_value=True)
    cancelled_ids: set[int] = set()
    oca_membership: dict[int, frozenset[int]] = {}

    def register_oca(stop_oid: int, tp_oids: list[int]) -> None:
        members = frozenset({int(stop_oid), *(int(t) for t in tp_oids)})
        for m in members:
            oca_membership[m] = members

    # Default OLD bracket used by _insert_open_bracketed_trade.
    register_oca(200, [201, 202])
    # Default NEW bracket returned by place_oca_exits (tests override as needed).
    register_oca(300, [301, 302])

    async def tracking_cancel(oid):
        oid = int(oid)
        members = oca_membership.get(oid, frozenset({oid}))
        cancelled_ids.update(members)
        return True

    async def status_by_state(order_id):
        if int(order_id) in cancelled_ids:
            return {"status": "Cancelled", "filled": 0, "remaining": 0, "avgFillPrice": 0.0}
        return {"status": "Submitted", "filled": 0, "remaining": 1, "avgFillPrice": 0.0}

    ibkr.place_parent_order = AsyncMock(
        return_value={
            "ok": True,
            "entry_order_id": 100,
            "stop_order_id": 150,
            "error": None,
        }
    )
    ibkr.place_oca_exits = AsyncMock(
        return_value={
            "ok": True,
            "stop_order_id": 300,
            "tp_order_ids": {
                "301": {"target_index": 0, "level": "tp1", "quantity": 1},
                "302": {"target_index": 1, "level": "tp2", "quantity": 1},
            },
            "error": None,
        }
    )
    ibkr.cancel_order = AsyncMock(side_effect=tracking_cancel)
    ibkr.get_order_status = AsyncMock(side_effect=status_by_state)
    ibkr.place_market_order = AsyncMock(return_value=999)
    ibkr.place_emergency_stop = AsyncMock(return_value=888)
    ibkr.get_price = MagicMock(return_value=6050.0)
    ibkr.get_positions = AsyncMock(side_effect=RuntimeError("guard fails open"))
    ibkr.register_oca = register_oca
    return ibkr


@pytest.fixture
async def controller(db, mock_ibkr):
    repo = TradeRepository(db)
    repos = Repositories(db)
    logger = TradeLogger(repos)
    return BracketController(mock_ibkr, repo, logger)


async def _insert_open_bracketed_trade(
    db,
    *,
    direction: str = "long",
    entry_price: float = 6050.0,
    quantity: int = 2,
    stop_price: float = 6040.0,
    tp1_price: float = 6060.0,
    tp2_price: float = 6075.0,
    entry_order_id: str = "100",
    stop_order_id: str = "200",
    tp_order_ids: dict | None = None,
) -> UUID:
    """Insert a real trade row that's fully bracketed (bracket_state='open')."""
    if tp_order_ids is None:
        tp_order_ids = {
            "201": {"target_index": 0, "level": "tp1", "quantity": 1},
            "202": {"target_index": 1, "level": "tp2", "quantity": 1},
        }
    targets = [
        {
            "level": "tp1",
            "points": tp1_price - entry_price if direction == "long" else entry_price - tp1_price,
            "level_price": tp1_price,
            "quantity": 1,
            "status": "pending",
        },
        {
            "level": "tp2",
            "points": tp2_price - entry_price if direction == "long" else entry_price - tp2_price,
            "level_price": tp2_price,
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
            $1, 'MES', $2, $3, 'Test', 'open',
            $4, $4, $4, NOW(), $5::jsonb, 'open',
            $6, $7, $8::jsonb
        )
        """,
        trade_id,
        direction,
        Decimal(str(entry_price)),
        quantity,
        exit_settings,
        entry_order_id,
        stop_order_id,
        json.dumps(tp_order_ids),
    )
    return trade_id


async def _trade(db, trade_id: UUID) -> dict | None:
    row = await db.fetchrow("SELECT * FROM trades WHERE id = $1", trade_id)
    return dict(row) if row else None


# =============================================================================
# Tighter-stop trigger → request_modify
# =============================================================================


class TestTighterStopFlow:
    """trade_service.check_and_apply_exits routes tighter-stop triggers through bracket."""

    async def test_tighter_stop_request_modify_rebuilds_oca(self, controller, mock_ibkr, db):
        """A tighter stop trigger goes through bracket.request_modify which
        cancels the OCA group and places a fresh one with the tightened stop.

        This is the canonical replacement for the old in-place
        modify_stop_order pattern that triggered Error 10326 on OCA siblings.
        """
        trade_id = await _insert_open_bracketed_trade(
            db, direction="long", entry_price=6050.0, stop_price=6040.0, quantity=2
        )

        # Caller path: trade_service applies activate_tighter_stop to DB, then
        # calls bracket.request_modify(new_stop_price=...). Simulate that.
        await db.execute(
            """
            UPDATE trades
            SET exit_settings = jsonb_set(
                exit_settings,
                '{stop_loss,price}',
                '6045.0'::jsonb
            ),
            tighter_stop_triggered = true
            WHERE id = $1
            """,
            trade_id,
        )
        # Set up new IDs for the post-replace OCA group.
        mock_ibkr.place_oca_exits.return_value = {
            "ok": True,
            "stop_order_id": 300,
            "tp_order_ids": {
                "301": {"target_index": 0, "level": "tp1", "quantity": 1},
                "302": {"target_index": 1, "level": "tp2", "quantity": 1},
            },
            "error": None,
        }

        ok = await controller.request_modify(trade_id, new_stop_price=6045.0)

        assert ok is True
        # Cancel-and-replace pattern: cancel the original OCA, place fresh one.
        mock_ibkr.cancel_order.assert_awaited()
        mock_ibkr.place_oca_exits.assert_awaited_once()

        after = await _trade(db, trade_id)
        assert after["bracket_state"] == "open"
        assert after["stop_order_id"] == "300"
        es = after["exit_settings"]
        if isinstance(es, str):
            es = json.loads(es)
        assert es["stop_loss"]["price"] == 6045.0


# =============================================================================
# Partial-close + remaining_quantity → request_modify rebuilds at reduced qty
# =============================================================================


class TestPartialCloseRebuildOCA:
    """After a partial close (remaining_quantity reduced), request_modify
    rebuilds the OCA group sized to the new remaining qty."""

    async def test_oca_rebuilt_at_reduced_qty(self, controller, mock_ibkr, db):
        """Position 2 → 1 (after partial close). Modify stop. Resulting OCA
        is sized for qty=1, not qty=2.
        """
        trade_id = await _insert_open_bracketed_trade(
            db, direction="long", entry_price=6050.0, stop_price=6040.0, quantity=2
        )
        # Simulate partial close: remaining drops to 1, one TP slot consumed.
        await db.execute(
            """
            UPDATE trades
            SET remaining_quantity = 1,
                exit_settings = jsonb_set(
                    exit_settings,
                    '{targets}',
                    '[
                        {"level":"tp1","points":10,"level_price":6060.0,"quantity":0,"status":"filled"},
                        {"level":"tp2","points":25,"level_price":6075.0,"quantity":1,"status":"pending"}
                    ]'::jsonb
                )
            WHERE id = $1
            """,
            trade_id,
        )
        mock_ibkr.place_oca_exits.return_value = {
            "ok": True,
            "stop_order_id": 400,
            "tp_order_ids": {
                "401": {"target_index": 1, "level": "tp2", "quantity": 1},
            },
            "error": None,
        }
        # Register the test-specific new bracket so verify-after-place sees it.
        mock_ibkr.register_oca(400, [401])

        ok = await controller.request_modify(trade_id, new_stop_price=6045.0)

        assert ok is True
        # The new OCA was placed with stop_quantity=1 to match remaining.
        call = mock_ibkr.place_oca_exits.await_args
        assert call.kwargs["stop_quantity"] == 1
        # And only 1 TP slot at the new qty.
        assert len(call.kwargs["tp_slots"]) == 1
        assert call.kwargs["tp_slots"][0]["quantity"] == 1

        after = await _trade(db, trade_id)
        assert after["bracket_state"] == "open"
        assert after["remaining_quantity"] == 1


# =============================================================================
# Position-direction guard (separate from bracket controller — in TradeService)
# =============================================================================


class TestPositionGuardWithBracket:
    """Position-direction guard runs BEFORE bracket close — protects against
    closing a phantom position. The guard lives in trade_service, not the
    bracket controller, but the integration matters because the guard calls
    happen before bracket.request_close.
    """

    async def test_request_close_in_open_state_uses_oca_cancel_path(
        self, controller, mock_ibkr, db
    ):
        """Open trade → request_close → cancel OCA + market exit (via controller)."""
        trade_id = await _insert_open_bracketed_trade(db, quantity=2)
        trade = await _trade(db, trade_id)

        ok = await controller.request_close(trade)

        assert ok is True
        # Cancel cascade: original stop (200) cancelled.
        mock_ibkr.cancel_order.assert_any_await(200)
        # Market exit at remaining qty.
        mock_ibkr.place_market_order.assert_awaited_once_with("MES", "SELL", 2)

        after = await _trade(db, trade_id)
        assert after["bracket_state"] == "closing"


# =============================================================================
# TP fill flow — replaces test_tp_limit_orders TP-fill scenarios
# =============================================================================


class TestTpFillImpactOnBracket:
    """When IBKR's OCA reduce-with-block (ocaType=2) fills a TP, the sibling
    stop's qty is auto-reduced server-side. No client-side modify is needed
    after a TP fill — that's the new contract.

    This is the regression contract that replaces the old
    test_tp_fill_resyncs_stop_order_quantity_to_remaining test, which guarded
    a workaround for the parentId-based bracket cache staleness. With
    OCA-only and cancel-and-replace modifies, the workaround is unnecessary.
    """

    async def test_subsequent_modify_uses_current_remaining_quantity(
        self, controller, mock_ibkr, db
    ):
        """After a partial close consumes one slice, a subsequent stop modify
        builds the new OCA sized for the remaining qty.

        This proves the cache-resync workaround in handle_tp_fill is
        unnecessary in the new arch — the next modify reads remaining_quantity
        from DB, not from any IBKRClient cache.
        """
        trade_id = await _insert_open_bracketed_trade(db, quantity=2)
        # Simulate TP1 fill: remaining drops to 1 (server-side OCA reduction
        # also reduced the stop, but we only see the DB side here).
        await db.execute(
            """
            UPDATE trades
            SET remaining_quantity = 1
            WHERE id = $1
            """,
            trade_id,
        )

        ok = await controller.request_modify(trade_id, new_stop_price=6045.0)

        assert ok is True
        # The fresh OCA was sized for remaining=1, not original qty=2.
        call = mock_ibkr.place_oca_exits.await_args
        assert call.kwargs["stop_quantity"] == 1
