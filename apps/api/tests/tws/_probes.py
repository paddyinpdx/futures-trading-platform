"""Low-level ib_async probes for the parallel-native-brackets redesign.

These helpers use ib_async directly (not the production IBKRClient wrapper)
so the tests can verify broker-side behavior of primitives that don't yet
exist in the production client. Once the redesign lands, these should be
replaced by tests that exercise the real production methods — but until
then, the probes let us prove the design's load-bearing assumptions
empirically before any production code is written.

Scope kept tight: each helper does one thing the production client doesn't
already do, and only what's needed for the tests in test_parallel_brackets.py.
"""

from __future__ import annotations

import asyncio
import warnings
from typing import Any, Optional

from ib_async import IB, LimitOrder, MarketOrder, Order, StopOrder
from ib_async import Trade as IBTrade


class ModifyNeededRetryWarning(UserWarning):
    """Surfaced when ``modify_and_await_propagation`` had to retry past attempt 1.

    The expected behavior is that ib_async's modifyOrder propagates on the
    first call within ``attempt_timeout``; needing a retry implies IBKR
    dropped the modify message (paper-environment noise). Tests still pass
    on retry, but accumulating this warning across many runs is the signal
    of a real primitive degradation — not just an isolated paper hiccup.
    """


def _qualified_contract(ibkr, ticker: str) -> Any:
    """Pull the qualified contract the production client uses for `ticker`.

    Probes go through the same contract object as production order placement,
    so behavior matches what Keryx would observe in real trading. Raises if
    the ticker isn't in the production map (test setup error).
    """
    contract = ibkr._qualified_contracts.get(ticker)
    if contract is None:
        raise RuntimeError(
            f"_qualified_contract: {ticker} not in IBKRClient._qualified_contracts "
            f"(test wiring should restrict to MNQ — see conftest._CONTRACT_MAP)."
        )
    return contract


async def place_standalone_stp(
    ibkr,
    ticker: str,
    action: str,
    quantity: int,
    aux_price: float,
) -> tuple[int, IBTrade]:
    """Place a standalone STP (no parent, no OCA) and return (orderId, IBTrade).

    Used by modify-atomicity probes — needs no surrounding bracket. Caller
    is responsible for cancelling on cleanup. tws_clean handles any
    residue if the test fails.
    """
    ib: IB = ibkr._ib
    contract = _qualified_contract(ibkr, ticker)
    oid = ib.client.getReqId()
    order = StopOrder(
        action,
        quantity,
        aux_price,
        orderId=oid,
        transmit=True,
        outsideRth=True,
        tif="GTC",
    )
    trade = ib.placeOrder(contract, order)
    return int(oid), trade


async def modify_order_in_place(
    ibkr,
    trade: IBTrade,
    *,
    new_aux_price: Optional[float] = None,
    new_limit_price: Optional[float] = None,
    new_quantity: Optional[int] = None,
) -> IBTrade:
    """Modify an existing order via placeOrder with the SAME orderId.

    This is ib_async's documented modify path. Updating fields on the
    Order object then re-calling placeOrder triggers IBKR's modify
    semantics (no new orderId, no cancel, in-place update).

    Returns the IBTrade reference (same object as input — placeOrder
    returns the existing trade for known orderIds).
    """
    ib: IB = ibkr._ib
    order = trade.order
    if new_aux_price is not None:
        order.auxPrice = new_aux_price
    if new_limit_price is not None:
        order.lmtPrice = new_limit_price
    if new_quantity is not None:
        order.totalQuantity = new_quantity
    contract = trade.contract
    return ib.placeOrder(contract, order)


async def modify_and_await_propagation(
    ibkr,
    trade: IBTrade,
    *,
    new_aux_price: Optional[float] = None,
    new_limit_price: Optional[float] = None,
    new_quantity: Optional[int] = None,
    attempt_timeout: float = 5.0,
    max_attempts: int = 3,
) -> tuple[bool, list[str]]:
    """Modify an order and wait until IBKR confirms the new value, with
    retry-on-silent-drop.

    IBKR paper occasionally drops a modify message without an errorEvent or
    openOrderEvent — the order's local fields are updated but the broker-
    side value never changes. This helper detects that by polling the
    order's actual ``auxPrice`` / ``lmtPrice`` / ``totalQuantity`` and
    re-issuing the modify if the broker hasn't propagated within
    ``attempt_timeout``. Capped at ``max_attempts``.

    Returns ``(True, log)`` on success where ``log`` is a list of
    per-attempt outcome strings. Returns ``(False, log)`` if the broker
    never reflected the new value after all attempts.

    When success requires more than one attempt, emits a
    :class:`ModifyNeededRetryWarning` so the operator can spot a real
    primitive degradation across runs while still accepting the
    occasional environmental drop.
    """
    expected: dict[str, Any] = {}
    if new_aux_price is not None:
        expected["auxPrice"] = float(new_aux_price)
    if new_limit_price is not None:
        expected["lmtPrice"] = float(new_limit_price)
    if new_quantity is not None:
        expected["totalQuantity"] = float(new_quantity)
    if not expected:
        raise ValueError("modify_and_await_propagation: must specify at least one field")

    log: list[str] = []
    for attempt in range(1, max_attempts + 1):
        await modify_order_in_place(
            ibkr,
            trade,
            new_aux_price=new_aux_price,
            new_limit_price=new_limit_price,
            new_quantity=new_quantity,
        )
        deadline = asyncio.get_event_loop().time() + attempt_timeout
        while asyncio.get_event_loop().time() < deadline:
            order = trade.order
            observed = {field: float(getattr(order, field) or 0) for field in expected}
            if all(abs(observed[f] - expected[f]) <= 0.01 for f in expected):
                log.append(f"attempt {attempt}: propagated")
                if attempt > 1:
                    warnings.warn(
                        f"modify_and_await_propagation: needed {attempt} attempts to "
                        f"propagate {expected!r} — first attempt(s) dropped by IBKR. "
                        f"Tolerated, but recurring instances indicate a real degradation. "
                        f"Log: {log}",
                        ModifyNeededRetryWarning,
                        stacklevel=2,
                    )
                return True, log
            await asyncio.sleep(0.05)
        observed = {field: float(getattr(trade.order, field) or 0) for field in expected}
        log.append(f"attempt {attempt}: still {observed!r}, expected {expected!r}")
    return False, log


