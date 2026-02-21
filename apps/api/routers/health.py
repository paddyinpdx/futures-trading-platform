"""
Health Router

Handles system health and status endpoints.
"""

from fastapi import APIRouter, Depends, Request

from services.broadcaster import websocket_count
from utils.dependencies import (
    get_repositories_optional,
    get_trading_engine_optional,
)
from utils.instruments import get_market_status
from schemas.responses import HealthResponse

router = APIRouter(prefix="/health", tags=["Health"])


@router.get("", response_model=HealthResponse)
async def health(
    request: Request,
    repos=Depends(get_repositories_optional),
    engine=Depends(get_trading_engine_optional),
):
    """Get the current service status and health information."""
    # Check IBKR connection and market data
    from main import _get_ibkr_client

    _ibkr_client = _get_ibkr_client()
    ibkr_connected = _ibkr_client.is_connected() if _ibkr_client is not None else None

    # Check position sync (lightweight — reads from IBKR cache + DB query)
    position_synced = None
    if ibkr_connected and engine:
        try:
            for t in ["MES", "MNQ"]:
                disc = await engine.reconcile_positions(t)
                if disc is not None and disc != 0:
                    position_synced = False
                    break
            else:
                position_synced = True
        except Exception:  # noqa: BLE001 - health check must not fail
            position_synced = None

    # Build IBKR health details
    ibkr_health = None
    if _ibkr_client is not None:
        ibkr_health = {
            "connected": ibkr_connected or False,
            "tickers": _ibkr_client.get_market_data_status() if ibkr_connected else {},
            "position_synced": position_synced,
        }

    # Market status (uses pandas_market_calendars + FOMC dates)
    market = get_market_status("MES")

    return {
        "status": "running",
        "tts_available": getattr(request.app.state, "polly_client", None) is not None,
        "database_connected": repos is not None,
        "trading_enabled": engine.is_trading_enabled() if engine else False,
        "connected_clients": websocket_count(),
        "ibkr_connected": ibkr_connected,
        "ibkr": ibkr_health,
        "position_synced": position_synced,
        "is_market_open": market["is_open"],
        "is_trading_day": market["is_trading_day"],
        "is_fomc_day": market["is_fomc_day"],
    }
