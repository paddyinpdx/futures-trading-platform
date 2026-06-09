"""Tests for IBKRClient.find_orders_by_ref.

Used by BracketController._send_market_exit to detect a lost-response window
on a closing market order. Must query BOTH reqOpenOrdersAsync and
reqCompletedOrdersAsync — by the time we re-query (1 second after the
failed first attempt), an instant fill may have already moved the order
out of the open feed and into completed.

See plans/naked-position-structural-fix.md F12.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from brokers.ibkr.client import IBKRClient


def _ib_trade(*, order_id: int, order_ref: str, status: str = "Filled") -> SimpleNamespace:
    """Build a minimal IBTrade-shaped object for the mock."""
    return SimpleNamespace(
        order=SimpleNamespace(
            orderId=order_id,
            orderRef=order_ref,
            action="SELL",
            totalQuantity=2,
            orderType="MKT",
            lmtPrice=0,
            auxPrice=0,
            clientId=1,
        ),
        orderStatus=SimpleNamespace(status=status),
        contract=SimpleNamespace(symbol="MES", localSymbol="MESM6"),
    )


def _build_client(*, open_returns, completed_returns, connected: bool = True) -> IBKRClient:
    client = IBKRClient.__new__(IBKRClient)
    # Bare minimum surface used by find_orders_by_ref.
    client._connected = connected
    client._open_orders_lock = asyncio.Lock()
    client._ib = MagicMock()
    client._ib.reqOpenOrdersAsync = AsyncMock(side_effect=open_returns)
    client._ib.reqCompletedOrdersAsync = AsyncMock(side_effect=completed_returns)
    return client


@pytest.mark.asyncio
async def test_returns_match_from_open_orders():
    """A submitted/working order with the target ref appears in the open feed."""
    target_ref = "keryx-close-abcd-1234"
    open_trade = _ib_trade(order_id=42, order_ref=target_ref, status="Submitted")
    client = _build_client(open_returns=[[open_trade]], completed_returns=[[]])

    result = await client.find_orders_by_ref(target_ref)

    assert len(result) == 1
    assert result[0]["order_id"] == 42


@pytest.mark.asyncio
async def test_returns_match_from_completed_orders():
    """An instant-filled order has already moved out of the open feed by the
    time we re-query. Without reqCompletedOrdersAsync this hit is invisible.
    """
    target_ref = "keryx-close-abcd-1234"
    completed_trade = _ib_trade(order_id=99, order_ref=target_ref, status="Filled")
    client = _build_client(
        open_returns=[[]],
        completed_returns=[[completed_trade]],
    )

    result = await client.find_orders_by_ref(target_ref)

    assert len(result) == 1
    assert result[0]["order_id"] == 99


@pytest.mark.asyncio
async def test_returns_empty_when_ref_not_found():
    """Neither feed has an order with the target ref. The first attempt
    legitimately failed at IBKR; retry is appropriate.
    """
    client = _build_client(open_returns=[[]], completed_returns=[[]])

    result = await client.find_orders_by_ref("keryx-close-xyz-9999")

    assert result == []


@pytest.mark.asyncio
async def test_filters_orders_with_different_ref():
    """Other orders without our ref must be filtered out — even if they
    match on ticker/action/qty (a concurrent close on the same trade with a
    different orderRef is not "our" order).
    """
    target_ref = "keryx-close-abcd-1234"
    other_ref = "keryx-close-efgh-5678"
    other_trade = _ib_trade(order_id=42, order_ref=other_ref)
    target_trade = _ib_trade(order_id=99, order_ref=target_ref)
    client = _build_client(
        open_returns=[[other_trade, target_trade]],
        completed_returns=[[]],
    )

    result = await client.find_orders_by_ref(target_ref)

    assert len(result) == 1
    assert result[0]["order_id"] == 99


@pytest.mark.asyncio
async def test_dedupes_orders_appearing_in_both_feeds():
    """An order can momentarily appear in BOTH open and completed feeds.
    De-dupe by orderId so the caller doesn't see it twice.
    """
    target_ref = "keryx-close-abcd-1234"
    same = _ib_trade(order_id=99, order_ref=target_ref)
    client = _build_client(
        open_returns=[[same]],
        completed_returns=[[same]],
    )

    result = await client.find_orders_by_ref(target_ref)

    assert len(result) == 1
    assert result[0]["order_id"] == 99


@pytest.mark.asyncio
async def test_open_query_failure_still_tries_completed_feed():
    """One feed failing is not a complete failure — the other feed may have
    the order. Don't bail out at the IBKR-client layer; let the caller
    decide whether the partial result is enough.
    """
    target_ref = "keryx-close-abcd-1234"
    completed_trade = _ib_trade(order_id=99, order_ref=target_ref)
    client = IBKRClient.__new__(IBKRClient)
    client._connected = True
    client._open_orders_lock = asyncio.Lock()
    client._ib = MagicMock()
    client._ib.reqOpenOrdersAsync = AsyncMock(side_effect=RuntimeError("open feed down"))
    client._ib.reqCompletedOrdersAsync = AsyncMock(return_value=[completed_trade])

    result = await client.find_orders_by_ref(target_ref)

    assert len(result) == 1
    assert result[0]["order_id"] == 99


@pytest.mark.asyncio
async def test_returns_empty_when_disconnected():
    """No queries should run if we're not connected to IBKR."""
    client = IBKRClient.__new__(IBKRClient)
    client._connected = False
    client._ib = MagicMock()
    client._ib.reqOpenOrdersAsync = AsyncMock()
    client._ib.reqCompletedOrdersAsync = AsyncMock()

    result = await client.find_orders_by_ref("keryx-close-x")

    assert result == []
    client._ib.reqOpenOrdersAsync.assert_not_called()
    client._ib.reqCompletedOrdersAsync.assert_not_called()


@pytest.mark.asyncio
async def test_returns_empty_for_empty_ref():
    """Defensive: an empty/None ref must short-circuit so we don't match
    every order with no ref set."""
    client = _build_client(open_returns=[[]], completed_returns=[[]])

    result = await client.find_orders_by_ref("")

    assert result == []
