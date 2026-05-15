"""TWS integration tests for the broker-aware pending-order flow.

Manual pending orders are placed at IBKR as live LMTs (not Keryx-only
placeholders), with the same UUID-and-row mutated in place when the LMT fills.

What no mock test can verify (and these tests can):
- ib_async accepts the LMT field shape Keryx constructs at submit_bracket time.
- The LMT actually shows working at IBKR with the requested params.
- request_close on an `awaiting_entry` row cancels that working LMT (the cancel
  path the router calls from /trades/{id}/cancel).
- The cancel-and-recreate cycle (router's update_pending_trade for parent-relevant
  edits): old order goes terminal at IBKR, new order alive at new params, and the
  reset_pending_for_resubmit + submit_bracket sequence is accepted in that order.
- A marketable LMT genuinely fills, on_entry_fill fires through the wired
  callback chain, activate_pending_to_open atomically flips status pending→open
  alongside bracket_state, and the bracket lands fully assembled at IBKR.

See tests/tws/README.md for setup. Each test uses qty=1 MNQ (~$2/test on paper).
"""

from __future__ import annotations

import asyncio
from decimal import Decimal

import pytest

from tests.tws._helpers import (
    ALIVE_STATUSES,
    TERMINAL_STATUSES,
    cleanup_trade_rows,
    fetch_brackets,
    fetch_trade,
    find_orders_by_id,
    insert_pending_trade_row,
    stop_price_from,
    wait_for_bracket_state,
)


pytestmark = pytest.mark.asyncio


# =============================================================================
# Helpers (local — wait-status probe specific to this file)
# =============================================================================


async def _wait_status_at_ibkr(ibkr, order_id: int, expected_set: tuple, timeout: float = 5.0):
    """Poll until an order's IBKR status is in expected_set, or timeout."""
    deadline = asyncio.get_event_loop().time() + timeout
    last_status = "<unknown>"
    while asyncio.get_event_loop().time() < deadline:
        by_id = find_orders_by_id(ibkr, [order_id])
        leg = by_id.get(order_id)
        if leg is not None:
            last_status = leg.orderStatus.status
            if last_status in expected_set:
                return leg
        await asyncio.sleep(0.1)
    raise AssertionError(
        f"order {order_id} status={last_status!r} after {timeout}s, expected one of {expected_set}"
    )


# =============================================================================
# Test 1: round trip — pending LMT placed and cancelled
# =============================================================================


async def test_pending_lmt_placed_and_cancelled_via_request_close(tws_harness, tws_clean):
    """Manual-pending happy path + cancel: end-to-end broker contract.

    submit_bracket on a status='pending' / bracket_state='pending' row places a
    real LMT at IBKR. The order shows working with the exact params Keryx sent.
    request_close on the row (the cancel path /trades/{id}/cancel uses) sends
    cancelOrder; IBKR moves the order to terminal and Keryx persists
    bracket_state='cancelled' via _cancel_parent_only.
    """
    pool = tws_harness.db_pool
    ibkr = tws_harness.ibkr
    ref = ibkr.get_price("MNQ")
    assert ref is not None and ref > 0, "MNQ price not yet streaming from TWS"

    # Long LMT well below market — won't fill, just sits working.
    limit_price = round(ref - 200.0, 2)

    trade_id = await insert_pending_trade_row(
        pool,
        ticker="MNQ",
        direction="long",
        limit_price=limit_price,
        quantity=1,
    )

    try:
        before = await fetch_trade(pool, trade_id)
        assert before is not None
        assert before["status"] == "pending"
        # Pre-submit: no trade_brackets rows exist yet (create_pending_trade
        # only writes the trades row; submit_bracket adds the bracket rows).
        pre_brackets = await pool.fetch(
            "SELECT id FROM trade_brackets WHERE trade_id = $1", trade_id
        )
        assert pre_brackets == []

        entry_oid = await tws_harness.bracket.submit_bracket(
            before, stop_price=stop_price_from(before), entry_limit_price=limit_price
        )
        assert entry_oid is not None, "submit_bracket returned None — parent placement failed"

        # Post-submit: trade.status stays 'pending'; per-bracket derived state
        # converges to 'awaiting_entry' once IBKR's openOrderEvent populates
        # the client's order cache (race-prone — poll briefly).
        after_submit = await fetch_trade(pool, trade_id)
        assert after_submit["status"] == "pending"
        post_brackets = await fetch_brackets(pool, trade_id)
        deadline = asyncio.get_event_loop().time() + 3.0
        last_states: dict[int, str] = {}
        while asyncio.get_event_loop().time() < deadline:
            last_states = {
                b["tp_rank"]: await tws_harness.bracket.derive_state_for_bracket(b)
                for b in post_brackets
            }
            if all(s == "awaiting_entry" for s in last_states.values()):
                break
            await asyncio.sleep(0.1)
        assert all(s == "awaiting_entry" for s in last_states.values()), (
            f"per-bracket derived state did not converge to 'awaiting_entry' "
            f"within 3s; last seen={last_states}"
        )
        bracket_rows = await pool.fetch(
            "SELECT ibkr_entry_order_id FROM trade_brackets WHERE trade_id = $1 ORDER BY tp_rank",
            trade_id,
        )
        persisted_oids = {
            int(r["ibkr_entry_order_id"]) for r in bracket_rows if r["ibkr_entry_order_id"]
        }
        assert entry_oid in persisted_oids, (
            f"submit_bracket returned {entry_oid} but trade_brackets entry "
            f"order ids are {sorted(persisted_oids)}"
        )
        # status remains 'pending' — only flips to 'open' on fill.
        assert after_submit["status"] == "pending"

        # Verify the LMT is alive at IBKR with the exact params Keryx sent.
        leg = await _wait_status_at_ibkr(ibkr, entry_oid, ALIVE_STATUSES, timeout=5.0)
        assert leg.order.orderType == "LMT", (
            f"expected LMT, got {leg.order.orderType} (entry order should be a limit)"
        )
        assert leg.order.action == "BUY", f"expected BUY for long, got {leg.order.action}"
        assert int(leg.order.totalQuantity) == 1
        assert abs(float(leg.order.lmtPrice) - limit_price) < 0.5, (
            f"limit price not at IBKR: expected {limit_price}, got {leg.order.lmtPrice}"
        )

        # Now cancel via the same call the cancel_pending_trade router makes.
        ok = await tws_harness.bracket.request_close(after_submit)
        assert ok is True, "request_close on awaiting_entry returned False"

        # IBKR should move it to terminal; Keryx persists bracket_state='cancelled'.
        await _wait_status_at_ibkr(ibkr, entry_oid, TERMINAL_STATUSES, timeout=5.0)

        after_cancel = await fetch_trade(pool, trade_id)
        assert after_cancel["status"] == "cancelled", (
            f"status={after_cancel['status']!r}, expected 'cancelled' after _cancel_parent_only"
        )

    finally:
        await cleanup_trade_rows(pool, [trade_id])


