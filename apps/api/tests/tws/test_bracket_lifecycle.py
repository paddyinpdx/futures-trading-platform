"""End-to-end bracket lifecycle tests against a localhost TWS paper account.

These tests exercise the real production wiring: real IBKRClient connected
to real TWS, real BracketController, real IBKRExecutionService, real DB
(testcontainer with the full migration set applied). The mock-based unit
suite cannot catch broker-contract bugs (fill-callback drift, OCA
semantics, bracket_state CAS races) — these can.

Each test inserts a trade row using the production INSERT (no
bracket_state override, so the column default applies) and drives it
through the bracket lifecycle, asserting both DB state and IBKR-side
state.

Assertion strategy: rather than scanning openTrades() and checking
against expected order types (fragile against IB's cache lag for filled
parents and against any residual orders from prior tests), each test
pulls the specific orderIds the bracket controller persisted into the
DB and verifies their type, status, and price attributes at IBKR. This
avoids both false positives (residual orders inflating counts) and
false negatives (cache propagation delays).

See tests/tws/README.md for setup and operational notes.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from tests.tws._helpers import (
    cleanup_trade_rows,
    fetch_trade,
    find_orders_by_id,
    insert_trade_row_default,
    stop_price_from,
    wait_for_bracket_state,
)


# IBKR statuses that mean "the order is working/protective at the broker".
ALIVE_STATUSES = ("Submitted", "PreSubmitted", "PendingSubmit", "ApiPending")
# IBKR statuses that mean "the order is finished — it will not fill or protect".
TERMINAL_STATUSES = ("Cancelled", "ApiCancelled", "Inactive", "Filled")


def _all_oca_order_ids(trade: dict) -> tuple[int, list[int]]:
    """Pull (stop_oid, [tp_oids]) from a trade row, normalizing JSONB-as-string."""
    stop_oid = int(trade["stop_order_id"])
    tp_ids_raw = trade["tp_order_ids"]
    if isinstance(tp_ids_raw, str):
        tp_ids_raw = json.loads(tp_ids_raw)
    return stop_oid, [int(k) for k in tp_ids_raw.keys()]


def _format_trade_log(leg) -> str:
    """Render a Trade's IBKR-side event log for diagnostics.

    Includes status, message, errorCode, and timestamp where available.
    Used in failure messages so we see *why* IBKR rejected (or otherwise
    moved) an order, not just the resulting status string.
    """
    entries = list(getattr(leg, "log", []) or [])
    if not entries:
        return "  (no log entries)"
    lines = []
    for e in entries:
        msg = (getattr(e, "message", "") or "").strip()
        code = getattr(e, "errorCode", None)
        ts = getattr(e, "time", None)
        prefix = f"  [{e.status}]"
        if code:
            prefix += f" code={code}"
        if ts:
            prefix += f" t={ts}"
        lines.append(f"{prefix} {msg}")
    return "\n".join(lines)


def _assert_alive(by_id: dict, oids: list[int]) -> None:
    """Each looked-up OCA leg must be in a working state at IBKR.

    Catches the failure mode where exits got placed but were immediately
    cancelled, rejected, or filled prematurely. On failure, dumps the leg's
    IBKR-side log so the rejection reason is visible — without that, an
    AssertionError of "status='ValidationError'" is uninformative.

    Note on transient ``ValidationError``: IBKR codes 2100-2169 are warnings,
    not rejections (e.g., 2109 "Attribute 'Outside Regular Trading Hours' is
    ignored… PlaceOrder is now being processed"). When a warning fires,
    ib_async briefly sets ``orderStatus.status='ValidationError'`` because
    that's the latest log event, then it settles to PendingSubmit/PreSubmitted
    as the order keeps progressing. ``_wait_legs_alive`` handles that race;
    direct callers of this function should use that wrapper instead.
    """
    for oid in oids:
        leg = by_id[oid]
        status = leg.orderStatus.status
        if status in ALIVE_STATUSES:
            continue
        order = leg.order
        raise AssertionError(
            f"OCA leg orderId={oid} ({order.orderType} {order.action} "
            f"qty={order.totalQuantity} "
            f"lmt={getattr(order, 'lmtPrice', None)} "
            f"aux={getattr(order, 'auxPrice', None)} "
            f"ocaGroup={order.ocaGroup!r} ocaType={order.ocaType}) "
            f"status={status!r}, expected one of {ALIVE_STATUSES}\n"
            f"IBKR trade log:\n{_format_trade_log(leg)}"
        )


async def _wait_legs_alive(ibkr, oids: list[int], timeout: float = 3.0) -> dict:
    """Poll until every leg is in a working state, then return the lookup dict.

    Wraps ``_assert_alive`` with a bounded retry loop. The retry is necessary
    because IBKR's order status can transiently report 'ValidationError'
    immediately after placement when a warning code (2100-2169 range) fires —
    these aren't rejections, the order continues through PendingSubmit/
    PreSubmitted/Submitted and we just need to let ib_async catch up.

    On timeout, raises with the same full diagnostic as ``_assert_alive`` so
    a *real* rejection (status that never settles) still surfaces clearly.
    """
    deadline = asyncio.get_event_loop().time() + timeout
    last_by_id: dict = {}
    while asyncio.get_event_loop().time() < deadline:
        last_by_id = find_orders_by_id(ibkr, oids)
        missing = set(oids) - set(last_by_id.keys())
        if not missing and all(
            last_by_id[oid].orderStatus.status in ALIVE_STATUSES for oid in oids
        ):
            return last_by_id
        await asyncio.sleep(0.1)
    # Timed out — surface the actual cause.
    missing = set(oids) - set(last_by_id.keys())
    if missing:
        raise AssertionError(f"OCA leg orderIds not found at IBKR within {timeout}s: {missing}")
    _assert_alive(last_by_id, oids)
    return last_by_id  # unreachable: _assert_alive always raises here


def _assert_terminal(by_id: dict, oids: list[int]) -> None:
    """Each looked-up OCA leg must be in a terminal state at IBKR.

    Used in close/modify tests to verify cancel-cascade reached the broker —
    not just "no longer in openTrades" (which would also be true if the
    cache simply hadn't updated).
    """
    for oid in oids:
        leg = by_id[oid]
        status = leg.orderStatus.status
        assert status in TERMINAL_STATUSES, (
            f"OCA leg orderId={oid} ({leg.order.orderType}) status={status!r}, "
            f"expected one of {TERMINAL_STATUSES} (cancelled/filled)"
        )


def _ibkr_net_position(ibkr, ticker: str) -> int:
    """Net position quantity at IBKR for a ticker. 0 if no position."""
    for pos in ibkr._ib.positions():
        if pos.contract.symbol == ticker:
            return int(pos.position)
    return 0


pytestmark = pytest.mark.asyncio


# =============================================================================
# Test 1: Regression for trade bdb706db (today's naked-position bug)
# =============================================================================


async def test_full_lifecycle_from_default_state(tws_harness, tws_clean):
    """Production INSERT path → submit → fill → exits live + position open.

    Regression for trade bdb706db (2026-04-28): migration 137 set
    bracket_state's column default to 'closed', so production INSERTs
    started new trades in 'closed'. submit_bracket's CAS to
    'awaiting_entry' silently failed; parent placed; on_entry_fill's CAS
    to 'placing_exits' silently failed; no exits placed. Position naked.

    Asserts the full chain end-to-end:
      - INSERT lands in pending|closed (whichever is the current default)
      - submit_bracket → on_entry_fill → bracket_state='open' in DB
      - stop + 2 TPs persisted to DB
      - Each persisted ID exists at IBKR with correct order type
      - Each is in a working/protective state (not Cancelled/Filled)
      - All 3 legs share a single non-empty OCA group
      - IBKR actually holds a +2 MNQ long position (parent really filled)
    """
    pool = tws_harness.db_pool
    ibkr = tws_harness.ibkr
    ref = ibkr.get_price("MNQ")
    assert ref is not None and ref > 0, "MNQ price not yet streaming from TWS"

    trade_id = await insert_trade_row_default(
        pool,
        ticker="MNQ",
        direction="long",
        entry_price=ref,
        quantity=2,
        stop_price=ref - 30.0,
        tp1_price=ref + 30.0,
        tp2_price=ref + 60.0,
    )

    try:
        before = await fetch_trade(pool, trade_id)
        assert before is not None
        assert before["bracket_state"] in ("pending", "closed"), (
            f"production INSERT should land in pending (post-#138) or closed "
            f"(pre-#138); got {before['bracket_state']!r}"
        )

        entry_oid = await tws_harness.bracket.submit_bracket(
            before, stop_price=stop_price_from(before)
        )
        assert entry_oid is not None, "submit_bracket returned None — parent placement failed"

        after = await wait_for_bracket_state(pool, trade_id, "open", timeout=20.0)

        assert after["entry_order_id"] is not None
        stop_oid, tp_oids = _all_oca_order_ids(after)
        assert len(tp_oids) == 2, f"expected 2 TP IDs in DB, got {tp_oids}"
        all_oca_ids = [stop_oid, *tp_oids]

        # Look up the persisted IDs at IBKR — settle past any benign IBKR
        # warning codes (2100-2169) that briefly report ValidationError.
        by_id = await _wait_legs_alive(ibkr, all_oca_ids)

        # Type check: stop is STP, both TPs are LMT.
        assert by_id[stop_oid].order.orderType == "STP", (
            f"stop {stop_oid} type={by_id[stop_oid].order.orderType}, expected STP"
        )
        for tp_oid in tp_oids:
            assert by_id[tp_oid].order.orderType == "LMT", (
                f"TP {tp_oid} type={by_id[tp_oid].order.orderType}, expected LMT"
            )

        # All legs share one non-empty OCA group.
        oca_groups = {by_id[oid].order.ocaGroup for oid in all_oca_ids}
        assert len(oca_groups) == 1 and oca_groups != {""}, (
            f"expected single non-empty OCA group across stop+TPs, got {oca_groups}"
        )

        # IBKR confirms the position is real. If the parent never filled
        # but Keryx mistakenly thought it did, this catches it.
        net = _ibkr_net_position(ibkr, "MNQ")
        assert net == 2, f"IBKR MNQ position={net}, expected +2 (long)"

    finally:
        await cleanup_trade_rows(pool, [trade_id])


# =============================================================================
# Test 2: Modify path — cancel-and-replace
# =============================================================================


async def test_request_modify_replaces_oca_at_new_stop(tws_harness, tws_clean):
    """Modify a live bracket → old stop terminal at IBKR, new stop alive at new price.

    request_modify implements cancel-and-replace because IBKR rejects
    in-place modifies on OCA children (Error 10326). Asserts both
    halves of the contract:
      - the OLD stop is in a terminal state at IBKR (cascade cancel reached it)
      - the NEW stop is alive at the requested price
      - the surviving TP legs (also rebuilt as part of the cancel-and-replace)
        are alive at IBKR too
    """
    pool = tws_harness.db_pool
    ibkr = tws_harness.ibkr
    ref = ibkr.get_price("MNQ")
    assert ref is not None and ref > 0

    trade_id = await insert_trade_row_default(
        pool,
        ticker="MNQ",
        entry_price=ref,
        quantity=2,
        stop_price=ref - 30.0,
        tp1_price=ref + 30.0,
        tp2_price=ref + 60.0,
    )

    try:
        trade = await fetch_trade(pool, trade_id)
        await tws_harness.bracket.submit_bracket(trade)
        await wait_for_bracket_state(pool, trade_id, "open", timeout=20.0)

        before = await fetch_trade(pool, trade_id)
        old_stop_oid, old_tp_oids = _all_oca_order_ids(before)

        new_stop_price = ref - 20.0  # tighter
        ok = await tws_harness.bracket.request_modify(trade_id, new_stop_price=new_stop_price)
        assert ok is True, "request_modify returned False — broker rejected"

        after = await fetch_trade(pool, trade_id)
        assert after["bracket_state"] == "open"
        new_stop_oid, new_tp_oids = _all_oca_order_ids(after)

        assert new_stop_oid != old_stop_oid, (
            "stop_order_id unchanged — modify is supposed to cancel-and-replace"
        )

        # Old OCA legs must be terminal at IBKR (cancel cascade reached them).
        old_ids = [old_stop_oid, *old_tp_oids]
        old_lookup = find_orders_by_id(ibkr, old_ids)
        missing_old = set(old_ids) - set(old_lookup.keys())
        assert not missing_old, f"old OCA legs not found at IBKR: {missing_old}"
        _assert_terminal(old_lookup, old_ids)

        # New OCA legs must be alive at IBKR.
        new_ids = [new_stop_oid, *new_tp_oids]
        new_lookup = await _wait_legs_alive(ibkr, new_ids)

        # New stop's price matches the request (within one tick — marketability
        # adjust may shift by a single MNQ tick of 0.25 if needed).
        new_stop_trade = new_lookup[new_stop_oid]
        assert new_stop_trade.order.orderType == "STP"
        assert abs(new_stop_trade.order.auxPrice - new_stop_price) < 0.5, (
            f"new stop price not at IBKR: expected ~{new_stop_price}, "
            f"got {new_stop_trade.order.auxPrice}"
        )

    finally:
        await cleanup_trade_rows(pool, [trade_id])


# =============================================================================
# Test 3: Close path — cancel cascade + flatten
# =============================================================================


async def test_request_close_cancels_oca_and_flattens(tws_harness, tws_clean):
    """Close a live bracket → all OCA legs terminal at IBKR, position back to 0.

    Verifies the close contract end-to-end:
      - capture pre-close OCA leg IDs (from DB)
      - request_close cancels the OCA group (cascade) and posts a market exit
      - after a brief wait: each pre-close leg is terminal at IBKR
      - IBKR position is flat (market exit filled)
      - DB row is in a closing/closed-ish bracket_state
    """
    pool = tws_harness.db_pool
    ibkr = tws_harness.ibkr
    ref = ibkr.get_price("MNQ")
    assert ref is not None and ref > 0

    trade_id = await insert_trade_row_default(
        pool,
        ticker="MNQ",
        entry_price=ref,
        quantity=2,
        stop_price=ref - 30.0,
        tp1_price=ref + 30.0,
        tp2_price=ref + 60.0,
    )

    try:
        trade = await fetch_trade(pool, trade_id)
        await tws_harness.bracket.submit_bracket(trade)
        await wait_for_bracket_state(pool, trade_id, "open", timeout=20.0)

        # Capture OCA leg IDs BEFORE close — they should all become terminal.
        opened = await fetch_trade(pool, trade_id)
        stop_oid, tp_oids = _all_oca_order_ids(opened)
        all_oca_ids = [stop_oid, *tp_oids]

        ok = await tws_harness.bracket.request_close(opened)
        assert ok is True

        # Allow time for: (a) cascade-cancel to terminate the OCA legs,
        # (b) the market exit to fill and flatten the position. 2s is
        # generous on paper accounts during RTH.
        await asyncio.sleep(2.0)

        # Pre-close OCA legs must all be terminal.
        by_id = find_orders_by_id(ibkr, all_oca_ids)
        missing = set(all_oca_ids) - set(by_id.keys())
        assert not missing, f"OCA legs missing from IBKR cache: {missing}"
        _assert_terminal(by_id, all_oca_ids)

        # Position is flat (market exit filled).
        net = _ibkr_net_position(ibkr, "MNQ")
        assert net == 0, f"IBKR MNQ position={net} after close, expected 0 (flat)"

        # DB row reflects the close path.
        after = await fetch_trade(pool, trade_id)
        assert after["bracket_state"] in ("closing", "closed", "closed_emergency"), (
            f"bracket_state={after['bracket_state']!r}, expected closing-ish after close"
        )

    finally:
        await cleanup_trade_rows(pool, [trade_id])


# =============================================================================
# Test 4: TP edit "reduce 2 to 1" — regression for green-toast bug
# =============================================================================


async def test_tp_edit_reduce_two_to_one_keeps_bracket_alive(tws_harness, tws_clean):
    """Reduce 2 real TPs to 1 (partial qty) → OCA stays at stop + 2 LMTs.

    Regression for trade 7b3813bf...: user dropped TP2 in the Edit Target
    modal, saw a green-success toast but IBKR cancelled BOTH TPs. The
    fix relies on pad_targets_with_placeholders returning [real, placeholder]
    so the router has 2 prices to pass to request_modify.

    Covers the *partial-qty* edit path: TP qtys stay partitioned (1+1),
    OCA has stop + 2 LMTs (real + unreachable placeholder). The
    *full-qty* variant — TP1 captures full position qty — produces a
    different OCA shape (stop + 1 TP, placeholder dropped by trim) and
    is covered by test_tp_edit_full_qty_single_tp_yields_stop_and_one_tp.

    Drives the post-router path: request_modify(new_tp_prices=[real, placeholder]).
    Verifies: post-modify OCA has stop + 2 LMT alive, with prices
    matching the real target + an unreachable placeholder.
    """
    pool = tws_harness.db_pool
    ibkr = tws_harness.ibkr
    ref = ibkr.get_price("MNQ")
    assert ref is not None and ref > 0

    trade_id = await insert_trade_row_default(
        pool,
        ticker="MNQ",
        entry_price=ref,
        quantity=2,
        stop_price=ref - 30.0,
        tp1_price=ref + 30.0,
        tp2_price=ref + 60.0,
    )

    try:
        trade = await fetch_trade(pool, trade_id)
        await tws_harness.bracket.submit_bracket(trade)
        await wait_for_bracket_state(pool, trade_id, "open", timeout=20.0)

        # The router builds new_tp_prices via pad_targets_with_placeholders;
        # we mirror that shape here so the controller sees the post-padded form.
        new_tp_real = ref + 20.0
        placeholder_price = ref + 1500.0  # PLACEHOLDER_TP_POINTS[1]
        ok = await tws_harness.bracket.request_modify(
            trade_id, new_tp_prices=[new_tp_real, placeholder_price]
        )
        assert ok is True, "request_modify returned False — broker rejected"

        after = await fetch_trade(pool, trade_id)
        assert after["bracket_state"] == "open"
        stop_oid, tp_oids = _all_oca_order_ids(after)

        assert len(tp_oids) == 2, (
            f"OCA group corrupted: expected 2 TP slots after reduce-to-1 "
            f"(real + placeholder), got {tp_oids}. This is the green-toast bug pattern."
        )

        all_oca_ids = [stop_oid, *tp_oids]
        by_id = await _wait_legs_alive(ibkr, all_oca_ids)

        assert by_id[stop_oid].order.orderType == "STP"
        for tp_oid in tp_oids:
            assert by_id[tp_oid].order.orderType == "LMT"

        # TP prices: one is the real target, one is the unreachable placeholder.
        tp_prices = sorted(by_id[oid].order.lmtPrice for oid in tp_oids)
        assert abs(tp_prices[0] - new_tp_real) < 0.5, (
            f"real TP price not at IBKR: expected ~{new_tp_real}, got {tp_prices[0]}"
        )
        assert tp_prices[1] >= ref + 1000.0, (
            f"placeholder TP not in unreachable range: got {tp_prices[1]}"
        )

    finally:
        await cleanup_trade_rows(pool, [trade_id])


# =============================================================================
# Test 5: TP edit "single TP at full position qty" — Option A path
# =============================================================================


async def test_tp_edit_full_qty_single_tp_yields_stop_and_one_tp(tws_harness, tws_clean):
    """Single TP at full position qty → OCA = stop + 1 TP (placeholder trimmed).

    Headline case for the Option A change to pad_targets_with_placeholders:
    when the user submits one TP that captures the full position qty
    (e.g., 2-contract long with TP1 qty=2), the helper returns
    [TP1 qty=position_qty, placeholder qty=1] — non-partition. The
    bracket controller's _build_exit_legs trim drops the placeholder
    before broker placement (total_tp_qty > position_qty), leaving
    stop qty=N + 1 LMT qty=N at the OCA group. When the LMT fills its
    full quantity, IBKR REDUCE_WITH_BLOCK reduces stop N→0 (cancelled).

    Same broker mechanic as the position_qty==1 path that's been in
    production since the bracket redesign — this test extends coverage
    to multi-contract trades.

    Drives the post-router path: writes the post-pad exit_settings
    directly to DB (qty=2 real + qty=1 placeholder at +1500), then
    calls request_modify with the matching price list.
    """
    pool = tws_harness.db_pool
    ibkr = tws_harness.ibkr
    ref = ibkr.get_price("MNQ")
    assert ref is not None and ref > 0

    trade_id = await insert_trade_row_default(
        pool,
        ticker="MNQ",
        entry_price=ref,
        quantity=2,
        stop_price=ref - 30.0,
        tp1_price=ref + 30.0,
        tp2_price=ref + 60.0,
    )

    try:
        trade = await fetch_trade(pool, trade_id)
        await tws_harness.bracket.submit_bracket(trade)
        await wait_for_bracket_state(pool, trade_id, "open", timeout=20.0)

        # Simulate the router writing the post-pad exit_settings: TP1 captures
        # full position qty=2, placeholder qty=1 at +1500. Mirrors what
        # pad_targets_with_placeholders([{qty:2}], 2) produces under Option A.
        from services.trading._placeholder_tp import (
            PLACEHOLDER_LEVEL,
            PLACEHOLDER_ORIGIN,
            PLACEHOLDER_TP_POINTS,
        )

        new_tp_real = ref + 20.0
        placeholder_price = ref + PLACEHOLDER_TP_POINTS[1]
        new_exit_settings = json.dumps(
            {
                "stop_loss": {"price": ref - 30.0},
                "targets": [
                    {
                        "level": "custom",
                        "points": 20.0,
                        "level_price": new_tp_real,
                        "quantity": 2,
                        "origin": "manual",
                        "status": "pending",
                    },
                    {
                        "level": PLACEHOLDER_LEVEL,
                        "points": PLACEHOLDER_TP_POINTS[1],
                        "level_price": placeholder_price,
                        "quantity": 1,
                        "origin": PLACEHOLDER_ORIGIN,
                        "status": "pending",
                    },
                ],
            }
        )
        async with pool.acquire() as conn:
            await conn.execute(
                "UPDATE trades SET exit_settings = $1::jsonb WHERE id = $2",
                new_exit_settings,
                trade_id,
            )

        ok = await tws_harness.bracket.request_modify(
            trade_id, new_tp_prices=[new_tp_real, placeholder_price]
        )
        assert ok is True, "request_modify returned False — broker rejected"

        after = await fetch_trade(pool, trade_id)
        assert after["bracket_state"] == "open"
        stop_oid, tp_oids = _all_oca_order_ids(after)

        # Headline assertion: bracket controller's trim should drop the
        # placeholder (total_tp_qty=3 > position_qty=2), so DB persists
        # only the real TP's order_id.
        assert len(tp_oids) == 1, (
            f"Option A: full-qty single TP should produce 1 TP child at IBKR "
            f"after controller trim, got {tp_oids}. If 2: trim isn't dropping "
            f"the placeholder. If 0: TP placement failed."
        )

        all_oca_ids = [stop_oid, *tp_oids]
        by_id = await _wait_legs_alive(ibkr, all_oca_ids)

        assert by_id[stop_oid].order.orderType == "STP"
        tp_leg = by_id[tp_oids[0]]
        assert tp_leg.order.orderType == "LMT"

        # Both legs share one OCA group (so REDUCE_WITH_BLOCK cancels stop on TP fill).
        oca_groups = {by_id[oid].order.ocaGroup for oid in all_oca_ids}
        assert len(oca_groups) == 1 and oca_groups != {""}, (
            f"expected single non-empty OCA group across stop+TP, got {oca_groups}"
        )

        # TP qty matches the full position so a fill closes everything in one shot.
        assert tp_leg.order.totalQuantity == 2, (
            f"TP qty={tp_leg.order.totalQuantity}, expected 2 (full position)"
        )
        assert by_id[stop_oid].order.totalQuantity == 2, (
            f"stop qty={by_id[stop_oid].order.totalQuantity}, expected 2"
        )

        # Real TP price matches the request (within one tick).
        assert abs(tp_leg.order.lmtPrice - new_tp_real) < 0.5, (
            f"TP price not at IBKR: expected ~{new_tp_real}, got {tp_leg.order.lmtPrice}"
        )

    finally:
        await cleanup_trade_rows(pool, [trade_id])


# =============================================================================
# Test 6: Structural — every OCA leg carries ocaType=2 (reduce-with-block)
# =============================================================================


async def test_oca_legs_carry_reduce_with_block_flag(tws_harness, tws_clean):
    """Every OCA child placed by Keryx has ocaType=2 (reduce-with-block) set.

    The architecture depends on ocaType=2: when one leg fills, IBKR
    auto-reduces the others' qty server-side (vs ocaType=1 which would
    *cancel* siblings outright). With ocaType=1, a TP1 fill on a
    2-contract bracket would orphan TP2 and leave the trade protected
    only by the (wrongly-sized) stop.

    Scope — this is a STRUCTURAL test:
      - Verifies Keryx sends the correct ocaType flag on every OCA leg.
      - Verifies the OCA group string is non-empty.
    Does NOT verify:
      - That IBKR actually honors ocaType=2 at fill time. That's
        documented IBKR API behavior and is separately verified by
        scripts/ibkr_bracket_probe.py:fill-cascade. Forcing a TP fill
        in this test layer isn't reliable: the bracket controller's
        marketability check correctly nudges any below-market long-TP
        back above market, so it can't be marketable on arrival.

    A regression here = Keryx code drifted to ocaType=1 or ocaType=3,
    which would silently break partial-fill behavior in production.
    """
    pool = tws_harness.db_pool
    ibkr = tws_harness.ibkr
    ref = ibkr.get_price("MNQ")
    assert ref is not None and ref > 0

    trade_id = await insert_trade_row_default(
        pool,
        ticker="MNQ",
        direction="long",
        entry_price=ref,
        quantity=2,
        stop_price=ref - 30.0,
        tp1_price=ref + 30.0,
        tp2_price=ref + 60.0,
    )

    try:
        trade = await fetch_trade(pool, trade_id)
        await tws_harness.bracket.submit_bracket(trade)
        opened = await wait_for_bracket_state(pool, trade_id, "open", timeout=20.0)

        stop_oid, tp_oids = _all_oca_order_ids(opened)
        all_oca_ids = [stop_oid, *tp_oids]
        by_id = find_orders_by_id(ibkr, all_oca_ids)
        missing = set(all_oca_ids) - set(by_id.keys())
        assert not missing, f"orderIds not found at IBKR: {missing}"

        for oid in all_oca_ids:
            order = by_id[oid].order
            assert order.ocaType == 2, (
                f"OCA leg {oid} ({order.orderType}) ocaType={order.ocaType}, "
                f"expected 2 (reduce-with-block)"
            )
            assert order.ocaGroup, f"OCA leg {oid} has empty ocaGroup — won't actually OCA"

    finally:
        await cleanup_trade_rows(pool, [trade_id])
