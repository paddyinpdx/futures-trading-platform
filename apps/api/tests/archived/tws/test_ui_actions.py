"""TWS integration tests for UI-exposed operator actions.

The Dashboard exposes a handful of broker-touching operator actions that
weren't covered by the existing TWS suite:

  1. Full close of an open bracketed trade — the "Close" button. Hits
     `BracketController.request_close` → cancels TPs → `_send_market_exit`
     (the single close-side chokepoint) → cancels SLs → finalize_close.
     If any of those links break, an operator click would leave the
     position naked at IBKR or never flatten. This is the most
     consequential UI path missing from TWS coverage.

  2. SL-only modify — adjust stop price on an open trade without touching
     TPs (the "tighter stop" path). Goes through `request_modify` with
     `new_stop_price` only. Different code path from the TP-only edit
     covered in test_bracket_lifecycle.

The "partial close on bracketed trade" rejection lives at the router
level (returns 400 before any IBKR call), so it doesn't belong in TWS.
"""

from __future__ import annotations

import asyncio

import pytest

from tests.tws._helpers import (
    ALIVE_STATUSES,
    TERMINAL_STATUSES,
    cleanup_trade_rows,
    fetch_brackets,
    fetch_trade,
    find_orders_by_id,
    insert_trade_row_default,
    mnq_round,
    stop_price_from,
    wait_for_bracket_state,
    wait_for_order_status,
    wait_for_portfolio_position,
)
from tests.tws._probes import get_position_qty, wait_for_price

pytestmark = pytest.mark.asyncio


# =============================================================================
# Full close of an open trade (operator clicks "Close")
# =============================================================================


async def test_full_close_open_trade_cancels_brackets_and_flattens(tws_harness, tws_clean):
    """Operator-initiated full close on a 2-bracket open trade.

    Drives the same path as `POST /trades/{id}/close` — `TradeService.close_trade`
    → `set_closing` → `_cancel_broker_orders_for_trade` → `request_close` →
    market exit places → fill → `finalize_close`. This is the path that runs
    in production when the operator clicks "Close" in the Dashboard, NOT
    the lower-level `request_close` primitive. Bypassing close_trade misses
    the status='closing' flip and the pending_modification.reason stash on
    the trade_orders_keryx exit leg that finalize_close needs.

    Verifies the full chain against the real broker:
      - close_trade returns a row in status='closing'
      - All bracket SLs and TPs reach a terminal state at IBKR
      - The market exit fills (IBKR net position back to 0)
      - finalize_close runs: trade.status='closed', remaining_quantity=0
      - trade_orders_keryx has a row (order_role='exit') for the close-side oid
    """
    from decimal import Decimal

    pool = tws_harness.db_pool
    ibkr = tws_harness.ibkr
    trade_service = tws_harness.trade_service
    assert trade_service is not None, "test requires trade_service wired on harness"
    market = await wait_for_price(ibkr, "MNQ")

    trade_id = await insert_trade_row_default(
        pool,
        ticker="MNQ",
        direction="long",
        entry_price=market,
        quantity=2,
        stop_price=market - 30.0,
        tp1_price=market + 30.0,
        tp2_price=market + 60.0,
    )

    try:
        before = await fetch_trade(pool, trade_id)
        assert before is not None
        await tws_harness.bracket.submit_bracket(before, stop_price=stop_price_from(before))
        await wait_for_bracket_state(pool, trade_id, "open", timeout=120.0)

        # Keryx-derived 'open' state can lead IBKR's positions/portfolio
        # streams — the bracket-state derivation reads from cached state
        # that the orderStatus event populates, but ib.positions() can
        # still be in transit. Block on the IBKR side before asserting or
        # taking actions that depend on the broker view (close, modify).
        # wait_for_portfolio_position is two-phase: broker truth via
        # reqPositionsAsync then production cache; both must show net=2.
        net_before = await wait_for_portfolio_position(ibkr, "MNQ", expected_qty=2)
        assert net_before == 2, f"pre-close IBKR position={net_before}, expected +2"

        brackets = await fetch_brackets(pool, trade_id)
        sl_oids = [int(b["ibkr_stop_order_id"]) for b in brackets]
        tp_oids = [int(b["ibkr_tp_order_id"]) for b in brackets]

        # Production path — same call the router makes.
        closing = await trade_service.close_trade(trade_id, Decimal(str(market)), "manual")
        assert closing is not None, "close_trade returned None — broker exit failed"
        assert closing["status"] == "closing", (
            f"close_trade should return a row in 'closing'; got {closing['status']!r}"
        )

        # Every SL and TP must terminate at IBKR.
        for tp_oid in tp_oids:
            await wait_for_order_status(ibkr, tp_oid, TERMINAL_STATUSES, timeout=5.0)
        for sl_oid in sl_oids:
            await wait_for_order_status(ibkr, sl_oid, TERMINAL_STATUSES, timeout=5.0)

        # Position drains as the market exit fills.
        deadline = asyncio.get_event_loop().time() + 10.0
        net = net_before
        while asyncio.get_event_loop().time() < deadline:
            net = await get_position_qty(ibkr, "MNQ")
            if net == 0:
                break
            await asyncio.sleep(0.25)
        assert net == 0, f"post-close IBKR position={net}, expected 0"

        # finalize_close runs after the exit fill arrives via execDetailsEvent.
        deadline = asyncio.get_event_loop().time() + 5.0
        final = None
        while asyncio.get_event_loop().time() < deadline:
            final = await fetch_trade(pool, trade_id)
            if final and final.get("status") == "closed":
                break
            await asyncio.sleep(0.1)
        assert final is not None
        assert final["status"] == "closed", (
            f"trade.status={final['status']!r}, expected 'closed' after market exit fill"
        )
        assert final["remaining_quantity"] == 0

        # The close-side market exit was recorded on trade_orders_keryx with
        # order_role='exit' (replacement for the dropped trades.exit_order_ids[]).
        exit_oids = await pool.fetch(
            """
            SELECT ibkr_order_id FROM trade_orders_keryx
            WHERE trade_id = $1 AND order_role = 'exit' AND ibkr_order_id IS NOT NULL
            """,
            trade_id,
        )
        assert len(exit_oids) >= 1, (
            f"trade_orders_keryx exit legs={exit_oids}, expected at least one close-side oid"
        )

    finally:
        await cleanup_trade_rows(pool, [trade_id])