# =============================================================================
# Test 2: edit cancel-and-recreate — old terminal, new alive
# =============================================================================


# Reruns for vol-induced ValidationError: the LMT's limit_price can land
# outside valid tick boundaries when price ticks fast between construction
# and submission. A retry samples a fresh price snapshot.
@pytest.mark.flaky(reruns=1, reruns_delay=10)
async def test_pending_edit_cancel_and_recreate_at_broker(tws_harness, tws_clean):
    """Edit-pending parent-relevant change: cancel-and-recreate at IBKR.

    Drives the orchestration the update_pending_trade router uses for
    parent-relevant edits (limit_price/quantity/direction):
      1. request_close cancels the old LMTs and flips trade_brackets rows
         to bracket_state='cancelled'.
      2. reset_pending_for_resubmit restores trades.bracket_state='pending'
         AND deletes the cancelled trade_brackets rows so the next
         submit_bracket's INSERT into (trade_id, tp_rank) succeeds.
      3. submit_bracket places fresh LMTs with new params.

    Verifies at IBKR that the OLD order is terminal and the NEW order is alive
    at the new limit price — the contract guarantee from the router-level
    cancel-and-recreate semantics.
    """
    pool = tws_harness.db_pool
    ibkr = tws_harness.ibkr
    ref = ibkr.get_price("MNQ")
    assert ref is not None and ref > 0

    old_limit = round(ref - 200.0, 2)
    new_limit = round(ref - 150.0, 2)

    trade_id = await insert_pending_trade_row(
        pool,
        ticker="MNQ",
        direction="long",
        limit_price=old_limit,
        quantity=1,
    )

    try:
        # Step 1: place initial LMTs.
        before = await fetch_trade(pool, trade_id)
        old_entry_oid = await tws_harness.bracket.submit_bracket(
            before, stop_price=stop_price_from(before), entry_limit_price=old_limit
        )
        assert old_entry_oid is not None
        await _wait_status_at_ibkr(ibkr, old_entry_oid, ALIVE_STATUSES, timeout=5.0)
        old_bracket_rows = await pool.fetch(
            "SELECT ibkr_entry_order_id FROM trade_brackets WHERE trade_id = $1",
            trade_id,
        )
        old_entry_oids = {
            int(r["ibkr_entry_order_id"]) for r in old_bracket_rows if r["ibkr_entry_order_id"]
        }
        assert old_entry_oids, "submit_bracket should have written ibkr_entry_order_ids"

        # Step 2: cancel old at broker (router's first action on edit).
        after_submit = await fetch_trade(pool, trade_id)
        ok = await tws_harness.bracket.request_close(after_submit)
        assert ok is True
        await _wait_status_at_ibkr(ibkr, old_entry_oid, TERMINAL_STATUSES, timeout=5.0)

        # Step 3: reset broker state so submit_bracket's CAS will accept it.
        # Must also drop the cancelled trade_brackets rows or the next INSERT
        # collides on UNIQUE (trade_id, tp_rank).
        reset_row = await tws_harness.trade_repo.reset_pending_for_resubmit(trade_id)
        assert reset_row is not None, "reset_pending_for_resubmit CAS rejected"
        assert reset_row["status"] == "pending"
        leftover = await pool.fetch("SELECT id FROM trade_brackets WHERE trade_id = $1", trade_id)
        assert leftover == [], (
            "reset_pending_for_resubmit must delete cancelled bracket rows so the "
            "next submit_bracket can INSERT fresh ones"
        )

        # Step 4: apply edit (new limit price + matching exit_settings.stop) and resubmit.
        # entry_price on trades is the LMT anchor pre-submit; intended_price on
        # the trade_orders_keryx entry leg gets repopulated by the next
        # submit_bracket, so we don't write to trade_orders_keryx here.
        new_stop = round(new_limit - 30.0, 2)
        async with pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE trades
                SET entry_price = $1,
                    exit_settings = jsonb_set(
                        exit_settings, '{stop_loss,price}', to_jsonb($2::numeric)
                    )
                WHERE id = $3
                """,
                Decimal(str(new_limit)),
                new_stop,
                trade_id,
            )
        edited = await fetch_trade(pool, trade_id)

        new_entry_oid = await tws_harness.bracket.submit_bracket(
            edited, stop_price=stop_price_from(edited), entry_limit_price=new_limit
        )
        assert new_entry_oid is not None, "resubmit returned None"
        assert new_entry_oid not in old_entry_oids, (
            f"new orderId {new_entry_oid} matches one of the old "
            f"{sorted(old_entry_oids)} — submit_bracket reused an order ID rather "
            f"than placing fresh"
        )

        # New leg is alive at IBKR with the new price.
        new_leg = await _wait_status_at_ibkr(ibkr, new_entry_oid, ALIVE_STATUSES, timeout=5.0)
        assert new_leg.order.orderType == "LMT"
        assert new_leg.order.action == "BUY"
        assert abs(float(new_leg.order.lmtPrice) - new_limit) < 0.5, (
            f"new limit not at IBKR: expected {new_limit}, got {new_leg.order.lmtPrice}"
        )

        # DB row + bracket rows reflect the new broker state.
        after_resubmit = await fetch_trade(pool, trade_id)
        assert after_resubmit["status"] == "pending"
        resubmit_brackets = await fetch_brackets(pool, trade_id)
        deadline = asyncio.get_event_loop().time() + 3.0
        resubmit_states: dict[int, str] = {}
        while asyncio.get_event_loop().time() < deadline:
            resubmit_states = {
                b["tp_rank"]: await tws_harness.bracket.derive_state_for_bracket(b)
                for b in resubmit_brackets
            }
            if all(s == "awaiting_entry" for s in resubmit_states.values()):
                break
            await asyncio.sleep(0.1)
        assert all(s == "awaiting_entry" for s in resubmit_states.values()), (
            f"resubmit per-bracket state did not converge to 'awaiting_entry' "
            f"within 3s; last seen={resubmit_states}"
        )
        new_bracket_rows = await pool.fetch(
            "SELECT ibkr_entry_order_id FROM trade_brackets WHERE trade_id = $1 ORDER BY tp_rank",
            trade_id,
        )
        new_entry_oids = {
            int(r["ibkr_entry_order_id"]) for r in new_bracket_rows if r["ibkr_entry_order_id"]
        }
        assert new_entry_oid in new_entry_oids, (
            f"submit_bracket returned {new_entry_oid} but trade_brackets entry "
            f"order ids are {sorted(new_entry_oids)}"
        )
        assert not (new_entry_oids & old_entry_oids), (
            "fresh bracket rows must hold new order IDs — found old "
            f"{sorted(new_entry_oids & old_entry_oids)} still present"
        )

    finally:
        await cleanup_trade_rows(pool, [trade_id])


# =============================================================================
# Test 3: marketable LMT fills → activate_pending_to_open + bracket assembled
# =============================================================================


async def test_pending_marketable_lmt_fills_and_activates_to_open(tws_harness, tws_clean):
    """Marketable LMT fills → on_entry_fill → activate_pending_to_open.

    The on_entry_fill atomicity contract: the same UPDATE that moves
    trades.bracket_state from 'awaiting_entry' to 'open' atomically flips
    status from 'pending' to 'open' for rows that came in via the manual-
    pending path. This test verifies the contract end-to-end:

      1. Create a status='pending' row + LMT priced through the market so it
         fills on arrival.
      2. The wired fill-listener chain (IBKRClient → IBKRExecutionService →
         bracket.on_entry_fill) fires.
      3. activate_pending_to_open flips both fields atomically — no externally
         visible window where bracket_state has advanced but status is still
         'pending'.
      4. The full bracket lands: entry filled, stop + TP(s) alive at IBKR.

    Position size: qty=1 (smallest). Uses MNQ for cheap commissions.
    """
    pool = tws_harness.db_pool
    ibkr = tws_harness.ibkr
    ref = ibkr.get_price("MNQ")
    assert ref is not None and ref > 0

    # Long LMT at +5 ticks above market — IBKR fills immediately at market.
    # MNQ tick is 0.25, so +1.25 is comfortably marketable.
    marketable_limit = round(ref + 5.0, 2)
    stop_price = round(ref - 30.0, 2)
    tp1 = round(ref + 30.0, 2)
    tp2 = round(ref + 60.0, 2)

    trade_id = await insert_pending_trade_row(
        pool,
        ticker="MNQ",
        direction="long",
        limit_price=marketable_limit,
        quantity=1,
        stop_price=stop_price,
        tp1_price=tp1,
        tp2_price=tp2,
    )

    try:
        before = await fetch_trade(pool, trade_id)
        assert before["status"] == "pending"

        entry_oid = await tws_harness.bracket.submit_bracket(
            before, stop_price=stop_price_from(before), entry_limit_price=marketable_limit
        )
        assert entry_oid is not None

        # Wait for the full lifecycle: the activate_pending_to_open transition
        # should land bracket_state='open' (and status='open') once on_entry_fill
        # completes _place_exits_with_defense.
        opened = await wait_for_bracket_state(pool, trade_id, "open", timeout=20.0)

        # Headline atomicity assertion: status flipped during on_entry_fill
        # — no zombie 'pending' state.
        assert opened["status"] == "open", (
            f"status={opened['status']!r}, expected 'open' after fill — "
            "activate_pending_to_open did not flip status atomically"
        )

        # Bracket is fully built: entry filled at IBKR, stop + TPs alive.
        # Under parallel-native-brackets, leg order IDs live on trade_brackets
        # rows, not denormalized columns on trades.
        bracket_rows = await pool.fetch(
            "SELECT ibkr_stop_order_id, ibkr_tp_order_id FROM trade_brackets "
            "WHERE trade_id = $1 ORDER BY tp_rank",
            trade_id,
        )
        stop_oids = [int(r["ibkr_stop_order_id"]) for r in bracket_rows if r["ibkr_stop_order_id"]]
        tp_oids = [int(r["ibkr_tp_order_id"]) for r in bracket_rows if r["ibkr_tp_order_id"]]
        assert len(stop_oids) >= 1, f"expected at least 1 SL at IBKR, got {stop_oids}"
        assert len(tp_oids) >= 1, f"expected at least 1 TP at IBKR, got {tp_oids}"

        # Entry must be Filled (or its ib_async cache equivalent) at IBKR.
        entry_leg = find_orders_by_id(ibkr, [entry_oid]).get(entry_oid)
        assert entry_leg is not None, f"entry order {entry_oid} not found in IBKR cache"
        assert entry_leg.orderStatus.status in ("Filled",) or entry_leg.orderStatus.filled >= 1, (
            f"entry {entry_oid} status={entry_leg.orderStatus.status!r}, expected Filled"
        )

        # Stop + TPs must be alive at IBKR (the bracket's protective state).
        protective_ids = [*stop_oids, *tp_oids]
        prot_lookup = find_orders_by_id(ibkr, protective_ids)
        missing = set(protective_ids) - set(prot_lookup.keys())
        assert not missing, f"protective legs not at IBKR: {missing}"
        for oid in protective_ids:
            assert prot_lookup[oid].orderStatus.status in ALIVE_STATUSES, (
                f"protective leg {oid} ({prot_lookup[oid].order.orderType}) "
                f"status={prot_lookup[oid].orderStatus.status!r}, "
                "expected alive (Submitted/PreSubmitted/etc.)"
            )

        # IBKR confirms the position is real.
        net = 0
        for pos in ibkr._ib.positions():
            if pos.contract.symbol == "MNQ":
                net = int(pos.position)
                break
        assert net == 1, f"IBKR MNQ position={net}, expected +1 (long)"

    finally:
        await cleanup_trade_rows(pool, [trade_id])
