"""
Broker Router

Endpoints for IBKR broker data (executions, fills).
"""

import asyncio
from datetime import date

from fastapi import APIRouter, Depends, Query

from repositories import Repositories
from repositories.trade_orders_ibkr import TradeOrderIbkrRow
from schemas.responses import (
    BrokerDailyPnlResponse,
    BrokerExecutionsResponse,
    BrokerOrderItem,
    BrokerOrdersByTradeResponse,
    BrokerOrdersResponse,
    BrokerPositionsResponse,
    BrokerSyncResponse,
    OpenPositionFillsResponse,
    PositionReconciliationResponse,
)
from utils.dependencies import get_repositories
from utils.instruments import get_contract_multiplier
from utils.validation import parse_uuid

router = APIRouter(prefix="/broker", tags=["Broker"])


@router.get(
    "/positions",
    summary="IBKR Portfolio Positions",
    response_model=BrokerPositionsResponse,
)
async def get_broker_positions() -> BrokerPositionsResponse:
    """Get current IBKR portfolio positions with unrealized P&L."""
    from main import _get_ibkr_client

    ibkr_client = _get_ibkr_client()
    if ibkr_client is None or not ibkr_client.is_connected():
        return BrokerPositionsResponse(positions=[], connected=False)

    positions = await ibkr_client.get_positions()
    return BrokerPositionsResponse(
        positions=[
            {
                "ticker": p["ticker"],
                "quantity": p["quantity"],
                "avg_cost": p["avg_cost"] / get_contract_multiplier(p["ticker"]),
                "unrealized_pnl": p["unrealized_pnl"],
            }
            for p in positions
        ],
        connected=True,
    )


@router.get(
    "/reconciliation",
    summary="Position Reconciliation",
    response_model=PositionReconciliationResponse,
)
async def get_position_reconciliation(
    repos: Repositories = Depends(get_repositories),
) -> PositionReconciliationResponse:
    """Compare IBKR positions vs Keryx open+closing trades."""
    from main import _get_ibkr_client, db_pool

    ibkr_client = _get_ibkr_client()
    if ibkr_client is None or not ibkr_client.is_connected() or db_pool is None:
        return PositionReconciliationResponse(mismatches=[], connected=False)

    from services.position_reconciliation_service import PositionReconciliationService

    service = PositionReconciliationService(db_pool, ibkr_client)
    mismatches = await service.check()
    return PositionReconciliationResponse(
        mismatches=[
            {
                "ticker": m["ticker"],
                "ibkr_quantity": m["ibkr_quantity"],
                "keryx_quantity": m["keryx_quantity"],
                "difference": m["difference"],
            }
            for m in mismatches
        ],
        connected=True,
    )


@router.get(
    "/daily-pnl",
    summary="IBKR Daily P&L",
    response_model=BrokerDailyPnlResponse,
)
async def get_broker_daily_pnl(
    target_date: date = Query(alias="date", description="Date (YYYY-MM-DD)"),
    repos: Repositories = Depends(get_repositories),
) -> BrokerDailyPnlResponse:
    """Get aggregated IBKR P&L for a given date, all tickers."""
    result = await repos.trade_executions_ibkr.get_daily_pnl(target_date)

    return BrokerDailyPnlResponse(
        date=target_date.isoformat(),
        realized_pnl=result.realized_pnl,
        commission=result.commission,
        net_pnl=result.net_pnl,
        points=result.points,
        unlinked_fill_count=result.unlinked_fill_count,
    )


