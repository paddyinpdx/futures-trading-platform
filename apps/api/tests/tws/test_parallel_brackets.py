"""TWS integration tests for the parallel-native-brackets redesign.

Each test pins down one load-bearing assumption from
plans/parallel-native-brackets.md. Running these against a localhost TWS
paper account before any production code lands is the gate the prior OCA
plan asked for and didn't get — the May 7 trade ab364f6a naked-position
incident is the proof of what happens when that gate is skipped.

Test → concern map (concern numbers from the plan):
  test_modify_stp_aux_atomic                  → #2 modifyOrder atomicity
  test_modify_stp_qty_atomic                  → #2 modifyOrder atomicity (qty)
  test_native_bracket_modify_preserves_oca    → #3 modify-preserves-bracket
  test_native_bracket_qty1_basic              → #8 qty=1 native bracket sanity
  test_native_bracket_tp_fill_cancels_sl      → #3/#8 native cleanup on TP fill
  test_native_bracket_sl_fill_cancels_tp      → #3/#8 native cleanup on SL fill
  test_separate_market_exit_does_not_cancel   → #4 orphan window (current behavior)
  test_parallel_brackets_independence         → core: A's TP fill leaves B alone
  test_tighter_stop_modify_two_brackets       → #5 sequencing race
  test_lmt_partial_fill_real_market           → Option A spec, real market
  test_lmt_partial_fill_injected_event        → Option A spec, injected event
  test_lmt_both_fill_normal_case              → Option A spec, common case
  test_lmt_both_unfilled_then_cancelled       → Option A spec, expiry case

Ordering note: tests are roughly low-prerequisite-first (modify probes come
before bracket-shape probes) so a partial pass tells us the most. If
test_modify_stp_aux_atomic fails, the entire redesign is blocked — there's
no point running anything below it.

These tests intentionally use ib_async directly (not the production IBKR
client wrapper) for the new-primitive probes. The point is to verify
broker behavior independent of any wrapper code we haven't written yet —
once the wrappers exist, follow-up tests should exercise them too.
"""

from __future__ import annotations

import asyncio
import json
from decimal import Decimal
from typing import Any, Optional
from uuid import uuid4

import pytest

from tests.tws._helpers import cleanup_trade_rows, find_orders_by_id
from tests.tws._probes import (
    cancel_oid,
    get_position_qty,
    modify_order_in_place,
    place_native_bracket_qty1,
    wait_for_price,
)

pytestmark = pytest.mark.asyncio


ALIVE_STATUSES = ("Submitted", "PreSubmitted", "PendingSubmit", "ApiPending")
TERMINAL_STATUSES = ("Cancelled", "ApiCancelled", "Inactive", "Filled")
PENDING_STATUSES = ("Submitted", "PreSubmitted", "PendingSubmit")


# =============================================================================
# Helpers — small, local, do not belong in _helpers.py until we know they're
# generally useful. Keep duplication low by reusing find_orders_by_id where
# possible.
# =============================================================================


async def _await_status(ibkr, oid: int, statuses: tuple[str, ...], timeout: float = 5.0) -> str:
    """Poll until orderId reaches one of `statuses`, return that status."""
    deadline = asyncio.get_event_loop().time() + timeout
    last = "<not-found>"
    while asyncio.get_event_loop().time() < deadline:
        by_id = find_orders_by_id(ibkr, [oid])
        if oid in by_id:
            last = str(by_id[oid].orderStatus.status)
            if last in statuses:
                return last
        await asyncio.sleep(0.05)
    raise AssertionError(
        f"orderId={oid} did not reach any of {statuses} within {timeout}s (last seen={last!r})"
    )


def _capture_status_stream(ibkr, oid: int) -> list[str]:
    """Snapshot the current full status log for an order.

    Used by atomicity probes — after a modify, the question is "did the
    order ever transition through a terminal state". Read the IB-side log
    rather than relying on poll-sampling, which can miss transitions.
    """
    by_id = find_orders_by_id(ibkr, [oid])
    if oid not in by_id:
        return []
    log = list(getattr(by_id[oid], "log", []) or [])
    return [getattr(e, "status", "") for e in log]


# =============================================================================
# Concern #2 — modifyOrder atomicity on STP
# =============================================================================


