"""
Alerts Router

Handles alert queries and manual alert submission.
"""

from datetime import datetime
from typing import Any, Literal, Optional

import pytz
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from constants.market import MARKET_CLOSE, MARKET_OPEN
from handlers.alerts import handle_trade_alert
from repositories import Repositories
from routers.settings import is_approval_required
from schemas.responses import AlertsHealthResponse, AlertsResponse
from utils.dependencies import get_db, get_trading_engine_optional, get_tts, get_repositories
from utils.transformers import get_confidence_level
from utils.validation import parse_date_param


def _validate_spx_rth(ticker: str, timestamp_str: Optional[str]) -> None:
    """
    Validate that SPX alerts are within regular trading hours.

    RTH for SPX: 6:30 AM - 1:00 PM PT (from constants/market.py)

    Args:
        ticker: Alert ticker symbol
        timestamp_str: Optional ISO timestamp (UTC)

    Raises:
        HTTPException: If SPX alert is outside RTH
    """
    if ticker != "SPX":
        return  # Only validate SPX

    # Parse timestamp - use provided or current time
    if timestamp_str:
        try:
            ts = datetime.fromisoformat(timestamp_str.replace("Z", "+00:00"))
        except ValueError:
            return  # If we can't parse, let it through
    else:
        ts = datetime.now(pytz.UTC)

    # Convert to PT
    pt = pytz.timezone("America/Los_Angeles")
    ts_pt = ts.astimezone(pt)

    # Parse market hours from constants
    open_parts = MARKET_OPEN.split(":")
    close_parts = MARKET_CLOSE.split(":")
    open_minutes = int(open_parts[0]) * 60 + int(open_parts[1])
    close_minutes = int(close_parts[0]) * 60 + int(close_parts[1])

    # Get current time in minutes
    current_minutes = ts_pt.hour * 60 + ts_pt.minute

    if current_minutes < open_minutes or current_minutes >= close_minutes:
        time_str = ts_pt.strftime("%I:%M %p")
        raise HTTPException(
            status_code=400,
            detail=f"SPX alerts are only valid during RTH ({MARKET_OPEN} - {MARKET_CLOSE} PT). "
            f"Selected time: {time_str}",
        )


class ManualAlertRequest(BaseModel):
    """Request body for manual alert submission."""

    message: str = Field(..., description="Alert message in TradingView format")
    timestamp: Optional[str] = Field(
        None, description="Optional ISO timestamp for historical alerts"
    )


router = APIRouter(prefix="/alerts", tags=["Alerts"])


def _format_trade_alert(alert: dict[str, Any]) -> dict[str, Any]:
    """Format a trade alert for frontend compatibility."""
    import json

    alert_dict = dict(alert)
    # Map 'traded' to 'has_trade' for frontend compatibility
    if "traded" in alert_dict:
        alert_dict["has_trade"] = alert_dict.pop("traded")
    # Map tv_alert_message to message for frontend compatibility
    if "tv_alert_message" in alert_dict:
        alert_dict["message"] = alert_dict.pop("tv_alert_message")

    # Parse qualification_details if it's a JSON string
    qd = alert_dict.get("qualification_details")
    if qd and isinstance(qd, str):
        try:
            alert_dict["qualification_details"] = json.loads(qd)
        except (json.JSONDecodeError, TypeError):
            alert_dict["qualification_details"] = None

    # Merge qualification_trace into qualification_details for frontend
    qualification_trace = alert_dict.pop("qualification_trace", None)
    if qualification_trace:
        # Parse if it's a JSON string
        if isinstance(qualification_trace, str):
            try:
                qualification_trace = json.loads(qualification_trace)
            except (json.JSONDecodeError, TypeError):
                qualification_trace = None

        # Merge into qualification_details
        if qualification_trace:
            if alert_dict.get("qualification_details"):
                alert_dict["qualification_details"]["qualification_trace"] = qualification_trace
            else:
                alert_dict["qualification_details"] = {"qualification_trace": qualification_trace}

    # Compute confidence level from qualified_score
    alert_dict["confidence_level"] = get_confidence_level(alert_dict.get("qualified_score"))

    alert_dict["alert_type"] = "trade"
    return alert_dict