@router.get(
    "/open-position-fills",
    summary="Open Position Fills",
    response_model=OpenPositionFillsResponse,
)
async def get_open_position_fills(
    repos: Repositories = Depends(get_repositories),
) -> OpenPositionFillsResponse:
    """Get fills from open Keryx trades alongside IBKR position summaries."""
    from main import _get_ibkr_client

    ibkr_client = _get_ibkr_client()
    if ibkr_client is None or not ibkr_client.is_connected():
        return OpenPositionFillsResponse(positions=[], fills=[], connected=False)

    ibkr_positions, fills, keryx_qty_by_ticker = await asyncio.gather(
        ibkr_client.get_positions(),
        repos.trade_executions_ibkr.get_open_trade_fills(),
        repos.trades.get_aggregate_position_by_ticker(),
    )

    position_summaries = []
    for pos in ibkr_positions:
        if pos["quantity"] == 0:
            continue
        pos_ticker = pos["ticker"]
        multiplier = get_contract_multiplier(pos_ticker)
        avg_cost = pos["avg_cost"] / multiplier if multiplier else pos["avg_cost"]
        keryx_qty = keryx_qty_by_ticker.get(pos_ticker, 0)
        position_summaries.append(
            {
                "ticker": pos_ticker,
                "ibkr_quantity": pos["quantity"],
                "ibkr_avg_cost": round(avg_cost, 2),
                "ibkr_unrealized_pnl": round(pos["unrealized_pnl"], 2),
                "keryx_quantity": keryx_qty,
                "mismatch": pos["quantity"] != keryx_qty,
            }
        )

    items = []
    for f in fills:
        trade_id_val = f["keryx_trade_id"]
        entry = f["trade_entry_price"]
        items.append(
            {
                "id": str(f["id"]),
                "ibkr_exec_id": f["ibkr_exec_id"],
                "ibkr_order_id": f["ibkr_order_id"],
                "keryx_trade_id": str(trade_id_val) if trade_id_val else None,
                "ticker": f["ticker"],
                "side": f["side"],
                "quantity": float(f["quantity"]),
                "price": float(f["price"]),
                "executed_at": f["executed_at"].isoformat(),
                "trade_direction": f["trade_direction"],
                "trade_entry_price": float(entry) if entry is not None else None,
                "trade_status": f["trade_status"],
            }
        )

    return OpenPositionFillsResponse(
        positions=position_summaries,
        fills=items,
        connected=True,
    )


@router.get(
    "/executions",
    summary="IBKR Executions for Date",
    response_model=BrokerExecutionsResponse,
)
async def get_broker_executions(
    target_date: date = Query(alias="date", description="Date (YYYY-MM-DD)"),
    repos: Repositories = Depends(get_repositories),
) -> BrokerExecutionsResponse:
    """Get all IBKR execution/fill records for a given date, all tickers."""
    executions = await repos.trade_executions_ibkr.get_by_date(target_date)

    items = []
    for ex in executions:
        trade_id_val = ex.get("keryx_trade_id")
        commission = ex.get("commission")
        realized_pnl = ex.get("realized_pnl")
        items.append(
            {
                "id": str(ex["id"]),
                "ibkr_exec_id": ex["ibkr_exec_id"],
                "ibkr_order_id": ex["ibkr_order_id"],
                "keryx_trade_id": str(trade_id_val) if trade_id_val else None,
                "ticker": ex["ticker"],
                "contract_ticker": ex.get("contract_ticker"),
                "side": ex["side"],
                "quantity": float(ex["quantity"]),
                "price": float(ex["price"]),
                "avg_price": float(ex["avg_price"]),
                "exchange": ex["exchange"],
                "commission": float(commission) if commission is not None else None,
                "realized_pnl": float(realized_pnl) if realized_pnl is not None else None,
                "client_id": ex.get("client_id"),
                "executed_at": ex["executed_at"].isoformat(),
                "trade_direction": ex.get("trade_direction"),
            }
        )

    return BrokerExecutionsResponse(
        date=target_date.isoformat(),
        executions=items,
        count=len(items),
    )


@router.post(
    "/executions/sync",
    summary="Sync IBKR Executions",
    response_model=BrokerSyncResponse,
)
async def sync_broker_executions(
    # Empty string means "sync all tickers" — intentional exception to the
    # NO TICKER DEFAULTS rule since this is an IBKR session-level sync,
    # not a trading operation that could silently use the wrong ticker.
    ticker: str = Query("", description="Ticker to sync (empty = all)"),
) -> BrokerSyncResponse:
    """
    Manually re-fetch and store all executions from IBKR for the current session.

    Useful for backfilling fills that may have been missed.

    Uses the GLOBAL `ibkr_execution_service` (initialized in main.py with
    bracket-fill callbacks wired). A fresh instance — as the legacy code did
    — would have all callback slots at None and silently drop bracket SL/TP
    fills when `_reconcile_exit_fill` reaches the per-bracket dispatch.
    See plans/naked-position-structural-fix.md F4.
    """
    from main import ibkr_execution_service

    if ibkr_execution_service is None:
        return BrokerSyncResponse(synced=0, error="IBKR execution service not initialized")

    count = await ibkr_execution_service.sync_executions(ticker)
    return BrokerSyncResponse(synced=count)


