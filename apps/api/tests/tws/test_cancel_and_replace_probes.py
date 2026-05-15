"""TWS probes that gate the cancel-and-replace design (diagrams 2 & 3).

Two empirical questions about IBKR behavior we cannot answer from ib_async
source, IBKR API docs, or code reading — only paper-account testing settles
them. Both tests bypass BracketController's modify path because production
code doesn't yet support these scenarios; the test results determine what
BracketController should look like.

Run only this file (NOT the whole TWS suite):

    python3 -m pytest apps/api/tests/tws/test_cancel_and_replace_probes.py --tws -v -s

The `-s` flag is important for Probe 2 (operator-interactive) so the prompt
prints to the terminal in real time.

Total wall time: <2 min (Probe 1: ~30-60s, Probe 2: paced by operator,
~30-90s of which is wait time).
"""

from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from ib_async import StopOrder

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
)
from tests.tws._probes import wait_for_price

pytestmark = pytest.mark.asyncio


# =============================================================================
# Helpers local to this file
# =============================================================================


async def _ibkr_order_status(ibkr, order_id: int) -> str:
    """Read current status from ib_async's local cache."""
    ib_trade = ibkr._orders.get(int(order_id))
    if ib_trade is None:
        return "<not-tracked>"
    return str(ib_trade.orderStatus.status)


async def _wait_for_ibkr_orders_aux_change(
    pool, ibkr_order_id: int, expected_aux: float, *, timeout: float = 120.0
) -> tuple[bool, float | None]:
    """Poll ibkr_orders.aux_price for the given order_id until it equals
    expected_aux (within MNQ tick tolerance), or timeout.

    Returns (matched, last_observed_aux). Used by Probe 2 to detect whether
    an externally-issued modify reached our event handlers and landed in
    the broker mirror table.
    """
    tolerance = 0.13  # half an MNQ tick (0.25) + slack
    deadline = asyncio.get_event_loop().time() + timeout
    last: float | None = None
    while asyncio.get_event_loop().time() < deadline:
        async with pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT aux_price FROM trade_orders_ibkr WHERE ibkr_order_id = $1",
                ibkr_order_id,
            )
        if row is not None and row["aux_price"] is not None:
            last = float(row["aux_price"])
            if abs(last - expected_aux) <= tolerance:
                return True, last
        await asyncio.sleep(0.5)
    return False, last


# =============================================================================
# Probe 1: parentId on a filled parent — does sibling cancel-on-fill survive?
# =============================================================================


