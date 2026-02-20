"""
Health Router

Handles system health and status endpoints.
"""

import os

import httpx
from fastapi import APIRouter, Depends, Query, Request

from services.broadcaster import websocket_count
from utils.dependencies import (
    get_repositories_optional,
    get_trading_engine_optional,
)
from schemas.responses import HealthResponse
from utils.logger import log_debug, log_warning

router = APIRouter(prefix="/health", tags=["Health"])


async def _check_tunnel_health():
    """Check if the Cloudflare tunnel is reachable."""
    tunnel_url = os.environ.get("TUNNEL_PUBLIC_URL")

    if not tunnel_url:
        return {"healthy": False, "configured": False, "error": "Not configured"}

    # Ping /health?internal=true through the tunnel (internal=true skips tunnel check)
    ping_url = f"{tunnel_url.rstrip('/')}/health?internal=true"

    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            response = await client.get(ping_url)

            if response.status_code == 200:
                log_debug(f"Tunnel health check passed: {ping_url}")
                return {"healthy": True, "configured": True}
            else:
                log_warning(f"Tunnel health check failed: HTTP {response.status_code}")
                return {
                    "healthy": False,
                    "configured": True,
                    "error": f"HTTP {response.status_code}",
                }
    except httpx.TimeoutException:
        log_warning(f"Tunnel health check timed out: {ping_url}")
        return {"healthy": False, "configured": True, "error": "Connection timed out"}
    except httpx.ConnectError:
        log_warning("Tunnel health check connection failed")
        return {"healthy": False, "configured": True, "error": "Connection failed"}
    except Exception as e:  # noqa: BLE001 - external health check failure
        log_warning(f"Tunnel health check error: {e}")
        return {"healthy": False, "configured": True, "error": str(e)}


@router.get("", response_model=HealthResponse)
async def health(
    request: Request,
    repos=Depends(get_repositories_optional),
    engine=Depends(get_trading_engine_optional),
    internal: bool = Query(False, description="Internal call - skip tunnel check"),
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

    result = {
        "status": "running",
        "tts_available": getattr(request.app.state, "polly_client", None) is not None,
        "database_connected": repos is not None,
        "trading_enabled": engine.is_trading_enabled() if engine else False,
        "connected_clients": websocket_count(),
        "ibkr_connected": ibkr_connected,
        "ibkr": ibkr_health,
        "position_synced": position_synced,
    }

    # Check tunnel health (skip if this is an internal call to avoid infinite loop)
    if not internal:
        result["tunnel"] = await _check_tunnel_health()

    return result
