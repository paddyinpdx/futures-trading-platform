"""
Integration tests for broker order wiring in TradeService.

Uses real database (testcontainers via db_pool) with IBKRClient mocked
at the boundary. Verifies that broker operations flow through to correct
DB state changes.
"""

from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID

import pytest
import pytz

from schemas.system_config import SystemConfig
from services.trading.trade_service import TradeService


def _broker_config() -> SystemConfig:
    """SystemConfig for broker tests."""
    return SystemConfig()


def _mock_ibkr() -> MagicMock:
    """IBKRClient mock with default success responses for the bracket primitives."""
    ibkr = MagicMock()
    ibkr.is_connected = MagicMock(return_value=True)
    ibkr.place_market_order = AsyncMock(return_value=100)

    # Counter so successive native-bracket placements get unique order IDs.
    counter = {"n": 100}

    def _place_native_bracket(**kwargs):
        n = counter["n"]
        counter["n"] += 100
        return {
            "ok": True,
            "ibkr_entry_order_id": n,
            "ibkr_stop_order_id": n + 1,
            "ibkr_tp_order_id": n + 2,
            "error": None,
        }

    ibkr.place_native_bracket = AsyncMock(side_effect=_place_native_bracket)
    ibkr.modify_order = AsyncMock(return_value=True)
    ibkr.cancel_order = AsyncMock(return_value=True)
    # Lost-response status check (used by _send_market_exit before retry).
    # Default to empty list — tests that need the "first attempt landed"
    # branch override via ibkr.find_orders_by_ref = AsyncMock(return_value=[...]).
    ibkr.find_orders_by_ref = AsyncMock(return_value=[])

    # Post-migration 145: per-bracket state is derived from broker truth.
    # _setup_open_bracket uses entry orderId 100, SL 200, TP 201/202. To make
    # derive_state_for_bracket return 'open' for those brackets the mock must
    # report entry Filled + SL/TP Submitted; any other orderId (cancel cascade
    # polls, sibling cancels, etc.) is reported as Cancelled. Concrete tests
    # that need a specific status override this with set_order_status_side_effect.
    def _default_order_status(oid):
        oid = int(oid)
        if oid in (100, 110):  # entry orders
            return {"status": "Filled", "filled": 1, "remaining": 0, "avgFillPrice": 6050.0}
        if oid in (200, 210):  # stop orders
            return {"status": "Submitted", "filled": 0, "remaining": 1, "avgFillPrice": 0.0}
        if 201 <= oid <= 220:  # tp orders
            return {"status": "Submitted", "filled": 0, "remaining": 1, "avgFillPrice": 0.0}
        return {"status": "Cancelled", "filled": 0, "remaining": 0, "avgFillPrice": 0.0}

    ibkr.get_order_status = AsyncMock(side_effect=_default_order_status)
    ibkr.get_price = MagicMock(return_value=6050.0)
    # Position-direction guard now fails CLOSED on query failures (post-2026-05-08
    # naked-position fix). Default mock returns an empty list so guard explicitly
    # blocks — tests that need the guard to pass override per-case via
    # _set_guard_inventory().
    ibkr.get_positions = AsyncMock(return_value=[])
    return ibkr


def _set_guard_inventory(ibkr, ticker: str, signed_qty: int) -> None:
    """Configure get_positions so the close-side position guard passes.

    signed_qty: +N for long, -N for short (mirrors IBKR's signed quantity).
    """
    ibkr.get_positions = AsyncMock(return_value=[{"ticker": ticker, "quantity": signed_qty}])


