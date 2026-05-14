"""TWS integration tests for the per-bracket SL-fill lifecycle.

These tests exercise the FULL Keryx code path: real IBKRClient → real
BracketController.submit_bracket → real native bracket at IBKR → SL fires
at IBKR → execDetailsEvent → IBKRExecutionService → handle_sl_fill →
DB state updated. They are the operator-facing acceptance gate for
plans/sl-fill-naked-position-fix.md.

Three scenarios:

1. test_native_bracket_sl_fill_cancels_tp_keryx_lifecycle
   Single-bracket trade, SL fires on first downward bid jitter. Proves:
   (a) IBKR's native bracket auto-cancels the sibling TP when the SL fills
   (b) Keryx's handle_sl_fill processes the event and CAS's the bracket to
       closed, decrements remaining_quantity, and DOES NOT issue any market
       order (the structural invariant from test_bracket_invariants.py).

2. test_two_separate_trades_one_sl_fires_other_alive_keryx_lifecycle
   TWO separate single-bracket trades (not two brackets in one trade —
   see note below). One has a tight SL that fires; the other has a loose
   SL that stays alive. Verifies handle_sl_fill correctly scopes to a
   single trade — firing trade A's SL does not pollute trade B's state.

3. test_two_brackets_both_sl_fire_no_oversell_keryx_lifecycle
   Two-bracket SAME-trade reproduction of the 2026-05-08 trade 3dc801cd
   pattern. Both SLs fire near-simultaneously. Asserts: trade closes via
   stop_loss, remaining=0, both brackets closed, IBKR position back to 0,
   ZERO Keryx-issued market orders, exactly 2 trade_exits rows with
   exit_reason='stop_loss'. If this test fails the incident has reproduced.

Firing model: SLs are placed 1 MNQ tick below market (TIGHT_SL_OFFSET).
After the parent fills, the first downward bid jitter crosses the aux
and fires the SL — no directional move required. This makes the tests
deterministic regardless of market regime; earlier 2pt offsets were
hostage to sustained uptrends in which no 2pt downtick arrived. Force-
fires via `modify_order` are deliberately NOT used: IBKR doesn't reliably
honor aux modifies on STP bracket children for triggering purposes
(standalone STPs at the same aux fire within 1s; modified bracket-child
STPs do not fire even when the market crosses).

PRODUCTION IMPLICATION: Keryx's `request_modify(new_stop_price=...)`
calls the same `modify_order` path on bracket child STPs. The existing
TWS tests only verify the local Order's auxPrice changed; they do NOT
prove the modified STP actually fires. Worth verifying against live or
asking IBKR support.

Run with:
    python3 -m pytest apps/api/tests/tws/test_sl_fill_lifecycle.py --tws -v
"""

from __future__ import annotations

import asyncio
import json

import pytest

from tests.tws._helpers import (
    ALIVE_STATUSES,
    TERMINAL_STATUSES,
    cleanup_trade_rows,
    fetch_brackets,
    fetch_exits,
    fetch_trade,
    find_orders_by_id,
    insert_trade_row_default,
    stop_price_from,
    wait_for_bracket_state,
    wait_for_order_status,
)
from tests.tws._probes import get_position_qty, wait_for_price

pytestmark = pytest.mark.asyncio

# Tight-fire timeout: with a 1-tick SL offset normal microstructure (spread
# jitter, bid oscillation) tags the stop within seconds. 60s is generous;
# longer values hide IBKR-side delivery issues we'd rather surface.
SL_FIRE_TIMEOUT = 60.0
# Initial SL placement distance below market (long) — 1 MNQ tick. With a
# 1-tick offset, the first downward bid jitter crosses the aux and fires
# the stop; on MNQ that happens within milliseconds-to-seconds even in a
# strongly trending session. This is deliberately NOT 2pt+: a 2pt offset
# requires a directional move to trigger, and on a sustained uptrend that
# move never comes, leaving the test hostage to market regime.
TIGHT_SL_OFFSET = 0.25
# Loose SL distance for sibling/comparison cases — comfortably below any
# normal market motion within test wall time.
LOOSE_SL_OFFSET = 30.0


