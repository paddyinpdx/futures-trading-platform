"""
Backtest Router

Handles backtesting operations for historical trading analysis.
"""

import time
from typing import Optional, cast
from datetime import date as dt_date, datetime, timedelta
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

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


@router.get("/check-rollover")
async def check_rollover(
    ticker: str = Query(description="Ticker to check (e.g., MNQ)"),
    start: dt_date = Query(description="Start date (YYYY-MM-DD)"),
    end: dt_date = Query(description="End date (YYYY-MM-DD)"),
    db=Depends(get_db),
):
    """Check if a date range is affected by a contract rollover.

    Uses tiered detection:
    1. Alert vs stored price comparison (high confidence)
    2. IBKR vs Databento price comparison (high confidence)
    3. Roll calendar fallback (low confidence)
    """
    from repositories.contract_rollovers import ContractRolloverRepository
    from utils.roll_calendar import crosses_roll_window

    repo = ContractRolloverRepository(db)
    threshold = 100.0 if "NQ" in ticker else 20.0

    # Tier 1 & 2: Check for price/alert divergence in DB
    contaminated_dates: list[str] = []
    detection_method = "roll_calendar"
    confidence = "low"

    # Tier 1: Compare trade alert prices against stored prices
    rows = await repo.find_alert_price_divergence(ticker, start, end, threshold)
    if rows:
        contaminated_dates = [str(r["alert_date"]) for r in rows]
        detection_method = "alert_vs_price"
        confidence = "high"

    # Tier 2: IBKR vs Databento comparison (if tier 1 found nothing)
    if not contaminated_dates:
        rows = await repo.find_source_price_divergence(ticker, start, end, threshold)
        if rows:
            contaminated_dates = [str(r["price_date"]) for r in rows]
            detection_method = "ibkr_vs_databento"
            confidence = "high"

    # Tier 3: Roll calendar fallback
    if not contaminated_dates:
        roll_windows = crosses_roll_window(start, end)
        if roll_windows:
            for w in roll_windows:
                d = w.window_start
                while d <= w.window_end:
                    if start <= d <= end:
                        contaminated_dates.append(str(d))
                    d += timedelta(days=1)
            detection_method = "roll_calendar"
            confidence = "low"

    clean = len(contaminated_dates) == 0

    # Build suggested clean ranges
    suggested_ranges: list[dict[str, str]] = []
    if clean:
        suggested_ranges = [{"start": str(start), "end": str(end)}]
    else:
        contam_set = {dt_date.fromisoformat(d) for d in contaminated_dates}
        range_start = start
        for d in sorted(contam_set):
            if d > range_start:
                prev = d + timedelta(days=-1)
                suggested_ranges.append({"start": str(range_start), "end": str(prev)})
            range_start = d + timedelta(days=1)
        if range_start <= end:
            suggested_ranges.append({"start": str(range_start), "end": str(end)})

    message = None
    if not clean:
        message = (
            f"Contract rollover detected: data may diverge on {', '.join(contaminated_dates)}."
        )

    return {
        "clean": clean,
        "detection_method": detection_method,
        "confidence": confidence,
        "message": message,
        "contaminated_dates": contaminated_dates,
        "suggested_ranges": suggested_ranges,
    }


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
    run_config, resolved_profile_name = await _build_run_config(body, request, repos)

    _validate_backtest_request(body, run_config, resolved_profile_name)

    assert resolved_profile_name is not None  # Validated above

    if body.date_range:
        date_start = body.date_range.start
        date_end = body.date_range.end
    else:
        assert body.date is not None  # Validated above
        date_start = body.date
        date_end = body.date

    resolved_ticker = run_config.position.ticker

    # Guard: a backfill run with EMATAG enabled must replay a FRESH primed batch.
    # Raises 409 (and drops a breadcrumb) if the primed EMATAG set is stale/missing.
    await _enforce_ematag_prime_guard(
        body, run_config, resolved_ticker, date_start, date_end, resolved_profile_name, db
    )

    # Create backtest run record (always saved for trade linkage)
    # DA check removed — TimeContext loads prices anyway and reports coverage via [TIMING] logs.
    # The standalone /backtest/check-availability endpoint remains for explicit checks.

    resolved_quantity = run_config.position.quantity

    # Build config snapshot, preserving the original override for UI re-display
    snapshot = run_config.model_dump()
    # Persist the request-level guard-bypass dimensions so a run that replayed a
    # stale/overridden EMATAG batch is diagnosable after the fact (the EMATAG prime
    # guard no-ops on non-backfill origin or force_stale_ematag — without these on
    # the snapshot, "how did this pass the guard?" is unanswerable).
    snapshot["_alert_origin"] = body.alert_origin
    snapshot["_force_stale_ematag"] = body.force_stale_ematag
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
        alert_origin=body.alert_origin,
    )

    start_time = time.time()

    try:
        result = await backtesting.run_backtest(backtest_config, db, engine, config)
        duration_ms = int((time.time() - start_time) * 1000)

        if result.get("error") and "workers are busy" in str(result.get("error", "")):
            await repos.backtest_runs.fail(run_id, str(result["error"]))
            raise HTTPException(status_code=429, detail=str(result["error"]))

        error_msg: str | None = None

        raw_coverage = result.get("price_coverage", [])
        price_coverage = (
            [PriceCoverageDay.model_validate(c) for c in raw_coverage if isinstance(c, dict)]
            if isinstance(raw_coverage, list)
            else []
        )

        raw_context = result.get("context_data", [])
        context_data = (
            [ContextDataDay.model_validate(c) for c in raw_context if isinstance(c, dict)]
            if isinstance(raw_context, list)
            else []
        )

        raw_summary = result.get("summary")

        if result.get("status") == "cancelled":
            await repos.backtest_runs.cancel(run_id)
            status = "cancelled"
        elif "error" not in result:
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
            # Persist summary (daily_results, stats, breakdowns) for instant page loads
            sm_data: dict[str, JsonValue] | None = (
                raw_summary if isinstance(raw_summary, dict) else None
            )
            await repos.backtest_runs.complete(run_id, data_availability=da_data, summary=sm_data)
            status = str(result.get("status", "completed"))
        else:
            error_msg = str(result["error"]) if result["error"] is not None else None
            await repos.backtest_runs.fail(run_id, error_msg or "Unknown error")
            status = "failed"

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

    if body.profile_name:
        profile = await repos.trading_profiles.get_by_name(body.profile_name)
        if profile:
            settings = profile.get("settings")
            if isinstance(settings, dict):
                run_config = settings
            resolved_profile_name = body.profile_name
    else:
        config_service = getattr(request.app.state, "profile_config_service", None)
        if config_service:
            active_profile = await config_service.get_active_profile()
            if active_profile:
                settings = active_profile.get("settings")
                if isinstance(settings, dict):
                    run_config = settings
                resolved_profile_name = cast(str | None, active_profile.get("name"))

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

    # At least one trade-opening source must be enabled — the peers under
    # qualification.alert_types: fvgrev, fvgcbo, lrctag, htfpvtswp, ematag.
    alert_types = run_config.qualification.alert_types
    enabled_alert_types = [
        name
        for name in ("fvgrev", "fvgcbo", "lrctag", "htfpvtswp", "ematag")
        if getattr(alert_types, name, None) and getattr(alert_types, name).enabled
    ]
    if not enabled_alert_types:
        errors.append(
            "Profile must have at least one trade-opening source enabled "
            "(qualification.alert_types.fvgrev / .fvgcbo / .lrctag / .htfpvtswp / .ematag)"
        )

    if errors:
        raise HTTPException(
            status_code=422,
            detail={
                "message": "Backtest request validation failed",
                "errors": errors,
            },
        )


