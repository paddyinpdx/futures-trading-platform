"""
Backtest Router

Handles backtesting operations for historical trading analysis.
"""

from datetime import date as dt_date
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from services import backtesting
from repositories import Repositories
from schemas.backtest import (
    BacktestAvailableDatesResponse,
    BacktestCompareRequest,
    BacktestCompareResponse,
    BacktestRequest,
    BacktestResultResponse,
    BacktestRunConfig,
    BacktestRunListResponse,
    BacktestRunResponse,
    BacktestRunTradesResponse,
    DataAvailabilityInfo,
    DataAvailabilityResponse,
    ManagementConfig,
    PositionConfig,
)
from services.data_availability import check_backtest_requirements, DataType
from utils.dependencies import get_config, get_db, get_repositories, get_trading_engine
from utils.exceptions import ValidationError
from utils.logger import log_error, log_info, log_warning

router = APIRouter(prefix="/backtest", tags=["Backtest"])


@router.get(
    "/available-dates",
    response_model=BacktestAvailableDatesResponse,
    summary="Backtest Available Dates",
)
async def get_backtest_available_dates(
    days: int = Query(
        default=730, ge=1, le=730, description="Number of days to look back (max 2 years)"
    ),
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
) -> BacktestAvailableDatesResponse:
    """All weekdays available for backtesting (excludes weekends and holidays)."""
    return await backtesting.get_available_dates(db, engine.tz, days)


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
    run_config, resolved_profile_name = await _build_run_config(body, request, repos, config)

    # Validate all requirements are met (raises 422 if not)
    _validate_backtest_request(body, run_config, resolved_profile_name)

    # Determine date range (validation ensures at least one is set)
    if body.date_range:
        date_start = body.date_range.start
        date_end = body.date_range.end
    else:
        date_start = body.date
        date_end = body.date

    # Get ticker from profile (validation ensures it exists)
    resolved_ticker = run_config["position"]["ticker"]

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

    # Create backtest run record (if saving)
    run_id = None
    if body.save_run:
        try:
            # Convert DA report to dict for storage (full report, not just summary)
            da_to_store = None
            if da_report:
                # Store full DA report with detailed requirements
                da_to_store = DataAvailabilityResponse.from_report(da_report).model_dump()
            elif data_availability_info:
                # Fallback to summary if report wasn't generated
                da_to_store = data_availability_info.model_dump()

            # Get quantity from profile (default to 1)
            resolved_quantity = run_config.get("position", {}).get("quantity", 1)

            run_record = await repos.backtest_runs.create(
                config_snapshot=run_config,
                date_range_start=date_start,
                date_range_end=date_end,
                ticker=resolved_ticker,
                quantity=resolved_quantity,
                profile_name=resolved_profile_name,
                data_availability=da_to_store,
            )
            run_id = run_record["id"]
            log_info(f"Created backtest run {run_id}")
        except Exception as e:
            log_error(f"Failed to create backtest run record: {e}")

    # Build validated config for backtester
    position = run_config.get("position", {})
    management = run_config.get("management", {})

    backtest_config = BacktestRunConfig(
        date_start=date_start,
        date_end=date_end,
        profile_name=resolved_profile_name,
        position=PositionConfig(
            ticker=position["ticker"],
            quantity=position.get("quantity", 1),
        ),
        qualification=run_config.get("qualification", {}),
        management=ManagementConfig(
            profit_target_pct=management.get("profit_target_pct", 50),
            stop_loss_pct=management.get("stop_loss_pct", 30),
            max_open_trades=management.get("max_open_trades", 10),
            breakeven=management.get("breakeven", {}),
            trailing=management.get("trailing", {}),
            exit_on_loss_of_ema=management.get("exit_on_loss_of_ema", {}),
            eod_risk_close=management.get("eod_risk_close", {}),
        ),
        backtest_run_id=run_id,
    )

    try:
        result = await backtesting.run_backtest(backtest_config, db, engine, config)

        # Update run record with results
        if run_id and "error" not in result:
            results_data = _extract_results(result)
            await repos.backtest_runs.complete(run_id, results_data)
            result["run_id"] = str(run_id)

        elif run_id and "error" in result:
            await repos.backtest_runs.fail(run_id, result["error"])

        # Include data availability info in response
        if data_availability_info:
            result["data_availability"] = data_availability_info.model_dump()

        return result

    except Exception as e:
        if run_id:
            await repos.backtest_runs.fail(run_id, str(e))
        raise


