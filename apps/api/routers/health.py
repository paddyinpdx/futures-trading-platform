"""
Health Router

Handles system health and status endpoints.
"""

from fastapi import APIRouter, Depends, Request

from utils.broadcaster import websocket_count
from utils.dependencies import (
    get_config,
    get_repositories_optional,
    get_trading_engine_optional,
    get_tts,
)
from utils.logger import log_warning

router = APIRouter(prefix="/health", tags=["Health"])


@router.get("")
async def health(
    request: Request,
    repos=Depends(get_repositories_optional),
    engine=Depends(get_trading_engine_optional),
    tts=Depends(get_tts),
):
    """Get the current service status and health information."""
    result = {
        "status": "running",
        "tts_available": tts is not None,
        "database_connected": repos is not None,
        "trading_enabled": engine.is_trading_enabled() if engine else False,
        "connected_clients": websocket_count(),
    }

    # Add mock time info if enabled
    if engine and engine.config.get("mock_rth_start_time"):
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

    return result


@router.get("/options")
async def options_health(request: Request, config=Depends(get_config)):
    """Get options trading health status."""
    # Get schwab_client from app.state if available
    schwab_client = getattr(request.app.state, "schwab_client", None)

    underlying_price = 0
    if schwab_client:
        try:
            underlying_price = schwab_client.get_underlying_price()
        except Exception as e:
            log_warning(f"Failed to get underlying price: {e}")

    return {
        "client": "schwab_rest" if schwab_client else "none",
        "live_trading": config.get("trading", {}).get("live_trading", False),
        "underlying_price": underlying_price,
    }
