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
    ManagementConfig,
    PositionConfig,
    PreflightCountsByType,
    PreflightDateData,
    PreflightResponse,
)
from services.data_availability import check_backtest_requirements, DataType
from utils.dependencies import get_config, get_db, get_repositories, get_trading_engine
from utils.exceptions import ServiceUnavailableError, ValidationError
from utils.logger import log_error, log_info, log_warning

router = APIRouter(prefix="/backtest", tags=["Backtest"])


@router.get("/available-dates", response_model=BacktestAvailableDatesResponse)
async def get_backtest_available_dates(
    days: int = Query(
        default=730, ge=1, le=730, description="Number of days to look back (max 2 years)"
    ),
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
) -> BacktestAvailableDatesResponse:
    """Get all weekdays available for backtesting (excludes weekends and holidays)."""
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
            # Convert DA info to dict for storage
            da_to_store = None
            if body.data_availability:
                # Frontend sent preflight data - use that
                da_to_store = body.data_availability
            elif data_availability_info:
                # Use backend DA check results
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

    # Legacy: apply trade_alert_qualification override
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
    """Extract results data for storage in backtest_runs."""
    return {
        "total_trades": result.get("trades", 0),
        "wins": result.get("wins", 0),
        "losses": result.get("losses", 0),
        "breakevens": 0,  # Not currently tracked
        "win_rate": result.get("win_rate", 0),
        "total_pnl_dollars": result.get("total_pnl_dollars", 0),
        "total_pnl_pct": 0,  # Not currently calculated
        "avg_win_pct": 0,  # Not currently tracked as %
        "avg_loss_pct": 0,
        "profit_factor": result.get("profit_factor", 0),
        "max_drawdown_pct": result.get("max_drawdown_pct", 0),
        "alerts_processed": result.get("alerts_found", 0),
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


@router.get("/runs/{run_id}", response_model=BacktestRunResponse)
async def get_backtest_run(
    run_id: UUID,
    repos: Repositories = Depends(get_repositories),
):
    """Get details of a specific backtest run."""
    run = await repos.backtest_runs.get_by_id(run_id)
    if not run:
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")
    return run


@router.get("/runs/{run_id}/trades", response_model=BacktestRunTradesResponse)
async def get_backtest_run_trades(
    run_id: UUID,
    repos: Repositories = Depends(get_repositories),
) -> BacktestRunTradesResponse:
    """Get trades for a specific backtest run."""
    run = await repos.backtest_runs.get_by_id(run_id)
    if not run:
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")

    trades = await repos.backtest_runs.get_trades_for_run(run_id)
    return {"trades": trades, "total": len(trades)}


@router.delete("/runs/{run_id}", status_code=204)
async def delete_backtest_run(
    run_id: UUID,
    repos: Repositories = Depends(get_repositories),
):
    """Delete a backtest run and its associated trades."""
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


async def _fetch_preflight_data_for_date(
    db, target_date: dt_date, ticker: str | None
) -> PreflightDateData:
    """Fetch preflight data counts for a single date."""
    ticker_filter = "AND ticker = $2" if ticker else ""
    params_base = [target_date, ticker] if ticker else [target_date]

    # Trade alerts by source (count raw alerts - backtester will qualify them during run)
    trade_alerts_query = f"""
        WITH all_sources AS (
            SELECT DISTINCT source FROM trade_alerts
        ),
        date_counts AS (
            SELECT source, COUNT(*) as count
            FROM trade_alerts
            WHERE DATE(created_at AT TIME ZONE 'America/Los_Angeles') = $1
            {ticker_filter}
            GROUP BY source
        )
        SELECT s.source, COALESCE(c.count, 0) as count
        FROM all_sources s
        LEFT JOIN date_counts c ON s.source = c.source
        ORDER BY s.source
    """
    trade_alert_rows = await db.fetch(trade_alerts_query, *params_base)
    trade_alerts_by_type = {row["source"]: row["count"] for row in trade_alert_rows}
    trade_alerts_total = sum(trade_alerts_by_type.values())

    # Market conditions by momentum_state
    conditions_query = f"""
        WITH all_states AS (
            SELECT DISTINCT momentum_state FROM market_conditions
            WHERE momentum_state IS NOT NULL
        ),
        date_counts AS (
            SELECT momentum_state, COUNT(*) as count
            FROM market_conditions
            WHERE DATE(created_at AT TIME ZONE 'America/Los_Angeles') = $1
            {ticker_filter}
            AND momentum_state IS NOT NULL
            GROUP BY momentum_state
        )
        SELECT s.momentum_state, COALESCE(c.count, 0) as count
        FROM all_states s
        LEFT JOIN date_counts c ON s.momentum_state = c.momentum_state
        ORDER BY s.momentum_state
    """
    conditions_rows = await db.fetch(conditions_query, *params_base)
    conditions_by_type = {row["momentum_state"]: row["count"] for row in conditions_rows}
    conditions_total = sum(conditions_by_type.values())

    # Levels by source|name
    levels_query = f"""
        WITH all_types AS (
            SELECT DISTINCT source, name FROM levels
        ),
        date_counts AS (
            SELECT source, name, COUNT(*) as count
            FROM levels
            WHERE DATE(created_at AT TIME ZONE 'America/Los_Angeles') = $1
            {ticker_filter}
            GROUP BY source, name
        )
        SELECT t.source, t.name, COALESCE(c.count, 0) as count
        FROM all_types t
        LEFT JOIN date_counts c ON t.source = c.source AND t.name = c.name
        ORDER BY t.source, t.name
    """
    levels_rows = await db.fetch(levels_query, *params_base)
    levels_by_type = {f"{row['source']}|{row['name']}": row["count"] for row in levels_rows}
    levels_total = sum(levels_by_type.values())

    # Zones by name
    zones_query = f"""
        WITH all_names AS (
            SELECT DISTINCT name FROM zones
        ),
        date_counts AS (
            SELECT name, COUNT(*) as count
            FROM zones
            WHERE DATE(created_at AT TIME ZONE 'America/Los_Angeles') = $1
            {ticker_filter}
            GROUP BY name
        )
        SELECT n.name, COALESCE(c.count, 0) as count
        FROM all_names n
        LEFT JOIN date_counts c ON n.name = c.name
        ORDER BY n.name
    """
    zones_rows = await db.fetch(zones_query, *params_base)
    zones_by_type = {row["name"]: row["count"] for row in zones_rows}
    zones_total = sum(zones_by_type.values())

    # Prices by ticker (SCHWAB and THETADATA sources only - used by backtester)
    prices_query = f"""
        WITH all_tickers AS (
            SELECT DISTINCT ticker FROM prices
            WHERE source IN ('SCHWAB', 'THETADATA')
        ),
        date_counts AS (
            SELECT ticker, COUNT(*) as count
            FROM prices
            WHERE DATE(created_at AT TIME ZONE 'America/Los_Angeles') = $1
            AND source IN ('SCHWAB', 'THETADATA')
            {ticker_filter}
            GROUP BY ticker
        )
        SELECT t.ticker, COALESCE(c.count, 0) as count
        FROM all_tickers t
        LEFT JOIN date_counts c ON t.ticker = c.ticker
        ORDER BY t.ticker
    """
    prices_rows = await db.fetch(prices_query, *params_base)
    prices_by_type = {row["ticker"]: row["count"] for row in prices_rows}
    prices_total = sum(prices_by_type.values())

    return PreflightDateData(
        trade_alerts=PreflightCountsByType(total=trade_alerts_total, by_type=trade_alerts_by_type),
        market_conditions=PreflightCountsByType(total=conditions_total, by_type=conditions_by_type),
        levels=PreflightCountsByType(total=levels_total, by_type=levels_by_type),
        zones=PreflightCountsByType(total=zones_total, by_type=zones_by_type),
        prices=PreflightCountsByType(total=prices_total, by_type=prices_by_type),
    )


@router.get("/preflight", response_model=PreflightResponse)
async def preflight_data_check(
    check_date: str = Query(description="Start date to check (YYYY-MM-DD)", alias="date"),
    check_end_date: str = Query(
        default=None, description="End date to check for range mode (YYYY-MM-DD)", alias="end_date"
    ),
    ticker: str = Query(default=None, description="Ticker filter (default: all tickers)"),
    db=Depends(get_db),
) -> PreflightResponse:
    """
    Preflight data availability check for a backtest date or date range.

    Returns counts of trade alerts, market conditions, levels, and zones
    broken down by type. Use this to verify sufficient data exists before
    running a backtest.

    For date ranges, provide both date and end_date to check both endpoints.
    """
    try:
        start_date = dt_date.fromisoformat(check_date)
    except ValueError as e:
        raise ValidationError(f"Invalid date format: {e}", code="INVALID_DATE_FORMAT")

    end_date = None
    if check_end_date:
        try:
            end_date = dt_date.fromisoformat(check_end_date)
        except ValueError as e:
            raise ValidationError(f"Invalid end_date format: {e}", code="INVALID_DATE_FORMAT")

    try:
        # Fetch data for start date
        start_data = await _fetch_preflight_data_for_date(db, start_date, ticker)

        # Fetch data for end date if provided
        end_data = None
        if end_date and end_date != start_date:
            end_data = await _fetch_preflight_data_for_date(db, end_date, ticker)

        return PreflightResponse(
            date=check_date,
            end_date=check_end_date if check_end_date and end_date != start_date else None,
            ticker=ticker,
            trade_alerts=start_data.trade_alerts,
            market_conditions=start_data.market_conditions,
            levels=start_data.levels,
            zones=start_data.zones,
            prices=start_data.prices,
            end_date_data=end_data,
        )

    except Exception as e:
        log_error(f"Preflight check failed: {e}")
        raise ServiceUnavailableError(f"Preflight check failed: {e}", code="PREFLIGHT_CHECK_FAILED")
