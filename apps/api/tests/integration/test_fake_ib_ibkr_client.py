"""IBKRClient-layer integration: real IBKRClient driving FakeIB.

The next layer up from ``test_fake_ib_smoke.py``: instead of poking
``FakeIB`` directly, real ``IBKRClient`` methods (``place_native_bracket``,
``modify_order``, ``cancel_order``) drive FakeIB through the same
ib_async-shaped API surface they use in prod.

If any of these tests breaks, IBKRClient's wrapper logic (transmit=True
on modify, parentId chaining, _ibkr_trades_cache tracking, etc.) has
diverged from the broker contract — which is exactly the kind of
silent bug we keep getting hit by.
"""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest

from tests.fake_tws import FakeIB


# ---------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------


@pytest.fixture
async def fake_ib():
    """A FakeIB substituted for ib_async.IB everywhere ib_async.IB is
    constructed during the test."""
    fake = FakeIB()
    with patch("brokers.ibkr.client.IB", return_value=fake):
        yield fake


@pytest.fixture
async def ibkr_client(fake_ib):
    """A real IBKRClient connected to FakeIB. Lifecycle managed by the
    fixture so tests don't have to call connect/disconnect."""
    from brokers.ibkr.client import IBKRClient

    client = IBKRClient(host="fake", port=0, client_id=1)
    await client.connect()
    yield client
    await client.disconnect()


# ---------------------------------------------------------------------
# place_native_bracket
# ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_place_native_bracket_creates_three_orders_with_parent_chain(ibkr_client, fake_ib):
    """A native bracket places the parent + SL + TP atomically. The
    parent gets transmit=False, the SL gets parentId=parent, the TP gets
    parentId=parent + transmit=True. Verified empirically by
    test_native_bracket_modify_preserves_oca on 2026-05-07 against live TWS.
    If we ever break the parentId chain, the broker rejects the bracket
    and Keryx ends up with an unbracketed parent — the naked-position
    failure mode behind the 2026-05-08 ``3dc801cd`` incident.
    """
    result = await ibkr_client.place_native_bracket(
        ticker="MNQ",
        direction="long",
        parent_type="market",
        quantity=1,
        sl_price=28800.00,
        tp_price=29000.00,
    )

    assert result["ok"] is True
    parent_oid = result["ibkr_entry_order_id"]
    sl_oid = result["ibkr_stop_order_id"]
    tp_oid = result["ibkr_tp_order_id"]
    assert parent_oid is not None and sl_oid is not None and tp_oid is not None
    assert len({parent_oid, sl_oid, tp_oid}) == 3, "All three orderIds must be unique"

    # Check FakeIB's internal view: 3 trades, child parentIds set correctly.
    assert len(fake_ib._trades) == 3
    parent = fake_ib._trades[parent_oid]
    sl = fake_ib._trades[sl_oid]
    tp = fake_ib._trades[tp_oid]

    assert int(sl.order.parentId) == parent_oid
    assert int(tp.order.parentId) == parent_oid
    assert parent.order.action == "BUY"
    assert sl.order.action == "SELL"
    assert tp.order.action == "SELL"
    assert float(sl.order.auxPrice) == 28800.00
    assert float(tp.order.lmtPrice) == 29000.00

    # Bracket-children index is populated for sibling-cancel routing.
    assert fake_ib._bracket_children[parent_oid] == {sl_oid, tp_oid}


@pytest.mark.asyncio
async def test_parent_fill_arms_children_to_submitted(ibkr_client, fake_ib):
    """Pre-fill: parent + SL + TP all sit in PreSubmitted (transmit=False
    on parent and SL means IBKR holds them off-market). When the parent
    fills, IBKR's native bracket primitive activates both children —
    Keryx sees orderStatus events flipping them PreSubmitted → Submitted.

    If this transition gets dropped, BracketController.derive_state_for_bracket
    returns 'awaiting_entry' forever, blocking modify/cancel operations.
    """
    result = await ibkr_client.place_native_bracket(
        ticker="MNQ",
        direction="long",
        parent_type="market",
        quantity=1,
        sl_price=28800.00,
        tp_price=29000.00,
    )
    parent_oid = result["ibkr_entry_order_id"]
    sl_oid = result["ibkr_stop_order_id"]
    tp_oid = result["ibkr_tp_order_id"]

    # Pre-fill statuses.
    assert fake_ib._trades[sl_oid].orderStatus.status == "PreSubmitted"
    assert fake_ib._trades[tp_oid].orderStatus.status == "PreSubmitted"

    fake_ib.fill_order(parent_oid, price=28900.00)

    # Parent terminal, children armed.
    assert fake_ib._trades[parent_oid].orderStatus.status == "Filled"
    assert fake_ib._trades[sl_oid].orderStatus.status == "Submitted"
    assert fake_ib._trades[tp_oid].orderStatus.status == "Submitted"


