"""TWS integration test for the partial-bracket-placement cleanup path.

When `submit_bracket` places N native brackets in parallel and any one of
them fails, the controller MUST cancel the parents that succeeded so the
trade can't land at IBKR as a half-bracket (no SL on the second leg, or a
naked entry). This is the partial-failure invariant from
`plans/naked-position-structural-fix.md` §3.

This is hard to trigger naturally — IBKR almost never returns a sync
placement failure for a well-formed bracket. So we hybrid-test: patch
`ibkr.place_native_bracket` to return ok=False for one specific TP price
(the second bracket), while letting the FIRST go to the real broker.
That exercises the same `_cleanup_partial_placement` path against a real
order resting at IBKR, which is what we actually care about.

Uses a LIMIT parent comfortably BELOW market so the succeeded BUY LMT
parent stays unfilled — for a BUY LMT, the limit price is a ceiling
("buy at LMT or LOWER"), so a LMT above market is instantly marketable.
We need LMT well below market so the order rests as a working LIMIT
that won't fill until price drops by 50pt. That gives cleanup time to
cancel cleanly without racing a fill.
"""

from __future__ import annotations

import asyncio

import pytest

from tests.tws._helpers import (
    cleanup_trade_rows,
    fetch_trade,
    insert_trade_row_default,
    open_orders_for_ticker,
    stop_price_from,
)
from tests.tws._probes import get_position_qty, wait_for_price

pytestmark = pytest.mark.asyncio


async def test_partial_bracket_placement_failure_cancels_succeeded_parent(tws_harness, tws_clean):
    """Two-bracket trade, 2nd placement synthetically fails → 1st parent cancelled.

    Verifies the end-to-end partial-cleanup path against a real broker:
      - submit_bracket returns None
      - trades.bracket_state='cancelled', trades.status='cancelled'
      - No working MNQ orders remain at IBKR (the succeeded parent was
        cancelled by `_cleanup_partial_placement`)
      - IBKR net position = 0 (the LIMIT parent never filled)
    """
    pool = tws_harness.db_pool
    ibkr = tws_harness.ibkr
    market = await wait_for_price(ibkr, "MNQ")

    # BUY LMT 50pt BELOW market — non-marketable (BUY LMT's price is a
    # ceiling, so a LMT above market would fill instantly). The 50pt
    # cushion below current market keeps the parent resting until
    # cleanup cancels it.
    entry_price = market - 50.0
    # TPs (SELL LMT) must stay ABOVE current market — empirically IBKR can
    # mark a TP child "Submitted" before its parent fills, and a SELL LMT
    # below market would fire immediately. Place TPs above market in
    # absolute terms, not entry-relative.
    tp1_price = market + 30.0
    tp2_price = market + 60.0  # the placement we synthetically fail
    # SL (SELL STP) below entry for a long. With entry at market-50, the
    # SL at market-80 sits 80pt below market — comfortably non-marketable.
    stop_price = market - 80.0

    trade_id = await insert_trade_row_default(
        pool,
        ticker="MNQ",
        direction="long",
        entry_price=entry_price,
        quantity=2,
        stop_price=stop_price,
        tp1_price=tp1_price,
        tp2_price=tp2_price,
    )

    real_place = ibkr.place_native_bracket
    invocations: list[float] = []

    async def synthetic_fail_on_tp2(**kwargs):
        invocations.append(float(kwargs["tp_price"]))
        if abs(float(kwargs["tp_price"]) - tp2_price) < 0.01:
            return {
                "ok": False,
                "entry_order_id": None,
                "stop_order_id": None,
                "tp_order_id": None,
                "error": "synthetic: forced 2nd-bracket failure",
            }
        return await real_place(**kwargs)

    ibkr.place_native_bracket = synthetic_fail_on_tp2

    try:
        before = await fetch_trade(pool, trade_id)
        assert before is not None

        result = await tws_harness.bracket.submit_bracket(
            before,
            stop_price=stop_price_from(before),
            entry_limit_price=entry_price,
        )
        assert result is None, (
            f"submit_bracket should return None when one bracket fails; got {result}"
        )
        assert len(invocations) == 2, (
            f"expected 2 placement attempts; got {len(invocations)}: {invocations}"
        )

        after = await fetch_trade(pool, trade_id)
        assert after is not None
        assert after["bracket_state"] == "cancelled", (
            f"trades.bracket_state should be 'cancelled'; got {after['bracket_state']!r}"
        )
        assert after["status"] == "cancelled", (
            f"trades.status should be 'cancelled'; got {after['status']!r}"
        )

        # Cleanup fires children-then-parent before submit_bracket returns;
        # give IBKR a few seconds for all 3 cancels to terminalize. 1s was
        # observed insufficient — the SL child can linger in PreSubmitted
        # for ~2s before status flips to Cancelled.
        await asyncio.sleep(3.0)
        residual = open_orders_for_ticker(ibkr, "MNQ")
        assert residual == [], (
            f"After partial-failure cleanup, no MNQ orders should remain working "
            f"at IBKR; got {[(t.order.orderId, t.orderStatus.status) for t in residual]}"
        )

        # LIMIT parent was 50pt above market — never filled before we cancelled it.
        net = await get_position_qty(ibkr, "MNQ")
        assert net == 0, (
            f"IBKR position={net}, expected 0 (cleanup before the LIMIT parent could fill)"
        )

    finally:
        ibkr.place_native_bracket = real_place
        await cleanup_trade_rows(pool, [trade_id])
