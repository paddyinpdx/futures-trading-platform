"""
Alerts Router

Handles alert queries and manual alert submission.
"""

from datetime import date, datetime
from typing import Literal, Optional

import pytz
from fastapi import APIRouter, Depends, HTTPException, Query

from constants.coverage import NOTIFY_SETTINGS_KEY, REGISTRY_ALERT_TICKERS, notify_key
from constants.market import MARKET_CLOSE, MARKET_OPEN, PT_TZ
from handlers.alerts import handle_trade_alert
from repositories import Repositories
from schemas.alerts import AlertNotifyRequest, ManualAlertRequest
from schemas.responses import AlertsResponse, SourceFilterInfo
from services.profile_config import get_profile_config_service
from utils.dependencies import get_db, get_trading_engine_optional, get_repositories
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
    if timestamp_str:
        try:
            ts = datetime.fromisoformat(timestamp_str.replace("Z", "+00:00"))
        except ValueError:
            return  # If we can't parse, let it through
    else:
        ts = datetime.now(pytz.UTC)

    ts_pt = ts.astimezone(PT_TZ)

    open_parts = MARKET_OPEN.split(":")
    close_parts = MARKET_CLOSE.split(":")
    open_minutes = int(open_parts[0]) * 60 + int(open_parts[1])
    close_minutes = int(close_parts[0]) * 60 + int(close_parts[1])

    current_minutes = ts_pt.hour * 60 + ts_pt.minute

    if current_minutes < open_minutes or current_minutes >= close_minutes:
        time_str = ts_pt.strftime("%I:%M %p")
        raise HTTPException(
            status_code=400,
            detail=f"Alerts are only valid during RTH ({MARKET_OPEN} - {MARKET_CLOSE} PT). "
            f"Selected time: {time_str} for {ticker}",
        )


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

    qd = alert_dict.get("qualification_details")
    if qd and isinstance(qd, str):
        try:
            alert_dict["qualification_details"] = json.loads(qd)
        except (json.JSONDecodeError, TypeError):
            alert_dict["qualification_details"] = None

    # Merge qualification_trace into qualification_details for frontend
    qualification_trace = alert_dict.pop("qualification_trace", None)
    if qualification_trace:
        if isinstance(qualification_trace, str):
            try:
                qualification_trace = json.loads(qualification_trace)
            except (json.JSONDecodeError, TypeError):
                qualification_trace = None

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
    "/coverage",
    summary="TV Alert Coverage (advisory)",
)
async def get_alert_coverage(
    repos: Repositories = Depends(get_repositories),
) -> dict[str, object]:
    """Every alert Keryx expects, per ticker, and whether it is arriving.

    **Deliberately has no top-level `status` key.** The health sidecar polls this and
    fires TTS + a P1 push per stale (alert, ticker) itself; a top-level status would let
    a generic `status != "ok"` reader widen what pages you. Read it, don't be woken by
    the envelope.

    Attested from `alert_observations` (live arrivals only), never from `levels` — a CSV
    backfill forges freshness in the data tables. See `services/coverage.py`.
    """
    from services.coverage import check_coverage

    records = await check_coverage(repos)
    return {
        "coverage": [
            {
                "alert": r.alert,
                "description": r.description,
                "indicator": r.indicator,
                "chart_tf": r.chart_tf,
                "ticker": r.ticker,
                "attestation": r.attestation,
                "inherits": r.inherits,
                "last_seen": r.last_seen_at.isoformat() if r.last_seen_at else None,
                "age_min": r.age_min,
                "max_age_min": r.max_age_min,
                "status": r.status,
                "notify": r.notify,
            }
            for r in records
        ]
    }


@router.put(
    "/coverage/notify",
    summary="Set an (alert, ticker) coverage-notify flag",
)
async def set_alert_notify(
    request: AlertNotifyRequest,
    repos: Repositories = Depends(get_repositories),
) -> dict[str, object]:
    """Mute or unmute staleness paging for one alert on one ticker. `notify=False` stops the
    health sidecar pushing/announcing when that (alert, ticker) goes stale (a temporarily-
    disabled indicator, say); the coverage tab greys the dot to neutral, its real status
    surviving only in the hover tooltip. Only explicit mutes are persisted — a pair absent
    from the stored map pages.
    """
    if (request.alert, request.ticker) not in REGISTRY_ALERT_TICKERS:
        raise HTTPException(
            status_code=404, detail=f"Unknown alert/ticker: {request.alert}/{request.ticker}"
        )

    key = notify_key(request.alert, request.ticker)
    overrides: dict[str, bool] = await repos.system_settings.get(NOTIFY_SETTINGS_KEY, {})
    if request.notify:
        overrides.pop(key, None)  # default is ON — store only the mutes
    else:
        overrides[key] = False
    await repos.system_settings.set(NOTIFY_SETTINGS_KEY, overrides)
    return {"alert": request.alert, "ticker": request.ticker, "notify": request.notify}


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
    from services.data_availability import get_all_source_ticker_pairs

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
                        pairs = get_all_source_ticker_pairs(validated)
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
                    pairs = get_all_source_ticker_pairs(bt_settings)
                    if pairs:
                        return pairs, SourceFilterInfo(
                            profile_name=latest_run.get("profile_name") or "unknown",
                            from_backtest=True,
                        )

        # No backtest — use current active profile
        profile_service = get_profile_config_service()
        if profile_service:
            active_settings = await profile_service.get_profile_settings()
            pairs = get_all_source_ticker_pairs(active_settings)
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