async def _enforce_ematag_prime_guard(
    body: BacktestRequest,
    run_config: ProfileSettings,
    ticker: str,
    date_start: dt_date,
    date_end: dt_date,
    profile_name: str | None,
    db,
) -> None:
    """Block a backfill backtest whose primed EMATAG set is stale or missing.

    EMATAG can't be trusted from the in-backtest dynamic detector, so a backfill
    run replays a primed batch. If that batch's fingerprint doesn't match the run's
    resolved settings (or its window doesn't cover the run), raise 409 with the
    cause, and drop a breadcrumb so the needed window is on record.

    No-ops for live mode, EMATAG-disabled profiles, or force_stale_ematag.
    """
    import json

    from repositories.backfill_history import BackfillHistoryRepository
    from repositories.contract_rollovers import ContractRolloverRepository
    from repositories.ematag_prime_requests import EmatagPrimeRequestRepository
    from services.ematag_prime import build_causes, compute_ematag_payload

    if body.force_stale_ematag or body.alert_origin != "backfill":
        return
    ematag = getattr(run_config.qualification.alert_types, "ematag", None)
    if not (ematag and ematag.enabled):
        return

    current_fp, current_payload = await compute_ematag_payload(
        run_config, ticker, ContractRolloverRepository(db)
    )
    batch = await BackfillHistoryRepository(db).get_latest_ematag_batch(ticker)

    causes: list[dict[str, object]] = []
    if batch is None:
        status = "missing"
    elif batch["config_fingerprint"] == current_fp:
        batch_start = cast(dt_date, batch["data_range_start"])
        batch_end = cast(dt_date, batch["data_range_end"])
        if batch_start <= date_start and date_end <= batch_end:
            return  # fresh batch covers this run
        status = "window_mismatch"
    else:
        status = "stale"
        primed = batch["config_detail"]
        if isinstance(primed, str):
            primed = json.loads(primed)
        causes = build_causes(
            cast("dict[str, object]", primed) if isinstance(primed, dict) else {}, current_payload
        )

    await EmatagPrimeRequestRepository(db).insert_if_absent(
        ticker, date_start, date_end, profile_name
    )

    primed_info = None
    if batch is not None:
        primed_info = {
            "window": [str(batch["data_range_start"]), str(batch["data_range_end"])],
            "backfilled_at": cast(datetime, batch["backfilled_at"]).isoformat(),
        }

    raise HTTPException(
        status_code=409,
        detail={
            "error": "ematag_prime_stale",
            "status": status,
            "primed": primed_info,
            "causes": causes,
            "skill_hint": (
                f"python scripts/prime_ematag.py --ticker {ticker} "
                f"--start {date_start} --end {date_end}"
            ),
        },
    )