async def _setup_open_bracket(
    db_pool,
    trade_uuid,
    *,
    ibkr_entry_order_id="100",
    ibkr_stop_order_id="200",
    ibkr_tp_order_ids=None,
):
    """Wire a real trade row up to look like a fully-bracketed open trade.

    Post-migration 145:
    - trades.bracket_state was dropped — per-bracket state is derived from
      keryx_orders + ibkr_orders via bracket_state_derivation.
      To exercise the production gating that branches on derived state,
      keryx_orders rows (one entry + one stop_loss + one take_profit
      per bracket) are inserted alongside the keryx_brackets rows.
    - keryx_brackets.bracket_state was dropped, and tp_rank is 1-based
      (CHECK tp_rank IN (1, 2)) instead of the old 0/1 target_index.
    - The IBKR orderId columns on keryx_brackets are bigint, not text.
    """
    import json as _json

    if ibkr_tp_order_ids is None:
        ibkr_tp_order_ids = {
            "201": {"tp_rank": 1, "level": "tp1", "quantity": 1},
            "202": {"tp_rank": 2, "level": "tp2", "quantity": 1},
        }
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
    await db_pool.execute(
        """
        UPDATE keryx_trades
        SET status = 'open',
            exit_settings = jsonb_set(exit_settings, '{targets}', $1::jsonb)
        WHERE id = $2
        """,
        _json.dumps(targets),
        trade_uuid,
    )
    # Mirror the trade-level setup as per-bracket rows (1-based tp_rank,
    # bigint order ids).
    entry_oid = int(ibkr_entry_order_id)
    stop_oid = int(ibkr_stop_order_id)
    for tp_oid, meta in ibkr_tp_order_ids.items():
        bracket_id = await db_pool.fetchval(
            """
            INSERT INTO keryx_brackets (trade_id, tp_rank, quantity)
            VALUES ($1, $2, 1)
            RETURNING id
            """,
            trade_uuid,
            meta["tp_rank"],
        )
        # keryx_orders intent rows so derive_bracket_state can resolve
        # the bracket's lifecycle. last_confirmed_at populated to indicate
        # we've seen broker confirmation (state derivation requires the
        # broker_orders dict lookup to find a matching status; production
        # paths inject this via IBKRClient.get_open_orders during the same
        # tick, so the helper rows are sufficient for unit-test plumbing).
        # Mirror keryx_orders into ibkr_orders in terminal state so
        # closure_ready returns True when partial_close_trade drains
        # remaining. Override via SET status='Submitted' for tests that
        # explicitly exercise the closure-pending behaviour.
        import secrets as _secrets

        for role, oid in (
            ("entry", entry_oid),
            ("stop_loss", stop_oid),
            ("take_profit", int(tp_oid)),
        ):
            order_type = "MKT" if role == "entry" else ("STP" if role == "stop_loss" else "LMT")
            await db_pool.execute(
                """
                INSERT INTO keryx_orders (
                    trade_id, bracket_id, order_role, order_type,
                    intended_price, intended_quantity, ibkr_order_id, last_confirmed_at
                ) VALUES ($1, $2, $3, $4, NULL, 1, $5, now())
                ON CONFLICT (bracket_id, order_role) DO NOTHING
                """,
                trade_uuid,
                bracket_id,
                role,
                order_type,
                oid,
            )
            mirror_status = "Cancelled" if role == "stop_loss" else "Filled"
            await db_pool.execute(
                """
                INSERT INTO ibkr_orders (
                    ibkr_perm_id, ibkr_order_id, keryx_trade_id, ticker,
                    action, order_type, quantity, status,
                    filled_qty, remaining_qty, submitted_at, last_status_at
                ) VALUES ($1, $2, $3, 'MES', 'BUY', $4, 1, $5, 0, 0, NOW(), NOW())
                ON CONFLICT (ibkr_perm_id) DO NOTHING
                """,
                _secrets.randbits(62),
                oid,
                trade_uuid,
                order_type,
                mirror_status,
            )


# =============================================================================
# close_trade() — DB state after broker-assisted close
# =============================================================================