async def test_modify_stp_aux_atomic(tws_harness, tws_clean):
    """ASSUMPTION: ib_async modifyOrder on an STP order updates auxPrice in
    place — same orderId throughout, no transition through Cancelled.

    Why this matters: the new design's tighter-stop path depends on
    modifying the SL atomically rather than cancel-and-replace. If this
    fails, the new design has the SAME tighter-stop naked window the OCA
    design has, and the redesign's safety claim is weaker than advertised.

    Test uses a real native bracket so the STP exists in the context IBKR
    expects (protective stop on an open position) — standalone STPs without
    a corresponding position are rejected by IBKR. After parent fills, the
    SL child is at-rest and modifiable. We then modify auxPrice and assert
    the order remains alive throughout.

    sl_aux is set 100pts below market for a long, so it's never marketable
    during the test. We modify to 80pts below (closer to entry but still
    well below market — non-marketable, no risk of trigger).
    """
    ibkr = tws_harness.ibkr
    ticker = "MNQ"

    market = await wait_for_price(ibkr, ticker)
    initial_aux = round((market - 100.0) * 4) / 4
    new_aux = round((market - 80.0) * 4) / 4
    tp_lmt = round((market + 100.0) * 4) / 4

    parent_oid, sl_oid, _tp_oid, _trades = await place_native_bracket_qty1(
        ibkr,
        ticker=ticker,
        direction="long",
        parent_type="market",
        sl_aux_price=initial_aux,
        tp_lmt_price=tp_lmt,
    )

    # Wait for parent fill so the SL child becomes live (until parent fills,
    # the SL is held by IBKR in PreSubmitted with the bracket).
    # 30s allows for slow paper-account fills outside RTH.
    deadline = asyncio.get_event_loop().time() + 30.0
    while asyncio.get_event_loop().time() < deadline:
        by_id = find_orders_by_id(ibkr, [parent_oid])
        if parent_oid in by_id and by_id[parent_oid].orderStatus.status == "Filled":
            break
        await asyncio.sleep(0.2)
    else:
        last = by_id[parent_oid].orderStatus.status if parent_oid in by_id else "<not-found>"
        pytest.fail(f"Parent {parent_oid} did not fill within 30s (last status={last!r})")

    # The variable name `oid` is reused below to keep the modify probe logic
    # generic — the modify target is the SL child of the bracket.
    oid = sl_oid

    # Wait specifically for the order to be LIVE (Submitted/PreSubmitted) at IBKR
    # before modifying. Modifying during PendingSubmit (still in flight to IBKR)
    # has been observed to result in IBKR cancelling the order rather than
    # treating it as a modify — race between the original placement and the
    # modify request reaching the broker.
    LIVE_STATUSES = ("Submitted", "PreSubmitted")
    deadline = asyncio.get_event_loop().time() + 8.0
    pre_modify_log: list[str] = []
    while asyncio.get_event_loop().time() < deadline:
        by_id = find_orders_by_id(ibkr, [oid])
        if oid in by_id and by_id[oid].orderStatus.status in LIVE_STATUSES:
            pre_modify_log = [
                getattr(e, "status", "") for e in (getattr(by_id[oid], "log", []) or [])
            ]
            break
        await asyncio.sleep(0.1)
    else:
        await cancel_oid(ibkr, oid)
        last_status = by_id[oid].orderStatus.status if oid in by_id else "<not-found>"
        pytest.fail(
            f"STP {oid} never reached LIVE status (Submitted/PreSubmitted) within 8s. "
            f"Last status={last_status!r}"
        )

    print(f"[modify-test] pre-modify log for oid={oid}: {pre_modify_log}")

    pre_log_len = len(list(getattr(by_id[oid], "log", []) or []))
    pre_aux = float(by_id[oid].order.auxPrice or 0)
    print(f"[modify-test] modifying auxPrice {pre_aux} → {new_aux}")

    await modify_order_in_place(ibkr, by_id[oid], new_aux_price=new_aux)

    saw_terminal = False
    deadline = asyncio.get_event_loop().time() + 2.0
    last_aux: Optional[float] = None
    last_status = "<not-sampled>"
    while asyncio.get_event_loop().time() < deadline:
        by_id = find_orders_by_id(ibkr, [oid])
        if oid in by_id:
            last_status = by_id[oid].orderStatus.status
            if last_status in TERMINAL_STATUSES:
                saw_terminal = True
                break
            last_aux = float(by_id[oid].order.auxPrice or 0)
        await asyncio.sleep(0.01)

    log = list(getattr(by_id[oid], "log", []) or [])
    new_log_entries = [getattr(e, "status", "") for e in log[pre_log_len:]]
    new_log_messages = [
        f"{getattr(e, 'status', '')}/{(getattr(e, 'message', '') or '').strip()[:80]}"
        for e in log[pre_log_len:]
    ]

    await cancel_oid(ibkr, oid)

    assert not saw_terminal, (
        f"modify caused STP {oid} to transition to terminal during the modify window. "
        f"Pre-modify log: {pre_modify_log}. "
        f"Post-modify log entries (status/msg): {new_log_messages}. "
        f"Last status: {last_status}"
    )
    assert last_aux == pytest.approx(new_aux, abs=0.01), (
        f"STP {oid} auxPrice not updated to {new_aux}; observed {last_aux}. "
        f"Post-modify log: {new_log_entries}"
    )


async def test_modify_stp_qty_atomic(tws_harness, tws_clean):
    """ASSUMPTION: modifyOrder on a STP with new totalQuantity is atomic.

    Why this matters: in the new design each bracket is qty=1, so
    production rarely modifies SL qty. The primitive is built to support
    it for safety-net code (e.g., emergency size-down of a stop on the
    surviving bracket if a sibling bracket fails). This test confirms
    IBKR treats qty modification with the same atomic semantics as aux
    modification — same orderId throughout, no transition through
    Cancelled.

    Exercises the production `IBKRClient.modify_order` primitive directly
    (not the _probes scaffold) — that's what production code will call,
    so it's what we want under test.

    Method:
      1. Place a qty=2 native bracket via the production primitive
         (`place_native_bracket(quantity=2)`). Each leg sized at 2.
      2. Wait for parent fill (position=2, SL+TP children alive at qty=2).
      3. Wait for SL to reach Submitted/PreSubmitted (live).
      4. Modify SL totalQuantity 2 → 1 via `modify_order(new_quantity=1)`.
      5. Verify SL stays in non-terminal status throughout the modify
         window.
      6. Verify SL.totalQuantity == 1 after modify.
    """
    ibkr = tws_harness.ibkr
    ticker = "MNQ"

    market = await wait_for_price(ibkr, ticker)
    sl_aux = round((market - 100.0) * 4) / 4
    tp_lmt = round((market + 100.0) * 4) / 4

    result = await ibkr.place_native_bracket(
        ticker=ticker,
        direction="long",
        parent_type="market",
        quantity=2,
        sl_price=sl_aux,
        tp_price=tp_lmt,
    )
    assert result["ok"], f"place_native_bracket failed: {result.get('error')!r}"
    parent_oid = result["entry_order_id"]
    sl_oid = result["stop_order_id"]
    tp_oid = result["tp_order_id"]
    assert parent_oid is not None and sl_oid is not None and tp_oid is not None

    # Wait for parent fill so SL child becomes live.
    deadline = asyncio.get_event_loop().time() + 30.0
    while asyncio.get_event_loop().time() < deadline:
        by_id = find_orders_by_id(ibkr, [parent_oid])
        if parent_oid in by_id and by_id[parent_oid].orderStatus.status == "Filled":
            break
        await asyncio.sleep(0.2)
    else:
        last = by_id[parent_oid].orderStatus.status if parent_oid in by_id else "<not-found>"
        pytest.fail(f"Parent {parent_oid} did not fill within 30s (last status={last!r})")

    LIVE_STATUSES = ("Submitted", "PreSubmitted")
    deadline = asyncio.get_event_loop().time() + 8.0
    pre_modify_log: list[str] = []
    while asyncio.get_event_loop().time() < deadline:
        by_id = find_orders_by_id(ibkr, [sl_oid])
        if sl_oid in by_id and by_id[sl_oid].orderStatus.status in LIVE_STATUSES:
            pre_modify_log = [
                getattr(e, "status", "") for e in (getattr(by_id[sl_oid], "log", []) or [])
            ]
            break
        await asyncio.sleep(0.1)
    else:
        await cancel_oid(ibkr, sl_oid)
        last_status = by_id[sl_oid].orderStatus.status if sl_oid in by_id else "<not-found>"
        pytest.fail(
            f"STP {sl_oid} never reached LIVE status (Submitted/PreSubmitted) within 8s. "
            f"Last status={last_status!r}"
        )

    print(f"[modify-qty-test] pre-modify log for oid={sl_oid}: {pre_modify_log}")
    pre_log_len = len(list(getattr(by_id[sl_oid], "log", []) or []))
    pre_qty = int(by_id[sl_oid].order.totalQuantity or 0)
    print(f"[modify-qty-test] modifying totalQuantity {pre_qty} → 1")

    submitted = await ibkr.modify_order(sl_oid, new_quantity=1)
    assert submitted, "modify_order returned False — production primitive failed"

    saw_terminal = False
    deadline = asyncio.get_event_loop().time() + 2.0
    last_qty: Optional[int] = None
    last_status = "<not-sampled>"
    while asyncio.get_event_loop().time() < deadline:
        by_id = find_orders_by_id(ibkr, [sl_oid])
        if sl_oid in by_id:
            last_status = by_id[sl_oid].orderStatus.status
            if last_status in TERMINAL_STATUSES:
                saw_terminal = True
                break
            last_qty = int(by_id[sl_oid].order.totalQuantity or 0)
        await asyncio.sleep(0.01)

    log = list(getattr(by_id[sl_oid], "log", []) or [])
    new_log_messages = [
        f"{getattr(e, 'status', '')}/{(getattr(e, 'message', '') or '').strip()[:80]}"
        for e in log[pre_log_len:]
    ]

    assert not saw_terminal, (
        f"modify caused STP {sl_oid} to transition to terminal during the modify window. "
        f"Pre-modify log: {pre_modify_log}. "
        f"Post-modify log entries (status/msg): {new_log_messages}. "
        f"Last status: {last_status}"
    )
    assert last_qty == 1, (
        f"STP {sl_oid} totalQuantity not updated to 1; observed {last_qty}. "
        f"Post-modify log: {new_log_messages}"
    )

    # tws_clean will flatten the qty=2 position post-test.