async def test_probe1_parentid_post_fill_retains_sibling_cancel(tws_harness, tws_clean):
    """Does parentId=<filled_parent_oid> on a freshly-placed child retain
    the native-bracket sibling cancel-on-fill semantic?

    Setup:
      1. Place a bracket (parent MKT, SL, TP). Wait for parent fill.
      2. Cancel the SL.
      3. Place a NEW SL via direct ib_async.placeOrder with
         parentId=<the now-filled parent's orderId>.
      4. Wait for new SL to be Submitted.
      5. Wait for the TP to fill naturally (set tight so it fills in seconds).
      6. Observe: does IBKR auto-cancel the new SL?

    PASS (new SL becomes Cancelled): cancel-and-replace design (diagram 2)
      is sound as drawn. IBKR handles sibling-cancel-on-fill server-side.
      BracketController doesn't need Keryx-side sibling-cancel logic.

    FAIL (new SL stays Submitted): parentId is NOT retained post-fill.
      BracketController needs explicit sibling cancellation triggered from
      fill events. Diagram 2's M3 footnote becomes a real behavior, not a
      fallback.

    Free bonus (logged regardless of pass/fail): the openOrderEvent status
    sequence for the new SL — whether it goes PreSubmitted → Submitted or
    Submitted directly. Q3 from cancel-and-replace-open-questions.md.
    """
    pool = tws_harness.db_pool
    ibkr = tws_harness.ibkr
    ref = await wait_for_price(ibkr, "MNQ")
    ref = mnq_round(ref)

    # Insert a 1-contract long bracket. TP set 8 points away — wide enough
    # that the parent's MKT fill has time to execute, the test's
    # cancel-and-replace dance has time to run (~5-10s), and then TP fills
    # naturally during RTH (typically <60s for 8pt move on MNQ).
    # SL set wide (30 points) so it won't trigger before the assertion.
    #
    # Previous attempt with 1pt TP filled simultaneously with parent
    # (market moved during MKT submission window) and the test skipped.
    trade_id = await insert_trade_row_default(
        pool,
        ticker="MNQ",
        direction="long",
        entry_price=ref,
        quantity=1,
        stop_price=mnq_round(ref - 30.0),
        tp1_price=mnq_round(ref + 8.0),  # wide enough to not fill instantly
    )

    try:
        # Place the bracket and wait for parent fill.
        trade = await fetch_trade(pool, trade_id)
        assert trade is not None
        entry_oid = await tws_harness.bracket.submit_bracket(
            trade, stop_price=stop_price_from(trade)
        )
        assert entry_oid is not None, "submit_bracket failed — parent placement"

        await wait_for_bracket_state(pool, trade_id, "open", timeout=60.0)

        # Pull the original SL, TP, and parent orderIds.
        brackets = await fetch_brackets(pool, trade_id)
        assert len(brackets) == 1
        b = brackets[0]
        parent_oid = int(b["ibkr_entry_order_id"])
        old_sl_oid = int(b["ibkr_stop_order_id"])
        tp_oid = int(b["ibkr_tp_order_id"])

        print(
            f"\n[Probe 1] Bracket placed:"
            f"\n  parent={parent_oid} (Filled at ~${ref:.2f})"
            f"\n  old_SL={old_sl_oid} @ aux ${ref - 30.0:.2f}"
            f"\n  TP={tp_oid} @ lmt ${ref + 1.0:.2f}"
        )

        # If TP already filled (we got here too slowly), abort the test
        # with a clear message rather than asserting something misleading.
        tp_status = await _ibkr_order_status(ibkr, tp_oid)
        if tp_status in TERMINAL_STATUSES:
            pytest.skip(
                f"TP filled too quickly (status={tp_status}). Re-run during "
                f"calmer market or widen tp1_price in this test."
            )

        # Cancel the original SL.
        cancel_ok = await ibkr.cancel_order(old_sl_oid)
        assert cancel_ok, f"cancel_order({old_sl_oid}) returned False"
        await wait_for_order_status(ibkr, old_sl_oid, ("Cancelled",), timeout=15.0)
        print(f"[Probe 1] Old SL {old_sl_oid} cancelled.")

        # Place a NEW SL with parentId pointing at the FILLED parent.
        # This is the cancel-and-replace pattern we're validating.
        contract = ibkr._qualified_contracts.get("MNQ")
        assert contract is not None, "MNQ contract not qualified — TWS issue"

        new_sl_oid = ibkr._ib.client.getReqId()
        new_sl_aux = mnq_round(ref - 25.0)  # similar protective distance
        new_sl_order = StopOrder(
            "SELL",
            1,
            new_sl_aux,
            orderId=new_sl_oid,
            parentId=parent_oid,  # ← THE QUESTION: does this work post-fill?
            transmit=True,
            tif="GTC",
            outsideRth=True,
        )

        # Capture initial cached status before placement so we can log the
        # status sequence (free Q3 answer).
        ib_trade = ibkr._ib.placeOrder(contract, new_sl_order)
        ibkr._orders[int(new_sl_oid)] = ib_trade

        # Log every status transition we see for the new SL until it
        # reaches a stable state. Captures whether it goes
        # PreSubmitted → Submitted or jumps straight to Submitted.
        seen_statuses: list[str] = []

        async def _watch_new_sl():
            last = ""
            deadline = asyncio.get_event_loop().time() + 30.0
            while asyncio.get_event_loop().time() < deadline:
                status = await _ibkr_order_status(ibkr, new_sl_oid)
                if status != last:
                    seen_statuses.append(status)
                    last = status
                if status in ALIVE_STATUSES + TERMINAL_STATUSES:
                    if status in ("Submitted",) + TERMINAL_STATUSES:
                        return
                await asyncio.sleep(0.1)

        await asyncio.wait_for(_watch_new_sl(), timeout=30.0)
        print(
            f"[Probe 1] New SL {new_sl_oid} placed with parentId={parent_oid}. "
            f"Status sequence observed: {seen_statuses}"
        )
        print(
            f"[Probe 1]   → Q3 answer: "
            f"{'PreSubmitted→Submitted (two events)' if 'PreSubmitted' in seen_statuses else 'Submitted directly (one event)'}"
        )

        # If new SL was rejected, the parentId path doesn't work AT ALL on
        # filled parents — different failure mode from "placed but no
        # sibling-cancel."
        if "Cancelled" in seen_statuses or "Inactive" in seen_statuses:
            pytest.fail(
                f"[Probe 1] New SL was REJECTED by IBKR (status sequence "
                f"{seen_statuses}). parentId=<filled_parent> is not accepted "
                f"by IBKR at all. Cancel-and-replace must use a different "
                f"strategy — likely no parentId + Keryx-side sibling cancel."
            )

        # Wait for the TP to fill naturally. During RTH on MNQ, a 1-point
        # tight TP should fill within ~10-30s.
        print("[Probe 1] Waiting for TP to fill naturally...")
        await wait_for_order_status(ibkr, tp_oid, ("Filled",), timeout=120.0)
        print(f"[Probe 1] TP {tp_oid} filled.")

        # Give IBKR a moment to act on the bracket primitive.
        await asyncio.sleep(3.0)

        new_sl_status = await _ibkr_order_status(ibkr, new_sl_oid)
        print(f"[Probe 1] After TP fill, new SL status: {new_sl_status}")

        if new_sl_status == "Cancelled":
            print(
                "\n✓ [Probe 1] PASS: parentId on filled parent RETAINS "
                "sibling cancel-on-fill semantic.\n"
                "  Cancel-and-replace design is sound as drawn (diagram 2).\n"
                "  BracketController does NOT need Keryx-side sibling-cancel logic."
            )
        else:
            pytest.fail(
                f"\n✗ [Probe 1] FAIL: new SL status={new_sl_status} after TP fill "
                f"(expected 'Cancelled').\n"
                f"  parentId-on-filled-parent does NOT retain sibling cancel "
                f"semantic.\n"
                f"  Cancel-and-replace design (diagram 2) needs Keryx-side "
                f"sibling-cancel logic in BracketController.\n"
                f"  Specifically: subscribe to fill events on each bracket leg; "
                f"on any leg fill, explicitly cancel the surviving sibling."
            )

    finally:
        await cleanup_trade_rows(pool, [trade_id])