class TestCloseTradeDBState:
    """Verify close_trade creates trade_exits record and updates trade status."""

    @pytest.mark.asyncio
    async def test_close_trade_creates_exit_record(self, db_pool, test_data):
        """close_trade() enters closing state, finalize_close() writes exit record.

        Post-migration 145: the `closing` lifecycle metadata
        (ibkr_pending_exit_reason / ibkr_closing_initiated_at / bracket_state)
        no longer lives on `trades`. Status='closing' is the on-trade
        signal; the close reason and start timestamp live on the
        keryx_orders exit-leg row (`pending_modification.reason` and
        `pending_since`).
        """
        trade_id = await test_data.create_trade(direction="long", entry_price=6050.0)
        trade_uuid = UUID(trade_id)

        await _setup_open_bracket(db_pool, trade_uuid, ibkr_stop_order_id="101")

        ibkr = _mock_ibkr()
        _set_guard_inventory(ibkr, "MES", +1)  # long qty=1
        svc = TradeService(db_pool, _broker_config(), ibkr_client=ibkr, ibkr_mode="live")

        # Phase 1: close_trade enters closing state (deferred close for IBKR)
        result = await svc.close_trade(trade_uuid, 6060.0, "take_profit")

        assert result is not None
        assert result["status"] == "closing"

        # Verify trade is in closing state in DB
        row = await db_pool.fetchrow("SELECT * FROM keryx_trades WHERE id = $1", trade_uuid)
        assert row["status"] == "closing"

        # Cancel each native bracket's children + a single combined market exit.
        # The chokepoint tags each market order with a stable orderRef for the
        # lost-response retry path; the test asserts the positional args and
        # ignores the per-call orderRef.
        ibkr.cancel_order.assert_any_await(101)
        ibkr.place_market_order.assert_called_once()
        call = ibkr.place_market_order.await_args
        assert call.args == ("MES", "SELL", 1)
        assert call.kwargs.get("order_ref", "").startswith("keryx-close-")

        # Phase 2: finalize_close completes the trade (simulates IBKR fill confirmation)
        closed = await svc.finalize_close(trade_uuid, 6060.0)
        assert closed is not None

        row = await db_pool.fetchrow("SELECT * FROM keryx_trades WHERE id = $1", trade_uuid)
        assert row["status"] == "closed"
        assert float(row["exit_price"]) == 6060.0
        # Long: (6060 - 6050) = 10 pts; MES multiplier=5, qty=1 → $50 / (5*1) = 10.0
        assert float(row["pnl_points"]) == 10.0

        # Verify trade_exits record exists with correct values
        exit_row = await db_pool.fetchrow(
            "SELECT * FROM trade_exits WHERE trade_id = $1", trade_uuid
        )
        assert exit_row is not None
        assert float(exit_row["exit_price"]) == 6060.0
        # Phase 3 Chunk 3: finalize_close resolves the close reason from the
        # keryx_orders exit-leg's exit_reason column (populated by
        # _send_market_exit at placement). The "take_profit" passed to
        # close_trade flows through to trade_exits.exit_reason.
        assert exit_row["exit_reason"] == "take_profit"
        assert float(exit_row["pnl_points"]) == 10.0
        assert exit_row["quantity"] == 1

    @pytest.mark.asyncio
    async def test_close_short_trade_pnl(self, db_pool, test_data):
        """Short trade: close_trade → closing, finalize_close → closed with P&L."""
        trade_id = await test_data.create_trade(direction="short", entry_price=6050.0)
        trade_uuid = UUID(trade_id)

        await _setup_open_bracket(db_pool, trade_uuid, ibkr_stop_order_id="101")

        ibkr = _mock_ibkr()
        _set_guard_inventory(ibkr, "MES", -1)  # short qty=1
        svc = TradeService(db_pool, _broker_config(), ibkr_client=ibkr, ibkr_mode="live")

        result = await svc.close_trade(trade_uuid, 6040.0, "stop_loss")
        assert result is not None
        assert result["status"] == "closing"

        # Finalize with fill confirmation
        closed = await svc.finalize_close(trade_uuid, 6040.0)
        assert closed is not None

        row = await db_pool.fetchrow("SELECT * FROM keryx_trades WHERE id = $1", trade_uuid)
        assert row["status"] == "closed"
        # Short: (6050 - 6040) = 10 pts
        assert float(row["pnl_points"]) == 10.0

        exit_row = await db_pool.fetchrow(
            "SELECT * FROM trade_exits WHERE trade_id = $1", trade_uuid
        )
        # Phase 3 Chunk 3: resolved from keryx_orders.exit_reason on the
        # exit-leg row written by _send_market_exit. See companion test
        # test_close_trade_creates_exit_record.
        assert exit_row["exit_reason"] == "stop_loss"
        assert float(exit_row["pnl_points"]) == 10.0

    @pytest.mark.asyncio
    @patch("services.trading.bracket_controller.asyncio.sleep", new_callable=AsyncMock)
    async def test_close_trade_returns_none_on_broker_failure(self, mock_sleep, db_pool, test_data):
        """Broker exit fails → trade stays in closing state, close_trade returns None.

        New architecture: BracketController._send_market_exit retries the market
        order once before returning False. The trade row stays in 'closing' so
        the reconciler can pick it up.
        """
        trade_id = await test_data.create_trade(direction="long", entry_price=6050.0)
        trade_uuid = UUID(trade_id)

        await _setup_open_bracket(db_pool, trade_uuid, ibkr_stop_order_id="101")

        ibkr = _mock_ibkr()
        _set_guard_inventory(ibkr, "MES", +1)  # long qty=1 — guard must pass to reach broker
        ibkr.place_market_order = AsyncMock(return_value=None)  # Both attempts fail
        svc = TradeService(db_pool, _broker_config(), ibkr_client=ibkr, ibkr_mode="live")

        result = await svc.close_trade(trade_uuid, 6060.0, "take_profit")

        assert result is None
        # Two attempts (initial + retry).
        assert ibkr.place_market_order.await_count == 2

        # Trade must still be open in DB
        row = await db_pool.fetchrow("SELECT * FROM keryx_trades WHERE id = $1", trade_uuid)
        assert row["status"] == "open"
        assert row["exit_price"] is None

        # No trade_exits record should exist
        exit_row = await db_pool.fetchrow(
            "SELECT * FROM trade_exits WHERE trade_id = $1", trade_uuid
        )
        assert exit_row is None


# =============================================================================
# check_live_orders() — Fill price correction in DB
# =============================================================================


