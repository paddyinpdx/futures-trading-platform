"""
Alerts Router

Handles alert queries, skipped signals, and manual alert submission.
"""

from typing import Literal, Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from handlers.alerts import handle_trade_alert
from repositories import Repositories
from routers.settings import is_approval_required
from schemas.responses import AlertsResponse, SkippedAlertsResponse
from utils.dependencies import get_db, get_trading_engine_optional, get_tts, get_repositories
from utils.validation import parse_date_param


class ManualAlertRequest(BaseModel):
    """Request body for manual alert submission."""

    message: str = Field(..., description="Alert message in TradingView format")
    timestamp: Optional[str] = Field(
        None, description="Optional ISO timestamp for historical alerts"
    )


router = APIRouter(prefix="/alerts", tags=["Alerts"])


def _format_trade_alert(alert: dict) -> dict:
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

    alert_dict["alert_type"] = "trade"
    return alert_dict


def _format_level_alert(alert: dict) -> dict:
    """Format a level alert for frontend compatibility."""
    alert_dict = dict(alert)
    alert_dict["alert_type"] = "level"
    # Map tv_alert_message to message for frontend compatibility
    if "tv_alert_message" in alert_dict:
        alert_dict["message"] = alert_dict.pop("tv_alert_message")
    return alert_dict


@router.get("", response_model=AlertsResponse, summary="Alerts")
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
) -> AlertsResponse:
    """Recent alerts with optional filtering by type and date range."""
    parsed_start = parse_date_param(start_date, "start_date")
    parsed_end = parse_date_param(end_date, "end_date")

    if alert_type == "level":
        alerts = await repos.alerts.get_level_alerts(
            start_date=parsed_start, end_date=parsed_end, limit=limit, offset=offset
        )
        items = [_format_level_alert(a) for a in alerts]
    else:
        alerts = await repos.alerts.get_trade_alerts(
            start_date=parsed_start, end_date=parsed_end, limit=limit, offset=offset
        )
        items = [_format_trade_alert(a) for a in alerts]

    return {"items": items, "count": len(items), "limit": limit, "offset": offset}


@router.get("/skipped", response_model=SkippedAlertsResponse, summary="Skipped Alerts")
async def get_skipped_alerts(
    limit: int = Query(default=100, ge=0, description="Maximum alerts to return"),
    offset: int = Query(default=0, ge=0, description="Number of alerts to skip"),
    repos: Repositories = Depends(get_repositories),
) -> SkippedAlertsResponse:
    """Trade alerts that were skipped by qualification."""
    skipped = await repos.alerts.get_skipped_alerts(limit, offset)
    return {"skipped_alerts": skipped, "count": len(skipped)}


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
    - "REVM|MES1|long|pin bar reversal (75%)|6050.25"
    - "REV|SPX|short|double top (80%)|5950.00"
    """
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
