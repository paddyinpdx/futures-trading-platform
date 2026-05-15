"""End-to-end bracket lifecycle tests against a localhost TWS paper account.

Pairs with `test_parallel_brackets.py` (atomicity and primitives) and
`test_pending_broker_lifecycle.py` (manual-pending flow). This file holds the
remaining scenarios those don't cover:
  - production INSERT path with the schema's column default → submit →
    fill → exits live (regression for trade bdb706db / migration 137).
  - TP edit "reduce 2 to 1" through `request_modify` (regression for the
    green-toast bug on trade 7b3813bf).

Assertion strategy: each test pulls the specific orderIds the bracket
controller persisted into `trade_brackets` and verifies their type, status,
and price attributes at IBKR — robust against openTrades() cache lag and
residual orders from prior tests.

See tests/tws/README.md for setup and operational notes.
"""

from __future__ import annotations

import asyncio

import pytest

from tests.tws._helpers import (
    ALIVE_STATUSES,
    cleanup_trade_rows,
    fetch_trade,
    find_orders_by_id,
    insert_trade_row_default,
    stop_price_from,
    wait_for_bracket_state,
)


async def _bracket_leg_ids(pool, trade_id) -> tuple[list[int], list[int], list[int]]:
    """(entry_oids, stop_oids, tp_oids) for a trade — one of each per bracket.

    Native parent-child brackets persist their order_ids on trade_brackets,
    one row per TP slot. The trade-level legacy columns were dropped in
    Chunk 9 (commit c231a7be).
    """
    rows = await pool.fetch(
        """
        SELECT ibkr_entry_order_id, ibkr_stop_order_id, ibkr_tp_order_id
        FROM trade_brackets
        WHERE trade_id = $1
        ORDER BY tp_rank
        """,
        trade_id,
    )
    entries = [int(r["ibkr_entry_order_id"]) for r in rows if r["ibkr_entry_order_id"]]
    stops = [int(r["ibkr_stop_order_id"]) for r in rows if r["ibkr_stop_order_id"]]
    tps = [int(r["ibkr_tp_order_id"]) for r in rows if r["ibkr_tp_order_id"]]
    return entries, stops, tps


def _format_trade_log(leg) -> str:
    """Render a Trade's IBKR-side event log for diagnostics."""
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
    """Each leg must be in a working state at IBKR. Surfaces IBKR's event log on fail."""
    for oid in oids:
        leg = by_id[oid]
        status = leg.orderStatus.status
        if status in ALIVE_STATUSES:
            continue
        order = leg.order
        raise AssertionError(
            f"bracket leg orderId={oid} ({order.orderType} {order.action} "
            f"qty={order.totalQuantity} "
            f"lmt={getattr(order, 'lmtPrice', None)} "
            f"aux={getattr(order, 'auxPrice', None)}) "
            f"status={status!r}, expected one of {ALIVE_STATUSES}\n"
            f"IBKR trade log:\n{_format_trade_log(leg)}"
        )


async def _wait_legs_alive(ibkr, oids: list[int], timeout: float = 3.0) -> dict:
    """Poll until every leg is in a working state, then return the lookup dict.

    Retries because IBKR can transiently report 'ValidationError' immediately
    after placement when warning codes (2100-2169) fire — these aren't
    rejections, the order continues through PendingSubmit/PreSubmitted.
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
    missing = set(oids) - set(last_by_id.keys())
    if missing:
        raise AssertionError(f"bracket leg orderIds not found at IBKR within {timeout}s: {missing}")
    _assert_alive(last_by_id, oids)
    return last_by_id  # unreachable: _assert_alive always raises here


def _ibkr_net_position(ibkr, ticker: str) -> int:
    """Net position quantity at IBKR for a ticker. 0 if no position."""
    for pos in ibkr._ib.positions():
        if pos.contract.symbol == ticker:
            return int(pos.position)
    return 0


pytestmark = pytest.mark.asyncio


# =============================================================================
# Test 1: Regression for trade bdb706db (migration-137 naked-position bug)
# =============================================================================


async def test_full_lifecycle_from_default_state(tws_harness, tws_clean):
    """Production INSERT path → submit → fill → exits live + position open.

    Regression for trade bdb706db (2026-04-28): migration 137 set
    bracket_state's column default to 'closed', so production INSERTs
    started new trades in 'closed'. submit_bracket's CAS to
    'awaiting_entry' silently failed; parent placed; on_entry_fill's CAS
    silently failed; no exits placed. Position naked.

    Asserts the full chain end-to-end:
      - INSERT lands in pending|closed (whichever is the current default).
      - submit_bracket → on_entry_fill → bracket_state='open' in DB.
      - Each bracket row has entry/stop/tp order_ids persisted.
      - Each persisted ID exists at IBKR with the correct order type.
      - Each is in a working/protective state.
      - IBKR holds the expected long position (parent really filled).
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
        # insert_trade_row_default leaves status='pending'; submit_bracket
        # below places the broker side and the entry fill flips it to 'open'.
        assert before["status"] == "pending", (
            f"helper-inserted trade should be status='pending'; got {before['status']!r}"
        )

        entry_oid = await tws_harness.bracket.submit_bracket(
            before, stop_price=stop_price_from(before)
        )
        assert entry_oid is not None, "submit_bracket returned None — parent placement failed"

        await wait_for_bracket_state(pool, trade_id, "open", timeout=120.0)

        entry_oids, stop_oids, tp_oids = await _bracket_leg_ids(pool, trade_id)
        assert entry_oids, (
            "trade_brackets has no ibkr_entry_order_id — submit_bracket didn't persist"
        )
        assert len(stop_oids) == len(entry_oids), (
            f"bracket rows have entries {entry_oids} but stops {stop_oids} — "
            "every bracket should carry its own SL leg"
        )
        assert len(tp_oids) == len(entry_oids), (
            f"bracket rows have entries {entry_oids} but TPs {tp_oids} — "
            "every bracket should carry its own TP leg"
        )

        # Each persisted leg is alive at IBKR with the correct type.
        all_ids = [*stop_oids, *tp_oids]
        by_id = await _wait_legs_alive(ibkr, all_ids)
        for stop_oid in stop_oids:
            assert by_id[stop_oid].order.orderType == "STP", (
                f"stop {stop_oid} type={by_id[stop_oid].order.orderType}, expected STP"
            )
        for tp_oid in tp_oids:
            assert by_id[tp_oid].order.orderType == "LMT", (
                f"TP {tp_oid} type={by_id[tp_oid].order.orderType}, expected LMT"
            )

        # IBKR confirms the position is real. If the parent never filled
        # but Keryx thought it did, this catches it.
        net = _ibkr_net_position(ibkr, "MNQ")
        assert net == 2, f"IBKR MNQ position={net}, expected +2 (long)"

    finally:
        await cleanup_trade_rows(pool, [trade_id])