class TestCheckLiveOrdersDB:
    """Verify check_live_orders updates entry_price in real DB."""

    @pytest.mark.asyncio
    async def test_fill_price_correction_updates_db(self, db_pool, test_data):
        """Fill price differs from entry → DB entry_price updated."""
        trade_id = await test_data.create_trade(direction="long", entry_price=6050.0)
        trade_uuid = UUID(trade_id)

        await _setup_open_bracket(
            db_pool, trade_uuid, ibkr_entry_order_id="500", ibkr_stop_order_id="501"
        )

        def status_side_effect(order_id):
            if order_id == 500:
                return {"status": "Filled", "avgFillPrice": 6050.50, "filled": 1, "remaining": 0}
            if order_id == 501:
                return {"status": "Submitted", "avgFillPrice": 0.0, "filled": 0, "remaining": 1}
            return None

        ibkr = _mock_ibkr()
        ibkr.get_order_status = AsyncMock(side_effect=status_side_effect)
        svc = TradeService(db_pool, _broker_config(), ibkr_client=ibkr, ibkr_mode="live")

        result = await svc.check_live_orders("MES")

        # Entry price correction should NOT appear in return list — trade is still open.
        # Callers treat returned trades as closed (TTS, WebSocket).
        assert result == []

        # Verify DB was updated to fill price
        row = await db_pool.fetchrow(
            "SELECT entry_price FROM keryx_trades WHERE id = $1", trade_uuid
        )
        assert float(row["entry_price"]) == 6050.50

    @pytest.mark.asyncio
    async def test_fill_price_correction_modifies_each_bracket_sl(self, db_pool, test_data):
        """Fill price correction shifts the stop via per-bracket modify_order.

        New architecture: trade_service computes the new stop, persists it,
        then calls bracket.request_modify(new_stop_price=...) which atomically
        modifies each live bracket's SL via IBKRClient.modify_order. No
        cancel-and-replace — that semantic was OCA-specific.
        """
        trade_id = await test_data.create_trade(direction="long", entry_price=6050.0)
        trade_uuid = UUID(trade_id)

        await _setup_open_bracket(
            db_pool, trade_uuid, ibkr_entry_order_id="500", ibkr_stop_order_id="501"
        )

        def status_side_effect(order_id):
            if order_id == 500:
                # Entry filled at 6050.50 instead of expected 6050.0 → 0.50 slippage.
                return {"status": "Filled", "avgFillPrice": 6050.50, "filled": 1, "remaining": 0}
            return {"status": "Submitted", "filled": 0, "remaining": 1, "avgFillPrice": 0.0}

        ibkr = _mock_ibkr()
        ibkr.get_order_status = AsyncMock(side_effect=status_side_effect)
        ibkr.modify_order = AsyncMock(return_value=True)
        svc = TradeService(db_pool, _broker_config(), ibkr_client=ibkr, ibkr_mode="live")

        await svc.check_live_orders("MES")

        # Per-bracket modify: each bracket's SL gets a modify_order call with
        # the new aux. _setup_open_bracket creates 2 brackets sharing the same
        # ibkr_stop_order_id (501), so we expect 2 modify calls on oid 501.
        modifies = [
            c
            for c in ibkr.modify_order.await_args_list
            if c.args and c.args[0] == 501 and c.kwargs.get("new_aux_price") is not None
        ]
        assert len(modifies) == 2, f"Expected 2 SL modifies (one per bracket), got {len(modifies)}"

        # exit_settings has stop_loss.initial=15.0 → new stop = 6050.50 - 15 = 6035.50.
        # That price is in exit_settings.stop_loss.price after the modify.
        import json as _json

        row = await db_pool.fetchrow(
            "SELECT exit_settings FROM keryx_trades WHERE id = $1", trade_uuid
        )
        es = row["exit_settings"]
        if isinstance(es, str):
            es = _json.loads(es)
        assert es["stop_loss"]["price"] == 6035.50

    @pytest.mark.asyncio
    async def test_fill_correction_skipped_when_brackets_awaiting_entry(self, db_pool, test_data):
        """When derived bracket state is 'awaiting_entry', fill correction defers.

        Reproduces the race that caused the ``BROKER ERROR: modify stop
        (fill correction) failed`` log on live trades 06aff045 and 3645652c
        (2026-05-08). Post-migration 145 the gate reads the *derived*
        per-bracket state via `bracket.derive_state_for_bracket` instead
        of a stored column. The derivation reflects real broker state, so
        to simulate the race the entry order's broker status is alive
        (Submitted) — this naturally derives 'awaiting_entry' and the
        correction defers without ever reading a `Filled` avgFillPrice.
        """
        trade_id = await test_data.create_trade(direction="long", entry_price=6050.0)
        trade_uuid = UUID(trade_id)

        await _setup_open_bracket(
            db_pool, trade_uuid, ibkr_entry_order_id="500", ibkr_stop_order_id="501"
        )

        def status_side_effect(order_id):
            # Entry alive (Submitted, no fill) → derive_bracket_state returns
            # 'awaiting_entry'; gate blocks the correction path.
            return {"status": "Submitted", "filled": 0, "remaining": 1, "avgFillPrice": 0.0}

        ibkr = _mock_ibkr()
        ibkr.get_order_status = AsyncMock(side_effect=status_side_effect)
        ibkr.modify_order = AsyncMock(return_value=True)
        svc = TradeService(db_pool, _broker_config(), ibkr_client=ibkr, ibkr_mode="live")

        await svc.check_live_orders("MES")

        # entry_price must not have been corrected — the gate deferred.
        row = await db_pool.fetchrow(
            "SELECT entry_price FROM keryx_trades WHERE id = $1", trade_uuid
        )
        assert float(row["entry_price"]) == 6050.0, (
            f"entry_price must not be updated while derived state=awaiting_entry; "
            f"got {row['entry_price']}"
        )

        # No modify_order call should fire — the gate defers before request_modify.
        modifies = [c for c in ibkr.modify_order.await_args_list]
        assert modifies == [], (
            f"modify_order must not be called while derived state=awaiting_entry; got {modifies}"
        )

    @pytest.mark.asyncio
    async def test_fill_correction_skipped_when_bracket_state_modifying(self, db_pool, test_data):
        """When derived bracket state is 'modifying' (concurrent dynamic-level
        update), fill correction defers — request_modify would also reject it.

        Post-migration 145: 'modifying' is derived from any
        keryx_orders leg with `pending_since` set. Setting it here
        mirrors the on-disk state that the controller would produce
        mid-modify.
        """
        trade_id = await test_data.create_trade(direction="long", entry_price=6050.0)
        trade_uuid = UUID(trade_id)

        await _setup_open_bracket(
            db_pool, trade_uuid, ibkr_entry_order_id="500", ibkr_stop_order_id="501"
        )
        # Mark any leg as pending → derived state = 'modifying'.
        await db_pool.execute(
            """
            UPDATE keryx_orders
            SET pending_since = now()
            WHERE trade_id = $1
              AND order_role = 'stop_loss'
            """,
            trade_uuid,
        )

        def status_side_effect(order_id):
            if order_id == 500:
                return {"status": "Filled", "avgFillPrice": 6050.50, "filled": 1, "remaining": 0}
            return {"status": "Submitted", "filled": 0, "remaining": 1, "avgFillPrice": 0.0}

        ibkr = _mock_ibkr()
        ibkr.get_order_status = AsyncMock(side_effect=status_side_effect)
        ibkr.modify_order = AsyncMock(return_value=True)
        svc = TradeService(db_pool, _broker_config(), ibkr_client=ibkr, ibkr_mode="live")

        await svc.check_live_orders("MES")

        row = await db_pool.fetchrow(
            "SELECT entry_price FROM keryx_trades WHERE id = $1", trade_uuid
        )
        assert float(row["entry_price"]) == 6050.0
        assert ibkr.modify_order.await_args_list == []

    @pytest.mark.asyncio
    async def test_stop_fill_detection_runs_during_awaiting_entry(self, db_pool, test_data):
        """Stop-fill detection has no state coupling and must run regardless.

        Edge case: parent fills, IBKR's native bracket auto-activates the SL,
        SL trips before Keryx's on_entry_fill has finished promoting state.
        ``check_live_orders``'s SL safety-net must still detect the fill and
        route through ``handle_sl_fill`` (post-2026-05-08 SL-fill fix). The
        entry-correction gate is per-section, not per-loop, so the SL path
        runs even when bracket_state is 'awaiting_entry'.
        """
        trade_id = await test_data.create_trade(direction="long", entry_price=6050.0)
        trade_uuid = UUID(trade_id)

        await _setup_open_bracket(
            db_pool, trade_uuid, ibkr_entry_order_id="500", ibkr_stop_order_id="501"
        )
        # Post-migration 145: keryx_brackets.bracket_state was dropped; the
        # awaiting_entry sub-state is derived from broker truth (entry not
        # yet Filled). The trade.status was set to 'open' by _setup_open_bracket;
        # to simulate the awaiting_entry edge case we don't need to UPDATE
        # the row — the status_side_effect below has the entry order Filled,
        # which the derivation reads.

        def status_side_effect(order_id):
            if order_id == 500:
                # Entry filled at the same price (no correction needed anyway).
                return {"status": "Filled", "avgFillPrice": 6050.0, "filled": 1, "remaining": 0}
            if order_id == 501:
                # Stop filled — must trigger close even though state is awaiting_entry.
                return {"status": "Filled", "avgFillPrice": 6035.0, "filled": 1, "remaining": 0}
            if 201 <= int(order_id) <= 220:
                # TP orders still alive at broker (OCA cancel hasn't propagated yet)
                # → derive_state_for_bracket returns 'open' so the safety net fires.
                return {"status": "Submitted", "filled": 0, "remaining": 1, "avgFillPrice": 0.0}
            return None

        ibkr = _mock_ibkr()
        ibkr.get_order_status = AsyncMock(side_effect=status_side_effect)
        svc = TradeService(db_pool, _broker_config(), ibkr_client=ibkr, ibkr_mode="live")

        # check_live_orders' SL safety-net routes per-bracket through
        # handle_sl_fill, which finalizes via partial_close_trade →
        # _execute_close. The trade goes to 'closed' directly (no 'closing'
        # state — that path is reserved for Keryx-issued market exits).
        # Returns [] because handle_sl_fill doesn't append to ``updated``.
        result = await svc.check_live_orders("MES")
        assert result == [], f"SL safety-net does not append to updated[]; got {result!r}"

        # Trade must be closed, with stop_loss exit recorded.
        row = await db_pool.fetchrow("SELECT status FROM keryx_trades WHERE id = $1", trade_uuid)
        assert row["status"] == "closed", (
            f"stop-fill detection must close trade regardless of bracket_state; "
            f"status={row['status']}"
        )
        exit_row = await db_pool.fetchrow(
            "SELECT * FROM trade_exits WHERE trade_id = $1", trade_uuid
        )
        assert exit_row is not None
        assert exit_row["exit_reason"] == "stop_loss"
        assert float(exit_row["exit_price"]) == 6035.0

    @pytest.mark.asyncio
    async def test_fill_correction_runs_when_bracket_state_open(self, db_pool, test_data):
        """Fill correction runs when the derived bracket state is 'open'.

        Post-migration 145: the new entry-correction gate (trade_service
        line ~2136) only allows correction when the derived state == 'open'.
        'degraded' is no longer a tolerated state — the derivation model
        replaces that vocabulary; if SL/TP legs are missing-at-broker the
        derivation returns 'closed', not 'degraded'. Happy-path coverage
        is left in place; the former ``degraded`` regression is folded
        into the awaiting-entry / modifying skip tests above.
        """
        trade_id = await test_data.create_trade(direction="long", entry_price=6050.0)
        trade_uuid = UUID(trade_id)

        await _setup_open_bracket(
            db_pool, trade_uuid, ibkr_entry_order_id="500", ibkr_stop_order_id="501"
        )

        def status_side_effect(order_id):
            if order_id == 500:
                return {"status": "Filled", "avgFillPrice": 6050.50, "filled": 1, "remaining": 0}
            return {"status": "Submitted", "filled": 0, "remaining": 1, "avgFillPrice": 0.0}

        ibkr = _mock_ibkr()
        ibkr.get_order_status = AsyncMock(side_effect=status_side_effect)
        ibkr.modify_order = AsyncMock(return_value=True)
        svc = TradeService(db_pool, _broker_config(), ibkr_client=ibkr, ibkr_mode="live")

        await svc.check_live_orders("MES")

        row = await db_pool.fetchrow(
            "SELECT entry_price FROM keryx_trades WHERE id = $1", trade_uuid
        )
        assert float(row["entry_price"]) == 6050.50, (
            "open-derived trades must have entry_price corrected"
        )
        # 2 brackets sharing stop oid 501 → 2 modify_order calls
        modifies = [
            c
            for c in ibkr.modify_order.await_args_list
            if c.args and c.args[0] == 501 and c.kwargs.get("new_aux_price") is not None
        ]
        assert len(modifies) == 2, (
            f"open state must trigger modify_order (2 brackets); got {len(modifies)}"
        )

    @pytest.mark.asyncio
    async def test_stop_fill_safety_net_closes_trade(self, db_pool, test_data):
        """IBKR stop order filled → safety-net polls it and closes the trade.

        Post-2026-05-08 SL-fill fix: check_live_orders' SL safety-net detects
        the bracket fill that the execDetailsEvent callback may have missed
        and routes through handle_sl_fill → partial_close_trade → _execute_close.
        Trade lands in 'closed' directly (no 'closing' intermediate state) —
        IBKR's native bracket cleanup has already settled the position, so
        Keryx only does bookkeeping.
        """
        trade_id = await test_data.create_trade(direction="long", entry_price=6050.0)
        trade_uuid = UUID(trade_id)

        await _setup_open_bracket(
            db_pool, trade_uuid, ibkr_entry_order_id="500", ibkr_stop_order_id="501"
        )

        # Post-migration 145: for the safety net to fire, derive_state_for_bracket
        # must return a non-terminal state. We mark TP orders as still Submitted
        # (OCA cancel still propagating from IBKR's bracket primitive) so the
        # derivation returns 'open' even though the SL itself reports Filled —
        # which is exactly the race the safety net catches.
        def status_side_effect(order_id):
            if order_id == 500:
                return {"status": "Filled", "avgFillPrice": 6050.0, "filled": 1, "remaining": 0}
            if order_id == 501:
                return {"status": "Filled", "avgFillPrice": 6035.0, "filled": 1, "remaining": 0}
            if 201 <= int(order_id) <= 220:
                # TP orders still alive (OCA cancel hasn't propagated yet)
                return {"status": "Submitted", "filled": 0, "remaining": 1, "avgFillPrice": 0.0}
            return None

        ibkr = _mock_ibkr()
        ibkr.get_order_status = AsyncMock(side_effect=status_side_effect)
        svc = TradeService(db_pool, _broker_config(), ibkr_client=ibkr, ibkr_mode="live")

        result = await svc.check_live_orders("MES")

        # SL safety-net does NOT append to updated[] (only entry-price
        # corrections do — and even those don't, because the corrected trade
        # is still open). Returns [] regardless of SL processing.
        assert result == [], f"SL safety-net does not append to updated[]; got {result!r}"

        # Trade must be closed directly, with stop_loss exit recorded.
        row = await db_pool.fetchrow("SELECT * FROM keryx_trades WHERE id = $1", trade_uuid)
        assert row["status"] == "closed"
        assert float(row["exit_price"]) == 6035.0
        # Long: (6035 - 6050) = -15 pts
        assert float(row["pnl_points"]) == -15.0

        # Verify trade_exits record
        exit_row = await db_pool.fetchrow(
            "SELECT * FROM trade_exits WHERE trade_id = $1", trade_uuid
        )
        assert exit_row is not None
        assert exit_row["exit_reason"] == "stop_loss"
        assert float(exit_row["exit_price"]) == 6035.0

        # Bookkeeping invariant: SL safety-net must NOT send a market exit on
        # top of IBKR's native bracket cleanup. The 2026-05-08 trade 3dc801cd
        # naked-position incident was caused by exactly this — a market order
        # racing IBKR's settlement and opening a fresh opposing leg.
        ibkr.place_market_order.assert_not_called()


