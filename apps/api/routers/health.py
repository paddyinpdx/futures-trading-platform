"""
Health Router

Handles system health and status endpoints.
"""

import os

import httpx
from fastapi import APIRouter, Depends, Request

from schemas.responses import HealthResponse
from services.broadcaster import websocket_count
from utils.dependencies import get_repositories_optional, get_trading_engine_optional
from utils.instruments import get_market_status

router = APIRouter(prefix="/health", tags=["Health"])

WEBHOOK_PUBLIC_URL = os.environ.get("TUNNEL_PUBLIC_URL", "https://alerts.keryx.io")


async def _check_webhook_health() -> dict[str, bool]:
    """Check webhook health via external public URL (validates full Cloudflare/Caddy chain)."""
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(f"{WEBHOOK_PUBLIC_URL}/health")
            if resp.status_code == 200:
                data = resp.json()
                return {
                    "reachable": True,
                    "redis_connected": data.get("redis") == "connected",
                }
            return {"reachable": False, "redis_connected": False}
    except Exception:
        return {"reachable": False, "redis_connected": False}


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

    # Build IBKR health details
    ibkr_health = None
    if _ibkr_client is not None:
        ibkr_health = {
            "connected": ibkr_connected or False,
            "tickers": _ibkr_client.get_market_data_status() if ibkr_connected else {},
        }

    # Check webhook health via external URL
    webhook_health = await _check_webhook_health()

    # Market status (uses pandas_market_calendars + FOMC dates)
    market = get_market_status("MES")

    # Active contract rollovers
    active_rollovers: list[dict[str, object]] = []
    if repos is not None:
        from services.rollover_service import get_active_rollovers

        active_rollovers = await get_active_rollovers(repos.db)

    return {
        "status": "running",
        "tts_available": getattr(request.app.state, "polly_client", None) is not None,
        "database_connected": repos is not None,
        "trading_enabled": engine is not None,
        "connected_clients": websocket_count(),
        "ibkr_connected": ibkr_connected,
        "ibkr": ibkr_health,
        "webhook": webhook_health,
        "is_market_open": market["is_open"],
        "is_trading_day": market["is_trading_day"],
        "is_fomc_day": market["is_fomc_day"],
        "active_rollovers": active_rollovers,
    }