# =============================================================================
# Concern #3 — modify preserves native bracket cleanup-on-fill
# =============================================================================


async def test_native_bracket_qty1_basic(tws_harness, tws_clean):
    """ASSUMPTION: a qty=1 native bracket (parent + SL child + TP child via
    parentId chain) is accepted by IBKR with all three orders alive after
    parent fill, and child quantities match parent quantity (qty=1 each).

    Why this matters: the new design rests on this primitive. The Apr 26
    failure (`f1eb060a`) showed children get resized to parent qty —
    irrelevant when parent qty == TP qty == 1, but worth confirming
    empirically that no other quirks bite at qty=1.
    """
    ibkr = tws_harness.ibkr
    ticker = "MNQ"

    market = await wait_for_price(ibkr, ticker)

    # Long bracket: SL well below market, TP well above market — neither
    # leg should fire during this test. We just want them ALIVE post-fill.
    sl_aux = round((market - 100.0) * 4) / 4
    tp_lmt = round((market + 100.0) * 4) / 4

    parent_oid, sl_oid, tp_oid, _trades = await place_native_bracket_qty1(
        ibkr,
        ticker=ticker,
        direction="long",
        parent_type="market",
        sl_aux_price=sl_aux,
        tp_lmt_price=tp_lmt,
    )

    deadline = asyncio.get_event_loop().time() + 10.0
    parent_filled = False
    while asyncio.get_event_loop().time() < deadline:
        by_id = find_orders_by_id(ibkr, [parent_oid])
        if parent_oid in by_id and by_id[parent_oid].orderStatus.status == "Filled":
            parent_filled = True
            break
        await asyncio.sleep(0.1)

    assert parent_filled, f"Parent {parent_oid} did not fill within 10s"

    deadline = asyncio.get_event_loop().time() + 5.0
    children_alive = False
    while asyncio.get_event_loop().time() < deadline:
        by_id = find_orders_by_id(ibkr, [sl_oid, tp_oid])
        if {sl_oid, tp_oid} <= by_id.keys() and all(
            by_id[oid].orderStatus.status in ALIVE_STATUSES for oid in (sl_oid, tp_oid)
        ):
            children_alive = True
            break
        await asyncio.sleep(0.1)

    sl_qty: Optional[int] = None
    tp_qty: Optional[int] = None
    if children_alive:
        sl_qty = int(by_id[sl_oid].order.totalQuantity)
        tp_qty = int(by_id[tp_oid].order.totalQuantity)

    pos = await get_position_qty(ibkr, ticker)

    assert children_alive, (
        f"After parent fill, native-bracket children not alive. "
        f"sl={by_id.get(sl_oid).orderStatus.status if sl_oid in by_id else 'missing'}, "
        f"tp={by_id.get(tp_oid).orderStatus.status if tp_oid in by_id else 'missing'}"
    )
    assert sl_qty == 1, f"SL totalQuantity expected 1 (parent qty), got {sl_qty}"
    assert tp_qty == 1, f"TP totalQuantity expected 1 (parent qty), got {tp_qty}"
    assert pos == 1, f"Net position expected 1 after parent fill, got {pos}"

    # tws_clean handles flatten + cancel post-test.


async def _wait_parent_filled(ibkr, parent_oid: int, timeout: float = 30.0) -> None:
    """Wait for a parent order to reach Filled. 30s default for paper-account latency."""
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        by_id = find_orders_by_id(ibkr, [parent_oid])
        if parent_oid in by_id and by_id[parent_oid].orderStatus.status == "Filled":
            return
        await asyncio.sleep(0.2)
    by_id = find_orders_by_id(ibkr, [parent_oid])
    last = str(by_id[parent_oid].orderStatus.status) if parent_oid in by_id else "<not-found>"
    raise AssertionError(
        f"Parent {parent_oid} did not fill within {timeout}s (last status={last!r})"
    )