# =============================================================================
# SIM close — immediate close without IBKR (regression test)
# =============================================================================


class TestSimCloseStillImmediate:
    """Verify SIM/backtest trades without ibkr_entry_order_id close immediately."""

    @pytest.mark.asyncio
    async def test_sim_trade_closes_immediately(self, db_pool, test_data):
        """Trade without ibkr_entry_order_id → immediate close (no closing state)."""
        trade_id = await test_data.create_trade(direction="long", entry_price=6050.0)
        trade_uuid = UUID(trade_id)

        # No ibkr_entry_order_id set → SIM path
        svc = TradeService(db_pool, _broker_config())

        result = await svc.close_trade(trade_uuid, 6060.0, "take_profit")

        assert result is not None
        assert result["status"] == "closed"
        assert float(result["exit_price"]) == 6060.0
        assert float(result["pnl_points"]) == 10.0

        # Verify DB — should be closed, not closing. Post-migration 145 the
        # ibkr_closing_initiated_at / ibkr_pending_exit_reason columns are
        # gone; the on-trade signal is status alone.
        row = await db_pool.fetchrow("SELECT * FROM keryx_trades WHERE id = $1", trade_uuid)
        assert row["status"] == "closed"

        # Verify trade_exits record was created
        exit_row = await db_pool.fetchrow(
            "SELECT * FROM trade_exits WHERE trade_id = $1", trade_uuid
        )
        assert exit_row is not None
        assert exit_row["exit_reason"] == "take_profit"

    @pytest.mark.asyncio
    async def test_ibkr_trade_without_ibkr_entry_order_id_closes_immediately(
        self, db_pool, test_data
    ):
        """IBKR connected but trade has no ibkr_entry_order_id → immediate close."""
        trade_id = await test_data.create_trade(direction="short", entry_price=6050.0)
        trade_uuid = UUID(trade_id)

        ibkr = _mock_ibkr()
        svc = TradeService(db_pool, _broker_config(), ibkr_client=ibkr, ibkr_mode="live")

        # No ibkr_entry_order_id set — shouldn't enter IBKR closing path
        result = await svc.close_trade(trade_uuid, 6040.0, "stop_loss")

        assert result is not None
        assert result["status"] == "closed"
        # Short: (6050 - 6040) = 10 pts
        assert float(result["pnl_points"]) == 10.0

        # Broker should NOT have been called
        ibkr.cancel_order.assert_not_called()
        ibkr.place_market_order.assert_not_called()