# =============================================================================
# SL-only modify (tighten stop)
# =============================================================================


async def test_modify_stop_price_only_updates_all_bracket_sls(tws_harness, tws_clean):
    """Tighten stop on an open trade — TPs unchanged, all SLs reprice.

    Covers `request_modify(trade_id, new_stop_price=...)` against a real
    broker. This is the path the tighter-stop trigger and the operator's
    SL editor both use; bug here would mean a tightened stop never lands
    at IBKR.

    Asserts:
      - request_modify returns True
      - Every bracket's SL at IBKR shows the new aux price
      - Every bracket's TP at IBKR is unchanged and still alive
      - Brackets remain in 'open' state
    """
    pool = tws_harness.db_pool
    ibkr = tws_harness.ibkr
    market = await wait_for_price(ibkr, "MNQ")

    initial_stop = market - 30.0
    tp1_price = market + 30.0
    tp2_price = market + 60.0

    trade_id = await insert_trade_row_default(
        pool,
        ticker="MNQ",
        direction="long",
        entry_price=market,
        quantity=2,
        stop_price=initial_stop,
        tp1_price=tp1_price,
        tp2_price=tp2_price,
    )

    try:
        before = await fetch_trade(pool, trade_id)
        await tws_harness.bracket.submit_bracket(before, stop_price=stop_price_from(before))
        await wait_for_bracket_state(pool, trade_id, "open", timeout=120.0)

        # trade.status='open' flips on the first parent fill; the second
        # parent's children may still be pre-active. Modifying an inactive
        # bracket child gets silently overridden when IBKR activates it
        # with its original params on parent fill. Wait for every bracket
        # to derive 'open' (all parents filled, all SL/TP active) AND for
        # IBKR's position stream to reflect both fills — Keryx-derived
        # state can lead IBKR's order/position stream by a few hundred
        # ms, and the modify path will hit IBKR before the bracket child
        # has actually activated server-side.
        deadline = asyncio.get_event_loop().time() + 30.0
        states: list[str] = []
        while asyncio.get_event_loop().time() < deadline:
            brackets_now = await tws_harness.trade_repo.get_brackets_for_trade(trade_id)
            states = [await tws_harness.bracket.derive_state_for_bracket(b) for b in brackets_now]
            if all(s == "open" for s in states):
                break
            await asyncio.sleep(0.2)
        else:
            raise AssertionError(
                f"Not every bracket converged to 'open' within 30s: states={states}"
            )

        # IBKR-side: every parent must be reflected in the positions
        # stream before we issue modify. Without this, modify hits IBKR
        # while one of the bracket children is still PendingSubmit and
        # gets silently overridden by IBKR's bracket-child activation.
        await wait_for_portfolio_position(ibkr, "MNQ", expected_qty=2)

        # Tighten stop closer to entry — half the original distance.
        new_stop = mnq_round(market - 15.0)
        ok = await tws_harness.bracket.request_modify(trade_id, new_stop_price=new_stop)
        assert ok is True, "request_modify returned False for SL-only update"

        post_brackets = await fetch_brackets(pool, trade_id)
        sl_oids = [int(b["ibkr_stop_order_id"]) for b in post_brackets]
        tp_oids = [int(b["ibkr_tp_order_id"]) for b in post_brackets]

        # Poll each SL's IBKR-side aux until it converges to new_stop and
        # every leg (SL + TP) is back in an alive status. IBKR can briefly
        # override a modify on a freshly-activated bracket child and IBKR
        # warnings (e.g. code 2109 about RTH attributes) flip the TP into
        # 'ValidationError' transiently before settling back to PreSubmitted.
        # Allow up to 5s for the local cache to reflect both signals.
        deadline = asyncio.get_event_loop().time() + 5.0
        by_id: dict = {}
        while asyncio.get_event_loop().time() < deadline:
            by_id = find_orders_by_id(ibkr, [*sl_oids, *tp_oids])
            sl_converged = all(
                sl_oid in by_id and abs(float(by_id[sl_oid].order.auxPrice) - new_stop) < 0.5
                for sl_oid in sl_oids
            )
            tps_alive = all(
                tp_oid in by_id and by_id[tp_oid].orderStatus.status in ALIVE_STATUSES
                for tp_oid in tp_oids
            )
            if sl_converged and tps_alive:
                break
            await asyncio.sleep(0.1)

        for sl_oid in sl_oids:
            leg = by_id.get(sl_oid)
            assert leg is not None, f"SL {sl_oid} not found at IBKR after modify"
            assert leg.orderStatus.status in ALIVE_STATUSES, (
                f"SL {sl_oid} status={leg.orderStatus.status}, expected alive"
            )
            assert abs(float(leg.order.auxPrice) - new_stop) < 0.5, (
                f"SL {sl_oid} aux={leg.order.auxPrice}, expected {new_stop} "
                f"(did not converge within 5s; IBKR override on bracket-child "
                f"activation not corrected by reconciler — investigate)"
            )

        for tp_oid in tp_oids:
            leg = by_id.get(tp_oid)
            assert leg is not None, f"TP {tp_oid} not found at IBKR after modify"
            assert leg.orderStatus.status in ALIVE_STATUSES, (
                f"TP {tp_oid} terminated during SL-only modify — should be unchanged"
            )

        # Post-modify, each bracket transitions 'open' → 'modifying' →
        # 'open' as pending_since is set by request_modify and then
        # cleared when IBKR's orderStatus event confirms the new price
        # matches intent. The intermediate 'modifying' state is the
        # explicit fix for the Bug 13.1 silent-revert race; the test
        # asserts the bracket converges back to 'open' within a bounded
        # window, not that it never left.
        deadline = asyncio.get_event_loop().time() + 5.0
        last_states: dict = {}
        while asyncio.get_event_loop().time() < deadline:
            last_states = {
                int(b["tp_rank"]): await tws_harness.bracket.derive_state_for_bracket(b)
                for b in post_brackets
            }
            if all(s == "open" for s in last_states.values()):
                break
            await asyncio.sleep(0.1)
        else:
            raise AssertionError(
                f"brackets did not return to 'open' within 5s after modify "
                f"(last states={last_states}); pending_since not cleared by "
                f"orderStatus confirmation — see _maybe_clear_pending_on_confirmation"
            )

    finally:
        await cleanup_trade_rows(pool, [trade_id])