def _to_order_item(row: TradeOrderIbkrRow) -> BrokerOrderItem:
    """Project a trade_orders_ibkr DB row onto the API response shape."""
    trade_id_val = row.get("keryx_trade_id")
    limit = row.get("limit_price")
    aux = row.get("aux_price")
    avg = row.get("avg_fill_price")
    return BrokerOrderItem(
        id=str(row["id"]),
        ibkr_perm_id=int(row["ibkr_perm_id"]),
        ibkr_order_id=int(row["ibkr_order_id"]),
        keryx_trade_id=str(trade_id_val) if trade_id_val else None,
        ticker=row["ticker"],
        contract_ticker=row.get("contract_ticker"),
        action=row["action"],
        order_type=row["order_type"],
        quantity=float(row["quantity"]),
        limit_price=float(limit) if limit is not None else None,
        aux_price=float(aux) if aux is not None else None,
        tif=row.get("tif"),
        ibkr_parent_order_id=row.get("ibkr_parent_order_id"),
        transmit=row.get("transmit"),
        outside_rth=row.get("outside_rth"),
        client_id=row.get("client_id"),
        status=row["status"],
        filled_qty=float(row["filled_qty"]),
        remaining_qty=float(row["remaining_qty"]),
        avg_fill_price=float(avg) if avg is not None else None,
        submitted_at=row["submitted_at"].isoformat(),
        last_status_at=row["last_status_at"].isoformat(),
    )


@router.get(
    "/orders",
    summary="IBKR Orders for Date",
    response_model=BrokerOrdersResponse,
)
async def get_broker_orders(
    target_date: date = Query(alias="date", description="Date (YYYY-MM-DD)"),
    repos: Repositories = Depends(get_repositories),
) -> BrokerOrdersResponse:
    """Full order lifecycle (placement, status, modify, cancel, fill) for a date.

    Use this to diagnose what IBKR did with each order without leaving Keryx.
    The trade_executions_ibkr fills view shows only Filled rows; this view
    shows everything — including the Cancelled and never-filled orders that
    are usually only visible in the IBKR mobile app.
    """
    rows = await repos.trade_orders_ibkr.get_by_date(target_date)
    items = [_to_order_item(r) for r in rows]
    return BrokerOrdersResponse(
        date=target_date.isoformat(),
        orders=items,
        count=len(items),
    )


@router.get(
    "/orders/by-trade/{trade_id}",
    summary="IBKR Orders for Trade",
    response_model=BrokerOrdersByTradeResponse,
)
async def get_broker_orders_by_trade(
    trade_id: str,
    repos: Repositories = Depends(get_repositories),
) -> BrokerOrdersByTradeResponse:
    """Every IBKR order linked to a specific Keryx trade.

    Includes each native bracket's entry parent + SL + TP, any modifications
    (cancel-and-replace produces fresh rows), and any market-exit children —
    the full audit trail for a single trade.
    """
    trade_uuid = parse_uuid(trade_id, "trade_id")
    rows = await repos.trade_orders_ibkr.get_by_trade_id(trade_uuid)
    items = [_to_order_item(r) for r in rows]
    return BrokerOrdersByTradeResponse(
        trade_id=str(trade_uuid),
        orders=items,
        count=len(items),
    )


@router.post(
    "/orders/sync",
    summary="Sync IBKR Orders",
    response_model=BrokerSyncResponse,
)
async def sync_broker_orders() -> BrokerSyncResponse:
    """Re-fetch all orders from IBKR for the current session and upsert.

    Useful after a Keryx restart that may have missed openOrder/orderStatus
    events while disconnected. IBKR's reqCompletedOrders retains ~24h, so
    multi-day history relies on the live event stream.

    Uses the GLOBAL `ibkr_execution_service` (see `sync_broker_executions`
    above for rationale).
    """
    from main import ibkr_execution_service

    if ibkr_execution_service is None:
        return BrokerSyncResponse(synced=0, error="IBKR execution service not initialized")

    count = await ibkr_execution_service.sync_orders()
    return BrokerSyncResponse(synced=count)