# Informational alerts that surface regardless of the active profile's
# ticker — they're useful context across all charts, so we union them
# into the resolved (source, ticker) filter rather than gating on a
# single profile's `position.ticker`. Add new informational sources here
# alongside the chart tickers they can fire on.
_ALWAYS_SHOWN_PAIRS = {
    ("SPX_0DTE_REV_CROSS", "SPX"),
    ("SPX_0DTE_REV_DIV", "SPX"),
    # VMVTREG retired 2026-06-13 (TTS + push dropped, lagged too much); TRC is
    # the sole "trend regime change" voice and takes its Alerts-page slot. VMVTREG
    # alerts still store but no longer surface here.
    ("TRC", "MNQ"),
}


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
    native: bool = Query(
        default=False,
        description="When true, return ONLY Keryx-native advisory alerts (CONF, scenario) "
        "for the Native Alerts feed, profile-independent. When false (TV Alerts feed), "
        "native sources are excluded.",
    ),
    exclude_backtest: bool = Query(
        default=True,
        description="When true, show only live qualifications; when false, prefer backtest qualifications",
    ),
    backtest_run_id: Optional[str] = Query(
        default=None,
        description="Specific backtest run ID. When provided, overrides latest-run resolution.",
    ),
    repos: Repositories = Depends(get_repositories),
):
    """Recent alerts with optional filtering by type and date range."""
    from uuid import UUID as _UUID

    parsed_start = parse_date_param(start_date, "start_date")
    parsed_end = parse_date_param(end_date, "end_date")

    source_filter: Optional[SourceFilterInfo] = None

    if alert_type == "level":
        level_alerts = await repos.alerts.get_level_alerts(
            start_date=parsed_start,
            end_date=parsed_end,
            limit=limit,
            offset=offset,
        )
        items = [_format_level_alert(dict(a)) for a in level_alerts]
    elif native:
        # Native Alerts feed: only Keryx-generated advisory sources, independent of
        # any trading profile (they're in none). No backtest split — native alerts
        # are live-only advisories.
        trade_alerts = await repos.alerts.get_trade_alerts(
            start_date=parsed_start,
            end_date=parsed_end,
            limit=limit,
            offset=offset,
            hours_filter=hours_filter,
            native_mode="only",
        )
        items = [_format_trade_alert(dict(a)) for a in trade_alerts]
    else:
        # Resolve source+ticker filter from profile settings
        pairs, source_filter = await _resolve_source_filter(
            repos, parsed_start, parsed_end, profile_name=profile_name
        )
        # Informational alerts (SPX 0DTE, POC tag, VMVT) always shown regardless of profile
        if pairs is not None:
            pairs = pairs | _ALWAYS_SHOWN_PAIRS

        # Resolve backtest_run_id for explicit filtering
        resolved_run_id = None
        if backtest_run_id and not exclude_backtest:
            # Pinned run: use directly
            try:
                resolved_run_id = _UUID(backtest_run_id)
            except ValueError:
                pass
        elif not exclude_backtest:
            target_date = parsed_start or parsed_end or date.today()
            latest_run = await repos.backtest_runs.get_latest_for_date(target_date)
            if latest_run:
                resolved_run_id = latest_run["id"]

        trade_alerts = await repos.alerts.get_trade_alerts(
            start_date=parsed_start,
            end_date=parsed_end,
            limit=limit,
            offset=offset,
            source_ticker_pairs=pairs,
            hours_filter=hours_filter,
            backtest_run_id=resolved_run_id,
            native_mode="exclude",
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
):
    """
    Submit a manual alert for processing.

    Two shapes accepted, distinguished by the presence of a pipe:

    - Pipe-format (source-routed indicator alert): "SOURCE|TICKER|...".
      Validated for ticker + RTH; flows through the trade pipeline
      identically to a real TradingView webhook alert.
        - "FVGREV|SPX|bullish|6050|Demand zone reversal|6045|6040|6048|09:45"
        - "BBREV_CROSS|MNQ|bearish|BB %B crossover|24150"

    - Plain text (manual TradingView user-set price alert): no pipe.
      Routes to the `not source` branch in handle_trade_alert — TTS only,
      plus Pushover heads-up for "Pending …" messages and an escalated
      push when the message contains a bare "P1" (priority-1, silenced
      during quiet hours), "P1!" (priority-1 but bypasses the quiet-hours
      downgrade — buzzes even inside the asleep window), or "P2"
      (priority-2 emergency, repeats until acknowledged) token; precedence
      P2 > P1! > P1. No DB writes, no trade pipeline, no alerts-page entry.
    """
    message = request.message.strip()
    if not message:
        raise HTTPException(status_code=400, detail="message is required")

    if "|" in message:
        parts = message.split("|")
        if len(parts) < 2 or not parts[1].strip():
            raise HTTPException(
                status_code=400,
                detail="Invalid alert format: ticker is required (SOURCE|TICKER|...)",
            )
        _validate_rth(parts[1].strip(), request.timestamp)

    payload: dict[str, str] = {"message": request.message}
    if request.timestamp:
        payload["timestamp"] = request.timestamp

    result = await handle_trade_alert(
        message=request.message,
        payload=payload,
        db_pool=db_pool,
        trading_engine=trading_engine,
    )

    return {"status": "ok", **result}