def _market_round(price: float) -> float:
    """Round to MNQ tick size (0.25)."""
    return round(price * 4) / 4


# =============================================================================
# Test 1: single-bracket SL fill — tight (1-tick) SL fires on bid jitter
# =============================================================================


async def test_native_bracket_sl_fill_cancels_tp_keryx_lifecycle(tws_harness, tws_clean):
    """qty=1 long bracket with SL placed 1 tick below market. The first
    downward bid jitter crosses the aux and fires the SL (no directional
    move required). Verify:
      - IBKR auto-cancels the sibling TP (native bracket cleanup)
      - Keryx handle_sl_fill fires: bracket→closed, trade→closed,
        remaining=0, exit_reason='stop_loss'
      - NO Keryx-issued market order (invariant)
      - IBKR net position back to 0
    """
    pool = tws_harness.db_pool
    ibkr = tws_harness.ibkr
    market = await wait_for_price(ibkr, "MNQ")
    assert market and market > 0

    sl_price = _market_round(market - TIGHT_SL_OFFSET)
    tp_price = _market_round(market + 100.0)  # safely far above

    trade_id = await insert_trade_row_default(
        pool,
        ticker="MNQ",
        direction="long",
        entry_price=market,
        quantity=1,
        stop_price=sl_price,
        tp1_price=tp_price,
    )

    real_place_market = ibkr.place_market_order
    market_orders_sent: list[tuple] = []

    async def _spy_place_market_order(*args, **kwargs):
        market_orders_sent.append((args, kwargs))
        return await real_place_market(*args, **kwargs)

    ibkr.place_market_order = _spy_place_market_order

    try:
        before = await fetch_trade(pool, trade_id)
        assert before is not None

        oid = await tws_harness.bracket.submit_bracket(before, stop_price=stop_price_from(before))
        assert oid is not None, "submit_bracket returned None — placement failed"

        await wait_for_bracket_state(pool, trade_id, "open", timeout=30.0)

        brackets = await fetch_brackets(pool, trade_id)
        assert len(brackets) == 1, f"expected 1 bracket for qty=1 trade, got {len(brackets)}"
        b = brackets[0]
        sl_oid = int(b["ibkr_stop_order_id"])
        tp_oid = int(b["ibkr_tp_order_id"])

        sl_terminal = await wait_for_order_status(
            ibkr, sl_oid, TERMINAL_STATUSES, timeout=SL_FIRE_TIMEOUT
        )
        assert sl_terminal == "Filled", (
            f"SL {sl_oid} (1 tick below entry) should have filled on the first "
            f"downward bid jitter within {SL_FIRE_TIMEOUT}s; got {sl_terminal}. "
            f"If market data is flowing this should be near-instant — investigate "
            f"the IBKR market-data subscription rather than re-running."
        )

        tp_terminal = await wait_for_order_status(ibkr, tp_oid, TERMINAL_STATUSES, timeout=5.0)
        assert tp_terminal in ("Cancelled", "ApiCancelled"), (
            f"After SL fill, sibling TP {tp_oid} should be Cancelled by native "
            f"bracket cleanup; got {tp_terminal}"
        )

        deadline = asyncio.get_event_loop().time() + 5.0
        while asyncio.get_event_loop().time() < deadline:
            t = await fetch_trade(pool, trade_id)
            if t and t.get("status") == "closed":
                break
            await asyncio.sleep(0.1)
        else:
            pytest.fail(
                f"Trade {trade_id} did not transition to status='closed' within 5s after "
                f"IBKR SL fill. handle_sl_fill event flow broken."
            )

        final = await fetch_trade(pool, trade_id)
        assert final is not None
        assert final["status"] == "closed"
        assert final["remaining_quantity"] == 0

        post_brackets = await fetch_brackets(pool, trade_id)
        state = await tws_harness.bracket.derive_state_for_bracket(post_brackets[0])
        assert state == "closed", f"bracket state={state}, expected 'closed'"

        exits = await fetch_exits(pool, trade_id)
        assert len(exits) == 1
        assert exits[0]["exit_reason"] == "stop_loss"
        assert exits[0]["quantity"] == 1

        assert market_orders_sent == [], (
            f"INVARIANT VIOLATION: handle_sl_fill issued market order(s): "
            f"{market_orders_sent}. Bracket SL fills must be bookkeeping-only."
        )

        net = await get_position_qty(ibkr, "MNQ")
        assert net == 0, f"After SL fill IBKR position={net}, expected 0"

    finally:
        ibkr.place_market_order = real_place_market
        await cleanup_trade_rows(pool, [trade_id])