async def _build_run_config(
    body: BacktestRequest, request: Request, repos: Repositories, config: dict
) -> tuple[dict, str | None]:
    """Build the configuration for a backtest run.

    Returns:
        Tuple of (run_config dict, resolved profile name or None)
    """
    run_config = {}
    resolved_profile_name = None

    # Start with profile settings if specified
    if body.profile_name:
        profile = await repos.trading_profiles.get_by_name(body.profile_name)
        if profile:
            run_config = profile["settings"].copy()
            resolved_profile_name = body.profile_name
    else:
        # Use active profile from config service
        config_service = getattr(request.app.state, "profile_config_service", None)
        if config_service:
            active_profile = await config_service.get_active_profile()
            if active_profile:
                run_config = active_profile["settings"].copy()
                resolved_profile_name = active_profile.get("name")

    # Apply settings_override if provided
    if body.settings_override:
        run_config = backtesting.deep_merge(run_config, body.settings_override)

    # Apply trade_alert_qualification override (convenience param for qualification settings)
    if body.trade_alert_qualification:
        if "qualification" not in run_config:
            run_config["qualification"] = {}
        run_config["qualification"] = backtesting.deep_merge(
            run_config.get("qualification", {}), body.trade_alert_qualification
        )

    return run_config, resolved_profile_name


def _validate_backtest_request(
    body: BacktestRequest, run_config: dict, resolved_profile_name: str | None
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

    # 3. Profile must have position.ticker
    position = run_config.get("position", {})
    if not position.get("ticker"):
        errors.append("Profile is missing 'position.ticker' configuration")

    # 4. At least one alert type must be enabled
    qualification = run_config.get("qualification", {})
    alert_types = qualification.get("alert_types", {})
    enabled_alert_types = [
        name
        for name in ["reversals", "death_cross", "golden_cross", "orb"]
        if alert_types.get(name, False)
    ]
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


def _extract_results(result: dict) -> dict:
    """Extract results data for storage in backtest_runs.

    IMPORTANT: Field names must match BacktestResultResponse schema exactly.
    The frontend expects these same names when rehydrating stored runs.
    """
    return {
        "total_trades": result.get("total_trades", 0),
        "wins": result.get("wins", 0),
        "losses": result.get("losses", 0),
        "win_rate": result.get("win_rate", 0),
        "total_pnl_dollars": result.get("total_pnl_dollars", 0),
        "total_points": result.get("total_points", 0),
        "profit_factor": result.get("profit_factor", 0),
        "max_drawdown_pct": result.get("max_drawdown_pct", 0),
        "alerts_processed": result.get("alerts_processed", 0),
        "alerts_skipped": result.get("alerts_skipped", 0),
        "tag_analysis": result.get("tag_analysis", {}),
        "time_of_day_analysis": result.get("time_of_day_analysis", {}),
        "daily_results": result.get("daily_results", []),
    }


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
    "/runs/{run_id}/trades", response_model=BacktestRunTradesResponse, summary="Backtest Run Trades"
)
async def get_backtest_run_trades(
    run_id: UUID,
    repos: Repositories = Depends(get_repositories),
) -> BacktestRunTradesResponse:
    """Trades for a specific backtest run."""
    run = await repos.backtest_runs.get_by_id(run_id)
    if not run:
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")

    trades = await repos.backtest_runs.get_trades_for_run(run_id)
    return {"trades": trades, "total": len(trades)}


@router.delete("/runs/{run_id}", status_code=204, summary="Backtest Run")
async def delete_backtest_run(
    run_id: UUID,
    repos: Repositories = Depends(get_repositories),
):
    """Remove a backtest run and its associated trades."""
    deleted = await repos.backtest_runs.delete(run_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")


@router.post("/runs/{run_id}/cancel")
async def cancel_backtest_run(run_id: UUID):
    """Cancel a running backtest.

    Marks the backtest for cancellation. The backtest will stop at the next
    event in its timeline and return partial results.
    """
    from services.backtesting import cancel_backtest

    cancel_backtest(str(run_id))
    log_info(f"Backtest run {run_id} cancellation requested")
    return {"status": "cancellation_requested", "run_id": str(run_id)}


@router.post("/compare", response_model=BacktestCompareResponse)
async def compare_backtest_runs(
    body: BacktestCompareRequest,
    repos: Repositories = Depends(get_repositories),
) -> BacktestCompareResponse:
    """Compare metrics across multiple backtest runs."""
    runs = []
    for run_id in body.run_ids:
        run = await repos.backtest_runs.get_by_id(run_id)
        if not run:
            raise HTTPException(status_code=404, detail=f"Run {run_id} not found")
        runs.append(run)

    # Build comparison data
    comparison = []
    for run in runs:
        results = run.get("results") or {}
        comparison.append(
            {
                "id": str(run["id"]),
                "date_range": f"{run['date_range_start']} - {run['date_range_end']}",
                "total_trades": results.get("total_trades", 0),
                "wins": results.get("wins", 0),
                "losses": results.get("losses", 0),
                "win_rate": results.get("win_rate", 0),
                "total_pnl_dollars": results.get("total_pnl_dollars", 0),
                "profit_factor": results.get("profit_factor", 0),
                "max_drawdown_pct": results.get("max_drawdown_pct", 0),
            }
        )

    return {"runs": comparison}


@router.get("/check-availability", response_model=DataAvailabilityResponse)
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
    da_report = await check_backtest_requirements(
        db_pool=db,
        profile_name=profile_name,
        profile_settings=profile["settings"],
        date_range=(parsed_start, parsed_end),
    )

    return DataAvailabilityResponse.from_report(da_report)
