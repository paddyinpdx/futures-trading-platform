"""Smoke tests for FakeIB.

Proves the substitution boundary works: real IBKRClient.connect() drives
real ib_async-shaped calls against FakeIB, and Keryx sees the same event
contract it sees in prod.

Subsequent test files exercise scenario-specific behavior (TP modify,
aged-out entry, etc.). Keep this file focused on contract proofs —
"the seam holds" — not on bug reproductions.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

from tests.fake_tws import FakeIB


# ---------------------------------------------------------------------
# Direct FakeIB checks (no IBKRClient yet; lowest-level proof)
# ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fake_ib_connect_disconnect_round_trip():
    """The simplest contract: connectAsync flips isConnected; disconnect
    flips it back. If this fails, nothing else works."""
    fake = FakeIB()
    assert not fake.isConnected()

    await fake.connectAsync(host="127.0.0.1", port=4002, clientId=1)
    assert fake.isConnected()
    assert fake.managedAccounts() == ["DU0000000"]

    fake.disconnect()
    assert not fake.isConnected()


@pytest.mark.asyncio
async def test_fake_ib_qualify_resolves_mnq():
    """qualifyContractsAsync round-trip: input has just symbol+secType+
    exchange; output is enriched with localSymbol, conId, currency."""
    from ib_async import ContFuture

    fake = FakeIB()
    await fake.connectAsync()

    contract = ContFuture("MNQ", exchange="CME")
    (qualified,) = await fake.qualifyContractsAsync(contract)
    assert qualified.localSymbol == "MNQM6"
    assert qualified.conId > 0
    assert qualified.currency == "USD"


# ---------------------------------------------------------------------
# IBKRClient drives FakeIB end-to-end
# ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ibkr_client_connect_against_fake_ib():
    """The full IBKRClient.connect() pipeline runs against FakeIB:
    connectAsync + qualifyContractsAsync (MES/MNQ/SPX) + reqMktData +
    reqAccountUpdates + event subscriptions.

    Substitution point: patch ib_async.IB so IBKRClient's
    ``self._ib = IB()`` returns our FakeIB instance.
    """
    fake = FakeIB()
    with patch("brokers.ibkr.client.IB", return_value=fake):
        from brokers.ibkr.client import IBKRClient

        client = IBKRClient(host="fake", port=0, client_id=42)
        await client.connect()

    assert client.is_connected()
    # MNQ resolution propagated through qualify → IBKRClient cache.
    assert client.get_contract_ticker("MNQ") == "MNQM6"
    assert client.get_contract_ticker("MES") == "MESM6"

    # No price ticks pushed yet — get_price returns None.
    assert client.get_price("MNQ") is None

    # Seed a price → IBKRClient should see it (reads from the Ticker
    # registered during reqMktData).
    fake.set_price("MNQ", 28937.00)
    assert client.get_price("MNQ") == 28937.00

    await client.disconnect()
    assert not client.is_connected()


# ---------------------------------------------------------------------
# Event surface: openOrder + orderStatus + execDetails fire correctly
# ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_place_order_emits_open_and_status_events():
    """When ib.placeOrder is called, both openOrderEvent and
    orderStatusEvent fire. Keryx's IBKRClient routes both to the same
    order-event callback (apps/api/brokers/ibkr/client.py:151-152) —
    if either doesn't fire, downstream order bookkeeping silently breaks.
    """
    from ib_async import LimitOrder, ContFuture

    fake = FakeIB()
    await fake.connectAsync()
    contract = (await fake.qualifyContractsAsync(ContFuture("MNQ", exchange="CME")))[0]

    open_seen: list[int] = []
    status_seen: list[tuple[int, str]] = []
    fake.openOrderEvent += lambda t: open_seen.append(t.order.orderId)
    fake.orderStatusEvent += lambda t: status_seen.append((t.order.orderId, t.orderStatus.status))

    order = LimitOrder("BUY", 1, 28937.00, orderId=fake.client.getReqId(), tif="GTC")
    ib_trade = fake.placeOrder(contract, order)

    assert ib_trade.orderStatus.status == "PreSubmitted"
    assert open_seen == [order.orderId]
    assert status_seen == [(order.orderId, "PreSubmitted")]


@pytest.mark.asyncio
async def test_fill_order_emits_status_exec_and_commission_in_order():
    """The fill cascade Keryx depends on: orderStatus(Filled) →
    execDetails(Fill) → commissionReport(CommissionReport). If any are
    missing or out of order, IBKREventService's bookkeeping (which
    writes trade_exits) breaks in subtle ways.
    """
    from ib_async import LimitOrder, ContFuture

    fake = FakeIB()
    await fake.connectAsync()
    contract = (await fake.qualifyContractsAsync(ContFuture("MNQ", exchange="CME")))[0]

    events: list[str] = []
    fake.orderStatusEvent += lambda t: events.append(f"status:{t.orderStatus.status}")
    fake.execDetailsEvent += lambda t, f: events.append(f"exec:{f.execution.price}")
    fake.commissionReportEvent += lambda t, f, r: events.append(f"commission:{r.execId}")

    order = LimitOrder("SELL", 1, 28940.00, orderId=fake.client.getReqId(), tif="GTC")
    fake.placeOrder(contract, order)
    events.clear()  # ignore the PreSubmitted from placement

    fake.fill_order(order.orderId, price=28940.00)

    # Order matters: status → exec → commission (mirrors ib_async).
    assert events[0] == "status:Filled"
    assert events[1].startswith("exec:28940")
    assert events[2].startswith("commission:fake.")