# =============================================================================
# Test 2: two SEPARATE trades — one SL fires, other trade unaffected
# =============================================================================


async def test_two_separate_trades_one_sl_fires_other_alive_keryx_lifecycle(tws_harness, tws_clean):
    """Two qty=1 long trades — trade A has a tight SL (fires), trade B
    has a loose SL (stays alive). Verifies handle_sl_fill correctly
    scopes its state mutations to the firing trade and does not
    affect other concurrent trades.
    """
    pool = tws_harness.db_pool
    ibkr = tws_harness.ibkr
    market = await wait_for_price(ibkr, "MNQ")
    assert market and market > 0

    firing_sl = _market_round(market - TIGHT_SL_OFFSET)
    loose_sl = _market_round(market - LOOSE_SL_OFFSET)
    tp_price = _market_round(market + 100.0)

    trade_a_id = await insert_trade_row_default(
        pool,
        ticker="MNQ",
        direction="long",
        entry_price=market,
        quantity=1,
        stop_price=firing_sl,
        tp1_price=tp_price,
    )
    trade_b_id = await insert_trade_row_default(
        pool,
        ticker="MNQ",
        direction="long",
        entry_price=market,
        quantity=1,
        stop_price=loose_sl,
        tp1_price=tp_price,
    )

    real_place_market = ibkr.place_market_order
    market_orders_sent: list[tuple] = []

    async def _spy_place_market_order(*args, **kwargs):
        market_orders_sent.append((args, kwargs))
        return await real_place_market(*args, **kwargs)

    ibkr.place_market_order = _spy_place_market_order

    try:
        a_before = await fetch_trade(pool, trade_a_id)
        b_before = await fetch_trade(pool, trade_b_id)
        assert a_before is not None and b_before is not None

        await tws_harness.bracket.submit_bracket(a_before, stop_price=stop_price_from(a_before))
        await tws_harness.bracket.submit_bracket(b_before, stop_price=stop_price_from(b_before))

        await wait_for_bracket_state(pool, trade_a_id, "open", timeout=30.0)
        await wait_for_bracket_state(pool, trade_b_id, "open", timeout=30.0)

        a_brackets = await fetch_brackets(pool, trade_a_id)
        b_brackets = await fetch_brackets(pool, trade_b_id)
        a_sl_oid = int(a_brackets[0]["ibkr_stop_order_id"])
        b_sl_oid = int(b_brackets[0]["ibkr_stop_order_id"])
        b_tp_oid = int(b_brackets[0]["ibkr_tp_order_id"])

        # Wait for trade A's SL to fire (1-tick offset → first bid jitter).
        a_terminal = await wait_for_order_status(
            ibkr, a_sl_oid, TERMINAL_STATUSES, timeout=SL_FIRE_TIMEOUT
        )
        assert a_terminal == "Filled", (
            f"Trade A's tight SL {a_sl_oid} should have filled; got {a_terminal}"
        )

        # Let handle_sl_fill propagate.
        await asyncio.sleep(2.0)

        a_final = await fetch_trade(pool, trade_a_id)
        b_final = await fetch_trade(pool, trade_b_id)
        assert a_final is not None and b_final is not None

        assert a_final["status"] == "closed", (
            f"Trade A should be closed after its SL fired; got {a_final['status']}"
        )
        assert a_final["remaining_quantity"] == 0
        assert b_final["status"] == "open", (
            f"Trade B should still be open; got {b_final['status']}. handle_sl_fill leaked!"
        )
        assert b_final["remaining_quantity"] == 1, (
            f"Trade B's remaining_quantity should be unchanged at 1; "
            f"got {b_final['remaining_quantity']}"
        )

        a_post_brackets = await fetch_brackets(pool, trade_a_id)
        a_state = await tws_harness.bracket.derive_state_for_bracket(a_post_brackets[0])
        assert a_state == "closed", f"Trade A's bracket state={a_state}, expected 'closed'"
        b_post_brackets = await fetch_brackets(pool, trade_b_id)
        b_state = await tws_harness.bracket.derive_state_for_bracket(b_post_brackets[0])
        assert b_state == "open", f"Trade B's bracket should still be open; got {b_state}"

        by_id = find_orders_by_id(ibkr, [b_sl_oid, b_tp_oid])
        b_sl_status = (
            str(by_id[b_sl_oid].orderStatus.status) if b_sl_oid in by_id else "<not-found>"
        )
        b_tp_status = (
            str(by_id[b_tp_oid].orderStatus.status) if b_tp_oid in by_id else "<not-found>"
        )
        assert b_sl_status in ALIVE_STATUSES, f"Trade B's SL should be alive; got {b_sl_status}"
        assert b_tp_status in ALIVE_STATUSES, f"Trade B's TP should be alive; got {b_tp_status}"

        assert market_orders_sent == [], (
            f"INVARIANT VIOLATION: market orders sent: {market_orders_sent}"
        )

        # Trade A closed (–1) + trade B still open (+1) = net +1 at IBKR.
        net = await get_position_qty(ibkr, "MNQ")
        assert net == 1, (
            f"After trade A's SL fill, IBKR net should be +1 (trade B still open); got {net}"
        )

    finally:
        ibkr.place_market_order = real_place_market
        await cleanup_trade_rows(pool, [trade_a_id, trade_b_id])