async def place_native_bracket_qty1(
    ibkr,
    ticker: str,
    direction: str,
    parent_type: str,
    sl_aux_price: float,
    tp_lmt_price: float,
    parent_lmt_price: Optional[float] = None,
) -> tuple[int, int, int, list[IBTrade]]:
    """Place a single native IBKR bracket: parent (qty=1) + SL + TP.

    All three orders share a parentId chain. transmit=True only on the
    last child (TP) so IBKR receives them as a batch.

    Returns (parent_oid, sl_oid, tp_oid, [parent_trade, sl_trade, tp_trade]).

    direction: 'long'/'bullish' for BUY entry; 'short'/'bearish' for SELL.
    parent_type: 'market' or 'limit'. parent_lmt_price required if 'limit'.
    """
    if parent_type == "limit" and parent_lmt_price is None:
        raise ValueError("place_native_bracket_qty1: limit parent needs parent_lmt_price")

    ib: IB = ibkr._ib
    contract = _qualified_contract(ibkr, ticker)
    is_long = direction in ("long", "bullish")
    entry_action = "BUY" if is_long else "SELL"
    exit_action = "SELL" if is_long else "BUY"

    parent_oid = ib.client.getReqId()
    sl_oid = ib.client.getReqId()
    tp_oid = ib.client.getReqId()

    if parent_type == "limit":
        assert parent_lmt_price is not None
        parent_order: Order = LimitOrder(
            entry_action,
            1,
            parent_lmt_price,
            orderId=parent_oid,
            transmit=False,
            outsideRth=True,
            tif="GTC",
        )
    else:
        parent_order = MarketOrder(
            entry_action,
            1,
            orderId=parent_oid,
            transmit=False,
            tif="GTC",
        )

    sl_order = StopOrder(
        exit_action,
        1,
        sl_aux_price,
        orderId=sl_oid,
        parentId=parent_oid,
        transmit=False,
        outsideRth=True,
        tif="GTC",
    )
    tp_order = LimitOrder(
        exit_action,
        1,
        tp_lmt_price,
        orderId=tp_oid,
        parentId=parent_oid,
        transmit=True,
        outsideRth=True,
        tif="GTC",
    )

    parent_trade = ib.placeOrder(contract, parent_order)
    sl_trade = ib.placeOrder(contract, sl_order)
    tp_trade = ib.placeOrder(contract, tp_order)

    return int(parent_oid), int(sl_oid), int(tp_oid), [parent_trade, sl_trade, tp_trade]


async def get_position_qty(ibkr, ticker: str) -> int:
    """Net position qty at IBKR for `ticker`. Forces a fresh refresh."""
    ib: IB = ibkr._ib
    await ib.reqPositionsAsync()
    for pos in ib.positions():
        if pos.contract.symbol == ticker:
            return int(pos.position)
    return 0


async def wait_for_price(ibkr, ticker: str, timeout: float = 10.0) -> float:
    """Block until ibkr.get_price(ticker) returns a positive value.

    Market-data subscription takes a moment after connect to start streaming.
    The very first test in a session may run before the cache is populated;
    later tests usually find a value immediately. This helper papers over that
    asymmetry. Returns the price; raises if the cache never populates.
    """
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        p = ibkr.get_price(ticker)
        if p is not None and p > 0:
            return float(p)
        await asyncio.sleep(0.25)
    raise AssertionError(
        f"wait_for_price: {ticker} price not streaming after {timeout}s — "
        f"check market data subscription on TWS for this contract."
    )


async def cancel_oid(ibkr, oid: int) -> None:
    """Best-effort cancel by orderId. Used for explicit test cleanup."""
    ib: IB = ibkr._ib
    for trade in ib.trades():
        if int(trade.order.orderId) == oid:
            try:
                ib.cancelOrder(trade.order)
            except Exception:  # noqa: BLE001
                pass
            return