# ---------------------------------------------------------------------
# modify_order
# ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_modify_tp_price_updates_limit_on_fake_ib(ibkr_client, fake_ib):
    """The bread-and-butter case: PATCH /price-profit-target ultimately
    drives ``ibkr_client.modify_order(tp_oid, new_limit_price=X)``. After
    the modify, FakeIB's tracked Order should reflect the new price.

    If this breaks, every operator TP edit silently no-ops at the broker
    — the trade card shows the new price but IBKR holds the old one.
    """
    result = await ibkr_client.place_native_bracket(
        ticker="MNQ",
        direction="long",
        parent_type="market",
        quantity=1,
        sl_price=28800.00,
        tp_price=29000.00,
    )
    tp_oid = result["ibkr_tp_order_id"]
    fake_ib.fill_order(result["ibkr_entry_order_id"], price=28937.00)

    ok = await ibkr_client.modify_order(tp_oid, new_limit_price=28950.00)
    assert ok is True
    assert float(fake_ib._trades[tp_oid].order.lmtPrice) == 28950.00


@pytest.mark.asyncio
async def test_modify_with_silent_drop_acks_but_leaves_price_unchanged(ibkr_client, fake_ib):
    """Reproducer for trade 884fc701 (2026-05-15): IBKR has a quirk where
    modifies issued with transmit=False are acked at the openOrder event
    but never applied at the broker. We pinned transmit=True in
    IBKRClient.modify_order to fix it; this test guards against
    regression by configuring FakeIB to silently drop the modify.

    Pins the read-your-own-write divergence that any modify-confirmation
    must respect: the in-place-mutated local cache echoes the operator's
    intent, but authoritative broker state (get_open_orders, which
    round-trips reqOpenOrdersAsync) still holds the OLD price. Confirming
    against the cache instead of broker truth produces a false
    confirmation (trade b45775ca).
    """
    result = await ibkr_client.place_native_bracket(
        ticker="MNQ",
        direction="long",
        parent_type="market",
        quantity=1,
        sl_price=28800.00,
        tp_price=29000.00,
    )
    tp_oid = result["ibkr_tp_order_id"]
    fake_ib.fill_order(result["ibkr_entry_order_id"], price=28937.00)

    fake_ib.drop_modify_silently(tp_oid)

    # modify_order returns True (ib_async's local placeOrder succeeded),
    # but the broker-side price didn't change. IBKRClient has no way to
    # know this synchronously from the cache — detection requires an
    # authoritative round-trip.
    ok = await ibkr_client.modify_order(tp_oid, new_limit_price=28950.00)
    assert ok is True

    # Local cache reflects the operator's intent (modify_order mutated the
    # Order in place before FakeIB silently dropped it).
    assert float(fake_ib._trades[tp_oid].order.lmtPrice) == 28950.00

    # Broker truth still holds the OLD price — the modify never landed.
    # This is the divergence a local-cache read hides and get_open_orders
    # (authoritative) exposes.
    broker_orders = await ibkr_client.get_open_orders()
    tp_broker = next((o for o in broker_orders if o["order_id"] == tp_oid), None)
    assert tp_broker is not None
    assert tp_broker["limit_price"] == 29000.00, (
        "broker must still report the pre-modify limit — the silent drop "
        "never moved it; only the locally-mutated cache shows 28950"
    )


# ---------------------------------------------------------------------
# get_open_orders — serialization + bounded round-trip
# ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_concurrent_open_orders_queries_are_serialized(ibkr_client, fake_ib):
    """reqOpenOrders is serialized behind a client lock so two in-flight
    callers (the 30s orders reconciler + a modify-path confirm) can't race on
    ib_async's single openOrderEnd completion — the race that wedged the modify
    worker in prod trade 9726d926. With a small delay on the broker query, two
    concurrent get_open_orders calls must NOT overlap: FakeIB's high-water mark
    of in-flight queries stays at 1. Without the lock it would reach 2.
    """
    fake_ib.set_open_orders_delay(0.1)
    await asyncio.gather(
        ibkr_client.get_open_orders(),
        ibkr_client.get_open_orders(),
        ibkr_client.get_open_orders(),
    )
    assert fake_ib.open_orders_max_inflight == 1, fake_ib.open_orders_max_inflight