# =============================================================================
# Test 3: BOTH bracket SLs fire — no oversell (the 2026-05-08 incident pattern)
# =============================================================================


async def test_two_brackets_both_sl_fire_no_oversell_keryx_lifecycle(tws_harness, tws_clean):
    """qty=2 long with both bracket SLs placed tight (1 tick below). Both fire on
    downticks — the 2026-05-08 trade 3dc801cd pattern reproduction.

    Asserts the no-oversell invariant under the most stressful path:
      - trade.status='closed', remaining=0
      - Both brackets in DB are 'closed'
      - exactly 2 trade_exits rows with exit_reason='stop_loss'
      - IBKR net position is exactly 0 (NOT -2 — that was the bug)
      - ZERO Keryx-issued market orders

    Regression test for the operator's incident. If it passes on TWS paper,
    the structural fix has live-broker validation.
    """
    pool = tws_harness.db_pool
    ibkr = tws_harness.ibkr
    market = await wait_for_price(ibkr, "MNQ")
    assert market and market > 0

    sl_price = _market_round(market - TIGHT_SL_OFFSET)
    tp1_price = _market_round(market + 50.0)
    tp2_price = _market_round(market + 100.0)

    trade_id = await insert_trade_row_default(
        pool,
        ticker="MNQ",
        direction="long",
        entry_price=market,
        quantity=2,
        stop_price=sl_price,
        tp1_price=tp1_price,
        tp2_price=tp2_price,
    )

    real_place_market = ibkr.place_market_order
    market_orders_sent: list[tuple] = []

    async def _spy_place_market_order(*args, **kwargs):
        market_orders_sent.append((args, kwargs))
        return await real_place_market(*args, **kwargs)

    ibkr.place_market_order = _spy_place_market_order

    try:
        before = await fetch_trade(pool, trade_id)
        assert before is not None

        oid = await tws_harness.bracket.submit_bracket(before, stop_price=stop_price_from(before))
        assert oid is not None
        await wait_for_bracket_state(pool, trade_id, "open", timeout=30.0)

        brackets = await fetch_brackets(pool, trade_id)
        assert len(brackets) == 2
        sl_oids = [int(b["ibkr_stop_order_id"]) for b in brackets]

        # Wait for both SLs to fire. With both at the same 1-tick aux they
        # typically fill on the same bid jitter; otherwise the second fires
        # on the next tick.
        deadline = asyncio.get_event_loop().time() + SL_FIRE_TIMEOUT
        statuses: list[str] = []
        while asyncio.get_event_loop().time() < deadline:
            by_id = find_orders_by_id(ibkr, sl_oids)
            statuses = [
                by_id[oid_].orderStatus.status if oid_ in by_id else "<not-found>"
                for oid_ in sl_oids
            ]
            if all(s == "Filled" for s in statuses):
                break
            await asyncio.sleep(0.2)
        else:
            pytest.fail(
                f"Both bracket SLs did not fill within {SL_FIRE_TIMEOUT}s. "
                f"Final statuses: {statuses}. Investigate IBKR market-data flow."
            )

        # Wait for Keryx to process both fill events and finalize.
        deadline = asyncio.get_event_loop().time() + 5.0
        while asyncio.get_event_loop().time() < deadline:
            t = await fetch_trade(pool, trade_id)
            if t and t.get("status") == "closed":
                break
            await asyncio.sleep(0.1)
        else:
            pytest.fail(f"Trade {trade_id} did not finalize within 5s after both SLs filled.")

        final = await fetch_trade(pool, trade_id)
        assert final is not None
        assert final["status"] == "closed"
        assert final["remaining_quantity"] == 0

        post_brackets = await fetch_brackets(pool, trade_id)
        for b in post_brackets:
            state = await tws_harness.bracket.derive_state_for_bracket(b)
            assert state == "closed", (
                f"Bracket tp_rank={b['tp_rank']} expected 'closed'; got {state}"
            )

        exits = await fetch_exits(pool, trade_id)
        assert len(exits) == 2, (
            f"Expected exactly 2 trade_exits rows from two bracket SL fills; got {len(exits)}"
        )
        for e in exits:
            assert e["exit_reason"] == "stop_loss", (
                f"Exit row {e['exit_sequence']} reason={e['exit_reason']}, expected stop_loss"
            )
            assert e["quantity"] == 1

        net = await get_position_qty(ibkr, "MNQ")
        assert net == 0, (
            f"NAKED POSITION REGRESSION: IBKR position={net}, expected 0. "
            f"This is the 2026-05-08 trade 3dc801cd incident pattern. "
            f"Keryx market_orders_sent={market_orders_sent}"
        )

        exit_oids_raw = final.get("exit_order_ids")
        if isinstance(exit_oids_raw, str):
            exit_oids_raw = json.loads(exit_oids_raw)
        assert (exit_oids_raw or []) == [], (
            f"exit_order_ids should be empty (no Keryx-issued exits on bracket SL "
            f"close); got {exit_oids_raw}"
        )

        assert market_orders_sent == [], (
            f"INVARIANT VIOLATION (NAKED-POSITION RISK): {len(market_orders_sent)} "
            f"market order(s) sent during bracket SL close path: {market_orders_sent}. "
            f"This is the bug that caused the 2026-05-08 incident."
        )

    finally:
        ibkr.place_market_order = real_place_market
        await cleanup_trade_rows(pool, [trade_id])
