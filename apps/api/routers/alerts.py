"""
Alerts Router

Handles alert queries, indicator versions, and skipped signals.
"""

from typing import Literal

from fastapi import APIRouter, Depends, Query

from repositories import Repositories
from schemas.responses import AlertsResponse, IndicatorVersionsResponse, SkippedAlertsResponse
from utils.dependencies import get_repositories
from utils.validation import parse_date_param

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


@router.get("", response_model=AlertsResponse)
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
    """Get recent alerts with optional filtering by type and date range."""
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


@router.get("/indicator-versions", response_model=IndicatorVersionsResponse)
async def get_indicator_versions(
    source: str = Query(default="REV", description="Alert source to filter by"),
    repos: Repositories = Depends(get_repositories),
) -> IndicatorVersionsResponse:
    """Get alert counts grouped by indicator source."""
    versions = await repos.alerts.get_indicator_versions(source)
    return {"items": versions, "count": len(versions)}


@router.get("/skipped", response_model=SkippedAlertsResponse)
async def get_skipped_alerts(
    limit: int = Query(default=100, ge=0, description="Maximum alerts to return"),
    offset: int = Query(default=0, ge=0, description="Number of alerts to skip"),
    repos: Repositories = Depends(get_repositories),
) -> SkippedAlertsResponse:
    """Get trade alerts that were skipped by qualification."""
    skipped = await repos.alerts.get_skipped_alerts(limit, offset)
    return {"skipped_alerts": skipped, "count": len(skipped)}