@pytest.mark.asyncio
async def test_open_orders_query_times_out_instead_of_hanging(ibkr_client, fake_ib):
    """An unresponsive open-orders query degrades to [] within the bound rather
    than hanging the caller forever (the root of the prod 504 / worker wedge)."""
    fake_ib.set_open_orders_delay(30.0)
    result = await asyncio.wait_for(ibkr_client.get_open_orders(), timeout=5.0)
    assert result == []


# ---------------------------------------------------------------------
# cancel_order
# ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cancel_marks_terminal_and_emits_orderstatus(ibkr_client, fake_ib):
    """ibkr_client.cancel_order(oid) → FakeIB transitions order to
    Cancelled and emits orderStatusEvent. Keryx's order-event handler
    is what writes the terminal state to ibkr_orders mirror."""
    result = await ibkr_client.place_native_bracket(
        ticker="MNQ",
        direction="long",
        parent_type="market",
        quantity=1,
        sl_price=28800.00,
        tp_price=29000.00,
    )
    sl_oid = result["ibkr_stop_order_id"]

    status_events: list[tuple[int, str]] = []
    fake_ib.orderStatusEvent += lambda t: status_events.append(
        (t.order.orderId, t.orderStatus.status)
    )

    cancelled = await ibkr_client.cancel_order(sl_oid)
    assert cancelled is True
    assert fake_ib._trades[sl_oid].orderStatus.status == "Cancelled"
    assert (sl_oid, "Cancelled") in status_events


# ---------------------------------------------------------------------
# Sibling cancel on bracket-child fill
# ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tp_fill_cancels_sibling_stop(ibkr_client, fake_ib):
    """The native bracket primitive: when TP fills, IBKR auto-cancels
    the sibling SL (and vice versa). FakeIB models this in fill_order.
    If this breaks, Keryx would think both legs are still alive after a
    partial close — the trade-card "pending" bracket display is partly
    rooted in this state.
    """
    result = await ibkr_client.place_native_bracket(
        ticker="MNQ",
        direction="long",
        parent_type="market",
        quantity=1,
        sl_price=28800.00,
        tp_price=29000.00,
    )
    parent_oid = result["ibkr_entry_order_id"]
    sl_oid = result["ibkr_stop_order_id"]
    tp_oid = result["ibkr_tp_order_id"]

    fake_ib.fill_order(parent_oid, price=28937.00)  # entry fill arms children
    fake_ib.fill_order(tp_oid, price=29000.00)  # TP fires

    assert fake_ib._trades[tp_oid].orderStatus.status == "Filled"
    assert fake_ib._trades[sl_oid].orderStatus.status == "Cancelled"


# ---------------------------------------------------------------------
# Price-driven auto-fill (5s tick replay precursor)
# ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_push_price_auto_fills_lmt_tp_when_crossed(ibkr_client, fake_ib):
    """Foundation for the 5s-tick replay scenario: when push_price ticks
    a market through a resting LMT TP boundary, the order auto-fills.
    Mimics IBKR's real broker behavior — a LMT SELL at $29000 fills as
    soon as bid ≥ $29000 (we simplify to last >= limit)."""
    result = await ibkr_client.place_native_bracket(
        ticker="MNQ",
        direction="long",
        parent_type="market",
        quantity=1,
        sl_price=28800.00,
        tp_price=29000.00,
    )
    parent_oid = result["ibkr_entry_order_id"]
    tp_oid = result["ibkr_tp_order_id"]

    fake_ib.fill_order(parent_oid, price=28937.00)  # arms children

    # Price drifts up. Neither cross yet.
    fake_ib.push_price("MNQ", 28950.00)
    assert fake_ib._trades[tp_oid].orderStatus.status == "Submitted"

    # Price crosses TP — auto-fill fires.
    fake_ib.push_price("MNQ", 29000.50)
    assert fake_ib._trades[tp_oid].orderStatus.status == "Filled"
    assert float(fake_ib._trades[tp_oid].orderStatus.avgFillPrice) == 29000.00