# =============================================================================
# Test 2: TP edit "reduce 2 to 1" — regression for the green-toast bug
# =============================================================================


async def test_tp_edit_reduce_two_to_one_keeps_bracket_alive(tws_harness, tws_clean):
    """Reduce 2 real TPs to 1 → bracket stays at 2 TP slots (real + placeholder).

    Regression for trade 7b3813bf: user dropped TP2, raised TP1 qty in the
    Edit Target modal, saw a green-success toast but IBKR cancelled BOTH
    TPs. Fix relies on `pad_targets_with_placeholders` forcing 2 TP slots
    (real + placeholder at +1500 pts) so the bracket child set never drops
    below the expected count.

    Drives the post-router path: `request_modify(new_tp_prices=[real, placeholder])`.
    Verifies: post-modify bracket has both TPs alive with the requested
    real price + an unreachable placeholder.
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
        await tws_harness.bracket.submit_bracket(trade, stop_price=stop_price_from(trade))
        await wait_for_bracket_state(pool, trade_id, "open", timeout=120.0)

        # trade.status='open' flips on the FIRST parent fill; the second
        # parent's children may still be pre-active at IBKR. Modifying an
        # inactive child gets silently overridden when IBKR activates the
        # child with its original params on parent fill. Wait for every
        # bracket to derive 'open' (both parents filled) before modifying.
        deadline = asyncio.get_event_loop().time() + 30.0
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

        # Router builds new_tp_prices via pad_targets_with_placeholders; mirror
        # that shape so the controller sees the post-padded form.
        new_tp_real = ref + 20.0
        placeholder_price = ref + 1500.0  # PLACEHOLDER_TP_POINTS[1]
        ok = await tws_harness.bracket.request_modify(
            trade_id, new_tp_prices=[new_tp_real, placeholder_price]
        )
        assert ok is True, "request_modify returned False — broker rejected"

        after = await fetch_trade(pool, trade_id)
        assert after["status"] == "open"
        _entry_oids, stop_oids, tp_oids = await _bracket_leg_ids(pool, trade_id)

        assert len(tp_oids) == 2, (
            f"bracket child set corrupted: expected 2 TP slots after reduce-to-1 "
            f"(real + placeholder), got {tp_oids}. This is the green-toast bug pattern."
        )

        all_ids = [*stop_oids, *tp_oids]
        by_id = await _wait_legs_alive(ibkr, all_ids)

        for stop_oid in stop_oids:
            assert by_id[stop_oid].order.orderType == "STP"
        for tp_oid in tp_oids:
            assert by_id[tp_oid].order.orderType == "LMT"

        # Poll IBKR's local cache until the modified TPs converge to the
        # requested prices (one real, one placeholder). IBKR can briefly
        # override a modify on a bracket child as the parent activates;
        # ib_async's openOrderEvent re-syncs once the modify is fully
        # applied. Up to 5s for the cache to reflect post-modify prices.
        deadline = asyncio.get_event_loop().time() + 5.0
        while asyncio.get_event_loop().time() < deadline:
            by_id = find_orders_by_id(ibkr, all_ids)
            prices = sorted(by_id[oid].order.lmtPrice for oid in tp_oids if oid in by_id)
            if (
                len(prices) == len(tp_oids)
                and abs(prices[0] - new_tp_real) < 0.5
                and prices[1] >= ref + 1000.0
            ):
                break
            await asyncio.sleep(0.1)

        # TP prices: one real, one unreachable placeholder.
        tp_prices = sorted(by_id[oid].order.lmtPrice for oid in tp_oids)
        assert abs(tp_prices[0] - new_tp_real) < 0.5, (
            f"real TP price not at IBKR: expected ~{new_tp_real}, got {tp_prices[0]}"
        )
        assert tp_prices[1] >= ref + 1000.0, (
            f"placeholder TP not in unreachable range: got {tp_prices[1]}"
        )

    finally:
        await cleanup_trade_rows(pool, [trade_id])