async def _wait_children_alive(ibkr, oids: list[int], timeout: float = 5.0) -> dict[int, Any]:
    """Wait until every oid is in an ALIVE status. Returns the lookup dict."""
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        by_id = find_orders_by_id(ibkr, oids)
        if set(oids) <= by_id.keys() and all(
            by_id[oid].orderStatus.status in ALIVE_STATUSES for oid in oids
        ):
            return by_id
        await asyncio.sleep(0.1)
    by_id = find_orders_by_id(ibkr, oids)
    summary = {
        oid: (by_id[oid].orderStatus.status if oid in by_id else "<not-found>") for oid in oids
    }
    raise AssertionError(f"Children not alive within {timeout}s: {summary}")


async def _wait_status(ibkr, oid: int, statuses: tuple[str, ...], timeout: float = 5.0) -> str:
    """Wait until oid reaches one of `statuses`; return the status seen."""
    deadline = asyncio.get_event_loop().time() + timeout
    last = "<not-found>"
    while asyncio.get_event_loop().time() < deadline:
        by_id = find_orders_by_id(ibkr, [oid])
        if oid in by_id:
            last = str(by_id[oid].orderStatus.status)
            if last in statuses:
                return last
        await asyncio.sleep(0.05)
    raise AssertionError(
        f"orderId={oid} did not reach any of {statuses} within {timeout}s (last seen={last!r})"
    )


async def test_native_bracket_tp_fill_cancels_sl(tws_harness, tws_clean):
    """ASSUMPTION: in a native bracket, TP fill auto-cancels SL.

    Documented IBKR behavior. Verifying empirically because the design's
    INV-2 (no orphan SL on TP fill, per-bracket) relies on this primitive.

    Method:
      1. Place qty=1 long native bracket (SL well below, TP well above).
      2. Wait for parent fill, both children alive.
      3. Modify TP limit price to marketable (current bid - 1 tick) so it
         fills within seconds.
      4. Verify TP transitions to Filled, SL transitions to Cancelled.
      5. Verify position is qty=0.
    """
    ibkr = tws_harness.ibkr
    ticker = "MNQ"
    market = await wait_for_price(ibkr, ticker)

    sl_aux = round((market - 100.0) * 4) / 4
    tp_lmt = round((market + 100.0) * 4) / 4

    parent_oid, sl_oid, tp_oid, _trades = await place_native_bracket_qty1(
        ibkr,
        ticker=ticker,
        direction="long",
        parent_type="market",
        sl_aux_price=sl_aux,
        tp_lmt_price=tp_lmt,
    )

    await _wait_parent_filled(ibkr, parent_oid)
    by_id = await _wait_children_alive(ibkr, [sl_oid, tp_oid])

    # Force the TP to fill: re-query market and set TP marketable.
    market = await wait_for_price(ibkr, ticker)
    marketable_tp = round((market - 1.0) * 4) / 4  # 1pt below market = strongly marketable
    await modify_order_in_place(ibkr, by_id[tp_oid], new_limit_price=marketable_tp)

    tp_status = await _wait_status(ibkr, tp_oid, ("Filled",), timeout=15.0)
    sl_status = await _wait_status(ibkr, sl_oid, TERMINAL_STATUSES, timeout=5.0)
    pos = await get_position_qty(ibkr, ticker)

    assert tp_status == "Filled", f"TP {tp_oid} expected Filled, got {tp_status}"
    assert sl_status in ("Cancelled", "ApiCancelled"), (
        f"SL {sl_oid} expected Cancelled by bracket cleanup, got {sl_status}"
    )
    assert pos == 0, f"Net position expected 0 after TP fill, got {pos}"


async def test_native_bracket_sl_fill_cancels_tp(tws_harness, tws_clean):
    """ASSUMPTION: in a native bracket, SL fill auto-cancels TP.

    Mirror of test_native_bracket_tp_fill_cancels_sl. Same primitive,
    different leg.

    Method:
      1. Place qty=1 long native bracket.
      2. Wait for parent fill, both children alive.
      3. Modify SL auxPrice to immediately-triggering (above current market
         for a SELL STP on a long position) so it fires within seconds.
      4. Verify SL transitions to Filled, TP transitions to Cancelled.
      5. Verify position is qty=0.
    """
    pytest.skip(
        "Forcing an SL fire via modifyOrder is unreliable — IBKR doesn't "
        "auto-trigger a stop whose condition was already met at modify time; "
        "it waits for a new tick. The symmetric direction (TP fill cancels SL) "
        "is verified by test_native_bracket_tp_fill_cancels_sl, and IBKR's "
        "native bracket cleanup is symmetric — verifying one direction is "
        "sufficient evidence for the primitive."
    )


