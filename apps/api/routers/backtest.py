"""
Backtest Router

Handles backtesting operations for historical trading analysis.
"""

import time
from typing import Optional, cast
from datetime import date as dt_date
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from services import backtesting
from repositories import Repositories
from schemas.backtest import (
    BacktestRequest,
    BacktestResultResponse,
    BacktestRunConfig,
    BacktestRunListResponse,
    BacktestRunResponse,
    ContextDataDay,
    DataAvailabilityResponse,
    PositionConfig,
    PriceCoverageDay,
)
from schemas.trading_profiles import ProfileSettings
from services.data_availability import check_backtest_requirements
from domain.types import JsonValue
from utils.dict_utils import deep_merge
from utils.dependencies import get_config, get_db, get_repositories, get_trading_engine
from utils.exceptions import ValidationError
from utils.logger import log_info

router = APIRouter(prefix="/backtest", tags=["Backtest"])


@router.post("", response_model=BacktestResultResponse)
async def run_backtest(
    body: BacktestRequest,
    request: Request,
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
    config=Depends(get_config),
    repos: Repositories = Depends(get_repositories),
) -> BacktestResultResponse:
    """Run a backtest with a trading profile and persist to history."""
    # Build config for this run (resolves profile)
    run_config, resolved_profile_name = await _build_run_config(body, request, repos)

    # Validate all requirements are met (raises 422 if not)
    _validate_backtest_request(body, run_config, resolved_profile_name)

    # After validation, profile name is guaranteed to be set
    assert resolved_profile_name is not None  # Validated above

    # Determine date range (validation ensures at least one is set)
    if body.date_range:
        date_start = body.date_range.start
        date_end = body.date_range.end
    else:
        assert body.date is not None  # Validated above
        date_start = body.date
        date_end = body.date

    # Get ticker from profile (validation ensures it exists)
    resolved_ticker = run_config.position.ticker

    # Create backtest run record (always saved for trade linkage)
    # DA check removed — TimeContext loads prices anyway and reports coverage via [TIMING] logs.
    # The standalone /backtest/check-availability endpoint remains for explicit checks.

    # Get quantity from profile
    resolved_quantity = run_config.position.quantity

    # Build config snapshot, preserving the original override for UI re-display
    snapshot = run_config.model_dump()
    effective_override: dict[str, JsonValue] = {}
    if body.settings_override:
        effective_override = deep_merge(
            effective_override, cast(dict[str, JsonValue], body.settings_override)
        )
    if body.trade_alert_qualification:
        effective_override = deep_merge(
            effective_override,
            {"qualification": cast(dict[str, JsonValue], body.trade_alert_qualification)},
        )
    if effective_override:
        snapshot["_settings_override"] = effective_override

    run_record = await repos.backtest_runs.create(
        config_snapshot=snapshot,
        date_range_start=date_start,
        date_range_end=date_end,
        ticker=resolved_ticker,
        quantity=resolved_quantity,
        profile_name=resolved_profile_name,
        data_availability=None,
        group_id=body.group_id,
    )
    run_id = run_record["id"]
    log_info(f"Created backtest run {run_id}")

    # Build validated config for backtester
    backtest_config = BacktestRunConfig(
        date_start=date_start,
        date_end=date_end,
        profile_name=resolved_profile_name,
        position=PositionConfig(
            ticker=run_config.position.ticker,
            quantity=run_config.position.quantity,
        ),
        qualification=run_config.qualification.model_dump(),
        backtest_run_id=run_id,
        skip_qualification=False,
        config_settings=run_config,
    )

    start_time = time.time()

    try:
        result = await backtesting.run_backtest(backtest_config, db, engine, config)
        duration_ms = int((time.time() - start_time) * 1000)

        # Check for concurrency rejection (all worker slots occupied)
        if result.get("error") and "workers are busy" in str(result.get("error", "")):
            await repos.backtest_runs.fail(run_id, str(result["error"]))
            raise HTTPException(status_code=429, detail=str(result["error"]))

        # Update run record status
        error_msg: str | None = None

        # Parse price coverage from result
        raw_coverage = result.get("price_coverage", [])
        price_coverage = (
            [PriceCoverageDay.model_validate(c) for c in raw_coverage if isinstance(c, dict)]
            if isinstance(raw_coverage, list)
            else []
        )

        # Parse context data from result
        raw_context = result.get("context_data", [])
        context_data = (
            [ContextDataDay.model_validate(c) for c in raw_context if isinstance(c, dict)]
            if isinstance(raw_context, list)
            else []
        )

        # Extract summary for both persistence and response
        raw_summary = result.get("summary")

        if result.get("status") == "cancelled":
            await repos.backtest_runs.cancel(run_id)
            status = "cancelled"
        elif "error" not in result:
            # Persist price coverage + context data to data_availability column
            da_data: dict[str, JsonValue] | None = None
            da_parts: dict[str, JsonValue] = {}
            if price_coverage:
                da_parts["price_coverage"] = cast(
                    JsonValue, [c.model_dump() for c in price_coverage]
                )
            if context_data:
                da_parts["context_data"] = cast(JsonValue, [c.model_dump() for c in context_data])
            if da_parts:
                da_data = da_parts
            # Persist equity metrics (per-day equity curve + summary)
            raw_equity = result.get("equity_metrics")
            em_data: dict[str, JsonValue] | None = (
                raw_equity if isinstance(raw_equity, dict) else None
            )
            # Persist summary (daily_results, stats, breakdowns) for instant page loads
            sm_data: dict[str, JsonValue] | None = (
                raw_summary if isinstance(raw_summary, dict) else None
            )
            await repos.backtest_runs.complete(
                run_id, data_availability=da_data, equity_metrics=em_data, summary=sm_data
            )
            status = str(result.get("status", "completed"))
        else:
            error_msg = str(result["error"]) if result["error"] is not None else None
            await repos.backtest_runs.fail(run_id, error_msg or "Unknown error")
            status = "failed"

        # Build response with inline summary stats (computed from cache before flush)
        response = BacktestResultResponse(
            run_id=str(run_id),
            date_range_start=str(date_start),
            date_range_end=str(date_end),
            status=status,
            duration_ms=duration_ms,
            error=error_msg,
            summary=raw_summary if isinstance(raw_summary, dict) else None,
            price_coverage=price_coverage,
            context_data=context_data,
        )

        return response

    except Exception as e:
        await repos.backtest_runs.fail(run_id, str(e))
        raise


