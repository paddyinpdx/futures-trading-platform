"""
Alerts Router

Handles alert queries and manual alert submission.
"""

from datetime import date, datetime, timedelta
from typing import Literal, Optional

import pytz
from fastapi import APIRouter, Depends, HTTPException, Query

from constants.market import MAINTENANCE_END, MARKET_CLOSE, MARKET_OPEN, PT_TZ
from handlers.alerts import handle_trade_alert
from repositories import Repositories
from routers.settings import is_approval_required
from schemas.alerts import ManualAlertRequest
from schemas.responses import AlertsHealthResponse, AlertsResponse, SourceFilterInfo
from services.profile_config import get_profile_config_service
from utils.dependencies import get_db, get_trading_engine_optional, get_tts, get_repositories
from utils.validation import parse_date_param


def _validate_rth(ticker: str, timestamp_str: Optional[str]) -> None:
    """
    Validate that alerts are within regular trading hours.

    RTH: 6:30 AM - 1:00 PM PT (from constants/market.py)

    Args:
        ticker: Alert ticker symbol
        timestamp_str: Optional ISO timestamp (UTC)

    Raises:
        HTTPException: If alert is outside RTH
    """
    # Parse timestamp - use provided or current time
    if timestamp_str:
        try:
            ts = datetime.fromisoformat(timestamp_str.replace("Z", "+00:00"))
        except ValueError:
            return  # If we can't parse, let it through
    else:
        ts = datetime.now(pytz.UTC)

    # Convert to PT
    ts_pt = ts.astimezone(PT_TZ)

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
            detail=f"Alerts are only valid during RTH ({MARKET_OPEN} - {MARKET_CLOSE} PT). "
            f"Selected time: {time_str} for {ticker}",
        )


def _cme_session_bounds(
    start_date: Optional[date], end_date: Optional[date]
) -> tuple[Optional[datetime], Optional[datetime]]:
    """Convert calendar dates to CME session timestamp bounds.

    CME futures sessions run from 15:00 PT (previous day) to 15:00 PT (current day).
    For a selected date D, the session window is [D-1 15:00 PT, D 15:00 PT).

    Args:
        start_date: Calendar start date (PT)
        end_date: Calendar end date (PT)

    Returns:
        Tuple of (session_start, session_end) as timezone-aware datetimes, or (None, None)
        if no dates are provided.
    """
    if not start_date and not end_date:
        return None, None

    # Parse the session boundary hour from MAINTENANCE_END ("15:00")
    parts = MAINTENANCE_END.split(":")
    boundary_hour = int(parts[0])
    boundary_minute = int(parts[1])

    session_start: Optional[datetime] = None
    session_end: Optional[datetime] = None

    if start_date:
        # Session starts at 15:00 PT on the day BEFORE start_date
        prev_day = start_date - timedelta(days=1)
        session_start = PT_TZ.localize(
            datetime(prev_day.year, prev_day.month, prev_day.day, boundary_hour, boundary_minute)
        )

    if end_date:
        # Session ends at 15:00 PT on end_date
        session_end = PT_TZ.localize(
            datetime(end_date.year, end_date.month, end_date.day, boundary_hour, boundary_minute)
        )

    return session_start, session_end


router = APIRouter(prefix="/alerts", tags=["Alerts"])


def _format_trade_alert(alert: dict[str, object]) -> dict[str, object]:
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
            qd = alert_dict.get("qualification_details")
            if isinstance(qd, dict):
                qd["qualification_trace"] = qualification_trace
            else:
                alert_dict["qualification_details"] = {"qualification_trace": qualification_trace}

    alert_dict["alert_type"] = "trade"
    return alert_dict


def _format_level_alert(alert: dict[str, object]) -> dict[str, object]:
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