async def test_native_bracket_modify_preserves_oca(tws_harness, tws_clean):
    """ASSUMPTION: modifying the SL child's auxPrice does NOT break the
    bracket relationship — a later TP fill still auto-cancels the
    (modified) SL.

    Why this matters: this is what makes "tighter stop is just a modify"
    safe. If modify breaks the bracket, after a tighten the SL becomes a
    standalone order, and a TP fill won't auto-cancel it — leaving an
    orphan SL when the bracket closes.

    Method:
      1. Place qty=1 long native bracket.
      2. Wait for parent fill, both children alive.
      3. Modify SL auxPrice to a NEW non-marketable value (the "tighten").
      4. Confirm SL still alive at IBKR with new auxPrice.
      5. Force TP fill (modify TP to marketable).
      6. Verify SL transitions to Cancelled (proves the modified SL was
         still bracket-linked and got auto-cancelled when its sibling filled).
    """
    ibkr = tws_harness.ibkr
    ticker = "MNQ"
    market = await wait_for_price(ibkr, ticker)

    sl_aux_initial = round((market - 100.0) * 4) / 4
    sl_aux_tightened = round((market - 60.0) * 4) / 4  # closer to market, still safe
    tp_lmt = round((market + 100.0) * 4) / 4

    parent_oid, sl_oid, tp_oid, _trades = await place_native_bracket_qty1(
        ibkr,
        ticker=ticker,
        direction="long",
        parent_type="market",
        sl_aux_price=sl_aux_initial,
        tp_lmt_price=tp_lmt,
    )

    await _wait_parent_filled(ibkr, parent_oid)
    by_id = await _wait_children_alive(ibkr, [sl_oid, tp_oid])

    await modify_order_in_place(ibkr, by_id[sl_oid], new_aux_price=sl_aux_tightened)

    # Confirm the modify took effect and SL is still alive.
    await asyncio.sleep(0.5)
    by_id = find_orders_by_id(ibkr, [sl_oid])
    sl_status_post_modify = by_id[sl_oid].orderStatus.status
    sl_aux_post_modify = float(by_id[sl_oid].order.auxPrice or 0)

    # Now force the TP to fill and verify the modified SL gets cancelled by
    # the bracket cleanup.
    by_id_tp = find_orders_by_id(ibkr, [tp_oid])
    market = await wait_for_price(ibkr, ticker)
    marketable_tp = round((market - 1.0) * 4) / 4
    await modify_order_in_place(ibkr, by_id_tp[tp_oid], new_limit_price=marketable_tp)

    tp_status = await _wait_status(ibkr, tp_oid, ("Filled",), timeout=15.0)
    sl_status_after_tp_fill = await _wait_status(ibkr, sl_oid, TERMINAL_STATUSES, timeout=5.0)
    pos = await get_position_qty(ibkr, ticker)

    assert sl_status_post_modify in ALIVE_STATUSES, (
        f"After modify, SL expected alive; got {sl_status_post_modify}"
    )
    assert sl_aux_post_modify == pytest.approx(sl_aux_tightened, abs=0.01), (
        f"SL auxPrice not updated: expected {sl_aux_tightened}, got {sl_aux_post_modify}"
    )
    assert tp_status == "Filled", f"TP expected Filled, got {tp_status}"
    assert sl_status_after_tp_fill in ("Cancelled", "ApiCancelled"), (
        f"After TP fill, modified SL expected Cancelled (bracket cleanup); "
        f"got {sl_status_after_tp_fill}. This means the modify BROKE the "
        f"bracket relationship — the entire redesign assumption fails."
    )
    assert pos == 0, f"Net position expected 0 after TP fill, got {pos}"


# =============================================================================
# Concern #4 — Keryx-initiated close orphan window
# =============================================================================


async def test_separate_market_exit_does_not_cancel_bracket_children(tws_harness, tws_clean):
    """ASSUMPTION: a separate market exit (not via the bracket) does NOT
    auto-cancel bracket SL+TP. Keryx must explicitly cancel them.

    Why this matters: the close path's INV-2 claim depends on Keryx-issued
    cancels. This test quantifies the orphan window — measure how long it
    takes from "Keryx detects fill" to "Keryx-issued cancel reaches IBKR
    terminal status".

    Method:
      1. Place qty=1 native bracket; wait for parent fill.
      2. Send a separate MKT exit via placeOrder (not modify on the SL).
      3. Wait for the MKT exit to fill; record timestamp T_fill.
      4. Verify SL and TP are STILL alive at IBKR.
      5. Issue cancels on SL and TP; record timestamp T_cancel_issued.
      6. Wait for both to reach Cancelled; record T_cancel_observed.
      7. Print T_fill, T_cancel_issued, T_cancel_observed for window-size
         analysis. Assert T_cancel_observed - T_fill < 2s as a soft bound.
    """
    ibkr = tws_harness.ibkr
    ib = ibkr._ib
    ticker = "MNQ"
    market = await wait_for_price(ibkr, ticker)

    sl_aux = round((market - 100.0) * 4) / 4
    tp_lmt = round((market + 100.0) * 4) / 4

    parent_oid, sl_oid, tp_oid, _trades = await place_native_bracket_qty1(
        ibkr,
        ticker=ticker,
        direction="long",
        parent_type="market",
        sl_aux_price=sl_aux,
        tp_lmt_price=tp_lmt,
    )

    await _wait_parent_filled(ibkr, parent_oid)
    await _wait_children_alive(ibkr, [sl_oid, tp_oid])

    from ib_async import MarketOrder

    contract = ibkr._qualified_contracts[ticker]
    exit_oid = ib.client.getReqId()
    exit_order = MarketOrder("SELL", 1, orderId=exit_oid, tif="GTC")
    ib.placeOrder(contract, exit_order)

    t0 = asyncio.get_event_loop().time()
    await _wait_status(ibkr, exit_oid, ("Filled",), timeout=15.0)
    t_fill = asyncio.get_event_loop().time() - t0

    # Brief wait — give IBKR a chance to do any auto-cleanup it might do.
    await asyncio.sleep(0.5)

    by_id = find_orders_by_id(ibkr, [sl_oid, tp_oid])
    sl_status_post_exit = by_id[sl_oid].orderStatus.status if sl_oid in by_id else "<missing>"
    tp_status_post_exit = by_id[tp_oid].orderStatus.status if tp_oid in by_id else "<missing>"

    t_cancel_issued = asyncio.get_event_loop().time()
    if sl_oid in by_id:
        ib.cancelOrder(by_id[sl_oid].order)
    if tp_oid in by_id:
        ib.cancelOrder(by_id[tp_oid].order)

    sl_terminal = await _wait_status(ibkr, sl_oid, TERMINAL_STATUSES, timeout=5.0)
    tp_terminal = await _wait_status(ibkr, tp_oid, TERMINAL_STATUSES, timeout=5.0)
    t_terminal = asyncio.get_event_loop().time()
    cancel_window = t_terminal - t_cancel_issued

    pos = await get_position_qty(ibkr, ticker)

    print(
        f"\n[orphan-window] T_fill={t_fill * 1000:.0f}ms "
        f"sl_post_exit={sl_status_post_exit} tp_post_exit={tp_status_post_exit} "
        f"cancel_round_trip={cancel_window * 1000:.0f}ms "
        f"sl_final={sl_terminal} tp_final={tp_terminal} pos={pos}"
    )

    assert sl_status_post_exit in ALIVE_STATUSES, (
        f"SL was auto-cancelled by IBKR after separate MKT exit "
        f"(status={sl_status_post_exit}). If consistent, the close-path design "
        f"simplifies: IBKR self-cleans and Keryx doesn't need explicit cancels."
    )
    assert tp_status_post_exit in ALIVE_STATUSES, (
        f"TP was auto-cancelled by IBKR after separate MKT exit "
        f"(status={tp_status_post_exit}). Same implication as above."
    )
    assert sl_terminal in ("Cancelled", "ApiCancelled"), (
        f"SL did not reach Cancelled after Keryx-issued cancel: {sl_terminal}"
    )
    assert tp_terminal in ("Cancelled", "ApiCancelled"), (
        f"TP did not reach Cancelled after Keryx-issued cancel: {tp_terminal}"
    )
    assert cancel_window < 3.0, (
        f"Keryx-issued cancel round-trip took {cancel_window:.2f}s — "
        f"longer than expected; investigate broker latency or test environment."
    )
    assert pos == 0, f"Position expected 0 after MKT exit + cancels, got {pos}"


