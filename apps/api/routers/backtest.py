"""
Backtest Router

Handles backtesting operations for historical trading analysis.
"""

import time
from typing import cast
from datetime import date as dt_date
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from services import backtesting
from repositories import Repositories
from schemas.backtest import (
    BacktestRequest,
    BacktestResultResponse,
    BacktestRunConfig,
    BacktestRunListResponse,
    BacktestRunResponse,
    DataAvailabilityInfo,
    DataAvailabilityResponse,
    ManagementConfig,
    PositionConfig,
)
from schemas.trading_profiles import ProfileSettings
from services.data_availability import check_backtest_requirements, DataType
from domain.types import JsonValue
from utils.dependencies import get_config, get_db, get_repositories, get_trading_engine
from utils.exceptions import ValidationError
from utils.logger import log_info, log_warning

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

    # --- Data Availability Check ---
    data_availability_info = None
    da_report = None
    if not body.skip_data_check:
        log_info(f"Checking data availability for {resolved_ticker} ({date_start} to {date_end})")

        da_report = await check_backtest_requirements(
            db_pool=db,
            profile_name=resolved_profile_name,
            profile_settings=run_config,
            date_range=(date_start, date_end),
        )

        # Calculate overall price coverage
        price_results = [r for r in da_report.results if r.requirement.data_type == DataType.PRICES]
        overall_coverage = 0.0
        if price_results:
            total_available = sum(r.available for r in price_results)
            total_expected = sum(r.expected for r in price_results)
            if total_expected > 0:
                overall_coverage = round(100 * total_available / total_expected, 1)

        data_availability_info = DataAvailabilityInfo(
            can_proceed=da_report.can_proceed,
            has_gaps=da_report.has_gaps,
            coverage_pct=overall_coverage,
            summary=da_report.summary,
        )

        if not da_report.can_proceed:
            log_warning(f"Data availability check failed: {da_report.summary}")
            return BacktestResultResponse(
                error="Data availability check failed - insufficient price data",
                data_availability=data_availability_info,
            )

        if da_report.has_gaps:
            log_warning(
                f"Data availability check passed with gaps ({overall_coverage:.1f}% coverage)"
            )

    # Create backtest run record (always saved for trade linkage)
    da_to_store = None
    if da_report:
        # Store full DA report with detailed requirements
        da_to_store = DataAvailabilityResponse.from_report(da_report).model_dump()
    elif data_availability_info:
        # Fallback to summary if report wasn't generated
        da_to_store = data_availability_info.model_dump()

    # Get quantity from profile
    resolved_quantity = run_config.position.quantity

    run_record = await repos.backtest_runs.create(
        config_snapshot=run_config.model_dump(),
        date_range_start=date_start,
        date_range_end=date_end,
        ticker=resolved_ticker,
        quantity=resolved_quantity,
        profile_name=resolved_profile_name,
        data_availability=da_to_store,
    )
    run_id = run_record["id"]
    log_info(f"Created backtest run {run_id}")

    # Build validated config for backtester
    # Map from new ManagementSettings structure to old ManagementConfig format
    exit_settings = run_config.management.exit_settings
    backtest_config = BacktestRunConfig(
        date_start=date_start,
        date_end=date_end,
        profile_name=resolved_profile_name,
        position=PositionConfig(
            ticker=run_config.position.ticker,
            quantity=run_config.position.quantity,
        ),
        qualification=run_config.qualification.model_dump(),
        management=ManagementConfig(
            profit_target_pct=50,  # Legacy field - not used in new architecture
            stop_loss_pct=30,  # Legacy field - stop_loss_points is used instead
            max_open_trades=run_config.management.max_open_trades,
            breakeven=exit_settings.breakeven.model_dump() if exit_settings.breakeven else {},
            trailing=exit_settings.trailing.model_dump() if exit_settings.trailing else {},
            exit_on_loss_of_ema=exit_settings.ema_exit.model_dump()
            if exit_settings.ema_exit
            else {},
            eod_risk_close=run_config.management.eod_risk_close.model_dump(),
        ),
        backtest_run_id=run_id,
    )

    start_time = time.time()

    try:
        result = await backtesting.run_backtest(backtest_config, db, engine, config)
        duration_ms = int((time.time() - start_time) * 1000)

        # Update run record status
        error_msg: str | None = None
        if "error" not in result:
            await repos.backtest_runs.complete(run_id)
            status = str(result.get("status", "completed"))
        else:
            error_msg = str(result["error"]) if result["error"] is not None else None
            await repos.backtest_runs.fail(run_id, error_msg or "Unknown error")
            status = "failed"

        # Build minimal response - frontend fetches stats from /trades/stats
        response = BacktestResultResponse(
            run_id=str(run_id),
            date_range_start=str(date_start),
            date_range_end=str(date_end),
            status=status,
            duration_ms=duration_ms,
            error=error_msg,
            data_availability=data_availability_info,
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
        run_config = backtesting.deep_merge(run_config, override)

    # Apply trade_alert_qualification override (convenience param for qualification settings)
    if body.trade_alert_qualification:
        if "qualification" not in run_config:
            run_config["qualification"] = {}
        qual_config = cast(dict[str, JsonValue], run_config.get("qualification", {}))
        qual_override = cast(dict[str, JsonValue], body.trade_alert_qualification)
        run_config["qualification"] = backtesting.deep_merge(qual_config, qual_override)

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
    enabled_alert_types = []
    if alert_types.reversals and alert_types.reversals.enabled:
        enabled_alert_types.append("reversals")
    if alert_types.death_cross and alert_types.death_cross.enabled:
        enabled_alert_types.append("death_cross")
    if alert_types.golden_cross and alert_types.golden_cross.enabled:
        enabled_alert_types.append("golden_cross")
    if alert_types.orb and alert_types.orb.enabled:
        enabled_alert_types.append("orb")
    if not enabled_alert_types:
        errors.append(
            "Profile must have at least one alert type enabled in qualification.alert_types "
            "(reversals, death_cross, golden_cross, or orb)"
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


@router.get("/runs", response_model=BacktestRunListResponse)
async def list_backtest_runs(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    status: str = Query(default=None, description="Filter by status"),
    repos: Repositories = Depends(get_repositories),
):
    """List past backtest runs with results."""
    runs = await repos.backtest_runs.get_all(limit=limit, offset=offset, status=status)
    return {"runs": runs, "total": len(runs)}


@router.get("/runs/{run_id}", response_model=BacktestRunResponse, summary="Backtest Run")
async def get_backtest_run(
    run_id: UUID,
    repos: Repositories = Depends(get_repositories),
):
    """Details of a specific backtest run."""
    run = await repos.backtest_runs.get_by_id(run_id)
    if not run:
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")
    return run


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
