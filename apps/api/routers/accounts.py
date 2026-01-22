"""
Accounts Router

Handles trading account queries.
"""

from fastapi import APIRouter, Depends

from schemas.responses import AccountsResponse
from utils.dependencies import get_trading_engine

router = APIRouter(prefix="/accounts", tags=["Accounts"])


@router.get("", response_model=AccountsResponse, summary="Accounts")
async def get_accounts(engine=Depends(get_trading_engine)) -> AccountsResponse:
    """List of available trading accounts."""
    return {
        "accounts": engine.trading_config.list_accounts(),
        "active_account": engine.trading_config.active_account_name,
    }