# =============================================================================
# Probe 2: Does IBKR emit openOrder for an external modify of a bracket child?
# =============================================================================


async def test_probe2_external_modify_emits_openorder_event(tws_harness, tws_clean):
    """OPERATOR ACTION REQUIRED — does IBKR emit openOrder when an SL aux_price
    on a bracket child is modified via TWS UI or IBKR mobile?

    Gates diagram 3's central premise. If yes: the cache-key fix in commit
    38e38390 makes the IBKR→Keryx flow work end-to-end (dashboard reflects
    mobile edits within seconds). If no: the reconciler 30s tick becomes
    the only path that catches such edits; dashboard freshness degrades
    accordingly.

    What this test does:
      1. Places a bracket on paper. Waits for parent fill.
      2. Prints the SL's orderId and current aux to the terminal.
      3. WAITS up to 120s for ibkr_orders.aux_price to change for that SL.

    What the operator must do during the wait:
      Open TWS (or IBKR mobile if connected to the same paper account) and
      modify the SL aux_price by +2 points. Submit the modification.

    The test asserts the modified aux landed in trade_orders_ibkr within
    the timeout. If it didn't, IBKR did not emit an openOrder (or our
    handler didn't process it) — that's the bug diagram 3 needs to design
    around.

    To skip if you don't want to do the manual step right now:
      pytest --tws -v -k "probe1"   (runs only Probe 1)
    """
    pool = tws_harness.db_pool
    ibkr = tws_harness.ibkr
    ref = await wait_for_price(ibkr, "MNQ")
    ref = mnq_round(ref)

    # Bracket with non-marketable TP so it doesn't fill during the wait.
    trade_id = await insert_trade_row_default(
        pool,
        ticker="MNQ",
        direction="long",
        entry_price=ref,
        quantity=1,
        stop_price=mnq_round(ref - 30.0),
        tp1_price=mnq_round(ref + 50.0),  # far — won't fill during the wait
    )

    try:
        trade = await fetch_trade(pool, trade_id)
        assert trade is not None
        entry_oid = await tws_harness.bracket.submit_bracket(
            trade, stop_price=stop_price_from(trade)
        )
        assert entry_oid is not None

        await wait_for_bracket_state(pool, trade_id, "open", timeout=60.0)

        brackets = await fetch_brackets(pool, trade_id)
        b = brackets[0]
        sl_oid = int(b["ibkr_stop_order_id"])

        original_aux = mnq_round(ref - 30.0)
        target_aux = mnq_round(original_aux + 2.0)

        # Print clear instructions. -s flag on pytest invocation needed for
        # the operator to see this in real time.
        print(
            f"\n\n"
            f"   ╔══════════════════════════════════════════════════════════╗\n"
            f"   ║   OPERATOR ACTION REQUIRED  ⏰                            ║\n"
            f"   ╠══════════════════════════════════════════════════════════╣\n"
            f"   ║                                                          ║\n"
            f"   ║   In TWS (or IBKR Mobile on the same paper account):     ║\n"
            f"   ║                                                          ║\n"
            f"   ║   1. Find order #{sl_oid:>10}  (MNQ SELL STP)              ║\n"
            f"   ║   2. Change aux from ${original_aux:>8.2f} to ${target_aux:>8.2f}     ║\n"
            f"   ║   3. Submit the modification.                            ║\n"
            f"   ║                                                          ║\n"
            f"   ║   This test will wait up to 120 seconds for the change   ║\n"
            f"   ║   to land in trade_orders_ibkr via openOrderEvent.       ║\n"
            f"   ║                                                          ║\n"
            f"   ╚══════════════════════════════════════════════════════════╝\n"
            f"\n",
            flush=True,
        )

        matched, last_aux = await _wait_for_ibkr_orders_aux_change(
            pool, sl_oid, target_aux, timeout=120.0
        )

        if matched:
            print(
                f"\n✓ [Probe 2] PASS: external modify reached Keryx via "
                f"openOrderEvent.\n"
                f"  trade_orders_ibkr.aux_price updated to ${target_aux:.2f} "
                f"within timeout.\n"
                f"  Diagram 3's premise is confirmed: IBKR emits openOrder "
                f"for mobile/UI edits on bracket children.\n"
                f"  Cache-key fix (commit 38e38390) is sufficient for the "
                f"IBKR→Keryx flow."
            )
        else:
            pytest.fail(
                f"\n✗ [Probe 2] FAIL: trade_orders_ibkr.aux_price for "
                f"orderId={sl_oid} did not reach ${target_aux:.2f} within "
                f"120s (last observed: {last_aux}).\n"
                f"\n"
                f"  Possible causes (need follow-up to narrow down):\n"
                f"   1. Operator did not perform the modify during the window.\n"
                f"   2. IBKR does NOT emit openOrder for external modifies on\n"
                f"      bracket children (diagram 3's premise is wrong).\n"
                f"   3. The TWS Master API ID setting blocks cross-client\n"
                f"      broadcasts (check Global Config → API).\n"
                f"\n"
                f"  If (2) is the case, diagram 3 needs major revision:\n"
                f"  the reconciler 30s tick becomes the only path that\n"
                f"  catches mobile-side edits; dashboard freshness drops\n"
                f"  from 'near-instant' to 'up to 30s stale.'"
            )

    finally:
        await cleanup_trade_rows(pool, [trade_id])