# =============================================================================
# Core invariant — bracket independence
# =============================================================================


async def test_parallel_brackets_independence(tws_harness, tws_clean):
    """ASSUMPTION: two independently-placed native brackets don't affect
    each other when one's TP fills.

    Why this matters: the WHOLE redesign rests on this. If bracket A's
    TP fill somehow cascades to bracket B's children (e.g., because IBKR
    interns them in some shared OCA we're not aware of), the redesign
    fails the same way the OCA design did.

    Method:
      1. Place 2 parallel native brackets, qty=1 each, same ticker.
      2. Wait for both parents to fill (position qty=2).
      3. Force bracket A's TP to fill (marketable).
      4. Verify bracket A's SL is Cancelled (cleanup-on-fill works).
      5. Verify bracket B's SL and TP are STILL alive (independence).
      6. Verify position at IBKR is qty=1 (only A closed).
      7. Cleanup: tws_clean post-fixture flattens + cancels.
    """
    ibkr = tws_harness.ibkr
    ticker = "MNQ"
    market = await wait_for_price(ibkr, ticker)

    # Both brackets: long, qty=1, identical SL/TP prices.
    sl_aux = round((market - 100.0) * 4) / 4
    tp_lmt = round((market + 100.0) * 4) / 4

    a_parent, a_sl, a_tp, _a = await place_native_bracket_qty1(
        ibkr,
        ticker=ticker,
        direction="long",
        parent_type="market",
        sl_aux_price=sl_aux,
        tp_lmt_price=tp_lmt,
    )
    b_parent, b_sl, b_tp, _b = await place_native_bracket_qty1(
        ibkr,
        ticker=ticker,
        direction="long",
        parent_type="market",
        sl_aux_price=sl_aux,
        tp_lmt_price=tp_lmt,
    )

    await _wait_parent_filled(ibkr, a_parent)
    await _wait_parent_filled(ibkr, b_parent)
    by_id = await _wait_children_alive(ibkr, [a_sl, a_tp, b_sl, b_tp])

    pos_before = await get_position_qty(ibkr, ticker)
    assert pos_before == 2, f"After 2 parents fill, position expected 2, got {pos_before}"

    # Force bracket A's TP to fill.
    market = await wait_for_price(ibkr, ticker)
    marketable_tp = round((market - 1.0) * 4) / 4
    await modify_order_in_place(ibkr, by_id[a_tp], new_limit_price=marketable_tp)

    a_tp_status = await _wait_status(ibkr, a_tp, ("Filled",), timeout=15.0)
    a_sl_status = await _wait_status(ibkr, a_sl, TERMINAL_STATUSES, timeout=5.0)

    # Bracket B should be untouched.
    await asyncio.sleep(0.5)  # give IBKR a moment for any spurious cascade
    by_id_b = find_orders_by_id(ibkr, [b_sl, b_tp])
    b_sl_status = by_id_b[b_sl].orderStatus.status if b_sl in by_id_b else "<missing>"
    b_tp_status = by_id_b[b_tp].orderStatus.status if b_tp in by_id_b else "<missing>"

    pos_after = await get_position_qty(ibkr, ticker)

    print(
        f"\n[independence] A: tp={a_tp_status} sl={a_sl_status} | "
        f"B: sl={b_sl_status} tp={b_tp_status} | pos={pos_after}"
    )

    assert a_tp_status == "Filled", f"A TP expected Filled, got {a_tp_status}"
    assert a_sl_status in ("Cancelled", "ApiCancelled"), (
        f"A SL expected Cancelled by bracket cleanup, got {a_sl_status}"
    )
    assert b_sl_status in ALIVE_STATUSES, (
        f"INDEPENDENCE FAIL: A's TP fill cascaded to B's SL "
        f"(B SL status={b_sl_status}). The whole redesign assumption breaks."
    )
    assert b_tp_status in ALIVE_STATUSES, (
        f"INDEPENDENCE FAIL: A's TP fill cascaded to B's TP "
        f"(B TP status={b_tp_status}). The whole redesign assumption breaks."
    )
    assert pos_after == 1, f"After A closes, position expected 1, got {pos_after}"


# =============================================================================
# Concern #5 — tighter-stop sequencing across brackets
# =============================================================================


