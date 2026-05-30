"""
Alerts Router

Handles alert queries and manual alert submission.
"""

from datetime import date, datetime
from typing import Literal, Optional

import pytz
from fastapi import APIRouter, Depends, HTTPException, Query

from constants.market import MARKET_CLOSE, MARKET_OPEN, PT_TZ
from handlers.alerts import handle_trade_alert
from repositories import Repositories
from schemas.alerts import ManualAlertRequest
from schemas.responses import AlertsHealthResponse, AlertsResponse, SourceFilterInfo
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
    - Levels by source (KDL, POC, MA) with expected level names
    - Market conditions (volatility, momentum, opinion)
    - FVG zones within proximity threshold (300 pts)

    Use this endpoint to verify that qualification will work correctly.
    Missing or stale data degrades qualification quality.
    """
    from services.data_availability import check_live_data_health

    return await check_live_data_health(repos)


# Indicators we expect to be heartbeating each session. Each entry is a
# (indicator_name, ticker, expected_tf) triple matching what the indicator
# emits in its HEARTBEAT alert payload. Scope is intentionally narrow: only
# indicators that produce *trade* alerts (PWR/FVGREV/BBREV_*/POCHVNTAG/SMCREV/
# VMVTREV/U5/U15/U30/VIX_SMT). Context-only indicators (KDL/RVW/2DVW/MA) are
# covered by the separate Levels Data health check. Keep this in sync
# with the emit_heartbeat() calls in the indicator .pine files.
#
# expected_tf is TradingView's raw resolution string ("1", "5", "15", "30",
# "60", "240", "D", ...). When set, /check-indicators-health downgrades to
# `warning` if the reported TF differs — catches a chart accidentally
# switched to the wrong period. None = display-only (no enforcement).
#
# expected_fire_time_pt is "HH:MM" of the daily heartbeat arrival in PT.
# Observed in indicator_heartbeats: 1m charts arrive ~06:01, 5m ETH charts
# ~06:05, 5m RTH charts ~06:35, 1H charts ~07:00. Staleness is computed
# relative to the most-recent expected fire time (plus a small grace
# window) — so between yesterday's beat and today's expected fire time,
# the indicator is NOT considered stale.
_HEARTBEAT_GRACE_MINUTES = 10
_EXPECTED_INDICATORS: list[tuple[str, str, str | None, str]] = [
    ("PB_POWER_MOVE", "MNQ", "5", "06:05"),
    ("PB_FVG", "MNQ", "1", "06:01"),
    ("PB_VPL", "MNQ", "5", "06:35"),
    ("PB_VMVT", "MNQ", "5", "06:05"),
    ("PB_SMC", "MNQ", "5", "06:35"),
    ("PB_LRC", "MNQ", "60", "07:00"),
    ("PB_PIVOT_TRACKER", "MNQ", "60", "07:00"),
    ("PB_DAYTRADER", "SPX", "5", "06:35"),
]


def _most_recent_expected_fire_pt(
    now_pt: "datetime", fire_time_str: str, grace_minutes: int = _HEARTBEAT_GRACE_MINUTES
) -> "datetime":
    """Return the most-recent expected heartbeat fire time in PT, accounting for
    weekends. The grace window means "after today's expected fire time + grace,
    today's heartbeat is overdue." Before that, yesterday's fire time is the
    bar.

    Works correctly across DST transitions: walks back naive calendar days
    and re-localizes at the end, so the returned datetime has the correct
    PST/PDT offset for its calendar date.

    Pure function; no DB access.
    """
    from datetime import time as _time
    from datetime import timedelta

    from constants.market import PT_TZ

    hh, mm = fire_time_str.split(":")
    fire_t = _time(int(hh), int(mm))

    today_fire = now_pt.replace(hour=fire_t.hour, minute=fire_t.minute, second=0, microsecond=0)
    if now_pt >= today_fire + timedelta(minutes=grace_minutes):
        most_recent_date = now_pt.date()
    else:
        most_recent_date = now_pt.date() - timedelta(days=1)

    # Skip weekends — TradingView doesn't fire indicator alerts when CME is
    # closed (Sat any time, Sun before 15:00 PT futures reopen). Walk naive
    # calendar dates so DST transitions don't muddle the tzinfo.
    while most_recent_date.weekday() in (5, 6):  # Saturday=5, Sunday=6
        most_recent_date -= timedelta(days=1)

    return PT_TZ.localize(datetime.combine(most_recent_date, fire_t))


@router.get(
    "/check-indicators-health",
    summary="Check Indicator Heartbeat Health",
)
async def get_indicators_health(
    repos: Repositories = Depends(get_repositories),
) -> dict[str, object]:
    """Per-indicator liveness status based on HEARTBEAT webhooks.

    Each indicator fires a HEARTBEAT alert daily, Mon-Fri. The arrival
    time depends on the chart timeframe: 1m chart fires ~06:01 PT, 5m ETH
    chart ~06:05 PT, 5m RTH-only chart ~06:35 PT, 1H chart ~07:00 PT.
    See `_EXPECTED_INDICATORS` for the per-indicator schedule.

    Status:
    - "ok" if last_seen >= most-recent expected fire time (-grace)
    - "error" if last_seen < most-recent expected fire time (stale)
    - "error" if never seen
    - "warning" only for ticker / timeframe mismatch (chart misconfigured)
    """
    from datetime import datetime

    from utils.time import now_pt

    rows = await repos.indicator_heartbeats.all_recent()
    # Two indexes:
    #   - seen_by_key: exact (name, ticker) match — happy path
    #   - seen_by_name: most-recent heartbeat per name regardless of ticker —
    #     lets us distinguish "indicator never ran" from "indicator ran on
    #     the wrong ticker" (operator chart misconfig).
    seen_by_key: dict[tuple[str, str], tuple[datetime, str | None]] = {}
    seen_by_name: dict[str, tuple[str, datetime, str | None]] = {}
    for r in rows:
        name_val = r.get("indicator_name")
        ticker_val = r.get("ticker")
        last_val = r.get("last_seen_at")
        tf_val = r.get("timeframe")
        if not (
            isinstance(name_val, str)
            and isinstance(ticker_val, str)
            and isinstance(last_val, datetime)
        ):
            continue
        tf = tf_val if isinstance(tf_val, str) else None
        seen_by_key[(name_val, ticker_val)] = (last_val, tf)
        prev = seen_by_name.get(name_val)
        if prev is None or last_val > prev[1]:
            seen_by_name[name_val] = (ticker_val, last_val, tf)

    now = now_pt()
    indicators: list[dict[str, object]] = []
    worst = "ok"
    for name, ticker, expected_tf, fire_time_pt in _EXPECTED_INDICATORS:
        entry = seen_by_key.get((name, ticker))
        actual_ticker: str = ticker
        timeframe: str | None = None
        last_seen: datetime | None = None
        details: list[str] = []
        status = "ok"

        if entry is None:
            # No heartbeat at (name, expected_ticker). Check if the indicator
            # is heartbeating somewhere else — that's a misconfigured chart,
            # not a missing indicator.
            elsewhere = seen_by_name.get(name)
            if elsewhere is not None:
                actual_ticker, last_seen, timeframe = elsewhere
                status = "warning"
                details.append(f"running on {actual_ticker}, expected {ticker}")
            else:
                status = "error"
                details.append("never seen")
        else:
            last_seen, timeframe = entry

        # Staleness anchored to the indicator's expected fire schedule, not
        # a raw hours-ago threshold. This eliminates the daily flicker where
        # an indicator that hasn't beat yet *today* but had its last fire
        # exactly ~24h ago would otherwise hover near the threshold.
        if last_seen is not None:
            most_recent_expected = _most_recent_expected_fire_pt(now, fire_time_pt)
            if last_seen < most_recent_expected:
                age_hours = int((now - last_seen).total_seconds() // 3600)
                details.append(f"{age_hours}h stale")
                status = "error"

        # TF mismatch — operator changed the chart period. Only enforced when
        # the registry pins an expected TF.
        if expected_tf is not None and timeframe is not None and timeframe != expected_tf:
            details.append(f"chart TF {timeframe}, expected {expected_tf}")
            if status == "ok":
                status = "warning"

        if status == "error":
            worst = "error"
        elif status == "warning" and worst != "error":
            worst = "warning"

        indicators.append(
            {
                "name": name,
                "ticker": actual_ticker,
                "expected_ticker": ticker,
                "last_seen": last_seen.isoformat() if last_seen else None,
                "timeframe": timeframe,
                "expected_timeframe": expected_tf,
                "status": status,
                "detail": "; ".join(details) if details else None,
            }
        )

    return {"status": worst, "indicators": indicators}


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
    ("BBREV_CROSS_SPX", "SPX"),
    ("BBREV_DIV_SPX", "SPX"),
    ("VIX_SMT", "MES"),
    ("VIX_SMT", "MNQ"),
    ("VIX_SMT", "SPX"),
    ("POCHVNTAG", "MES"),
    ("POCHVNTAG", "MNQ"),
    ("VMVTREV", "MES"),
    ("VMVTREV", "MNQ"),
    ("VMVTREG", "MES"),
    ("VMVTREG", "MNQ"),
    ("SMCREV", "MES"),
    ("SMCREV", "MNQ"),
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
    else:
        # Resolve source+ticker filter from profile settings
        pairs, source_filter = await _resolve_source_filter(
            repos, parsed_start, parsed_end, profile_name=profile_name
        )
        # Informational alerts (SPX 0DTE, VIX SMT) always shown regardless of profile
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
      plus Pushover heads-up for "Pending …" messages and a priority-1
      push when the message contains a bare "P1" token. No DB writes,
      no trade pipeline, no alerts-page entry.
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