async def _resolve_source_filter(
    repos: Repositories,
    parsed_start: Optional[date],
    parsed_end: Optional[date],
    profile_name: Optional[str] = None,
) -> tuple[Optional[set[tuple[str, str]]], Optional[SourceFilterInfo]]:
    """Resolve which (source, ticker) pairs to show based on profile settings.

    Resolution order:
    1. If profile_name is provided → load that profile directly
    2. If a completed backtest exists for the date → use its config_snapshot
    3. If today / no backtest → use current active profile
    4. On any error or no profile → no filtering (show all alerts)

    Returns:
        Tuple of (source_ticker_pairs or None, SourceFilterInfo or None)
    """
    from services.data_availability import get_enabled_source_ticker_pairs

    target_date = parsed_start or parsed_end

    try:
        # If explicit profile_name requested, load it directly
        if profile_name:
            profile_row = await repos.trading_profiles.get_by_name(profile_name)
            if profile_row:
                settings = profile_row.get("settings")
                if isinstance(settings, dict):
                    profile_service = get_profile_config_service()
                    if profile_service:
                        validated = profile_service.validate_snapshot(settings)
                        pairs = get_enabled_source_ticker_pairs(validated)
                        if pairs:
                            return pairs, SourceFilterInfo(
                                profile_name=profile_name,
                                from_backtest=False,
                            )

        # Check for a completed backtest for this date
        if target_date:
            latest_run = await repos.backtest_runs.get_latest_for_date(target_date)
            config_snapshot = latest_run.get("config_snapshot") if latest_run else None
            if latest_run and isinstance(config_snapshot, dict):
                profile_service = get_profile_config_service()
                if profile_service:
                    bt_settings = profile_service.validate_snapshot(config_snapshot)
                    pairs = get_enabled_source_ticker_pairs(bt_settings)
                    if pairs:
                        return pairs, SourceFilterInfo(
                            profile_name=latest_run.get("profile_name") or "unknown",
                            from_backtest=True,
                        )

        # No backtest — use current active profile
        profile_service = get_profile_config_service()
        if profile_service:
            active_settings = await profile_service.get_profile_settings()
            pairs = get_enabled_source_ticker_pairs(active_settings)
            if pairs:
                profile = await profile_service.get_active_profile()
                pname = profile["name"] if profile else "active"
                return pairs, SourceFilterInfo(
                    profile_name=pname,
                    from_backtest=False,
                )
    except Exception:  # noqa: BLE001 - graceful fallback, show all alerts
        pass

    return None, None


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
    profile_name: Optional[str] = Query(
        default=None, description="Profile name to use for source/ticker filtering"
    ),
    hours_filter: Literal["rth", "extended", "all"] = Query(
        default="all", description="Filter by trading hours: rth, extended, or all"
    ),
    repos: Repositories = Depends(get_repositories),
):
    """Recent alerts with optional filtering by type and date range."""
    parsed_start = parse_date_param(start_date, "start_date")
    parsed_end = parse_date_param(end_date, "end_date")

    # Compute CME session bounds for session-aware filtering
    session_start, session_end = _cme_session_bounds(parsed_start, parsed_end)

    source_filter: Optional[SourceFilterInfo] = None

    if alert_type == "level":
        level_alerts = await repos.alerts.get_level_alerts(
            start_date=parsed_start,
            end_date=parsed_end,
            limit=limit,
            offset=offset,
            session_start=session_start,
            session_end=session_end,
        )
        items = [_format_level_alert(dict(a)) for a in level_alerts]
    else:
        # Resolve source+ticker filter from profile settings
        pairs, source_filter = await _resolve_source_filter(
            repos, parsed_start, parsed_end, profile_name=profile_name
        )

        trade_alerts = await repos.alerts.get_trade_alerts(
            start_date=parsed_start,
            end_date=parsed_end,
            limit=limit,
            offset=offset,
            source_ticker_pairs=pairs,
            hours_filter=hours_filter,
            session_start=session_start,
            session_end=session_end,
        )
        items = [_format_trade_alert(dict(a)) for a in trade_alerts]

    return {
        "items": items,
        "count": len(items),
        "limit": limit,
        "offset": offset,
        "source_filter": source_filter,
    }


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
    - "REV|SPX|bullish|Pin Bar|6050.25"
    - "REVM|MES1|bearish|Engulfing|5950.00"

    Format: SOURCE|TICKER|DIRECTION|PATTERN|PRICE

    Alerts are validated to be within regular trading hours (RTH).
    """
    # Extract ticker from message (format: SOURCE|TICKER|...)
    parts = request.message.split("|")
    if len(parts) < 2 or not parts[1].strip():
        raise HTTPException(
            status_code=400, detail="Invalid alert format: ticker is required (SOURCE|TICKER|...)"
        )
    ticker = parts[1].strip()

    # Validate alerts are within RTH
    _validate_rth(ticker, request.timestamp)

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