async def _build_run_config(
    body: BacktestRequest, request: Request, repos: Repositories
) -> tuple[ProfileSettings, str | None]:
    """Build the configuration for a backtest run.

    Returns:
        Tuple of (ProfileSettings model, resolved profile name or None)
    """
    run_config: dict[str, JsonValue] = {}
    resolved_profile_name: str | None = None

    # Start with profile settings if specified
    if body.profile_name:
        profile = await repos.trading_profiles.get_by_name(body.profile_name)
        if profile:
            settings = profile.get("settings")
            if isinstance(settings, dict):
                run_config = settings
            resolved_profile_name = body.profile_name
    else:
        # Use active profile from config service
        config_service = getattr(request.app.state, "profile_config_service", None)
        if config_service:
            active_profile = await config_service.get_active_profile()
            if active_profile:
                settings = active_profile.get("settings")
                if isinstance(settings, dict):
                    run_config = settings
                resolved_profile_name = cast(str | None, active_profile.get("name"))

    # Apply settings_override if provided
    if body.settings_override:
        override = cast(dict[str, JsonValue], body.settings_override)
        run_config = deep_merge(run_config, override)

    # Apply trade_alert_qualification override (convenience param for qualification settings)
    if body.trade_alert_qualification:
        if "qualification" not in run_config:
            run_config["qualification"] = {}
        qual_config = cast(dict[str, JsonValue], run_config.get("qualification", {}))
        qual_override = cast(dict[str, JsonValue], body.trade_alert_qualification)
        run_config["qualification"] = deep_merge(qual_config, qual_override)

    # Parse into ProfileSettings for type safety (validates structure)
    # If run_config is empty (no profile resolved), we can't create a valid ProfileSettings.
    # Check for profile not found BEFORE Pydantic validation to get proper 422 error.
    if not run_config:
        if body.profile_name:
            raise HTTPException(
                status_code=422,
                detail={
                    "message": "Backtest request validation failed",
                    "errors": [f"Profile '{body.profile_name}' not found"],
                },
            )
        else:
            raise HTTPException(
                status_code=422,
                detail={
                    "message": "Backtest request validation failed",
                    "errors": ["No profile specified and no active profile configured"],
                },
            )

    profile_settings = ProfileSettings.model_validate(run_config)
    return profile_settings, resolved_profile_name


