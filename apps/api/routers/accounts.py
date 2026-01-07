"""
Accounts Router

Handles trading account queries.
"""

from fastapi import APIRouter, Depends

from utils.dependencies import get_trading_engine

router = APIRouter(prefix="/accounts", tags=["Accounts"])


@router.get("")
async def get_accounts(engine=Depends(get_trading_engine)):
    """
    Get list of available trading accounts.

    Returns:
        {
            "accounts": [
                {
                    "name": "Brokerage",
                    "type": "brokerage",
                    "default_ticker": "SPX",
                    "enabled": true,
                    "is_demo": false,
                    "can_place_orders": true
                },
                ...
            ],
            "active_account": "Brokerage"
        }
    """
    return {
        "accounts": engine.trading_config.list_accounts(),
        "active_account": engine.trading_config.active_account_name,
    }