# === Run History Endpoints ===


@router.get("/runs/latest-for-date", summary="Latest Backtest Run for Date")
async def get_latest_backtest_for_date(
    date: str = Query(..., description="Date to check (YYYY-MM-DD)"),
    repos: Repositories = Depends(get_repositories),
):
    """Get the latest completed backtest run that includes a specific date.

    Returns {id, completed_at} or null if no backtest exists for the date.
    """
    try:
        parsed_date = dt_date.fromisoformat(date)
    except ValueError:
        raise HTTPException(
            status_code=422, detail=f"Invalid date format: {date}. Expected YYYY-MM-DD"
        )
    run = await repos.backtest_runs.get_latest_for_date(parsed_date)
    if not run:
        return None
    return {"id": str(run["id"]), "completed_at": run.get("completed_at")}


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
    run_id: str,
    lightweight: bool = Query(
        False,
        description="Skip large JSONB fields (data_availability)",
    ),
    repos: Repositories = Depends(get_repositories),
):
    """Details of a specific backtest run. Accepts full UUID or short prefix (8+ chars)."""
    try:
        full_id = UUID(run_id)
        run = await repos.backtest_runs.get_by_id(full_id, lightweight=lightweight)
    except ValueError:
        if len(run_id) < 8:
            raise HTTPException(
                status_code=400, detail="Run ID prefix must be at least 8 characters"
            )
        run = await repos.backtest_runs.get_by_id_prefix(run_id, lightweight=lightweight)

    if not run:
        raise HTTPException(status_code=404, detail=f"Run {run_id} not found")
    return run


@router.get("/runs/{run_id}/details", summary="Backtest Run Details")
async def get_backtest_run_details(
    run_id: UUID,
    repos: Repositories = Depends(get_repositories),
):
    """Fetch heavy fields (data_availability) for a backtest run."""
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
        buffer, filename, anomaly_count = await generate_backtest_export(run_id, db)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))

    resp_headers: dict[str, str] = {
        "Content-Disposition": f'attachment; filename="{filename}"',
    }
    if anomaly_count > 0:
        resp_headers["X-Anomaly-Count"] = str(anomaly_count)
        resp_headers["Access-Control-Expose-Headers"] = "X-Anomaly-Count"

    return StreamingResponse(
        buffer,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers=resp_headers,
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

    profile = await repos.trading_profiles.get_by_name(profile_name)
    if not profile:
        raise HTTPException(status_code=404, detail=f"Profile '{profile_name}' not found")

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