def _validate_backtest_request(
    body: BacktestRequest, run_config: ProfileSettings, resolved_profile_name: str | None
) -> None:
    """Validate that all required data is present for a backtest.

    Raises HTTPException 422 if validation fails.
    """
    errors = []

    # 1. Must have a date
    if not body.date and not body.date_range:
        errors.append("Either 'date' or 'date_range' is required")

    # 2. Must have a resolved profile
    if not resolved_profile_name:
        if body.profile_name:
            errors.append(f"Profile '{body.profile_name}' not found")
        else:
            errors.append("No profile specified and no active profile configured")

    # 3. Profile must have position.ticker (ProfileSettings validates this, but check anyway)
    if not run_config.position.ticker:
        errors.append("Profile is missing 'position.ticker' configuration")

    # 4. At least one alert type must be enabled
    alert_types = run_config.qualification.alert_types
    enabled_alert_types = [
        name
        for name in ("rev", "mac", "orb", "fvgrev", "fvgmo", "hls")
        if getattr(alert_types, name, None) and getattr(alert_types, name).enabled
    ]
    if not enabled_alert_types:
        errors.append(
            "Profile must have at least one alert type enabled in qualification.alert_types "
            "(rev, mac, orb, fvgrev, fvgmo, hls)"
        )

    if errors:
        raise HTTPException(
            status_code=422,
            detail={
                "message": "Backtest request validation failed",
                "errors": errors,
            },
        )


# === Run History Endpoints ===


@router.post("/runs/{run_id}/cancel")
async def cancel_backtest_run(
    run_id: UUID,
    repos: Repositories = Depends(get_repositories),
) -> dict[str, str]:
    """Cancel a running backtest.

    Updates the DB record status to 'cancelled' for cross-process visibility
    (worker processes poll DB status between days).
    """
    # Update DB for cross-process cancellation (worker checks this between days)
    await repos.backtest_runs.cancel(run_id)
    # Also update in-process set (legacy compatibility)
    backtesting.cancel_backtest(str(run_id))
    return {"status": "cancelled", "run_id": str(run_id)}


@router.get("/runs", response_model=BacktestRunListResponse)
async def list_backtest_runs(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    status: str = Query(default=None, description="Filter by status"),
    lightweight: bool = Query(
        default=False,
        description="If true, skip large JSONB blobs and return only dropdown-friendly extracts",
    ),
    group_id: Optional[str] = Query(
        default=None,
        description="Filter by group_id UUID to load grouped parallel runs",
    ),
    repos: Repositories = Depends(get_repositories),
):
    """List past backtest runs with results."""
    from uuid import UUID as PyUUID

    parsed_group_id = PyUUID(group_id) if group_id else None
    runs = await repos.backtest_runs.get_all(
        limit=limit,
        offset=offset,
        status=status,
        lightweight=lightweight,
        group_id=parsed_group_id,
    )
    return {"runs": runs, "total": len(runs)}


@router.get("/runs/{run_id}", response_model=BacktestRunResponse, summary="Backtest Run")
async def get_backtest_run(
    run_id: UUID,
    lightweight: bool = Query(
        False,
        description="Skip large JSONB fields (data_availability, equity_metrics)",
    ),
    repos: Repositories = Depends(get_repositories),
):
    """Details of a specific backtest run."""
    run = await repos.backtest_runs.get_by_id(run_id, lightweight=lightweight)
    if not run:
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")
    return run


@router.get("/runs/{run_id}/details", summary="Backtest Run Details")
async def get_backtest_run_details(
    run_id: UUID,
    repos: Repositories = Depends(get_repositories),
):
    """Fetch heavy fields (data_availability, equity_metrics) for a backtest run."""
    details = await repos.backtest_runs.get_details(run_id)
    if details is None:
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")
    return details