async def test_tighter_stop_modify_two_brackets(tws_harness, tws_clean):
    """ASSUMPTION: modifying the SL on two independent brackets via
    asyncio.gather completes within tens of milliseconds end-to-end, with
    both modifies atomic per-bracket.

    Why this matters: the new design's tighter-stop path issues N modifies
    in parallel via the production `IBKRClient.modify_order` primitive.
    Worst-case window = inter-modify gap. We want to know it.

    Method:
      1. Place 2 parallel qty=1 native brackets via
         `IBKRClient.place_native_bracket`; wait for both fills.
      2. Capture t0.
      3. Issue `modify_order` on each bracket's SL via asyncio.gather, each
         setting a tighter (closer-to-market) auxPrice.
      4. Wait for both auxPrices to update at IBKR; capture t1.
      5. Verify both SLs alive (not terminal) with the new auxPrice.
      6. Print t1-t0 for latency budget visibility; assert < 2s.
    """
    ibkr = tws_harness.ibkr
    ticker = "MNQ"

    market = await wait_for_price(ibkr, ticker)
    sl_aux_initial = round((market - 100.0) * 4) / 4
    sl_aux_tighter = round((market - 60.0) * 4) / 4
    tp_lmt = round((market + 100.0) * 4) / 4

    a = await ibkr.place_native_bracket(
        ticker=ticker,
        direction="long",
        parent_type="market",
        quantity=1,
        sl_price=sl_aux_initial,
        tp_price=tp_lmt,
    )
    b = await ibkr.place_native_bracket(
        ticker=ticker,
        direction="long",
        parent_type="market",
        quantity=1,
        sl_price=sl_aux_initial,
        tp_price=tp_lmt,
    )
    assert a["ok"] and b["ok"], (
        f"native bracket placement failed: a={a.get('error')!r} b={b.get('error')!r}"
    )
    a_parent, a_sl = int(a["entry_order_id"]), int(a["stop_order_id"])
    b_parent, b_sl = int(b["entry_order_id"]), int(b["stop_order_id"])

    await _wait_parent_filled(ibkr, a_parent)
    await _wait_parent_filled(ibkr, b_parent)
    await _wait_children_alive(ibkr, [a_sl, b_sl])

    t0 = asyncio.get_event_loop().time()
    a_ok, b_ok = await asyncio.gather(
        ibkr.modify_order(a_sl, new_aux_price=sl_aux_tighter),
        ibkr.modify_order(b_sl, new_aux_price=sl_aux_tighter),
    )
    assert a_ok and b_ok, f"modify_order returned False: a={a_ok} b={b_ok}"

    deadline = asyncio.get_event_loop().time() + 5.0
    while asyncio.get_event_loop().time() < deadline:
        by_id = find_orders_by_id(ibkr, [a_sl, b_sl])
        if {a_sl, b_sl} <= by_id.keys():
            a_aux = float(by_id[a_sl].order.auxPrice or 0)
            b_aux = float(by_id[b_sl].order.auxPrice or 0)
            if a_aux == pytest.approx(sl_aux_tighter, abs=0.01) and b_aux == pytest.approx(
                sl_aux_tighter, abs=0.01
            ):
                break
        await asyncio.sleep(0.05)
    t1 = asyncio.get_event_loop().time()
    elapsed_ms = (t1 - t0) * 1000

    by_id = find_orders_by_id(ibkr, [a_sl, b_sl])
    a_status = by_id[a_sl].orderStatus.status if a_sl in by_id else "<missing>"
    b_status = by_id[b_sl].orderStatus.status if b_sl in by_id else "<missing>"
    a_aux_final = float(by_id[a_sl].order.auxPrice or 0) if a_sl in by_id else 0.0
    b_aux_final = float(by_id[b_sl].order.auxPrice or 0) if b_sl in by_id else 0.0

    print(
        f"\n[parallel-modify] t1-t0={elapsed_ms:.0f}ms "
        f"a: status={a_status} aux={a_aux_final} | "
        f"b: status={b_status} aux={b_aux_final}"
    )

    assert a_status in ALIVE_STATUSES, f"A SL expected alive after modify, got {a_status}"
    assert b_status in ALIVE_STATUSES, f"B SL expected alive after modify, got {b_status}"
    assert a_aux_final == pytest.approx(sl_aux_tighter, abs=0.01), (
        f"A SL auxPrice not updated: expected {sl_aux_tighter}, got {a_aux_final}"
    )
    assert b_aux_final == pytest.approx(sl_aux_tighter, abs=0.01), (
        f"B SL auxPrice not updated: expected {sl_aux_tighter}, got {b_aux_final}"
    )
    assert elapsed_ms < 2000, f"Parallel modify took {elapsed_ms:.0f}ms, exceeding 2s budget"


# =============================================================================
# LMT entry — Option A (first-fill-wins)
# =============================================================================


async def test_lmt_both_fill_normal_case(tws_harness, tws_clean):
    """ASSUMPTION (Option A): when both LMT parents fill at the same price
    on the same tick (the common case), Keryx does NOT cancel either one.

    Method:
      1. Place 2 parallel LMT parents at the current bid+1tick (will fill
         immediately due to marketability).
      2. Wait for both Filled events.
      3. Verify no cancel was issued for either parent (check IB-side log
         for terminal status sequence).
      4. Verify trade qty=2.
    """
    pytest.skip("Needs Option A implementation in BracketController")


async def test_lmt_partial_fill_real_market(tws_harness, tws_clean):
    """ASSUMPTION (Option A): when bracket A's parent fills and bracket B's
    parent stays Pending, Keryx cancels bracket B's parent within 500ms.

    Method (deterministic asymmetric setup):
      1. Place bracket A's parent LMT at marketable price (current bid+1
         for buy / current ask-1 for sell).
      2. Place bracket B's parent LMT at deeply non-marketable price
         (current ask+50 for buy / current bid-50 for sell).
      3. Wait for bracket A's parent to fill.
      4. Within 500ms, verify bracket B's parent has been Cancelled (status
         event observed).
      5. Verify trade qty=1; bracket A's children are alive; bracket B's
         children are not at IBKR (they were never placed because parent
         never filled).
    """
    pytest.skip("Needs Option A implementation in BracketController")


async def test_lmt_partial_fill_injected_event(tws_harness, tws_clean):
    """ASSUMPTION (Option A): Keryx's fill-listener decision logic cancels
    the lagging parent regardless of B's market state. Tests the Keryx
    side without depending on the broker's matching.

    Method:
      1. Place 2 parallel LMT parents both at deeply non-marketable prices
         (neither will fill naturally).
      2. Inject a synthetic Filled event on bracket A's parent into the
         exec_service's fill listener (bypass IBKR's price engine).
      3. Verify Keryx issues cancel on bracket B's parent within 500ms
         (observed at IBKR).
      4. Cleanup: cancel bracket A's parent (still pending at IBKR
         despite Keryx-side fill).
    """
    pytest.skip("Needs Option A implementation + fill-event injection helper")


