"""
Backtest Router

Handles backtesting operations for historical trading analysis.
"""

from datetime import date
from datetime import date as dt_date
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from core import backtester
from repositories import Repositories
from schemas.backtest import (
    BacktestCompareRequest,
    BacktestRequest,
    BacktestRunListResponse,
    BacktestRunResponse,
)
from utils.dependencies import get_config, get_db, get_repositories, get_trading_engine
from utils.exceptions import ServiceUnavailableError, ValidationError
from utils.logger import log_error, log_info

router = APIRouter(prefix="/backtest", tags=["Backtesting"])


@router.get("/available-dates")
async def get_backtest_available_dates(
    days: int = Query(default=60, ge=1, le=365, description="Number of days to look back"),
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
):
    """Get dates that have sufficient data for backtesting."""
    return await backtester.get_available_dates(db, engine.tz, days)


@router.post("")
async def run_backtest(
    body: BacktestRequest,
    request: Request,
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
    config=Depends(get_config),
    repos: Repositories = Depends(get_repositories),
):
    """
    Run a backtest with optional profile and persist to history.

    If profile_name is provided, uses that profile's settings.
    If settings_override is provided, merges with profile settings.
    """
    # Determine date range
    if body.date_range:
        date_start = body.date_range.start
        date_end = body.date_range.end
    elif body.date:
        date_start = body.date
        date_end = body.date
    else:
        date_start = date.today()
        date_end = date.today()

    # Build config for this run
    run_config = await _build_run_config(body, request, repos, config)

    # Create backtest run record (if saving)
    run_id = None
    if body.save_run:
        try:
            run_record = await repos.backtest_runs.create(
                config_snapshot=run_config,
                date_range_start=date_start,
                date_range_end=date_end,
                name=body.run_name,
                profile_name=body.profile_name,
                ticker=body.ticker,
                instrument_type=body.instrument_type,
                quantity=body.quantity,
            )
            run_id = run_record["id"]
            log_info(f"Created backtest run {run_id}")
        except Exception as e:
            log_error(f"Failed to create backtest run record: {e}")

    # Convert to legacy params format for backtester
    params = _build_legacy_params(body, run_config)

    # Pass run_id to backtester for trade linkage
    if run_id:
        params["backtest_run_id"] = str(run_id)

    try:
        result = await backtester.run_single_day(params, db, engine, config)

        # Update run record with results
        if run_id and "error" not in result:
            results_data = _extract_results(result)
            await repos.backtest_runs.complete(run_id, results_data)
            result["run_id"] = str(run_id)

        elif run_id and "error" in result:
            await repos.backtest_runs.fail(run_id, result["error"])

        return result

    except Exception as e:
        if run_id:
            await repos.backtest_runs.fail(run_id, str(e))
        raise


async def _build_run_config(
    body: BacktestRequest, request: Request, repos: Repositories, config: dict
) -> dict:
    """Build the configuration for a backtest run."""
    run_config = {}

    # Start with profile settings if specified
    if body.profile_name:
        profile = await repos.trading_profiles.get_by_name(body.profile_name)
        if profile:
            run_config = profile["settings"].copy()
    else:
        # Use active profile from config service
        config_service = getattr(request.app.state, "profile_config_service", None)
        if config_service:
            active_profile = config_service.get_active_profile()
            if active_profile:
                run_config = active_profile["settings"].copy()

    # Apply settings_override if provided
    if body.settings_override:
        run_config = backtester.deep_merge(run_config, body.settings_override)

    # Legacy: apply trade_alert_qualification override
    if body.trade_alert_qualification:
        if "qualification" not in run_config:
            run_config["qualification"] = {}
        run_config["qualification"] = backtester.deep_merge(
            run_config.get("qualification", {}), body.trade_alert_qualification
        )

    return run_config


def _build_legacy_params(body: BacktestRequest, run_config: dict) -> dict:
    """Convert new request format to legacy backtester params."""
    params = {}

    if body.date:
        params["date"] = body.date.isoformat()
    if body.date_range:
        params["date_range"] = {
            "start": body.date_range.start.isoformat(),
            "end": body.date_range.end.isoformat(),
        }

    # Extract qualification settings for legacy format
    if "qualification" in run_config:
        params["trade_alert_qualification"] = run_config["qualification"]

    # Extract management settings from profile
    if "management" in run_config:
        management = run_config["management"]
        params["profit_target_pct"] = management.get("profit_target_pct")
        params["stop_loss_pct"] = management.get("stop_loss_pct", 30)
        params["max_open_trades"] = management.get("max_open_trades", 10)
        params["breakeven"] = management.get("breakeven", {})
        params["trailing"] = management.get("trailing", {})
        params["exit_on_loss_of_ema"] = management.get("exit_on_loss_of_ema", {})
        params["eod_risk_close"] = management.get("eod_risk_close", {})

    return params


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


@router.get("/runs/{run_id}/trades")
async def get_backtest_run_trades(
    run_id: UUID,
    repos: Repositories = Depends(get_repositories),
):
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


@router.post("/compare")
async def compare_backtest_runs(
    body: BacktestCompareRequest,
    repos: Repositories = Depends(get_repositories),
):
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
                "name": run.get("name") or f"{run['date_range_start']} to {run['date_range_end']}",
                "profile_name": run.get("profile_name"),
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


@router.get("/check-missing-data")
async def check_missing_data(
    start_date: str,
    end_date: str,
    ticker: str = "SPX",
    db=Depends(get_db),
):
    """
    Check for missing data in the specified date range before backtesting.

    Query params:
        start_date: Start date (YYYY-MM-DD)
        end_date: End date (YYYY-MM-DD)
        ticker: Symbol to check (default: SPX)

    Returns:
        {
            "status": "ok" | "warning" | "blocked",
            "message": "...",
            "summary": {"total_gaps": N, "critical": N, "warning": N, "info": N},
            "gaps": {
                "alerts": [...],
                "option_quotes": [...],
                "price_snapshots": [...],
                "levels": [...]
            }
        }
    """
    from core.data_gap_detector import DataGapDetector

    try:
        start = dt_date.fromisoformat(start_date)
        end = dt_date.fromisoformat(end_date)
    except ValueError as e:
        raise ValidationError(f"Invalid date format: {e}", code="INVALID_DATE_FORMAT")

    try:
        detector = DataGapDetector(db)
        report = await detector.generate_gap_report(start, end, ticker)
        return report
    except Exception as e:
        log_error(f"Failed to check missing data: {e}")
        raise ServiceUnavailableError(
            f"Failed to check missing data: {e}", code="DATA_CHECK_FAILED"
        )
