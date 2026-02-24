"""
Broker Router

Endpoints for IBKR broker data (executions, fills).
"""

from datetime import date

from fastapi import APIRouter, Depends, Query

from repositories import Repositories
from schemas.responses import BrokerExecutionsResponse, BrokerSyncResponse
from utils.dependencies import get_repositories

router = APIRouter(prefix="/broker", tags=["Broker"])


@router.get(
    "/executions",
    summary="IBKR Executions for Date",
    response_model=BrokerExecutionsResponse,
)
async def get_broker_executions(
    ticker: str = Query(..., description="Ticker to filter by"),
    target_date: date = Query(alias="date", description="Date (YYYY-MM-DD)"),
    repos: Repositories = Depends(get_repositories),
) -> BrokerExecutionsResponse:
    """Get all IBKR execution/fill records for a given date and ticker."""
    executions = await repos.trade_executions_ibkr.get_by_date(target_date, ticker)

    items = []
    for ex in executions:
        trade_id_val = ex.get("trade_id")
        commission = ex.get("commission")
        realized_pnl = ex.get("realized_pnl")
        items.append(
            {
                "id": str(ex["id"]),
                "exec_id": ex["exec_id"],
                "order_id": ex["order_id"],
                "trade_id": str(trade_id_val) if trade_id_val else None,
                "ticker": ex["ticker"],
                "side": ex["side"],
                "quantity": float(ex["quantity"]),
                "price": float(ex["price"]),
                "avg_price": float(ex["avg_price"]),
                "exchange": ex["exchange"],
                "commission": float(commission) if commission is not None else None,
                "realized_pnl": float(realized_pnl) if realized_pnl is not None else None,
                "executed_at": ex["executed_at"].isoformat(),
            }
        )

    return BrokerExecutionsResponse(
        date=target_date.isoformat(),
        ticker=ticker,
        executions=items,  # type: ignore[arg-type]  # Pydantic converts dicts to models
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
    """
    from main import db_pool
    from services.ibkr_execution_service import IBKRExecutionService

    if db_pool is None:
        return BrokerSyncResponse(synced=0, error="Database not available")

    service = IBKRExecutionService(db_pool)
    count = await service.sync_executions(ticker)
    return BrokerSyncResponse(synced=count)