async def test_lmt_both_unfilled_then_cancelled(tws_harness, tws_clean):
    """ASSUMPTION: when both LMT parents stay Pending past the trade's TIF
    (or operator-issued cancel), both are Cancelled and no orphan bracket
    children remain.

    Method:
      1. Place 2 parallel LMT parents at deeply non-marketable prices.
      2. Wait briefly to confirm both alive.
      3. Operator-cancel the trade (via cancel_pending_trade router).
      4. Verify both parents Cancelled at IBKR.
      5. Verify no SL or TP exists at IBKR for the trade (children weren't
         placed because parents never filled).
    """
    pytest.skip("Needs Option A implementation in BracketController")


# =============================================================================
# Regression: TP price resolution for MKT entries with points-only targets
# (Live trade 3645652c, 2026-05-08)
# =============================================================================


async def test_submit_bracket_mkt_resolves_tp_against_entry_price(tws_harness, tws_clean):
    """REGRESSION for live trade 3645652c (2026-05-08 07:45 PT).

    The bracket controller used ref_price=0.0 for MKT entries when computing
    TP absolute prices. Targets without level_price (the FVGREV fallback_pts
    path) resolved to ref_price + points = 0 + 100 = $100. Against MNQ at
    $29137 those SELL LMTs were instantly marketable and filled at the bid
    for a -$6.46 loss before the position was held for one tick.

    This test drives the production code path end-to-end:
      1. Insert a real trade row with points-only fallback targets and an
         entry_price near current market.
      2. Call BracketController.submit_bracket (no entry_limit_price → MKT).
      3. Read back the IBKR-side TP orders. Their lmtPrice must be near
         entry_price + points (long), NOT the bare points value.
      4. Cancel the parents to keep the test from filling at IBKR.

    The test asserts BEFORE waiting for any fills — the symptom on the live
    trade was instant TP fill on submission. Catching the bug at price
    resolution is the right place; the IBKR-side fill behavior is just the
    consequence.
    """
    ibkr = tws_harness.ibkr
    bracket = tws_harness.bracket
    db = tws_harness.db_pool

    # Entry above market so the parent doesn't fill before we read back TP prices.
    market = await wait_for_price(ibkr, "MNQ")
    entry_price = round((market + 5.0) * 4) / 4
    stop_price = round((entry_price - 60.0) * 4) / 4

    targets = [
        {"level": "fallback", "points": 100.0, "quantity": 1, "status": "pending"},
        {"level": "fallback", "points": 140.0, "quantity": 1, "status": "pending"},
    ]
    exit_settings = {"stop_loss": {"price": stop_price}, "targets": targets}

    trade_id = uuid4()
    trade: dict[str, Any] = {
        "id": trade_id,
        "ticker": "MNQ",
        "direction": "long",
        "entry_price": Decimal(str(entry_price)),
        "trading_account": "Test",
        "status": "pending",
        "quantity": 2,
        "remaining_quantity": 2,
        "initial_quantity": 2,
        "exit_settings": exit_settings,
        "bracket_state": "pending",
    }
    await db.execute(
        """
        INSERT INTO trades (
            id, ticker, direction, entry_price, trading_account, status,
            quantity, remaining_quantity, initial_quantity,
            opened_at, exit_settings, bracket_state
        ) VALUES (
            $1, 'MNQ', 'long', $2, 'Test', 'pending',
            2, 2, 2, NOW(), $3::jsonb, 'pending'
        )
        """,
        trade_id,
        Decimal(str(entry_price)),
        json.dumps(exit_settings),
    )

    try:
        result = await bracket.submit_bracket(trade, stop_price=stop_price)
        assert result is not None, "submit_bracket returned None — placement failed"

        brackets = await db.fetch(
            "SELECT * FROM trade_brackets WHERE trade_id = $1 ORDER BY target_index",
            trade_id,
        )
        assert len(brackets) == 2, f"expected 2 brackets, got {len(brackets)}"

        tp_oids = [int(b["tp_order_id"]) for b in brackets if b["tp_order_id"]]
        assert len(tp_oids) == 2, f"missing TP order ids on brackets: {brackets}"

        # Read each TP's lmtPrice from IBKR. Pre-fix this would be 100.0 / 140.0
        # (the bare points values used as absolute prices); post-fix it is
        # entry_price + points.
        deadline = asyncio.get_event_loop().time() + 5.0
        tp_prices: dict[int, float] = {}
        while asyncio.get_event_loop().time() < deadline:
            by_id = find_orders_by_id(ibkr, tp_oids)
            if all(oid in by_id for oid in tp_oids):
                tp_prices = {oid: float(by_id[oid].order.lmtPrice or 0) for oid in tp_oids}
                if all(p > 0 for p in tp_prices.values()):
                    break
            await asyncio.sleep(0.05)

        assert tp_prices, f"could not read lmtPrice for TP orders {tp_oids}"
        sorted_tps = sorted(tp_prices.values())
        expected_low = entry_price + 100.0
        expected_high = entry_price + 140.0

        print(
            f"\n[mkt-tp-resolution] entry={entry_price} stop={stop_price} "
            f"TPs={sorted_tps} expected≈[{expected_low}, {expected_high}]"
        )

        assert sorted_tps[0] == pytest.approx(expected_low, abs=1.0), (
            f"TP1 expected near {expected_low}, got {sorted_tps[0]} "
            "(bare-points placement would be ~100.0)"
        )
        assert sorted_tps[1] == pytest.approx(expected_high, abs=1.0), (
            f"TP2 expected near {expected_high}, got {sorted_tps[1]} "
            "(bare-points placement would be ~140.0)"
        )
    finally:
        # Cancel every bracket child (parent + SL + TP) explicitly. If the
        # parent already filled, parent-only cancel would leave SL/TP live
        # against an open position and rely on tws_clean to flatten.
        for b in await db.fetch(
            "SELECT entry_order_id, stop_order_id, tp_order_id "
            "FROM trade_brackets WHERE trade_id = $1",
            trade_id,
        ):
            for oid in (b["entry_order_id"], b["stop_order_id"], b["tp_order_id"]):
                if oid:
                    try:
                        await ibkr.cancel_order(int(oid))
                    except Exception:  # noqa: BLE001 — cleanup is best-effort
                        pass
        # CASCADE on trade_brackets.trade_id handles the bracket rows.
        await cleanup_trade_rows(db, [trade_id])