# =============================================================================
# finalize_close() — edge cases
# =============================================================================


class TestFinalizeCloseEdgeCases:
    """Edge cases for finalize_close()."""

    @pytest.mark.asyncio
    async def test_finalize_close_on_open_trade_succeeds(self, db_pool, test_data):
        """finalize_close on an open trade → succeeds (race condition: fill before set_closing)."""
        trade_id = await test_data.create_trade(direction="long", entry_price=6050.0)
        trade_uuid = UUID(trade_id)

        svc = TradeService(db_pool, _broker_config())

        result = await svc.finalize_close(trade_uuid, 6060.0)

        assert result is not None

        # Trade should be closed
        row = await db_pool.fetchrow("SELECT status FROM keryx_trades WHERE id = $1", trade_uuid)
        assert row["status"] == "closed"

    @pytest.mark.asyncio
    async def test_finalize_close_on_closed_trade_returns_none(self, db_pool, test_data):
        """finalize_close on already-closed trade → returns None."""
        trade_id = await test_data.create_trade(direction="long", entry_price=6050.0)
        trade_uuid = UUID(trade_id)

        # Close the trade first (SIM path)
        svc = TradeService(db_pool, _broker_config())
        await svc.close_trade(trade_uuid, 6060.0, "take_profit")

        # Try to finalize again
        result = await svc.finalize_close(trade_uuid, 6065.0)

        assert result is None

        # Original close values should be preserved
        row = await db_pool.fetchrow("SELECT * FROM keryx_trades WHERE id = $1", trade_uuid)
        assert row["status"] == "closed"
        assert float(row["exit_price"]) == 6060.0  # original, not 6065

    @pytest.mark.asyncio
    async def test_finalize_close_nonexistent_trade_returns_none(self, db_pool):
        """finalize_close with nonexistent trade_id → returns None."""
        from uuid import uuid4

        svc = TradeService(db_pool, _broker_config())

        result = await svc.finalize_close(uuid4(), 6060.0)

        assert result is None

    @pytest.mark.asyncio
    async def test_finalize_close_uses_fill_price_not_original(self, db_pool, test_data):
        """finalize_close uses IBKR fill price, not the exit_price from close_trade call."""
        trade_id = await test_data.create_trade(direction="long", entry_price=6050.0)
        trade_uuid = UUID(trade_id)

        await _setup_open_bracket(db_pool, trade_uuid, ibkr_stop_order_id="101")

        ibkr = _mock_ibkr()
        _set_guard_inventory(ibkr, "MES", +1)  # long qty=1
        svc = TradeService(db_pool, _broker_config(), ibkr_client=ibkr, ibkr_mode="live")

        # close_trade was called with exit_price=6060, but IBKR fills at 6058.50
        await svc.close_trade(trade_uuid, 6060.0, "take_profit")

        # Finalize with actual IBKR fill price (different from original)
        closed = await svc.finalize_close(trade_uuid, 6058.50)
        assert closed is not None

        row = await db_pool.fetchrow("SELECT * FROM keryx_trades WHERE id = $1", trade_uuid)
        assert float(row["exit_price"]) == 6058.50  # IBKR fill price, not 6060
        # Long: (6058.5 - 6050) = 8.5 pts
        assert float(row["pnl_points"]) == 8.5