def _format_level_alert(alert: dict[str, Any]) -> dict[str, Any]:
    """Format a level alert for frontend compatibility."""
    alert_dict = dict(alert)
    alert_dict["alert_type"] = "level"
    # Map tv_alert_message to message for frontend compatibility
    if "tv_alert_message" in alert_dict:
        alert_dict["message"] = alert_dict.pop("tv_alert_message")
    return alert_dict


@router.get(
    "/check-qual-data",
    response_model=AlertsHealthResponse,
    summary="Check Trade Alert Qualification Data Availability",
)
async def get_alerts_qual_data_availability(
    repos: Repositories = Depends(get_repositories),
    trading_engine=Depends(get_trading_engine_optional),
) -> AlertsHealthResponse:
    """
    Check data availability for trade alert qualification.

    Returns status of required data for the active profile's position ticker:
    - Levels by source (KDL, MPL, MA) with expected level names
    - Market conditions (volatility, momentum, opinion)
    - FVG zones within proximity threshold (300 pts)

    Use this endpoint to verify that qualification will work correctly.
    Missing or stale data degrades qualification quality.
    """
    from services.data_availability import check_live_data_health

    return await check_live_data_health(repos)


@router.get("", response_model=AlertsResponse, summary="List Alerts")
async def get_alerts(
    limit: int = Query(
        default=100, ge=1, le=1000, description="Maximum number of alerts to return"
    ),
    offset: int = Query(default=0, ge=0, description="Number of alerts to skip"),
    alert_type: Literal["trade", "level"] = Query(
        default="trade", description="Type of alerts to return"
    ),
    start_date: str = Query(default=None, description="Filter from this date (YYYY-MM-DD) in PT"),
    end_date: str = Query(default=None, description="Filter to this date (YYYY-MM-DD) in PT"),
    repos: Repositories = Depends(get_repositories),
):
    """Recent alerts with optional filtering by type and date range."""
    parsed_start = parse_date_param(start_date, "start_date")
    parsed_end = parse_date_param(end_date, "end_date")

    if alert_type == "level":
        level_alerts = await repos.alerts.get_level_alerts(
            start_date=parsed_start, end_date=parsed_end, limit=limit, offset=offset
        )
        items = [_format_level_alert(dict(a)) for a in level_alerts]
    else:
        trade_alerts = await repos.alerts.get_trade_alerts(
            start_date=parsed_start, end_date=parsed_end, limit=limit, offset=offset
        )
        items = [_format_trade_alert(dict(a)) for a in trade_alerts]

    return {"items": items, "count": len(items), "limit": limit, "offset": offset}


@router.post("/manual", summary="Submit Manual Alert")
async def submit_manual_alert(
    request: ManualAlertRequest,
    db_pool=Depends(get_db),
    trading_engine=Depends(get_trading_engine_optional),
    kokoro_tts=Depends(get_tts),
):
    """
    Submit a manual trade alert for processing.

    This endpoint is used by the frontend to submit alerts manually,
    bypassing the webhook service. The alert goes through the same
    qualification and trade opening flow as real TradingView alerts.

    The message should be in TradingView format, e.g.:
    - "REV|SPX|bullish|Pin Bar|75|6050.25"
    - "REVM|MES1|bearish|Engulfing|80|5950.00"

    Format: SOURCE|TICKER|DIRECTION|PATTERN|RAW_SCORE|PRICE

    SPX alerts are validated to be within regular trading hours (RTH).
    """
    # Extract ticker from message (format: SOURCE|TICKER|...)
    parts = request.message.split("|")
    ticker = parts[1] if len(parts) > 1 else "SPX"

    # Validate SPX alerts are within RTH
    _validate_spx_rth(ticker, request.timestamp)

    # Build payload dict with optional timestamp
    payload = {"message": request.message}
    if request.timestamp:
        payload["timestamp"] = request.timestamp

    result = await handle_trade_alert(
        message=request.message,
        payload=payload,
        db_pool=db_pool,
        trading_engine=trading_engine,
        kokoro_tts=kokoro_tts,
        is_approval_required_func=is_approval_required,
    )

    return {"status": "ok", **result}
