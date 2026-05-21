"""Admin endpoints for the FakeIB local-dev mode.

Mounted only when ``KERYX_FAKE_BROKER=1``. Lets a streamer / test
script drive FakeIB's scenario knobs (push_price, fill_order, age out,
etc.) without having to reach into the API's Python state directly.

Every endpoint is gated on the env flag: even if this router is somehow
mounted in non-fake mode, calls return 404 instead of touching state.
This is dev infrastructure — never expose externally.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, cast

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from sim.fake_ib import FakeIB


router = APIRouter(prefix="/admin/fake", tags=["admin-fake"])


def _require_fake_mode() -> "FakeIB":
    """Resolve the live FakeIB instance and reject if we're not in fake mode."""
    if os.environ.get("KERYX_FAKE_BROKER") != "1":
        raise HTTPException(
            status_code=404,
            detail="Fake-broker admin endpoints are disabled (KERYX_FAKE_BROKER!=1)",
        )
    # Import inside the request handler so a startup-time import error in
    # production mode is impossible.
    from main import _get_ibkr_client

    client = _get_ibkr_client()
    if client is None:
        raise HTTPException(
            status_code=503,
            detail="IBKRClient not yet initialized — wait for startup to complete",
        )
    fake = getattr(client, "_ib", None)
    if fake is None or type(fake).__name__ != "FakeIB":
        raise HTTPException(
            status_code=500,
            detail=(
                "IBKRClient is not bound to FakeIB. Did you start the API with "
                "KERYX_FAKE_BROKER=1 from the very first connect? Restart required."
            ),
        )
    return cast("FakeIB", fake)


# ---------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------


class PushPriceRequest(BaseModel):  # type: ignore[explicit-any]  # Pydantic BaseModel
    ticker: str = Field(..., description="IB symbol — MNQ / MES / SPX")
    price: float = Field(..., gt=0, description="Last price to inject")


class FillOrderRequest(BaseModel):  # type: ignore[explicit-any]  # Pydantic BaseModel
    order_id: int = Field(..., description="IBKR orderId to force-fill")
    price: float = Field(..., gt=0)
    quantity: float | None = Field(
        None, description="Optional partial-fill quantity (default: full)"
    )


class AgeOutRequest(BaseModel):  # type: ignore[explicit-any]  # Pydantic BaseModel
    order_id: int = Field(..., description="Drop this orderId from open-orders cache")


class SilentDropRequest(BaseModel):  # type: ignore[explicit-any]  # Pydantic BaseModel
    order_id: int = Field(..., description="Acks subsequent modifyOrder but never applies")


# ---------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------


@router.post("/push_price")
async def push_price(body: PushPriceRequest) -> dict[str, object]:
    """Push a market-data tick to FakeIB.

    Updates the cached last price for ``body.ticker`` AND walks every
    live order, auto-filling any LMT/STP whose price is crossed. The
    sibling-cancel cascade on bracket-child fill is automatic.
    """
    fake = _require_fake_mode()
    fake.push_price(body.ticker, body.price)
    return {"ok": True, "ticker": body.ticker, "price": body.price}


@router.post("/fill_order")
async def fill_order(body: FillOrderRequest) -> dict[str, object]:
    """Force-fill a specific order at the given price. Bypasses the
    price-crosses-limit check — useful for scripting exact fill sequences
    that don't depend on a price walk."""
    fake = _require_fake_mode()
    fake.fill_order(body.order_id, price=body.price, qty=body.quantity)
    return {"ok": True, "order_id": body.order_id, "price": body.price}


@router.post("/age_out_order")
async def age_out_order(body: AgeOutRequest) -> dict[str, object]:
    """Remove an order from FakeIB's open-orders cache without changing
    its status. Reproduces the IBKR-cache-aging behavior behind the
    2026-05-19 phantom-exit incident — subsequent reqOpenOrders won't
    return the order, but its bookkeeping is otherwise intact."""
    fake = _require_fake_mode()
    fake.age_out_order(body.order_id)
    return {"ok": True, "order_id": body.order_id}


@router.post("/drop_modify_silently")
async def drop_modify_silently(body: SilentDropRequest) -> dict[str, object]:
    """Configure FakeIB to ack subsequent modifyOrder calls on this
    order without applying them. Reproduces the transmit=False
    carryover bug behind trade 884fc701."""
    fake = _require_fake_mode()
    fake.drop_modify_silently(body.order_id)
    return {"ok": True, "order_id": body.order_id}


@router.get("/state")
async def get_state() -> dict[str, object]:
    """Snapshot of FakeIB's in-memory state — useful for debugging the
    streamer or scripting assertions. Returns order summaries and the
    last-known price per ticker."""
    fake = _require_fake_mode()
    orders = []
    for oid, trade in fake._trades.items():
        order = trade.order
        st = trade.orderStatus
        orders.append(
            {
                "order_id": oid,
                "symbol": getattr(trade.contract, "symbol", ""),
                "order_type": order.orderType,
                "action": order.action,
                "quantity": float(order.totalQuantity),
                "lmt_price": float(getattr(order, "lmtPrice", 0) or 0),
                "aux_price": float(getattr(order, "auxPrice", 0) or 0),
                "parent_id": int(getattr(order, "parentId", 0) or 0),
                "status": st.status,
                "filled": float(st.filled),
                "remaining": float(st.remaining),
                "avg_fill_price": float(st.avgFillPrice),
                "aged_out": oid in fake._aged_out,
                "silent_modify_drop": oid in fake._drop_modify_silently_set,
            }
        )
    return {
        "connected": fake.isConnected(),
        "accounts": fake.managedAccounts(),
        "last_prices": dict(fake._last_prices),
        "orders": orders,
    }