# =============================================================================
# Probe 3: Is in-place modify on a native bracket child reliable?
# =============================================================================


async def test_probe3_in_place_modify_reliability(tws_harness, tws_clean):
    """Does IBKRClient.modify_order() reliably apply aux_price changes to a
    native bracket SL child, when measured against TWO independent confirmation
    oracles (not the local _orders cache that produced the 884fc701 false
    confirmation)?

    Gates the cancel-and-replace architecture decision. The 2026-05-15 status
    doc claims "IBKR's API is unreliable for in-place modifies of native-bracket
    children" — but cites `bracket-redesign.md` probe results that were about
    OCA-grouped orders, not native bracket children. Meanwhile
    `parallel-native-brackets.md:251` claims modify is TWS-validated against
    paper, and `IBKRClient.modify_order` docstring (line 547-549) asserts
    "IBKR treats this as a true modify — the order does not transition through
    Cancelled, the orderId is preserved." Those two sources contradict each
    other. Probe 3 settles it empirically.

    Setup:
      1. Open a 1-contract long MNQ bracket. Parent MKT, SL ~30 pts below entry,
         TP ~50 pts above (won't fill during the test).
      2. Run a loop of 10 in-place SL aux_price modifies with varied deltas.
      3. After each modify, confirm via two independent oracles:
           (a) trade_orders_ibkr.aux_price (event-chain confirmation —
               openOrderEvent → _on_order_event → _store_order_event UPSERT)
           (b) ibkr.get_open_orders() (broker round-trip via reqOpenOrdersAsync)
      4. Report which oracles agreed on each iteration, summarize, and decide.

    Decision matrix:
      • Both oracles agree on all 10 modifies → in-place modify is reliable;
        cancel-and-replace direction is unnecessary; fix is the confirmation
        oracle in modify_order's caller (dual-await on openOrderEvent with new
        aux_price), not architectural surgery.
      • Round-trip succeeds but event chain doesn't (some/all) → IBKR applies
        modifies reliably but openOrder emission for status-unchanged modifies
        is flaky; confirmation oracle must use round-trip not events.
      • Round-trip disagrees with intended new_aux on any modify → in-place
        modify IS genuinely unreliable; cancel-and-replace direction is
        justified for the bracket-child case.

    Important: this probe is about modify reliability, NOT about Keryx's
    confirmation oracle. We use independent oracles deliberately so the test
    result isn't poisoned by the read-your-own-write bug we already know about.
    """
    pool = tws_harness.db_pool
    ibkr = tws_harness.ibkr
    ref = await wait_for_price(ibkr, "MNQ")
    ref = mnq_round(ref)

    # SL well below entry (30 pts), TP well above (50 pts). Generous gaps so
    # the modifies in the loop stay safely away from market and the trade
    # doesn't close mid-test.
    trade_id = await insert_trade_row_default(
        pool,
        ticker="MNQ",
        direction="long",
        entry_price=ref,
        quantity=1,
        stop_price=mnq_round(ref - 30.0),
        tp1_price=mnq_round(ref + 50.0),
    )

    try:
        trade = await fetch_trade(pool, trade_id)
        assert trade is not None
        entry_oid = await tws_harness.bracket.submit_bracket(
            trade, stop_price=stop_price_from(trade)
        )
        assert entry_oid is not None

        await wait_for_bracket_state(pool, trade_id, "open", timeout=60.0)

        brackets = await fetch_brackets(pool, trade_id)
        assert len(brackets) == 1
        sl_oid = int(brackets[0]["ibkr_stop_order_id"])
        tp_oid = int(brackets[0]["ibkr_tp_order_id"])

        original_aux = mnq_round(ref - 30.0)
        print(
            f"\n[Probe 3] Bracket opened at ref ${ref:.2f}: "
            f"sl_oid={sl_oid} @ ${original_aux:.2f}, tp_oid={tp_oid}"
        )

        # Aux trajectory: walk the SL around within a safe band (-35 to -15
        # from entry). Each delta is applied to the *current* aux, so the
        # SL drifts but stays within range. Mixing positive and negative
        # deltas exercises both "tighten" and "loosen" directions.
        deltas = [+2.0, -1.0, +0.5, -2.5, +3.0, -0.75, +1.25, -1.5, +2.0, -2.0]

        results: list[dict[str, Any]] = []
        current_aux = original_aux

        for i, delta in enumerate(deltas):
            new_aux = mnq_round(current_aux + delta)

            # Clamp to safe range. If we ever drift outside [-35, -15] from
            # entry, snap back to mid (-25) to keep the test stable.
            if not (ref - 35.0 <= new_aux <= ref - 15.0):
                new_aux = mnq_round(ref - 25.0)

            t0 = asyncio.get_event_loop().time()

            modify_ok = await ibkr.modify_order(sl_oid, new_aux_price=new_aux)
            t_modify = asyncio.get_event_loop().time() - t0

            # Oracle (a): event-chain confirmation via trade_orders_ibkr.
            # Poll up to 4s at 100ms intervals.
            event_seen = False
            event_t: float | None = None
            for _ in range(40):
                async with pool.acquire() as conn:
                    row = await conn.fetchrow(
                        "SELECT aux_price FROM trade_orders_ibkr "
                        "WHERE ibkr_order_id = $1",
                        sl_oid,
                    )
                if row is not None and row["aux_price"] is not None:
                    db_aux = float(row["aux_price"])
                    if abs(db_aux - new_aux) <= 0.13:
                        event_seen = True
                        event_t = asyncio.get_event_loop().time() - t0
                        break
                await asyncio.sleep(0.1)

            # Oracle (b): broker round-trip via get_open_orders (reqOpenOrdersAsync).
            # Independent of our local cache.
            broker_orders = await ibkr.get_open_orders()
            round_trip_aux: float | None = None
            round_trip_status: str | None = None
            for bo in broker_orders:
                if int(bo.get("order_id", -1)) == sl_oid:
                    aux = bo.get("aux_price")
                    round_trip_aux = float(aux) if aux is not None else None
                    round_trip_status = bo.get("status")
                    break

            round_trip_match = (
                round_trip_aux is not None
                and abs(round_trip_aux - new_aux) <= 0.13
            )

            results.append(
                {
                    "iter": i,
                    "delta": delta,
                    "old": current_aux,
                    "new": new_aux,
                    "modify_ok": modify_ok,
                    "modify_t": t_modify,
                    "event_seen": event_seen,
                    "event_t": event_t,
                    "round_trip_aux": round_trip_aux,
                    "round_trip_match": round_trip_match,
                    "round_trip_status": round_trip_status,
                }
            )

            current_aux = new_aux
            await asyncio.sleep(1.0)  # gap between modifies

        # Print per-iteration results table.
        print("\n[Probe 3] Per-iteration results:")
        print(
            f"  {'i':>2} {'delta':>7} {'new_aux':>10} "
            f"{'mod':>5} {'evt':>5} {'evt_t':>8} "
            f"{'rt_aux':>10} {'rt_match':>9} {'rt_status':>14}"
        )
        for r in results:
            evt_t = f"{r['event_t']:.2f}s" if r["event_t"] is not None else "—"
            rt_aux = (
                f"{r['round_trip_aux']:.2f}"
                if r["round_trip_aux"] is not None
                else "—"
            )
            rt_status = r["round_trip_status"] or "—"
            print(
                f"  {r['iter']:>2} {r['delta']:>+7.2f} {r['new']:>10.2f} "
                f"{str(r['modify_ok']):>5} {str(r['event_seen']):>5} {evt_t:>8} "
                f"{rt_aux:>10} {str(r['round_trip_match']):>9} {rt_status:>14}"
            )

        n = len(results)
        modify_ok_count = sum(1 for r in results if r["modify_ok"])
        event_ok_count = sum(1 for r in results if r["event_seen"])
        rt_ok_count = sum(1 for r in results if r["round_trip_match"])

        print(f"\n[Probe 3] Summary across {n} modifies:")
        print(f"  modify_order returned True:                 {modify_ok_count}/{n}")
        print(f"  openOrderEvent reached trade_orders_ibkr:   {event_ok_count}/{n}")
        print(f"  reqOpenOrdersAsync confirms new aux_price:  {rt_ok_count}/{n}")

        rt_fails = [r for r in results if not r["round_trip_match"]]
        event_only_fails = [
            r for r in results if r["round_trip_match"] and not r["event_seen"]
        ]

        # Decision branches.
        if rt_fails:
            failed_summary = "\n".join(
                f"    iter {r['iter']}: intended ${r['new']:.2f}, "
                f"round-trip ${r['round_trip_aux']}, status={r['round_trip_status']}"
                for r in rt_fails
            )
            pytest.fail(
                f"\n✗ [Probe 3] FAIL — in-place modify is NOT reliable.\n"
                f"  {len(rt_fails)}/{n} modifies did not land at IBKR per "
                f"reqOpenOrdersAsync round-trip:\n{failed_summary}\n\n"
                f"  Implication: cancel-and-replace direction is justified.\n"
                f"  In-place modify on native bracket children genuinely loses\n"
                f"  modifications. The Keryx-side confirmation oracle bug "
                f"(884fc701) was real but not the only failure mode."
            )

        if event_only_fails:
            event_only_summary = "\n".join(
                f"    iter {r['iter']}: intended ${r['new']:.2f}, "
                f"round-trip confirmed but openOrderEvent never observed"
                for r in event_only_fails
            )
            print(
                f"\n⚠ [Probe 3] PARTIAL — in-place modify works at IBKR, "
                f"but openOrder emission for status-unchanged modifies is flaky.\n"
                f"  {len(event_only_fails)}/{n} modifies had round-trip "
                f"confirmation without event-chain confirmation:\n"
                f"{event_only_summary}\n\n"
                f"  Implication: keep in-place modify, but the confirmation\n"
                f"  oracle must round-trip via reqOpenOrdersAsync rather than\n"
                f"  awaiting openOrderEvent. Cancel-and-replace still unnecessary."
            )
        else:
            print(
                f"\n✓ [Probe 3] PASS — in-place modify on native bracket "
                f"children is RELIABLE.\n"
                f"  All {n} modifies landed at IBKR AND emitted openOrderEvent.\n"
                f"  Implication: cancel-and-replace direction is UNNECESSARY.\n"
                f"  Fix is the confirmation oracle only — replace the\n"
                f"  read-your-own-write cache poll in\n"
                f"  BracketController._confirm_modify_against_broker with\n"
                f"  dual-await on openOrderEvent for the modified orderId\n"
                f"  with the new aux_price. The native bracket primitive\n"
                f"  remains intact; sibling cancel-on-fill stays server-side;\n"
                f"  Scenario B from the design discussion does not exist."
            )

    finally:
        await cleanup_trade_rows(pool, [trade_id])
