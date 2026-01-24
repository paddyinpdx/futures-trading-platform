"""
Health Router

Handles system health and status endpoints.
"""

import os

import httpx
from fastapi import APIRouter, Depends, Query, Request

from utils.broadcaster import websocket_count
from utils.dependencies import (
    get_repositories_optional,
    get_trading_engine_optional,
    get_tts,
)
from schemas.responses import HealthResponse, TunnelHealth
from utils.logger import log_debug, log_warning

router = APIRouter(prefix="/health", tags=["Health"])


async def _check_tunnel_health() -> TunnelHealth:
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
    except Exception as e:
        log_warning(f"Tunnel health check error: {e}")
        return {"healthy": False, "configured": True, "error": str(e)}


@router.get("", response_model=HealthResponse)
async def health(
    request: Request,
    repos=Depends(get_repositories_optional),
    engine=Depends(get_trading_engine_optional),
    tts=Depends(get_tts),
    internal: bool = Query(False, description="Internal call - skip tunnel check"),
) -> HealthResponse:
    """Get the current service status and health information."""
    result = {
        "status": "running",
        "tts_available": tts is not None,
        "database_connected": repos is not None,
        "trading_enabled": engine.is_trading_enabled() if engine else False,
        "connected_clients": websocket_count(),
    }

    # Add mock time info if enabled
    if engine and engine.system_config.mock_rth_start_time is not None:
        mock_time = engine._now()
        result["mock_time_enabled"] = True
        # Format as "HH:MM PST" (America/Los_Angeles = PST/PDT)
        result["mock_time"] = mock_time.strftime("%H:%M PST")
    else:
        result["mock_time_enabled"] = False

    # Add active gap info if available
    if repos:
        active_gaps = await repos.gaps.get_active_gaps()

        if active_gaps:
            gaps_list = []
            for gap in active_gaps:
                gaps_list.append(
                    {
                        "ticker": gap["ticker"],
                        "distance": float(gap["distance"]),
                        "direction": gap["direction"],
                        "fill_price": float(gap["fill_price"]),
                        "created_at": gap["created_at"].isoformat(),
                    }
                )
            result["gaps"] = gaps_list
        else:
            result["gaps"] = []
    else:
        result["gaps"] = []

    # Check tunnel health (skip if this is an internal call to avoid infinite loop)
    if not internal:
        result["tunnel"] = await _check_tunnel_health()

    return result
