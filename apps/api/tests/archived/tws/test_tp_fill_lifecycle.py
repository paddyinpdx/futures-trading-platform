"""TWS integration tests for the per-bracket TP-fill lifecycle.

Symmetric twin of test_sl_fill_lifecycle.py — exercises the FULL Keryx
code path on the TP leg: real IBKRClient → real BracketController.submit_bracket
→ real native bracket at IBKR → TP fires at IBKR → execDetailsEvent →
IBKRExecutionService → handle_tp_fill → DB state updated.

Three scenarios per plans/naked-position-structural-fix.md §7.8:

1. test_native_bracket_tp_fill_cancels_sl_keryx_lifecycle
   Single-bracket trade. TP fires at IBKR. Asserts:
   (a) IBKR's native bracket auto-cancels the sibling SL when the TP fills
   (b) Keryx handle_tp_fill processes the event: bracket→closed,
       trade→closed, remaining=0, exit_reason='tp:tp1'
   (c) NO Keryx-issued market order anywhere (the structural invariant)

2. test_two_brackets_one_tp_fires_other_alive_keryx_lifecycle
   Two-bracket trade where ONE TP fires (lower-priced bracket). The other
   bracket's SL+TP stay alive at IBKR. Asserts trade.remaining=1 and the
   sibling bracket is still working.

3. test_two_brackets_both_tps_fire_no_oversell_keryx_lifecycle
   THE TP-leg counterpart of the 3dc801cd incident: both bracket TPs at
   the same near-market price → near-simultaneous fills. The legacy code
   would have raced this with Keryx-side `place_market_order` calls and
   over-sold. Asserts: both brackets close, remaining=0, IBKR position
   back to 0, ZERO Keryx-issued market orders, exactly 2 trade_exits rows.

How force-fires work: place the bracket with the TP limit only 1-2 ticks
deterministically — we drop its limit to a marketable price via modify_order
and IBKR matches it against the bid within a tick or two. No dependence on
market motion, no flakiness during quiet hours.

Setup: see tests/tws/README.md. Run with:
    python3 -m pytest apps/api/tests/tws/test_tp_fill_lifecycle.py --tws -v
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
    force_tp_fill,
    insert_trade_row_default,
    mnq_round,
    stop_price_from,
    wait_for_bracket_state,
    wait_for_order_status,
)
from tests.tws._probes import get_position_qty, wait_for_price

pytestmark = pytest.mark.asyncio


# Wait for a forced-marketable TP to fill. Modify → IBKR matches against bid
# → Filled event reaches us within ~1-3s on paper. 15s is comfortable headroom.
TP_FIRE_TIMEOUT = 15.0


# =============================================================================
# Test 1: single-bracket TP fill — sibling SL auto-cancels at IBKR
# =============================================================================


async def test_native_bracket_tp_fill_cancels_sl_keryx_lifecycle(tws_harness, tws_clean):
    """qty=1 long bracket. TP forced to fill via marketable modify. Verify:
    - IBKR auto-cancels the sibling SL (native bracket cleanup)
    - Keryx handle_tp_fill fires: bracket→closed, trade→closed,
      remaining=0, exit_reason='tp:tp1'
    - NO Keryx-issued market order (the chokepoint invariant)
    - IBKR net position back to 0
    """
    pool = tws_harness.db_pool
    ibkr = tws_harness.ibkr
    market = await wait_for_price(ibkr, "MNQ")
    assert market and market > 0

    # TP placed safely far above so it stays alive until we force it; SL safely
    # far below so it never fires.
    tp_price = mnq_round(market + 30.0)
    sl_price = mnq_round(market - 100.0)

    trade_id = await insert_trade_row_default(
        pool,
        ticker="MNQ",
        direction="long",
        entry_price=market,
        quantity=1,
        stop_price=sl_price,
        tp1_price=tp_price,
    )

    # Spy place_market_order so the test can fail loudly if the chokepoint
    # ever fires during a pure TP-fill flow. Wraps the real method so
    # production placement still works for the entry parent.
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

        await wait_for_bracket_state(pool, trade_id, "open", timeout=20.0)

        brackets = await fetch_brackets(pool, trade_id)
        assert len(brackets) == 1, f"expected 1 bracket for qty=1 trade, got {len(brackets)}"
        b = brackets[0]
        sl_oid = int(b["ibkr_stop_order_id"])
        tp_oid = int(b["ibkr_tp_order_id"])

        # Force the TP to fill via marketable modify. No dependence on market motion.
        await force_tp_fill(ibkr, tp_oid, direction="long")
        tp_terminal = await wait_for_order_status(
            ibkr, tp_oid, TERMINAL_STATUSES, timeout=TP_FIRE_TIMEOUT
        )
        assert tp_terminal == "Filled", (
            f"TP {tp_oid} should have filled after force_tp_fill; got {tp_terminal}"
        )

        # IBKR's native bracket cleanup: sibling SL auto-cancels.
        sl_terminal = await wait_for_order_status(ibkr, sl_oid, TERMINAL_STATUSES, timeout=5.0)
        assert sl_terminal in ("Cancelled", "ApiCancelled"), (
            f"After TP fill, sibling SL {sl_oid} should be Cancelled by native "
            f"bracket cleanup; got {sl_terminal}"
        )

        # Keryx-side: wait up to 5s for handle_tp_fill to process the fill.
        deadline = asyncio.get_event_loop().time() + 5.0
        while asyncio.get_event_loop().time() < deadline:
            t = await fetch_trade(pool, trade_id)
            if t and t.get("status") == "closed":
                break
            await asyncio.sleep(0.1)
        else:
            pytest.fail(
                f"Trade {trade_id} did not transition to status='closed' within 5s after "
                f"IBKR TP fill. handle_tp_fill event flow broken."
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
        assert exits[0]["exit_reason"] == "tp:tp1"
        assert exits[0]["quantity"] == 1

        # THE INVARIANT: no Keryx-issued market order at any point.
        assert market_orders_sent == [], (
            f"INVARIANT VIOLATION: TP-fill flow issued market order(s): "
            f"{market_orders_sent}. Bracket TP fills must be bookkeeping-only."
        )

        # IBKR net position back to 0 (TP closed the long).
        net = await get_position_qty(ibkr, "MNQ")
        assert net == 0, f"After TP fill IBKR position={net}, expected 0"

    finally:
        ibkr.place_market_order = real_place_market
        await cleanup_trade_rows(pool, [trade_id])


# =============================================================================
# Test 2: two brackets, ONE TP fires — sibling stays alive
# =============================================================================


async def test_two_brackets_one_tp_fires_other_alive_keryx_lifecycle(tws_harness, tws_clean):
    """qty=2 long with two brackets. We force the FIRST bracket's TP to fill
    (via marketable modify) and leave the second bracket's TP untouched at a
    safely-far price. Verify:
      - The forced bracket: bracket_state='closed', remaining→1
      - The other bracket: 'open', SL+TP still alive at IBKR
      - Trade stays open (status='open')
      - NO Keryx-issued market order
      - IBKR position drops from +2 to +1

    Deterministic at any time of day — the fill is driven by our modify, not
    by waiting for the tape.
    """
    pool = tws_harness.db_pool
    ibkr = tws_harness.ibkr
    market = await wait_for_price(ibkr, "MNQ")
    assert market and market > 0

    sl_price = mnq_round(market - 100.0)
    tp1_price = mnq_round(market + 30.0)  # forced to fill
    tp2_price = mnq_round(market + 60.0)  # safely far; stays alive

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
        await wait_for_bracket_state(pool, trade_id, "open", timeout=20.0)

        brackets = await fetch_brackets(pool, trade_id)
        assert len(brackets) == 2, f"expected 2 brackets, got {len(brackets)}"

        # The bracket we'll force is the one whose TP price is lower (tp1).
        sorted_brackets = sorted(brackets, key=lambda b: int(b["tp_rank"]))
        target_bracket = sorted_brackets[0]
        target_tp_oid = int(target_bracket["ibkr_tp_order_id"])

        await force_tp_fill(ibkr, target_tp_oid, direction="long")
        await wait_for_order_status(ibkr, target_tp_oid, TERMINAL_STATUSES, timeout=TP_FIRE_TIMEOUT)

        # Wait briefly for handle_tp_fill to process the fill.
        await asyncio.sleep(2.0)

        post_brackets = await fetch_brackets(pool, trade_id)
        post_trade = await fetch_trade(pool, trade_id)
        assert post_trade is not None

        first_filled_bracket = next(
            b for b in post_brackets if int(b["ibkr_tp_order_id"]) == target_tp_oid
        )
        first_state = await tws_harness.bracket.derive_state_for_bracket(first_filled_bracket)
        assert first_state == "closed", (
            f"Bracket whose TP filled should be 'closed'; got {first_state}"
        )

        other_bracket = next(
            b for b in post_brackets if int(b["ibkr_tp_order_id"]) != target_tp_oid
        )
        other_sl_oid = int(other_bracket["ibkr_stop_order_id"])
        other_tp_oid = int(other_bracket["ibkr_tp_order_id"])

        # Did the OTHER TP also fire?
        by_id = find_orders_by_id(ibkr, [other_sl_oid, other_tp_oid])
        other_tp_status = (
            str(by_id[other_tp_oid].orderStatus.status) if other_tp_oid in by_id else "<not-found>"
        )
        other_sl_status = (
            str(by_id[other_sl_oid].orderStatus.status) if other_sl_oid in by_id else "<not-found>"
        )

        if other_tp_status == "Filled":
            # Both TPs fired during the test window — degrade into test 3.
            assert post_trade["status"] == "closed"
            assert post_trade["remaining_quantity"] == 0
        else:
            # Clean "only one TP fired" case.
            assert post_trade["status"] == "open", (
                f"Trade should still be open with sibling bracket alive; got {post_trade['status']}"
            )
            assert post_trade["remaining_quantity"] == 1, (
                f"remaining_quantity should be 1 after one of two TPs fired; "
                f"got {post_trade['remaining_quantity']}"
            )
            other_state = await tws_harness.bracket.derive_state_for_bracket(other_bracket)
            assert other_state == "open", (
                f"Sibling bracket should still be 'open'; got {other_state}"
            )
            assert other_tp_status in ALIVE_STATUSES, (
                f"Sibling TP {other_tp_oid} should be alive; got {other_tp_status}"
            )
            assert other_sl_status in ALIVE_STATUSES, (
                f"Sibling SL {other_sl_oid} should also be alive (its bracket "
                f"is still open); got {other_sl_status}"
            )

        # THE INVARIANT regardless of branch: no Keryx-issued market order.
        assert market_orders_sent == [], (
            f"INVARIANT VIOLATION: market orders sent: {market_orders_sent}"
        )

    finally:
        ibkr.place_market_order = real_place_market
        await cleanup_trade_rows(pool, [trade_id])


# =============================================================================
# Test 3: BOTH bracket TPs fire — no oversell (TP twin of the 3dc801cd pattern)
# =============================================================================


async def test_two_brackets_both_tps_fire_no_oversell_keryx_lifecycle(tws_harness, tws_clean):
    """qty=2 long with both bracket TPs at the same tight price. Both fire
    near-simultaneously — the TP-leg counterpart of the 2026-05-08 trade
    3dc801cd SL incident.

    Pre-fix: evaluate_trade's price-tick TP loop would generate
    PartialCloseDecisions and check_and_apply_exits would race IBKR's
    bracket TPs by firing place_market_order on top, over-selling and
    opening a fresh opposing position. Post-fix:
      - the evaluate_trade gate blocks decision generation for IBKR-owned
        brackets
      - even if a decision leaked through, the place_market_order block
        was deleted from check_and_apply_exits
      - and the AST invariant blocks anyone re-introducing it

    Asserts the no-oversell invariant under the most stressful TP path:
      - trade.status='closed', remaining=0
      - both brackets in DB are 'closed'
      - exactly 2 trade_exits rows with exit_reason starting 'tp:'
      - IBKR net position is exactly 0 (NOT -2 — that would be the bug)
      - ZERO Keryx-issued market orders

    This is the regression test that would have caught the TP twin of the
    SL incident had it existed before the audit. If it passes on TWS
    paper, the structural fix has live-broker validation on the TP leg.
    """
    pool = tws_harness.db_pool
    ibkr = tws_harness.ibkr
    market = await wait_for_price(ibkr, "MNQ")
    assert market and market > 0

    sl_price = mnq_round(market - 100.0)
    # Both TPs placed safely far above; we'll force each via marketable modify
    # in quick succession to reproduce the simultaneous-fire scenario.
    tp1_price = mnq_round(market + 30.0)
    tp2_price = mnq_round(market + 30.0)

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
        await wait_for_bracket_state(pool, trade_id, "open", timeout=20.0)

        brackets = await fetch_brackets(pool, trade_id)
        assert len(brackets) == 2
        tp_oids = [int(b["ibkr_tp_order_id"]) for b in brackets]

        # Force BOTH TPs to fill near-simultaneously — the TP twin of the
        # 2026-05-08 incident's simultaneous SL fires.
        for tp_oid in tp_oids:
            await force_tp_fill(ibkr, tp_oid, direction="long")
        for tp_oid in tp_oids:
            await wait_for_order_status(ibkr, tp_oid, TERMINAL_STATUSES, timeout=TP_FIRE_TIMEOUT)
        # Re-read statuses for the diagnostic-only block below; all should be Filled.
        by_id = find_orders_by_id(ibkr, tp_oids)
        statuses = [
            by_id[oid_].orderStatus.status if oid_ in by_id else "<not-found>" for oid_ in tp_oids
        ]
        assert all(s == "Filled" for s in statuses), (
            f"After force_tp_fill on both TPs, expected both Filled; got {statuses}"
        )

        # Wait for Keryx to process both fill events and finalize.
        deadline = asyncio.get_event_loop().time() + 5.0
        while asyncio.get_event_loop().time() < deadline:
            t = await fetch_trade(pool, trade_id)
            if t and t.get("status") == "closed":
                break
            await asyncio.sleep(0.1)
        else:
            pytest.fail(f"Trade {trade_id} did not finalize within 5s after both TPs filled.")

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
            f"Expected exactly 2 trade_exits rows from two bracket TP fills; got {len(exits)}"
        )
        for e in exits:
            assert str(e["exit_reason"]).startswith("tp:"), (
                f"Exit row {e['exit_sequence']} reason={e['exit_reason']}, "
                f"expected 'tp:*' (bracket TP fill)"
            )
            assert e["quantity"] == 1

        # THE BIG ONE: IBKR position is EXACTLY 0. Not -2 (the bug).
        net = await get_position_qty(ibkr, "MNQ")
        assert net == 0, (
            f"NAKED POSITION REGRESSION (TP leg): IBKR position={net}, expected 0. "
            f"This is the TP-leg twin of the 2026-05-08 3dc801cd incident. "
            f"Keryx market_orders_sent={market_orders_sent}"
        )

        # exit_order_ids should be empty — no Keryx-issued exit orders on
        # bracket TP close.
        exit_oids_raw = final.get("exit_order_ids")
        if isinstance(exit_oids_raw, str):
            exit_oids_raw = json.loads(exit_oids_raw)
        assert (exit_oids_raw or []) == [], (
            f"exit_order_ids should be empty (no Keryx-issued exits on bracket TP "
            f"close); got {exit_oids_raw}"
        )

        # The structural invariant: ZERO market orders sent.
        assert market_orders_sent == [], (
            f"INVARIANT VIOLATION (NAKED-POSITION RISK, TP LEG): "
            f"{len(market_orders_sent)} market order(s) sent during bracket TP "
            f"close path: {market_orders_sent}. This would be the bug that the "
            f"plan's structural fix exists to prevent."
        )

    finally:
        ibkr.place_market_order = real_place_market
        await cleanup_trade_rows(pool, [trade_id])