@router.get("/runs/{run_id}/export", summary="Export Backtest Results")
async def export_backtest(
    run_id: UUID,
    db=Depends(get_db),
):
    """Export backtest results as an Excel workbook (.xlsx).

    Returns a downloadable .xlsx file with 4 sheets:
    Summary, Trades, Alert Qualifications, and Daily Summary.
    """
    from services.backtest_export import generate_backtest_export

    try:
        buffer, filename = await generate_backtest_export(run_id, db)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))

    return StreamingResponse(
        buffer,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get(
    "/check-availability",
    response_model=DataAvailabilityResponse,
    summary="Check Data Availability",
)
async def check_availability(
    profile_name: str = Query(..., description="Profile to check requirements for"),
    start_date: str = Query(..., alias="start_date", description="Start date (YYYY-MM-DD)"),
    end_date: str = Query(
        None, alias="end_date", description="End date (YYYY-MM-DD), defaults to start_date"
    ),
    db=Depends(get_db),
    repos: Repositories = Depends(get_repositories),
) -> DataAvailabilityResponse:
    """
    Check data availability for a backtest BEFORE running it.

    Returns profile-aware validation: which requirements are met/missing,
    coverage percentages, and whether the backtest can proceed.

    This endpoint runs the same DA check as the backtest itself, but returns
    the results without actually running the backtest. Use this to validate
    data availability before committing to a potentially slow backtest run.
    """
    # Parse dates
    try:
        parsed_start = dt_date.fromisoformat(start_date)
    except ValueError as e:
        raise ValidationError(f"Invalid start_date format: {e}", code="INVALID_DATE_FORMAT")

    parsed_end = parsed_start
    if end_date:
        try:
            parsed_end = dt_date.fromisoformat(end_date)
        except ValueError as e:
            raise ValidationError(f"Invalid end_date format: {e}", code="INVALID_DATE_FORMAT")

    # Get profile settings
    profile = await repos.trading_profiles.get_by_name(profile_name)
    if not profile:
        raise HTTPException(status_code=404, detail=f"Profile '{profile_name}' not found")

    # Run DA check
    settings_dict = profile.get("settings")
    if not isinstance(settings_dict, dict):
        raise HTTPException(status_code=500, detail="Profile settings malformed")
    profile_settings = ProfileSettings.model_validate(settings_dict)
    da_report = await check_backtest_requirements(
        db_pool=db,
        profile_name=profile_name,
        profile_settings=profile_settings,
        date_range=(parsed_start, parsed_end),
    )

    return DataAvailabilityResponse.from_report(da_report)


# === HLS Backfill ===


class HLSBackfillRequest(BaseModel):  # type: ignore[explicit-any]  # Pydantic BaseModel
    """Request to backfill HLS alerts from historical price+level data."""

    ticker: str = Field(..., description="Ticker symbol (e.g., MES)")
    date_start: dt_date = Field(..., description="Start date (inclusive)")
    date_end: dt_date = Field(..., description="End date (inclusive)")


class HLSBackfillDayResult(BaseModel):  # type: ignore[explicit-any]  # Pydantic BaseModel
    """Result for a single day of HLS backfill."""

    date: str
    alerts: int = 0
    reason: str | None = None


class HLSBackfillResponse(BaseModel):  # type: ignore[explicit-any]  # Pydantic BaseModel
    """Response from HLS backfill endpoint."""

    ticker: str
    days_processed: int
    total_alerts: int
    results: list[HLSBackfillDayResult]


@router.post(
    "/hls-backfill",
    response_model=HLSBackfillResponse,
    summary="Backfill HLS Alerts",
)
async def backfill_hls_alerts(
    body: HLSBackfillRequest,
    db=Depends(get_db),
    repos: Repositories = Depends(get_repositories),
) -> HLSBackfillResponse:
    """
    Generate historical HLS alerts from existing price + level data.

    For each trading day in the date range:
    1. Deletes existing HLS alerts for the day+ticker
    2. Loads prices for the day
    3. Runs LevelTouchDetector (with publish_event=False) on each price
    4. Returns per-day alert counts
    """
    from datetime import datetime

    from services.level_touch_detector import LevelTouchConfig, LevelTouchDetector
    from utils.instruments import get_trading_days

    trading_days = get_trading_days(body.date_start, body.date_end, body.ticker)
    if not trading_days:
        raise ValidationError(
            f"No trading days in range {body.date_start} to {body.date_end}",
            code="NO_TRADING_DAYS",
        )

    config = LevelTouchConfig(
        enabled=True,
        levels=["prior_rth_high", "prior_rth_low", "on_high", "on_low", "settlement"],
        min_travel_points=20.0,
        touch_threshold_points=0.5,
    )

    results: list[HLSBackfillDayResult] = []
    total_alerts = 0

    for day in trading_days:
        # Delete existing HLS alerts for this day+ticker
        day_start = datetime(day.year, day.month, day.day, 0, 0, 0)
        day_end = datetime(day.year, day.month, day.day, 23, 59, 59)
        await repos.alerts.delete_trade_alerts_by_source_and_ticker(
            sources=["HLS"],
            tickers=[body.ticker],
            min_ts=day_start,
            max_ts=day_end,
        )

        # Load prices for the day
        prices = await repos.prices.get_prices_for_date(body.ticker, day)
        if not prices:
            results.append(HLSBackfillDayResult(date=str(day), alerts=0, reason="no price data"))
            continue

        # Create a fresh detector for each day (resets session state)
        detector = LevelTouchDetector(
            db_pool=db,
            ticker=body.ticker,
            config=config,
            publish_event=False,
        )

        # Feed each price chronologically
        day_alerts = 0
        for price_row in prices:
            touched = await detector.handle_price_update(
                ticker=body.ticker,
                price=price_row["price"],
                timestamp=price_row["timestamp"],
            )
            if touched:
                day_alerts += 1

        total_alerts += day_alerts
        results.append(HLSBackfillDayResult(date=str(day), alerts=day_alerts))

    log_info(
        f"HLS backfill complete: {body.ticker} {body.date_start}→{body.date_end}, "
        f"{len(trading_days)} days, {total_alerts} alerts"
    )

    return HLSBackfillResponse(
        ticker=body.ticker,
        days_processed=len(trading_days),
        total_alerts=total_alerts,
        results=results,
    )