# =============================================================================
# check_closing_timeouts() — timeout watchdog
# =============================================================================


class TestCheckClosingTimeouts:
    """Tests for check_closing_timeouts() — alerting on stuck trades."""

    @pytest.mark.asyncio
    @patch("services.tts_service.announce")
    @patch("services.trading.trade_service.notify")
    async def test_alerts_after_30_seconds(self, mock_notify, mock_announce, db_pool, test_data):
        """Trade in closing state >30s with stale exit-leg → alert fires.

        Post-migration 145: the on-trade ``ibkr_closing_initiated_at`` /
        ``ibkr_pending_exit_reason`` columns were dropped. The 'when did
        closing start?' timestamp lives on the ``keryx_orders``
        exit-leg row (`pending_since`); the close reason lives on
        ``pending_modification.reason``. The test inserts the exit leg
        directly so check_closing_timeouts has the lifecycle metadata it
        needs to fire the watchdog.
        """
        import services.trading.trade_service as ts_module

        trade_id = await test_data.create_trade(direction="long", entry_price=6050.0)
        trade_uuid = UUID(trade_id)

        await _setup_open_bracket(db_pool, trade_uuid, ibkr_stop_order_id="101")
        old_time = datetime.now(pytz.UTC) - timedelta(seconds=60)
        await db_pool.execute(
            "UPDATE keryx_trades SET status = 'closing' WHERE id = $1", trade_uuid
        )
        # Anchor the closing exit-leg with a stale pending_since so the
        # watchdog sees >30s elapsed.
        bracket_id = await db_pool.fetchval(
            "SELECT id FROM keryx_brackets WHERE trade_id = $1 LIMIT 1", trade_uuid
        )
        await db_pool.execute(
            """
            INSERT INTO keryx_orders (
                trade_id, bracket_id, order_role, order_type,
                intended_price, intended_quantity, pending_since,
                pending_modification
            ) VALUES ($1, $2, 'exit', 'MKT', NULL, 1, $3,
                      '{"reason": "take_profit"}'::jsonb)
            """,
            trade_uuid,
            bracket_id,
            old_time,
        )

        # Clear module-level alert set so this trade hasn't been alerted yet
        ts_module._closing_alerted.discard(trade_uuid)

        svc = TradeService(db_pool, _broker_config())
        await svc.check_closing_timeouts("MES")

        mock_notify.assert_called_once()
        notify_msg = mock_notify.call_args.args[0]
        assert "CRITICAL" in notify_msg
        assert str(trade_uuid)[:8] in notify_msg

        # Cleanup module state
        ts_module._closing_alerted.discard(trade_uuid)

    @pytest.mark.asyncio
    @patch("services.tts_service.announce")
    @patch("services.trading.trade_service.notify")
    async def test_no_alert_before_30_seconds(self, mock_notify, mock_announce, db_pool, test_data):
        """Trade in closing state <30s → no alert.

        Post-migration 145: pending_since on the exit leg drives the
        elapsed calculation. With a recent timestamp, no alert is
        expected regardless of whether prod is fully wired.
        """
        trade_id = await test_data.create_trade(direction="long", entry_price=6050.0)
        trade_uuid = UUID(trade_id)

        await _setup_open_bracket(db_pool, trade_uuid, ibkr_stop_order_id="101")
        recent_time = datetime.now(pytz.UTC) - timedelta(seconds=5)
        await db_pool.execute(
            "UPDATE keryx_trades SET status = 'closing' WHERE id = $1", trade_uuid
        )
        bracket_id = await db_pool.fetchval(
            "SELECT id FROM keryx_brackets WHERE trade_id = $1 LIMIT 1", trade_uuid
        )
        await db_pool.execute(
            """
            INSERT INTO keryx_orders (
                trade_id, bracket_id, order_role, order_type,
                intended_price, intended_quantity, pending_since,
                pending_modification
            ) VALUES ($1, $2, 'exit', 'MKT', NULL, 1, $3,
                      '{"reason": "stop_loss"}'::jsonb)
            """,
            trade_uuid,
            bracket_id,
            recent_time,
        )

        svc = TradeService(db_pool, _broker_config())
        await svc.check_closing_timeouts("MES")

        mock_notify.assert_not_called()

    @pytest.mark.asyncio
    @patch("services.tts_service.announce")
    @patch("services.trading.trade_service.notify")
    async def test_no_duplicate_alerts(self, mock_notify, mock_announce, db_pool, test_data):
        """Repeated calls do not double-alert.

        The first call alerts (>30s elapsed on the exit leg's pending_since);
        the trade id is added to the module-level _closing_alerted set, so
        the second call is a no-op.
        """
        import services.trading.trade_service as ts_module

        trade_id = await test_data.create_trade(direction="long", entry_price=6050.0)
        trade_uuid = UUID(trade_id)

        await _setup_open_bracket(db_pool, trade_uuid, ibkr_stop_order_id="101")
        old_time = datetime.now(pytz.UTC) - timedelta(seconds=60)
        await db_pool.execute(
            "UPDATE keryx_trades SET status = 'closing' WHERE id = $1", trade_uuid
        )
        bracket_id = await db_pool.fetchval(
            "SELECT id FROM keryx_brackets WHERE trade_id = $1 LIMIT 1", trade_uuid
        )
        await db_pool.execute(
            """
            INSERT INTO keryx_orders (
                trade_id, bracket_id, order_role, order_type,
                intended_price, intended_quantity, pending_since,
                pending_modification
            ) VALUES ($1, $2, 'exit', 'MKT', NULL, 1, $3,
                      '{"reason": "take_profit"}'::jsonb)
            """,
            trade_uuid,
            bracket_id,
            old_time,
        )

        ts_module._closing_alerted.discard(trade_uuid)

        svc = TradeService(db_pool, _broker_config())

        await svc.check_closing_timeouts("MES")
        assert mock_notify.call_count == 1, "First call should alert"
        await svc.check_closing_timeouts("MES")
        assert mock_notify.call_count == 1, "Repeated calls must not duplicate notifications"

        # Cleanup
        ts_module._closing_alerted.discard(trade_uuid)
