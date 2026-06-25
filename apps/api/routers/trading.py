"""
Trading Router

Handles trade CRUD operations, pending orders, and trade parameter updates.
"""

import asyncio
import os
from dataclasses import dataclass
from datetime import date, datetime, tzinfo
from decimal import Decimal
from typing import Optional, cast
from uuid import UUID

import pytz

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse

from domain.types import (
    BacktestRunRow,
    StopLossSettingsDict,
    TargetDict,
    TradeRow,
    TradeRowWithContext,
)
from repositories import Repositories
from schemas.responses import (
    ApproveTradeRequest,
    ApproveTradeResponse,
    CancelTradeResponse,
    CloseAllResponse,
    ClosedTradesResponse,
    ManualTradeOpenedResponse,
    MarketDateCheckResponse,
    MarketStatusResponse,
    OpenTradesResponse,
    OrderCapacityResponse,
    PendingTradeResponse,
    PendingTradesResponse,
    SourcePerformanceItem,
    TagAnalysisItem,
    TimeOfDayAnalysisItem,
    TradeClosedResponse,
    TradeExecutionsResponse,
    TradeLogsResponse,
    TradeStatsResponse,
    TradeSummaryItem,
    TradeUpdateResponse,
)
from schemas.trading import (
    ManualTradeRequest,
    PendingTradeUpdate,
    PriceProfitTargetUpdate,
    PriceStopLossUpdate,
)
from schemas.trading_profiles import ManagementSettings
from events import (
    TradePendingEvent,
    TradeSettingsChangedEvent,
    get_event_bus,
)
from utils.instruments import (
    compute_open_trade_pnl,
    derive_pnl_pct,
    get_contract_multiplier,
    get_market_status,
    get_trade_pnl_dollars,
    is_market_open,
    is_trading_day,
    normalize_ticker,
)
from utils.dependencies import (
    get_db,
    get_price_cache,
    get_repositories,
    get_trading_engine,
)
from utils.exceptions import (
    InvalidTradeOperationError,
    QuoteNotAvailableError,
    ServiceUnavailableError,
    TradeNotFoundError,
    ValidationError,
)
from utils.logger import log_debug, log_error, log_info, log_warning
from brokers.ibkr.client import SUPPORTED_TICKERS
from services.prices import get_ticker_price
from services.trading._placeholder_tp import (
    pad_targets_with_placeholders,
    target_abs_price,
    to_manual_target,
)
from services.trading.trade_logger import TradeLogger
from utils.time import now_pt
from utils.transformers import transform_pending_trade
from utils.validation import parse_uuid

router = APIRouter(prefix="/trades", tags=["Trades"])

# Pending-edit cancel-and-recreate flow waits for the broker cancel to
# propagate to ibkr_orders.status before reset_pending_for_resubmit
# runs (whose DELETE guard requires no non-terminal references to the
# bracket's orderIds). Without this wait, the DELETE skips, the bracket
# stays, and the subsequent submit_bracket hits UNIQUE(trade_id, tp_rank).
# Empirically observed on trade c7b5f864 (2026-05-15) — IBKR sometimes
# takes ~90s to push the Cancelled status; typical is sub-second.
_CANCEL_PROPAGATION_TIMEOUT_S = 10.0
_CANCEL_PROPAGATION_POLL_INTERVAL_S = 0.25


def is_marketable_limit(direction: str, limit_price: float, current_price: Optional[float]) -> bool:
    """A limit that crosses the market fills immediately — not actually waiting
    for a better price. Returns False when current_price is unknown (fail open)."""
    if current_price is None:
        return False
    if direction == "long":
        return limit_price >= current_price
    if direction == "short":
        return limit_price <= current_price
    return False


def _parse_date(date_str: str) -> date:
    """Parse YYYY-MM-DD string or raise ValidationError."""
    try:
        return datetime.strptime(date_str, "%Y-%m-%d").date()
    except ValueError:
        raise ValidationError(
            "Invalid date format. Use YYYY-MM-DD",
            code="INVALID_DATE_FORMAT",
            details={"field": "date", "value": date_str},
        )


def _bracket_modify_http_error(
    error: Optional[str], trade_uuid: UUID, action: str
) -> HTTPException:
    """Map a BracketController.request_modify failure to an HTTPException.

    Distinguishes state-rejection (nothing was sent to IBKR) from actual
    broker rejection so the operator can tell why the change didn't take.
    A blanket 502 with "Broker rejected" used to fire on every failure
    mode here; an operator's first guess from "Broker rejected" was that
    IBKR said no, when in reality the call hadn't even reached IBKR
    (2026-05-19).
    """
    err = (error or "unknown failure").strip()
    el = err.lower()

    if (
        "no live brackets" in el
        or "cannot modify in trade status" in el
        or "no order ids to modify" in el
        or "trade not found" in el
    ):
        return HTTPException(
            status_code=409,
            detail=(
                f"Cannot {action} for trade {trade_uuid}: {err}. "
                "The bracket isn't in a modifiable state at IBKR — "
                "check open orders / trade status."
            ),
        )

    if "timeout" in el:
        return HTTPException(
            status_code=504,
            detail=(
                f"IBKR did not respond in time while attempting to {action} "
                f"for trade {trade_uuid}: {err}"
            ),
        )

    if "modifies failed" in el:
        return HTTPException(
            status_code=502,
            detail=(
                f"Broker rejected {action} for trade {trade_uuid}: {err}. "
                "Trade is in DEGRADED state — emergency stop only. "
                "Check trade logs and broker positions before retrying."
            ),
        )

    return HTTPException(
        status_code=502,
        detail=f"{action} failed for trade {trade_uuid}: {err}",
    )


@router.get(
    "/market-status",
    response_model=MarketStatusResponse | MarketDateCheckResponse,
    summary="Check Market Status",
)
async def check_market_status(
    ticker: str = Query(..., description="Ticker symbol (e.g., MES, MNQ)"),
    date: Optional[str] = Query(default=None, description="Date in YYYY-MM-DD format"),
    db=Depends(get_db),
) -> MarketStatusResponse | MarketDateCheckResponse:
    """
    Get market status - either current status or for a specific date.

    This is the SINGLE SOURCE OF TRUTH for market open/closed status.
    Frontend should use this instead of local isMarketOpen() functions.
    """
    if date is None:
        # Return current market status
        status = get_market_status(ticker)
        return MarketStatusResponse(**status)

    # Check specific date
    from datetime import datetime as dt

    try:
        check_date = dt.strptime(date, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid date format. Use YYYY-MM-DD.")

    is_tday, reason = is_trading_day(check_date, ticker)
    return MarketDateCheckResponse(is_closed=not is_tday, is_trading_day=is_tday, reason=reason)


async def compute_order_capacity(
    ticker: str, mgmt: ManagementSettings, repos: Repositories
) -> OrderCapacityResponse:
    """Effective margin headroom for a manual order RIGHT NOW.

    The ONE place the RTH-vs-overnight cap selection and the account-level
    open-contract count live. Both the order-placement margin gate
    (`open_manual_trade`) and the read-only `/order-capacity` endpoint call
    this, so the dialog's pre-fill default can never drift from what the
    server actually enforces.
    """
    in_rth = is_market_open(ticker, allow_extended_hours=False)
    cap = mgmt.max_open_contracts_rth
    window = "RTH"
    if not in_rth and mgmt.max_open_contracts_overnight is not None:
        cap = mgmt.max_open_contracts_overnight
        window = "overnight"
    # Account-level: an open MNQ position consumes the same slot budget as MES.
    open_trades = await repos.trades.get_all_open_trades()
    open_count = sum(t.get("remaining_quantity", t.get("initial_quantity", 1)) for t in open_trades)
    return OrderCapacityResponse(
        in_rth=in_rth,
        cap=cap,
        margin_window=window,
        open_contracts=open_count,
        available=max(0, cap - open_count),
    )


@router.get(
    "/order-capacity",
    response_model=OrderCapacityResponse,
    summary="Effective margin headroom for a manual order",
)
async def get_order_capacity(
    ticker: str = Query(..., description="Ticker symbol (e.g., MES, MNQ)"),
    repos: Repositories = Depends(get_repositories),
) -> OrderCapacityResponse:
    """Contracts the active profile allows for a new manual order right now:
    the session (RTH/overnight) cap minus contracts already open. The manual
    Open Position dialog reads `available` to pre-fill its quantity; the value
    is shared with the placement-time margin gate so the two never disagree."""
    from services.profile_config import get_profile_config_service

    pcs = get_profile_config_service()
    if pcs is None:
        raise HTTPException(status_code=503, detail="Profile config service unavailable")
    mgmt = await pcs.get_management_settings()
    return await compute_order_capacity(normalize_ticker(ticker), mgmt, repos)


async def get_trade_or_error(
    repos: Repositories,
    trade_uuid: UUID,
    required_status: Optional[str | tuple[str, ...]] = None,
) -> TradeRow:
    """
    Fetch a trade by UUID with optional status validation.
    Raises TradeNotFoundError if not found.
    Raises InvalidTradeOperationError if status doesn't match.

    ``required_status`` may be a single status string or a tuple of allowed
    statuses (e.g. ``("pending", "pending_approval")`` for routes that
    operate on both unsubmitted and approved-but-unfilled trades).
    """
    trade = await repos.trades.get_trade_by_id(trade_uuid)

    if not trade:
        raise TradeNotFoundError(str(trade_uuid))

    if required_status is not None:
        allowed = (required_status,) if isinstance(required_status, str) else required_status
        if trade["status"] not in allowed:
            expected = "/".join(allowed)
            raise InvalidTradeOperationError(
                message=f"Trade is {trade['status']}, expected {expected}",
                operation=f"require_{expected}",
            )

    return trade


@dataclass
class CategorizedTrades:
    backtest_run_id: UUID | None
    latest_run: BacktestRunRow | None
    closed_trades: list[TradeRowWithContext]
    carried_over_raw: list[TradeRowWithContext]
    carried_in_from_prior: list[TradeRowWithContext]
    day_start: datetime
    day_end: datetime


async def _get_scoped_open_trades(
    repos: Repositories,
    tz: tzinfo,
    exclude_backtest: bool,
) -> list[TradeRowWithContext]:
    """Resolve open trades using the same backtest-scoping logic as the Dashboard."""
    if exclude_backtest:
        return await repos.trades.get_non_backtest_trades(["open"])
    from utils.time import today_pt

    today = today_pt()
    latest_run = await repos.backtest_runs.get_latest_for_date(today)
    if latest_run:
        return await repos.trades.get_trades_by_run(["open"], latest_run["id"])
    return await repos.trades.get_non_backtest_trades(["open"])


async def _fetch_categorized_trades(
    repos: Repositories,
    target_date: date,
    tz: tzinfo,
    exclude_backtest: bool,
    backtest_run_id: UUID | None = None,
) -> CategorizedTrades:
    """Fetch and categorize trades for a date with backtest toggle logic.

    Shared by /trades/stats and /trades/closed to ensure consistent behavior.
    Single code path: backtest_run_id is either a UUID or None — both
    get_trades() and get_carried_over_trades() handle both cases.

    If backtest_run_id is provided, use it directly (pinned run from frontend).
    Otherwise, resolve the latest run for the date.
    """
    if backtest_run_id and not exclude_backtest:
        # Pinned run: validate it exists
        latest_run = await repos.backtest_runs.get_by_id(backtest_run_id)
        if not latest_run:
            latest_run = await repos.backtest_runs.get_latest_for_date(target_date)
            backtest_run_id = latest_run["id"] if latest_run else None
    else:
        latest_run = await repos.backtest_runs.get_latest_for_date(target_date)
        backtest_run_id = latest_run["id"] if latest_run and not exclude_backtest else None

    from utils.time import session_range_utc

    day_start, day_end = session_range_utc(target_date)

    closed_trades = await repos.trades.get_trades(
        ["closed"],
        backtest_run_id=backtest_run_id,
        day_start=day_start,
        day_end=day_end,
        date_field="closed_at",
    )
    carried_over_raw = await repos.trades.get_carried_over_trades(
        day_start,
        day_end,
        backtest_run_id=backtest_run_id,
    )
    carried_in_from_prior = await repos.trades.get_open_trades_carried_in(
        day_start,
        backtest_run_id=backtest_run_id,
    )

    return CategorizedTrades(
        backtest_run_id=backtest_run_id,
        latest_run=latest_run,
        closed_trades=closed_trades,
        carried_over_raw=carried_over_raw,
        carried_in_from_prior=carried_in_from_prior,
        day_start=day_start,
        day_end=day_end,
    )


def _split_carried_trades(
    carried_over_raw: list[TradeRowWithContext],
    carried_in_from_prior: list[TradeRowWithContext],
) -> tuple[list[TradeRowWithContext], list[TradeRowWithContext], list[TradeRowWithContext]]:
    """Split carried trades into closed vs still-open.

    Returns (closed_carried_over, still_open_from_today, still_open_from_prior).

    Closed carried-in trades are dropped — they already appear in closed_trades
    (matched by closed_at within the date range).
    """
    closed_carried_over = []
    still_open_from_today = []
    for trade in carried_over_raw:
        if trade.get("status") != "closed":
            still_open_from_today.append(trade)
        else:
            closed_carried_over.append(trade)

    still_open_from_prior = [t for t in carried_in_from_prior if t.get("status") != "closed"]

    return closed_carried_over, still_open_from_today, still_open_from_prior


async def _compute_unrealized_pnl(
    repos: Repositories,
    open_trades: list[TradeRowWithContext],
    target_date: date,
) -> tuple[dict[str, float], float, float]:
    """Compute unrealized P&L for open trades using last price of the trading day.

    Shared by /trades/stats (totals) and /trades/closed (per-trade enrichment).

    Returns (last_prices_by_ticker, total_unrealized_points, total_unrealized_dollars).
    """
    last_prices: dict[str, float] = {}
    if not open_trades:
        return last_prices, 0.0, 0.0

    tickers = {t.get("ticker", "") for t in open_trades if t.get("ticker")}
    for ticker in tickers:
        price = await repos.prices.get_last_price_for_date(ticker, target_date)
        if price is not None:
            last_prices[ticker] = price

    total_pts = 0.0
    total_dollars = 0.0

    for trade in open_trades:
        ticker = trade.get("ticker", "")
        closing_price = last_prices.get(ticker)
        if closing_price is None:
            continue

        entry_price = float(trade.get("entry_price", 0))
        if not entry_price:
            continue

        direction = trade.get("direction", "")
        remaining_qty = trade.get("remaining_quantity") or trade.get("initial_quantity", 1)
        multiplier = get_contract_multiplier(ticker) if ticker else 1

        if direction == "long":
            pts = closing_price - entry_price
        else:
            pts = entry_price - closing_price

        total_pts += pts
        total_dollars += pts * multiplier * remaining_qty

    return last_prices, total_pts, total_dollars


@router.get("/stats", response_model=TradeStatsResponse, summary="Trade Stats")
async def get_trade_stats(
    date: Optional[str] = Query(
        default=None,
        description="Date in YYYY-MM-DD format. Defaults to today.",
    ),
    exclude_backtest: bool = Query(
        default=False,
        description="When true, show only non-backtest trades. When false, show latest backtest run's trades if one exists.",
    ),
    backtest_run_id: Optional[str] = Query(
        default=None,
        description="Specific backtest run ID. When provided, overrides latest-run resolution.",
    ),
    repos: Repositories = Depends(get_repositories),
    engine=Depends(get_trading_engine),
) -> TradeStatsResponse:
    """
    Comprehensive trade statistics for a date.

    This is the SINGLE SOURCE OF TRUTH for trade statistics.
    Used by both Dashboard and Backtester for on-demand stats.

    Either/or toggle: shows EITHER the latest backtest run's trades OR
    non-backtest trades. Never mixed.

    For today: includes open_count for live positions.
    For historical dates: only closed trade stats (no open positions).

    Returns:
        Full statistics including wins, losses, P&L, exit breakdown,
        tag analysis, and time-of-day analysis.
    """
    from utils.stats import (
        compute_full_trade_stats,
        compute_max_drawdown,
    )

    from utils.time import now_pt, trading_date_for

    target_date = _parse_date(date) if date else trading_date_for(now_pt())

    parsed_run_id = parse_uuid(backtest_run_id) if backtest_run_id else None
    ctx = await _fetch_categorized_trades(
        repos, target_date, engine.tz, exclude_backtest, backtest_run_id=parsed_run_id
    )
    closed_carried_over, still_open_from_today, still_open_from_prior = _split_carried_trades(
        ctx.carried_over_raw, ctx.carried_in_from_prior
    )

    closed_trades = ctx.closed_trades
    latest_run = ctx.latest_run

    trade_ids = [t["id"] for t in closed_trades]
    exits_by_trade = await repos.trades.get_exits_for_trades(trade_ids)

    # Compute full stats using shared function
    stats = compute_full_trade_stats(closed_trades, exits_by_trade, display_tz=engine.tz)

    all_open = still_open_from_today + still_open_from_prior
    open_count = len(all_open)

    # Compute unrealized P&L from still-open trades (separate from realized)
    _, unrealized_pts, unrealized_dollars = await _compute_unrealized_pnl(
        repos, all_open, target_date
    )

    if ctx.backtest_run_id is not None:
        alert_stats = await repos.alerts.get_qualification_stats_for_run(
            ctx.backtest_run_id, day_start=ctx.day_start, day_end=ctx.day_end
        )
    else:
        alert_stats = await repos.alerts.get_qualification_stats_for_day(
            day_start=ctx.day_start, day_end=ctx.day_end
        )

    dollar_per_point: float | None = None
    if closed_trades:
        first = closed_trades[0]
        ticker = first.get("ticker", "")
        qty = first.get("initial_quantity", 1)
        multiplier = get_contract_multiplier(ticker) if ticker else 0
        if multiplier and qty:
            dollar_per_point = float(multiplier * qty)

    drawdown = compute_max_drawdown(closed_trades, exits_by_trade, dollar_per_point)

    trade_summaries = [
        TradeSummaryItem(
            alert_source=t.get("alert_source") or ("Manual" if t.get("manual") else "Unknown"),
            opened_at=t["opened_at"].isoformat()
            if hasattr(t["opened_at"], "isoformat")
            else str(t["opened_at"]),
            pnl_dollars=get_trade_pnl_dollars(t),
            pnl_points=float(t.get("pnl_points") or 0),
        )
        for t in closed_trades
    ]

    return TradeStatsResponse(
        date=target_date.isoformat(),
        backtest_run_id=str(latest_run["id"]) if latest_run else None,
        total_trades=stats["total_trades"] + len(closed_carried_over),
        wins=stats["wins"],
        losses=stats["losses"],
        open_count=open_count,
        carried_over_count=len(closed_carried_over),
        alerts_total=alert_stats["alerts_total"],
        alerts_traded=alert_stats["alerts_traded"],
        alerts_skipped=alert_stats["alerts_skipped"],
        win_rate=stats["win_rate"],
        total_pnl_dollars=stats["total_pnl_dollars"],
        total_points=stats["total_points"],
        unrealized_pnl_dollars=unrealized_dollars,
        unrealized_points=unrealized_pts,
        avg_win_dollars=stats["avg_win_dollars"],
        avg_loss_dollars=stats["avg_loss_dollars"],
        profit_factor=stats["profit_factor"],
        exit_breakdown=stats["exit_breakdown"],
        source_breakdown=stats["source_breakdown"],
        source_performance={
            k: SourcePerformanceItem(**v) for k, v in stats["source_performance"].items()
        },
        tag_analysis={k: TagAnalysisItem(**v) for k, v in stats["tag_analysis"].items()},
        time_of_day_analysis={
            k: TimeOfDayAnalysisItem(**v) for k, v in stats["time_of_day_analysis"].items()
        },
        trade_summaries=trade_summaries,
        max_drawdown=float(drawdown["max_drawdown"] or 0),
        max_drawdown_points=float(v)
        if (v := drawdown.get("max_drawdown_points")) is not None
        else None,
    )


@router.get("/price/{ticker}", summary="Get Current Price for Ticker")
async def get_current_price(
    ticker: str,
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
) -> dict[str, object]:
    """Return the current price for a ticker from IBKR or the prices table."""
    price = (
        await engine.price_provider.get_price(ticker) if engine.price_provider else None
    ) or await get_ticker_price(db, ticker)
    if price is None:
        raise QuoteNotAvailableError(f"No price available for {ticker}")
    return {"ticker": ticker, "price": price}


async def _derive_bracket_states(engine, brackets) -> dict[UUID, str] | None:
    """Resolve per-bracket lifecycle state for the trade-card badge.

    Returns {bracket_id: state} from BracketStateDerivation, or None when no
    broker engine is wired (backtest / local dev) — the card then falls back
    to 'pending'. Brackets are few per trade (one per TP slot), so the
    per-bracket derive is cheap on the dashboard read path.
    """
    if engine.bracket is None or not brackets:
        return None
    return {b["id"]: await engine.bracket.derive_state_for_bracket(b) for b in brackets}


@router.get("/open", response_model=OpenTradesResponse, summary="List Open Trades")
async def get_open_trades(
    exclude_backtest: bool = Query(
        default=False,
        description="When true, show only non-backtest open trades. When false, show latest backtest run's open trades if one exists.",
    ),
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
    repos: Repositories = Depends(get_repositories),
) -> OpenTradesResponse:
    """
    Open trades with current P&L.

    Returns today's open trades with calculated P&L based on current prices.
    Prices are delivered via WebSocket - not included in this response.
    Includes partial exit data (remaining quantity, realized P&L) when applicable.
    """
    from utils.transformers import (
        transform_base_trade_fields,
        transform_brackets,
        transform_partial_exit_fields,
        transform_target_fields,
    )

    trades = await _get_scoped_open_trades(repos, engine.tz, exclude_backtest)

    trade_ids = [trade["id"] for trade in trades]
    exits_by_trade = await repos.trades.get_exits_for_trades(trade_ids)
    brackets_by_trade = await repos.trades.get_brackets_for_trades(trade_ids)

    result_trades = []
    total_pnl_pct = 0.0
    total_pnl_dollars = 0.0

    for trade in trades:
        entry_price = float(trade["entry_price"])
        ticker = trade.get("ticker")
        if not ticker:
            raise ValueError(f"Trade {trade['id']} missing required 'ticker' field")

        ticker_current_price = (
            (await engine.price_provider.get_price(ticker) if engine.price_provider else None)
            or await get_ticker_price(db, ticker)
            or entry_price
        )

        remaining_qty = trade.get("remaining_quantity") or trade.get("initial_quantity", 1)
        partial_exits = exits_by_trade.get(trade["id"], [])

        pnl = compute_open_trade_pnl(
            entry_price=entry_price,
            current_price=ticker_current_price,
            direction=trade.get("direction", "long"),
            ticker=ticker,
            remaining_qty=remaining_qty,
            partial_exits=partial_exits,
            peak_pnl_pts=float(trade.get("peak_pnl_pts", 0) or 0),
            max_drawdown_pts=float(trade.get("max_drawdown_pts", 0) or 0),
        )

        total_pnl_pct += pnl.pnl_pct
        total_pnl_dollars += pnl.total_dollars

        position = transform_base_trade_fields(trade)
        position["price_updated_at"] = datetime.now(pytz.UTC).isoformat()
        position["current_price"] = round(ticker_current_price, 2)
        position["points"] = round(pnl.price_diff, 2)
        position["pnl_pct"] = round(pnl.pnl_pct)
        position["pnl_dollars"] = round(pnl.total_dollars, 2)
        position["peak_pnl_pts"] = round(pnl.peak_pnl_pts, 2)
        position["peak_pnl_dollars"] = round(pnl.peak_pnl_dollars, 2)
        position["max_drawdown_pts"] = round(pnl.max_drawdown_pts, 2)
        position["max_drawdown_dollars"] = round(pnl.max_drawdown_dollars, 2)
        position.update(transform_target_fields(trade))

        position.update(transform_partial_exit_fields(trade, partial_exits))

        bracket_rows = brackets_by_trade.get(trade["id"], [])
        position["brackets"] = transform_brackets(
            bracket_rows, await _derive_bracket_states(engine, bracket_rows)
        )

        result_trades.append(position)

    return OpenTradesResponse(
        trades=result_trades,
        count=len(result_trades),
        total_pnl_pct=round(total_pnl_pct, 2),
        total_pnl_dollars=round(total_pnl_dollars, 2),
    )


@router.get("/closed", response_model=ClosedTradesResponse, summary="List Closed Trades")
async def get_closed_trades(
    date: Optional[str] = Query(
        default=None,
        description="Date in YYYY-MM-DD format. Defaults to today.",
    ),
    exclude_backtest: bool = Query(
        default=False,
        description="When true, show only non-backtest trades. When false, show latest backtest run's trades if one exists.",
    ),
    backtest_run_id: Optional[str] = Query(
        default=None,
        description="Specific backtest run ID. When provided, overrides latest-run resolution.",
    ),
    engine=Depends(get_trading_engine),
    repos: Repositories = Depends(get_repositories),
) -> ClosedTradesResponse:
    """
    Closed trades for a date.

    Either/or toggle: shows EITHER the latest backtest run's trades OR
    non-backtest trades. Never mixed.
    Includes partial exit breakdown when applicable.
    """
    from utils.transformers import (
        transform_base_trade_fields,
        transform_brackets,
        transform_closed_position,
        transform_partial_exit,
        transform_partial_exit_fields,
        transform_target_fields,
    )

    from utils.time import now_pt, trading_date_for

    target_date = _parse_date(date) if date else trading_date_for(now_pt())

    parsed_run_id = parse_uuid(backtest_run_id) if backtest_run_id else None
    ctx = await _fetch_categorized_trades(
        repos, target_date, engine.tz, exclude_backtest, backtest_run_id=parsed_run_id
    )
    closed_carried_over, still_open_from_today, still_open_from_prior = _split_carried_trades(
        ctx.carried_over_raw, ctx.carried_in_from_prior
    )

    closed_trades = ctx.closed_trades

    # Adjust non-backtest trade prices to TV frame for display alignment.
    # Backtest trades are already in TV frame (backtester adjusts at simulation time).
    # Live/paper trades have native contract prices that may need offset.
    from services.price_fetch_service import get_price_fetch_service

    pfs = get_price_fetch_service()
    _offset_cache: dict[str, float] = {}

    async def _get_offset(ticker: str) -> float:
        if ticker not in _offset_cache:
            _offset_cache[ticker] = await pfs.get_price_offset(ticker, target_date) if pfs else 0.0
        return _offset_cache[ticker]

    all_trade_lists = [closed_trades, ctx.carried_over_raw, ctx.carried_in_from_prior]
    for trade_list in all_trade_lists:
        for trade in trade_list:
            if trade.get("backtest_run_id"):
                continue  # Already in TV frame
            ticker = trade.get("ticker", "")
            offset = await _get_offset(ticker) if ticker else 0.0
            if not offset:
                continue
            ep = trade.get("entry_price")
            if ep is not None:
                trade["entry_price"] = Decimal(str(float(ep) + offset))
            xp = trade.get("exit_price")
            if xp is not None:
                trade["exit_price"] = Decimal(str(float(xp) + offset))

    trade_ids = [trade["id"] for trade in closed_trades]
    carried_ids = [t["id"] for t in ctx.carried_over_raw]
    carried_in_ids = [t["id"] for t in ctx.carried_in_from_prior]
    all_ids = trade_ids + carried_ids + carried_in_ids
    exits_by_trade = await repos.trades.get_exits_for_trades(all_ids)
    brackets_by_trade = await repos.trades.get_brackets_for_trades(all_ids)

    # Adjust exit prices for non-backtest trades (same offset as entry)
    for trade_list in all_trade_lists:
        for trade in trade_list:
            if trade.get("backtest_run_id"):
                continue
            ticker = trade.get("ticker", "")
            offset = _offset_cache.get(ticker, 0.0)
            if not offset:
                continue
            for exit_row in exits_by_trade.get(trade["id"], []):
                xp = exit_row.get("exit_price")
                if xp is not None:
                    exit_row["exit_price"] = Decimal(str(float(xp) + offset))

    def _build_closed_result(trade: TradeRowWithContext) -> dict[str, object]:
        exits = exits_by_trade.get(trade["id"], [])
        result = transform_closed_position(trade, exits)
        if exits:
            result["initial_quantity"] = trade.get("initial_quantity", 1)
            ticker = trade.get("ticker", "")
            mult = get_contract_multiplier(ticker) if ticker else 1
            result["exits"] = [transform_partial_exit(e, mult) for e in exits]
        result["brackets"] = transform_brackets(brackets_by_trade.get(trade["id"], []))
        return result

    # Session end for this trading date (15:00 PT) — used for CO badge.
    # CO = trade spans into a different trading session, not "held through
    # cash close at 13:00 PT". A trade opened and closed entirely within the
    # same session (even after the 13:00 PT RTH close) is NOT carried over.
    from utils.time import session_range_utc

    _, session_end_pt = session_range_utc(target_date)

    def _is_carried_over(trade: TradeRowWithContext) -> bool:
        """CO = trade was still open at session end (15:00 PT on trading date)."""
        opened_at = trade.get("opened_at")
        closed_at = trade.get("closed_at")
        if opened_at is None or opened_at >= session_end_pt:
            return False
        return closed_at is None or closed_at > session_end_pt

    trades = []
    for trade in closed_trades:
        result = _build_closed_result(trade)
        result["is_carried_over"] = _is_carried_over(trade)
        trades.append(result)

    # Transform carried-over trades (opened this date, closed on a later date)
    carried_over = []
    for trade in closed_carried_over:
        result = _build_closed_result(trade)
        result["is_carried_over"] = _is_carried_over(trade)
        carried_over.append(result)

    # Combine: trades opened today that are still open + trades carried in from prior days
    all_open = still_open_from_today + still_open_from_prior

    last_prices: dict[str, float] = {}
    if all_open:
        open_tickers = {trade.get("ticker", "") for trade in all_open if trade.get("ticker")}
        for t in open_tickers:
            last_price = await repos.prices.get_last_price_for_date(t, target_date)
            if last_price is not None:
                last_prices[t] = last_price

    open_positions = []
    for trade in all_open:
        position = transform_base_trade_fields(trade)
        position.update(transform_target_fields(trade))
        partial_exits = exits_by_trade.get(trade["id"], [])
        position.update(transform_partial_exit_fields(trade, partial_exits))
        bracket_rows = brackets_by_trade.get(trade["id"], [])
        position["brackets"] = transform_brackets(
            bracket_rows, await _derive_bracket_states(engine, bracket_rows)
        )

        ticker = trade.get("ticker", "")
        multiplier = get_contract_multiplier(ticker) if ticker else 1
        rem = trade.get("remaining_quantity")
        remaining_qty = rem if rem is not None else trade.get("initial_quantity", 1)
        entry_price = float(trade.get("entry_price", 0))
        direction = trade.get("direction", "")

        closing_price = last_prices.get(ticker)
        if closing_price is not None and entry_price:
            if direction == "long":
                pts = closing_price - entry_price
            else:
                pts = entry_price - closing_price
            position["points"] = round(pts, 2)
            position["pnl_dollars"] = round(pts * multiplier * remaining_qty, 2)
            position["pnl_pct"] = None
            position["current_price"] = closing_price
        else:
            position["points"] = None
            position["pnl_pct"] = None
            position["pnl_dollars"] = None

        peak_pts = float(trade.get("peak_pnl_pts", 0) or 0)
        dd_pts = float(trade.get("max_drawdown_pts", 0) or 0)
        position["peak_pnl_pts"] = round(peak_pts, 2)
        position["peak_pnl_dollars"] = round(peak_pts * multiplier * remaining_qty, 2)
        position["max_drawdown_pts"] = round(dd_pts, 2)
        position["max_drawdown_dollars"] = round(dd_pts * multiplier * remaining_qty, 2)

        open_positions.append(position)

    stuck_closing = []
    if exclude_backtest:
        stuck_closing_raw = await repos.trades.get_stuck_closing_trades(older_than_seconds=60)
        stuck_ids = [t["id"] for t in stuck_closing_raw]
        stuck_brackets = await repos.trades.get_brackets_for_trades(stuck_ids) if stuck_ids else {}
        for trade in stuck_closing_raw:
            position = transform_base_trade_fields(trade)
            position.update(transform_target_fields(trade))
            partial_exits = exits_by_trade.get(trade["id"], [])
            position.update(transform_partial_exit_fields(trade, partial_exits))
            bracket_rows = stuck_brackets.get(trade["id"], [])
            position["brackets"] = transform_brackets(
                bracket_rows, await _derive_bracket_states(engine, bracket_rows)
            )
            # Add P&L fields so PositionCard can render without crashing
            peak_pts = float(trade.get("peak_pnl_pts", 0) or 0)
            dd_pts = float(trade.get("max_drawdown_pts", 0) or 0)
            ticker = trade.get("ticker", "")
            multiplier = get_contract_multiplier(ticker) if ticker else 1
            rem = trade.get("remaining_quantity")
            remaining_qty = rem if rem is not None else trade.get("initial_quantity", 1)
            position["peak_pnl_pts"] = round(peak_pts, 2)
            position["peak_pnl_dollars"] = round(peak_pts * multiplier * remaining_qty, 2)
            position["max_drawdown_pts"] = round(dd_pts, 2)
            position["max_drawdown_dollars"] = round(dd_pts * multiplier * remaining_qty, 2)
            position["points"] = None
            position["pnl_pct"] = None
            position["pnl_dollars"] = None
            stuck_closing.append(position)

    return ClosedTradesResponse(
        trades=trades,
        count=len(trades),
        carried_over=carried_over,
        open_positions=open_positions,
        stuck_closing=stuck_closing,
    )


@router.get("/pending", response_model=PendingTradesResponse, summary="List Pending Trades")
async def get_pending_trades(
    repos: Repositories = Depends(get_repositories),
    engine=Depends(get_trading_engine),
) -> PendingTradesResponse:
    """Pending limit orders for today."""
    from utils.time import session_range_utc, trading_date_for, now_pt
    from utils.transformers import transform_brackets

    today_start, _ = session_range_utc(trading_date_for(now_pt()))
    pending_raw = await repos.trades.get_pending_trades(today_start)
    pending_ids = [p["id"] for p in pending_raw]
    brackets_by_trade = await repos.trades.get_brackets_for_trades(pending_ids)
    pending = []
    for p in pending_raw:
        item = transform_pending_trade(p)
        bracket_rows = brackets_by_trade.get(p["id"], [])
        item["brackets"] = transform_brackets(
            bracket_rows, await _derive_bracket_states(engine, bracket_rows)
        )
        pending.append(item)
    return PendingTradesResponse(pending_trades=pending, count=len(pending))


@router.post("/{trade_id}/cancel", response_model=CancelTradeResponse)
async def cancel_pending_trade(
    trade_id: str,
    repos: Repositories = Depends(get_repositories),
    engine=Depends(get_trading_engine),
) -> CancelTradeResponse:
    """Cancel a pending limit order.

    If the LMT is queued at the broker (entry_order_id set), the broker parent
    is cancelled first; only on broker confirmation does the row's status flip
    to 'cancelled'. If the broker cancel fails, the row is left untouched and
    the error surfaced — the reconciler will reattempt on the next sweep.
    """
    trade_uuid = parse_uuid(trade_id, "trade_id")
    trade = await get_trade_or_error(
        repos, trade_uuid, required_status=("pending", "pending_approval")
    )

    if engine.bracket is not None and await repos.trades.trade_has_brackets(trade_uuid):
        ok = await engine.bracket.request_close(trade, exit_reason="operator_cancel_pending")
        if not ok:
            raise HTTPException(
                status_code=502,
                detail=(
                    f"Broker rejected cancel for trade {trade_uuid}. "
                    "Pending order remains live at IBKR; reconciler will retry."
                ),
            )

    await repos.trades.cancel_trade(trade_uuid)

    entry_legs = await repos.keryx_orders.get_for_trade(trade_uuid)
    intended_price = next(
        (leg.get("intended_price") for leg in entry_legs if leg.get("order_role") == "entry"),
        None,
    )
    log_info(
        f"Cancelled pending {trade['direction']} order at "
        f"${float(intended_price) if intended_price else 0:.2f}"
    )
    return CancelTradeResponse(status="ok", message="Pending order cancelled")


@router.post(
    "/{trade_id}/approve",
    response_model=ApproveTradeResponse,
    summary="Approve Pending-Approval Trade",
)
async def approve_pending_approval_trade(
    trade_id: str,
    body: ApproveTradeRequest = ApproveTradeRequest(),
    repos: Repositories = Depends(get_repositories),
    engine=Depends(get_trading_engine),
) -> ApproveTradeResponse:
    """Operator approval of a pending_approval trade.

    The trade was created in 'pending_approval' state by the
    approval-window gate (a qualified alert fired inside the active
    profile's approval window). No IBKR order has been placed yet.

    On approval:
      1. (Optional) the operator can pass `limit_price` to override the
         proposed limit before submission.
      2. The trade status flips to 'pending'.
      3. The LMT bracket is submitted to IBKR. On broker failure, the
         status rolls back to 'pending_approval' so the operator can retry.
    """
    trade_uuid = parse_uuid(trade_id, "trade_id")
    # Validate state up front so we surface 4xx instead of 500.
    await get_trade_or_error(repos, trade_uuid, required_status="pending_approval")

    try:
        refreshed = await engine.approve_pending_approval_trade(
            trade_uuid, limit_price_override=body.limit_price
        )
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except RuntimeError as e:
        # Broker rejected — _submit_limit_bracket_for_trade has already
        # rolled status back to pending_approval so the operator can retry.
        raise HTTPException(status_code=502, detail=str(e)) from e

    return ApproveTradeResponse(
        status="ok",
        trade_id=str(refreshed["id"]),
        limit_price=float(refreshed.get("limit_price") or refreshed.get("entry_price") or 0),
    )


@router.patch(
    "/{trade_id}/price-profit-target",
    response_model=TradeUpdateResponse,
    summary="Update Take Profit",
)
async def update_trade_price_profit_target(
    trade_id: str,
    body: PriceProfitTargetUpdate,
    repos: Repositories = Depends(get_repositories),
    engine=Depends(get_trading_engine),
) -> TradeUpdateResponse:
    """
    Update profit target prices on an open trade. Modify-in-place only.

    Every bracket has exactly 2 TP slots (structural invariant). This endpoint
    updates prices on those existing slots — it never cancels, replaces, or
    adds TP child orders. To "remove" a TP, submit fewer targets; the missing
    slots are filled with placeholder TPs at unreachable points.

    Body options:
    - {"price_profit_target": 6050.00} — single real target (slot 2 becomes placeholder).
    - {"targets": [{"points": 10, "quantity": 1, "level": "rvw_w"}]} — 0-2 real targets.

    Rejects more than 2 targets with 422 — "close and re-enter" to change structure.
    """
    trade_uuid = parse_uuid(trade_id, "trade_id")
    trade = await get_trade_or_error(repos, trade_uuid, required_status="open")

    entry_price = float(trade.get("entry_price") or 0)
    direction = trade.get("direction", "long")
    remaining_qty = int(trade.get("remaining_quantity") or trade.get("initial_quantity", 1))
    is_long = direction in ("long", "bullish")

    import json

    exit_settings_raw = trade.get("exit_settings")
    if exit_settings_raw:
        if isinstance(exit_settings_raw, str):
            try:
                exit_settings_raw = json.loads(exit_settings_raw)
            except json.JSONDecodeError:
                exit_settings_raw = {}
    if not isinstance(exit_settings_raw, dict):
        exit_settings_raw = {}

    existing_targets = cast(list[TargetDict], exit_settings_raw.get("targets", []))

    old_value: Optional[float] = None
    if isinstance(existing_targets, list) and existing_targets and entry_price:
        for et in existing_targets:
            if isinstance(et, dict) and et.get("origin") == "manual":
                pts = et.get("points", 0)
                first_pts = float(pts) if isinstance(pts, (int, float)) else 0.0
                old_value = entry_price + first_pts if is_long else entry_price - first_pts
                break

    user_real: list[TargetDict] = []
    if body.targets is not None:
        # level='placeholder' is a server-only sentinel for bracket padding.
        # If the client echoes one back (stale state), drop it before padding
        # to avoid duplicating the +1500 slot.
        non_zero = [t for t in body.targets if t.quantity > 0 and t.level != "placeholder"]
        if len(non_zero) > 2:
            raise HTTPException(
                status_code=422,
                detail=(
                    "A trade opens with 2 TPs; up to 2 targets can be set. "
                    "Close and re-enter to change the bracket structure."
                ),
            )
        for t in non_zero:
            user_real.append(to_manual_target(t.points, t.quantity, t.level))
        new_value = non_zero[0].points if non_zero else None
        new_value_display = f"{len(non_zero)} real target(s)"
    else:
        target_price = float(body.price_profit_target)  # type: ignore[arg-type]
        points = target_price - entry_price if is_long else entry_price - target_price
        user_real.append(to_manual_target(round(points, 2), remaining_qty, "custom"))
        new_value = target_price
        new_value_display = str(target_price)

    try:
        padded = pad_targets_with_placeholders(user_real, remaining_qty)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e

    # Preserve the qty=0 'remainder' slot if the user didn't replace it.
    # `targets[].order_id` is not an IBKR orderId pointer (those live on
    # keryx_orders), so there's nothing to carry across edits.
    existing_remainder = [
        t for t in existing_targets if isinstance(t, dict) and t.get("level") == "remainder"
    ]
    padded_real = [t for t in padded if t.get("level") != "remainder"]
    padded_remainder = [t for t in padded if t.get("level") == "remainder"]

    merged: list[TargetDict] = padded_real + (padded_remainder or existing_remainder)

    # Persist target list first; the BracketController issues an in-place
    # modify on each native bracket's TP child.
    updated = await repos.trades.update_trade_targets(trade_uuid, merged)

    if engine and engine.bracket is not None and await repos.trades.trade_has_brackets(trade_uuid):
        new_prices = [target_abs_price(t, entry_price, is_long) for t in padded_real]
        ok, err = await engine.bracket.request_modify(
            trade_uuid, new_tp_prices=new_prices, log_label="manual edit"
        )
        if not ok:
            log_warning(
                f"Trade {trade_uuid}: bracket modify failed for new TP prices {new_prices}: {err}"
            )
            raise _bracket_modify_http_error(err, trade_uuid, "update profit target")

    logger = TradeLogger(repos)
    await logger.log_target_edited(
        trade_id=trade_uuid,
        old_price=old_value,
        new_price=new_value
        if isinstance(new_value, (int, float))
        else user_real[0]["points"]
        if user_real
        else 0.0,
        context_time=datetime.now(pytz.UTC),
    )

    if updated:
        await get_event_bus().publish(
            "TradeSettingsChangedEvent",
            TradeSettingsChangedEvent(trade=updated, timestamp=datetime.now(pytz.UTC)),
        )

    log_info(f"Trade {trade_id} profit targets updated: {new_value_display}")
    return TradeUpdateResponse(
        status="ok",
        trade_id=trade_id,
        previous=old_value,
        new_value=new_value if isinstance(new_value, (int, float)) else None,
    )


@router.patch(
    "/{trade_id}/price-stop-loss", response_model=TradeUpdateResponse, summary="Update Stop Loss"
)
async def update_trade_price_stop_loss(
    trade_id: str,
    body: PriceStopLossUpdate,
    repos: Repositories = Depends(get_repositories),
    engine=Depends(get_trading_engine),
) -> TradeUpdateResponse:
    """Update price-based stop loss. Body: {"price_stop_loss": 6000.00}"""
    trade_uuid = parse_uuid(trade_id, "trade_id")
    trade = await get_trade_or_error(repos, trade_uuid, required_status="open")

    from utils.instruments import round_price_for_ticker

    new_price = round_price_for_ticker(float(body.price_stop_loss), trade.get("ticker", "MES"))

    raw_exit = trade.get("exit_settings")
    if isinstance(raw_exit, str):
        import json

        exit_settings_dict = json.loads(raw_exit)
    elif isinstance(raw_exit, dict):
        exit_settings_dict = dict(raw_exit)
    else:
        exit_settings_dict = {}
    sl_dict: StopLossSettingsDict | None = exit_settings_dict.get("stop_loss")
    old_price = sl_dict.get("price") if isinstance(sl_dict, dict) else None
    old_value: Optional[float] = float(old_price) if isinstance(old_price, (int, float)) else None

    stop_tvid: Optional[str] = None
    if body.stop_level and body.stop_level.startswith("fvg_"):
        from utils.tvid import lookup_zone_tvid
        from domain.types import ZoneLikeDict

        zones = [
            cast(ZoneLikeDict, dict(z))
            for z in await repos.zones.get_current_zones(trade.get("ticker", "MES"))
        ]
        stop_tvid = lookup_zone_tvid(body.stop_level, new_price, zones)

    updated = await repos.trades.update_trade_stop_price(
        trade_uuid, new_price, body.stop_level, stop_tvid
    )

    logger = TradeLogger(repos)
    now = datetime.now(pytz.UTC)
    await logger.log_stop_edited(
        trade_id=trade_uuid,
        old_price=old_value,
        new_price=new_price,
        context_time=now,
    )

    if (
        engine
        and engine.bracket is not None
        and updated
        and await repos.trades.trade_has_brackets(trade_uuid)
    ):
        ok, err = await engine.bracket.request_modify(
            trade_uuid, new_stop_price=new_price, log_label="manual edit"
        )
        if not ok:
            await logger.log_broker_error(
                trade_uuid, "modify stop (manual edit)", f"target=${new_price:.2f}"
            )
            raise _bracket_modify_http_error(err, trade_uuid, "update stop loss")

    # Publish trade update event (triggers WebSocket broadcast)
    if updated:
        await get_event_bus().publish(
            "TradeSettingsChangedEvent",
            TradeSettingsChangedEvent(trade=updated, timestamp=datetime.now(pytz.UTC)),
        )

    log_info(f"Trade {trade_id} price stop loss set to {body.price_stop_loss}")
    return TradeUpdateResponse(
        status="ok",
        trade_id=trade_id,
        previous=old_value,
        new_value=new_price,
    )


@router.patch("/{trade_id}/pending")
async def update_pending_trade(
    trade_id: str,
    body: PendingTradeUpdate,
    repos: Repositories = Depends(get_repositories),
    engine=Depends(get_trading_engine),
):
    """Update a pending limit order.

    For TP/stop-only edits (no parent-relevant change), the row's
    exit_settings are updated and the IBKR LMT continues unchanged — the
    new stop/TP values are applied when the parent fills and exits get built.

    For parent-relevant edits (limit_price, quantity, direction) on a row
    whose LMT is queued at the broker, performs cancel-and-recreate at IBKR:
    cancel the existing LMT, atomically reset the row's broker state, apply
    the field updates, place a fresh LMT. If the resubmit fails, the row is
    marked cancelled and a 502 is surfaced — there is no silent fallback to
    Keryx-only tracking.
    """
    from domain.types import PendingTradeUpdateInput

    trade_uuid = parse_uuid(trade_id, "trade_id")
    trade = await get_trade_or_error(
        repos, trade_uuid, required_status=("pending", "pending_approval")
    )

    # Snapshot the trade's pre-edit state so the post-edit audit log can
    # show old → new values. exit_settings is stored as JSONB; parse if
    # serialized.
    import json as _json  # local import — used only on the audit path

    pre_exit_raw = trade.get("exit_settings")
    if isinstance(pre_exit_raw, str):
        try:
            pre_exit = _json.loads(pre_exit_raw)
        except Exception:  # noqa: BLE001 — bad JSON shouldn't block the edit
            pre_exit = {}
    else:
        pre_exit = pre_exit_raw or {}
    pre_limit_price = float(trade.get("entry_price") or 0) or None
    pre_quantity = trade.get("initial_quantity")
    pre_direction = trade.get("direction")
    pre_stop = (
        float((pre_exit.get("stop_loss") or {}).get("price") or 0) or None
        if isinstance(pre_exit, dict)
        else None
    )
    pre_targets = pre_exit.get("targets") if isinstance(pre_exit, dict) else None
    pre_tp = (
        float(pre_targets[0].get("level_price") or 0) or None
        if isinstance(pre_targets, list) and pre_targets and isinstance(pre_targets[0], dict)
        else None
    )

    parent_relevant = (
        body.direction is not None or body.limit_price is not None or body.quantity is not None
    )
    needs_broker_recreate = (
        parent_relevant
        and engine.bracket is not None
        and await repos.trades.trade_has_brackets(trade_uuid)
    )

    updates = PendingTradeUpdateInput()
    if body.direction is not None:
        updates["direction"] = body.direction
    # limit_price isn't a trades column — we still update entry_price
    # (the alert-time anchor) when the limit changes, then write the new
    # limit_price to keryx_orders after the resubmit lands. SL/TP
    # prices are config-only in exit_settings; live values live on
    # keryx_orders and the resubmit path repopulates them.
    if body.limit_price is not None:
        updates["entry_price"] = body.limit_price
    if body.quantity is not None:
        updates["quantity"] = body.quantity
    if body.targets is not None:
        non_zero = [t for t in body.targets if t.quantity > 0]
        if len(non_zero) > 2:
            raise HTTPException(
                status_code=422,
                detail="Up to 2 targets allowed; close and re-enter to change structure.",
            )
        updates["targets"] = [to_manual_target(t.points, t.quantity, t.level) for t in non_zero]

    # SL / TP edits on a pending trade update the exit_settings JSONB directly.
    # The pending trade has no live SL/TP at the broker yet (those are placed
    # when the entry fills via the native bracket primitive), so a JSONB
    # update is sufficient — submit_bracket reads exit_settings to build the
    # SL/TP children when the entry fires.
    exit_settings_patches: dict[str, float] = {}
    if body.price_stop_loss is not None:
        exit_settings_patches["stop_loss"] = float(body.price_stop_loss)
    if body.price_profit_target is not None:
        exit_settings_patches["take_profit"] = float(body.price_profit_target)

    if not updates and not exit_settings_patches:
        raise ValidationError("No updates provided", code="NO_UPDATES")

    if needs_broker_recreate:
        cancel_ok = await engine.bracket.request_close(trade, exit_reason="operator_edit_recreate")
        if not cancel_ok:
            raise HTTPException(
                status_code=502,
                detail=(
                    f"Broker rejected cancel for trade {trade_uuid}. "
                    "Edit aborted; original pending order remains; reconciler will retry."
                ),
            )

        # Wait for the broker cancel to propagate to ibkr_orders.status
        # before reset_pending_for_resubmit. See module-level comment on
        # _CANCEL_PROPAGATION_TIMEOUT_S for the race-window background.
        loop = asyncio.get_event_loop()
        deadline = loop.time() + _CANCEL_PROPAGATION_TIMEOUT_S
        non_terminal = await repos.ibkr_orders.count_non_terminal_for_trade(trade_uuid)
        while non_terminal > 0 and loop.time() < deadline:
            await asyncio.sleep(_CANCEL_PROPAGATION_POLL_INTERVAL_S)
            non_terminal = await repos.ibkr_orders.count_non_terminal_for_trade(trade_uuid)
        if non_terminal > 0:
            raise HTTPException(
                status_code=502,
                detail=(
                    f"Broker cancel for trade {trade_uuid} did not confirm within "
                    f"{_CANCEL_PROPAGATION_TIMEOUT_S:.0f}s "
                    f"({non_terminal} orders still in non-terminal status). "
                    "The cancel was issued but IBKR has not yet acknowledged. "
                    "Retry the edit; if persistent, investigate IBKR connectivity."
                ),
            )

        reset_row = await repos.trades.reset_pending_for_resubmit(trade_uuid)
        if reset_row is None:
            raise HTTPException(
                status_code=500,
                detail=(
                    f"Trade {trade_uuid} could not be reset for resubmit. Broker order was "
                    "cancelled; row may be in an inconsistent state — operator review required."
                ),
            )

        updated_trade = await repos.trades.update_pending_trade_fields(trade_uuid, updates)
        if not updated_trade:
            raise TradeNotFoundError(str(trade_uuid))

        # Normalize exit_settings.targets to the bracket invariant (exactly
        # 2 qty>0 entries) before broker resubmit. The creation path calls
        # enforce_bracket_invariant; this edit path historically did not,
        # so a pending trade whose JSONB targets carried only 1 user entry
        # would 500 inside _place_broker_orders_for_trade with
        # "Bracket invariant violated at placement time". Padding here
        # makes the edit independent of whichever upstream branch produced
        # the un-padded JSONB. Repro: 2026-05-27 trade 71c0d02c — operator
        # tried to nudge the limit on a 2-contract MNQ short with one
        # fallback target stored; resubmit hit the invariant and the trade
        # was force-cancelled with the LMT slot lost.
        position_qty = int(updated_trade.get("initial_quantity") or 0)
        exit_raw = updated_trade.get("exit_settings")
        if isinstance(exit_raw, str):
            try:
                exit_raw = _json.loads(exit_raw)
            except Exception:  # noqa: BLE001 - malformed JSONB shouldn't block the edit
                exit_raw = None
        if isinstance(exit_raw, dict) and position_qty >= 1:
            current_targets = exit_raw.get("targets") or []
            if isinstance(current_targets, list):
                try:
                    padded = pad_targets_with_placeholders(
                        cast(list[TargetDict], current_targets), position_qty
                    )
                except ValueError as e:
                    raise HTTPException(
                        status_code=422,
                        detail=(
                            f"Cannot normalize targets for resubmit on trade {trade_uuid}: {e}"
                        ),
                    ) from e
                if padded != current_targets:
                    persisted = await repos.trades.update_trade_targets(trade_uuid, padded)
                    if persisted is not None:
                        updated_trade = persisted

        # The intended stop price for resubmit comes from
        # body.price_stop_loss if the operator provided one; otherwise we
        # carry the previous stop forward. Read it from
        # exit_settings.stop_loss.price — the keryx_orders rows were just
        # deleted by reset_pending_for_resubmit (FK cascade from
        # keryx_brackets DELETE), so the post-reset keryx_orders lookup
        # would return nothing. exit_settings JSONB is preserved across
        # reset and is the durable source of stop-price intent for a
        # pending trade.
        prev_stop_from_settings = (
            float((pre_exit.get("stop_loss") or {}).get("price") or 0) or None
            if isinstance(pre_exit, dict)
            else None
        )
        stop_loss_price = (
            float(body.price_stop_loss)
            if body.price_stop_loss is not None
            else prev_stop_from_settings
        )
        new_limit = float(body.limit_price) if body.limit_price is not None else None

        if stop_loss_price is None or stop_loss_price <= 0 or new_limit is None or new_limit <= 0:
            await repos.trades.cancel_trade(trade_uuid, status="cancelled")
            raise HTTPException(
                status_code=422,
                detail=(
                    f"Edit produced invalid stop_loss.price ({stop_loss_price!r}) or "
                    f"limit_price ({new_limit!r}); trade {trade_uuid} cancelled."
                ),
            )

        new_entry_oid = await engine._place_broker_orders_for_trade(
            updated_trade,
            stop_price=float(stop_loss_price),
            entry_limit_price=new_limit,
        )
        if new_entry_oid is None:
            # Fail loud rather than fall back to Keryx-only tracking — the
            # original LMT is already cancelled, so the user must re-issue.
            refetched = await repos.trades.get_trade_by_id(trade_uuid)
            if refetched and refetched.get("status") not in ("cancelled",):
                await repos.trades.cancel_trade(trade_uuid, status="cancelled")
            raise HTTPException(
                status_code=502,
                detail=(
                    f"Broker rejected resubmit for trade {trade_uuid}; row marked cancelled. "
                    "Original LMT was cancelled before resubmit. Please re-create the order."
                ),
            )

        # When the operator changed the stop, persist it back into exit_settings
        # so the durable source of stop intent stays in lockstep with what was
        # just placed at the broker. Without this the pending-list read (which
        # falls back to exit_settings.stop_loss.price — get_pending_trades has
        # no sl_display LATERAL) re-displays the pre-edit stop, and a later
        # edit's carry-forward default reads the stale value. A carry-forward
        # (price_stop_loss=None) already resolved stop_loss_price *from*
        # exit_settings, so writing it back would be a no-op.
        if body.price_stop_loss is not None:
            await repos.trades.update_exit_settings_prices(
                trade_uuid, stop_loss_price=float(stop_loss_price)
            )

        updated_trade = await repos.trades.get_trade_by_id(trade_uuid)
        if not updated_trade:
            raise TradeNotFoundError(str(trade_uuid))

        log_info(
            f"Pending trade edit: trade={str(trade_uuid)[:8]} "
            f"new_entry_order_id={new_entry_oid} new_limit=${new_limit:.2f}"
        )
        # Persistent audit row — previously the edit was only in API logs.
        try:
            edit_parts: list[str] = ["broker recreate"]
            if pre_limit_price is not None and new_limit is not None:
                edit_parts.append(f"limit ${pre_limit_price:.2f}→${new_limit:.2f}")
            if body.quantity is not None and pre_quantity is not None:
                edit_parts.append(f"qty {pre_quantity}→{int(body.quantity)}")
            if body.direction is not None and pre_direction is not None:
                edit_parts.append(f"dir {pre_direction}→{body.direction}")
            if body.price_stop_loss is not None and pre_stop is not None:
                edit_parts.append(f"stop ${pre_stop:.2f}→${float(body.price_stop_loss):.2f}")
            if body.price_profit_target is not None and pre_tp is not None:
                edit_parts.append(f"tp ${pre_tp:.2f}→${float(body.price_profit_target):.2f}")
            edit_parts.append(f"new_entry_order_id={new_entry_oid}")
            await TradeLogger(repos).log(
                trade_id=trade_uuid,
                message=f"PENDING ORDER EDITED ({', '.join(edit_parts)})",
            )
        except Exception as e:  # noqa: BLE001 — audit log must not break edit
            log_info(f"Pending edit audit log failed for {trade_uuid}: {e}")
    else:
        if updates:
            updated_trade = await repos.trades.update_pending_trade_fields(trade_uuid, updates)
            if not updated_trade:
                raise TradeNotFoundError(str(trade_uuid))
        else:
            updated_trade = trade

        # Apply SL/TP JSONB edits to exit_settings (config-only).
        if exit_settings_patches:
            await repos.trades.update_exit_settings_prices(
                trade_uuid,
                stop_loss_price=exit_settings_patches.get("stop_loss"),
                take_profit_price=exit_settings_patches.get("take_profit"),
            )
            updated_trade = await repos.trades.get_trade_by_id(trade_uuid)
            if not updated_trade:
                raise TradeNotFoundError(str(trade_uuid))

        # limit_price source is the entry leg's intent. Keep
        # intended_price in sync with the operator's edit so the
        # no-broker-recreate path doesn't drift from the row.
        # (The broker-recreate path above repopulates intents via
        # _place_broker_orders_for_trade.)
        if body.limit_price is not None or body.quantity is not None:
            entry_legs_pre = await repos.keryx_orders.get_for_trade(trade_uuid)
            entry_leg = next(
                (leg for leg in entry_legs_pre if leg.get("order_role") == "entry"),
                None,
            )
            if entry_leg is not None:
                leg_id = entry_leg.get("id")
                if leg_id is not None:
                    await repos.keryx_orders.update_intent(
                        leg_id,
                        intended_price=(
                            float(body.limit_price) if body.limit_price is not None else None
                        ),
                        intended_quantity=(
                            int(body.quantity) if body.quantity is not None else None
                        ),
                    )

        entry_legs_after = await repos.keryx_orders.get_for_trade(trade_uuid)
        limit_price = next(
            (
                leg.get("intended_price")
                for leg in entry_legs_after
                if leg.get("order_role") == "entry"
            ),
            None,
        )
        log_info(f"Updated pending order: limit=${float(limit_price) if limit_price else 0:.2f}")
        # Persistent audit row — JSONB-only path (no broker recreate).
        try:
            edit_parts = ["jsonb only"]
            new_limit_val = float(limit_price) if limit_price else None
            if (
                pre_limit_price is not None
                and new_limit_val is not None
                and abs(pre_limit_price - new_limit_val) > 1e-9
            ):
                edit_parts.append(f"limit ${pre_limit_price:.2f}→${new_limit_val:.2f}")
            if body.quantity is not None and pre_quantity is not None:
                if int(body.quantity) != int(pre_quantity):
                    edit_parts.append(f"qty {pre_quantity}→{int(body.quantity)}")
            if body.price_stop_loss is not None and pre_stop is not None:
                if abs(pre_stop - float(body.price_stop_loss)) > 1e-9:
                    edit_parts.append(f"stop ${pre_stop:.2f}→${float(body.price_stop_loss):.2f}")
            if body.price_profit_target is not None and pre_tp is not None:
                if abs(pre_tp - float(body.price_profit_target)) > 1e-9:
                    edit_parts.append(f"tp ${pre_tp:.2f}→${float(body.price_profit_target):.2f}")
            if len(edit_parts) > 1:
                await TradeLogger(repos).log(
                    trade_id=trade_uuid,
                    message=f"PENDING ORDER EDITED ({', '.join(edit_parts)})",
                )
        except Exception as e:  # noqa: BLE001 — audit log must not break edit
            log_info(f"Pending edit audit log failed for {trade_uuid}: {e}")

    # Publish pending trade update event (triggers positions broadcast)
    await get_event_bus().publish(
        "TradePendingEvent",
        TradePendingEvent(trade=updated_trade, timestamp=datetime.now(pytz.UTC)),
    )

    return {"status": "ok", "trade": updated_trade}


@router.post("/manual", response_model=PendingTradeResponse | ManualTradeOpenedResponse)
async def open_manual_trade(
    body: ManualTradeRequest,
    engine=Depends(get_trading_engine),
    price_cache=Depends(get_price_cache),
    repos: Repositories = Depends(get_repositories),
) -> PendingTradeResponse | ManualTradeOpenedResponse:
    """
    Manually open a trade without an alert.
    Bypasses confidence threshold and max trades check.
    Does not create alert or confidence entries.
    """
    allow_extended = False
    extended_hours_start = "post_1300"
    from services.profile_config import get_profile_config_service

    pcs = get_profile_config_service()
    mgmt = None
    pos_settings = None
    if pcs:
        try:
            mgmt = await pcs.get_management_settings()
            if mgmt:
                allow_extended = mgmt.allow_opening_trades_during_extended_hours
                extended_hours_start = mgmt.extended_hours_start
        except Exception:  # noqa: BLE001 - graceful fallback
            log_debug("Failed to load extended hours setting, using default")
    if not is_market_open(body.ticker, allow_extended_hours=allow_extended):
        raise ValidationError(
            "Cannot open trades outside market hours",
            code="MARKET_CLOSED",
        )
    # Mirror qualifier Stage 8a: when ext-hours opening is on with post_1500,
    # block manual entries during the 13:00-15:00 PT pre-ON window.
    # Fake-broker sim is driven at arbitrary wall-clock times; skip the pre-ON
    # window block there. Inert in prod (env var unset).
    fake_broker = os.environ.get("KERYX_FAKE_BROKER") == "1"
    if allow_extended and extended_hours_start == "post_1500" and not fake_broker:
        from constants.market import GLOBEX_MAINTENANCE_END, RTH_CLOSE_TIME

        now = now_pt().time()
        if RTH_CLOSE_TIME <= now < GLOBEX_MAINTENANCE_END:
            raise ValidationError(
                "Profile set to post_1500: manual opens blocked 13:00-15:00 PT (pre-ON window)",
                code="EXTENDED_HOURS_PRE_ON_SKIPPED",
            )

    # Manual trades may use any IBKR-qualified ticker, not just the profile's.
    # Active profile remains for auto-trading; manual is per-order.
    if normalize_ticker(body.ticker) not in SUPPORTED_TICKERS:
        raise ValidationError(
            f"Ticker {body.ticker} is not supported. Supported: {sorted(SUPPORTED_TICKERS)}",
            code="UNSUPPORTED_TICKER",
            details={"ticker": body.ticker, "supported": sorted(SUPPORTED_TICKERS)},
        )

    if pcs:
        try:
            pos_settings = await pcs.get_position_settings()
        except Exception:  # noqa: BLE001 - graceful fallback
            log_debug("Failed to load profile position settings")

    if body.quantity is not None and pos_settings and mgmt:
        if body.quantity > pos_settings.quantity:
            raise ValidationError(
                f"Quantity {body.quantity} exceeds profile per-trade max {pos_settings.quantity}",
                code="QUANTITY_EXCEEDS_POSITION",
                details={"requested": body.quantity, "max": pos_settings.quantity},
            )

        capacity = await compute_order_capacity(body.ticker, mgmt, repos)
        total_after = capacity.open_contracts + body.quantity
        if total_after > capacity.cap:
            raise ValidationError(
                f"Quantity {body.quantity} would push open contracts to "
                f"{total_after}, exceeding {capacity.margin_window} margin limit "
                f"{capacity.cap} ({capacity.open_contracts} already open)",
                code="QUANTITY_EXCEEDS_MARGIN",
                details={
                    "requested": body.quantity,
                    "open_contracts": capacity.open_contracts,
                    "margin_cap": capacity.cap,
                    "margin_window": capacity.margin_window,
                },
            )

    # Manual trades don't create alert entries or confidence records
    alert_id = None
    trade_alert_qualification_id = None

    # Determine order type from explicit field (no more price-diff heuristic)
    is_limit_order = body.order_type == "limit"

    # Drop zero-qty targets — UI allows them as a way to exclude a target.
    non_zero_targets = [t for t in body.targets if t.quantity > 0] if body.targets else []
    if body.targets and not non_zero_targets:
        raise ValidationError(
            "At least one target must have quantity greater than 0.",
            code="INVALID_TARGETS",
        )
    if len(non_zero_targets) > 2:
        raise ValidationError(
            "Up to 2 take-profit targets allowed.",
            code="INVALID_TARGETS",
        )
    target_dicts = (
        [TargetDict(points=t.points, quantity=t.quantity, level=t.level) for t in non_zero_targets]
        if non_zero_targets
        else None
    )

    if is_limit_order:
        current_price = price_cache.get(body.ticker, {}).get("price")
        price_display = f"${current_price:.2f}" if current_price is not None else "N/A"
        log_info(
            f"Creating pending {body.direction} order for {body.ticker} at ${body.price} (current: {price_display})"
        )

        # A BUY LMT at/above market or SELL LMT at/below market is marketable —
        # it fills immediately, defeats the "wait for X" intent, and lets the
        # stop / TP placements (sized as ± points from the typed limit) spawn
        # on the wrong side of the real fill. Reject; if the operator actually
        # wants immediate fill, they can use order_type='market'.
        if is_marketable_limit(body.direction, body.price, current_price):
            relation = "at or above" if body.direction == "long" else "at or below"
            raise ValidationError(
                f"Limit price ${body.price:.2f} is {relation} current "
                f"${current_price:.2f} — this would fill immediately. "
                f"Use a market order or a limit price on the other side.",
                code="LIMIT_PRICE_WRONG_SIDE",
                details={
                    "limit_price": body.price,
                    "current_price": current_price,
                    "direction": body.direction,
                },
            )

        try:
            # TradePendingEvent is published internally by trade_service.create_limit_order_for_manual_trade()
            pending_trade = await engine.create_limit_order_for_manual_trade(
                alert_id,
                {
                    "ticker": body.ticker,
                    "direction": body.direction,
                    "price": body.price,
                },
                limit_price=body.price,
                trade_alert_qualification_id=trade_alert_qualification_id,
                ticker=body.ticker,
                targets=target_dicts,
                price_stop_loss=body.price_stop_loss,
                quantity_override=body.quantity,
            )
        except ValueError as e:
            raise ValidationError(
                f"Cannot create pending trade: {e}",
                code="TRADE_OPEN_FAILED",
            )
        except Exception as e:  # noqa: BLE001 - API endpoint boundary
            log_error(f"Failed to create pending trade: {e}")
            raise ServiceUnavailableError(
                f"Failed to create pending trade: {e}", code="TRADE_OPEN_FAILED"
            )

        return PendingTradeResponse(
            status="pending",
            trade_id=str(pending_trade["id"]),
            direction=body.direction,
            limit_price=body.price,
            current_price=current_price,
            ticker=body.ticker,
            message=f"Pending {body.ticker} {body.direction} order created at ${body.price}",
        )

    try:
        trade = await engine.open_manual_trade(
            ticker=body.ticker,
            direction=body.direction,
            price=body.price,
            targets=target_dicts,
            price_stop_loss=body.price_stop_loss,
            stop_level=body.stop_level,
            quantity_override=body.quantity,
        )
    except ValueError as e:
        raise ValidationError(
            f"Cannot open trade: {e}",
            code="TRADE_OPEN_FAILED",
        )
    except Exception as e:  # noqa: BLE001 - API endpoint boundary
        log_error(f"Failed to open manual trade: {e}")
        raise ServiceUnavailableError(f"Failed to open trade: {e}", code="TRADE_OPEN_FAILED")

    # TradeOpenedEvent is published internally by trade_service._create_trade()
    return ManualTradeOpenedResponse(
        status="opened",
        trade_id=str(trade["id"]),
        direction=body.direction,
        entry_price=float(trade["entry_price"]),
        ticker=body.ticker,
        price_stop_loss=body.price_stop_loss,
    )


def _resolve_close_pnl(closed) -> tuple[float, float]:  # noqa: ANN001 — dynamic trade dict
    """Resolve (pnl_pct, pnl_dollars) from a manual-close result dict.

    ``close_trade`` injects both only on the synchronous ``_execute_close`` path;
    when a background finalize raced the trade to 'closed' during the closing
    window it returns the raw DB row, where neither is a column. Prefer the
    injected values (they carry broker-truth dollars), else derive from stored
    fields via the canonical helpers.
    """
    pnl_pct = closed.get("pnl_pct")
    if pnl_pct is None:
        pnl_pct = derive_pnl_pct(
            float(closed.get("pnl_points") or 0), float(closed.get("entry_price") or 0)
        )
    pnl_dollars = closed.get("pnl_dollars")
    if pnl_dollars is None:
        pnl_dollars = get_trade_pnl_dollars(closed)
    return float(pnl_pct), float(pnl_dollars)


@router.post("/{trade_id}/close", response_model=TradeClosedResponse)
async def close_trade_manually(
    trade_id: str,
    quantity: Optional[int] = Query(None, description="Contracts to close (omit for full close)"),
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
    repos: Repositories = Depends(get_repositories),
):
    """Manually close an open trade, fully or partially."""
    trade_uuid = parse_uuid(trade_id, "trade_id")
    trade = await get_trade_or_error(repos, trade_uuid)

    if trade["status"] not in ("open", "closing"):
        raise InvalidTradeOperationError(
            message=f"Trade is {trade['status']}, expected open or closing",
            operation="close",
        )

    remaining = trade.get("remaining_quantity", trade.get("initial_quantity", 1))
    if quantity is not None:
        if quantity < 1:
            raise InvalidTradeOperationError(
                message="Quantity must be at least 1",
                operation="partial_close",
            )
        if quantity > remaining:
            raise InvalidTradeOperationError(
                message=f"Cannot close {quantity} contracts — only {remaining} remaining",
                operation="partial_close",
            )
    # Live bracketed partial close goes through the broker: cancel the target
    # bracket's protection, place a MKT for `quantity`, and let the fill
    # decrement state + write the trade_exits row asynchronously
    # (request_partial_close → handle_keryx_partial_exit_fill). Handle it
    # BEFORE the price fetch — a MKT needs no quote, so a momentarily-empty
    # price feed must not block a risk-reducing partial close. A slice that
    # doesn't align to whole brackets raises PartialCloseMisalignedError (409).
    if (
        quantity is not None
        and quantity < remaining
        and await repos.trades.trade_has_brackets(trade_uuid)
    ):
        placed = await engine.request_partial_close(
            trade_uuid, quantity, exit_reason="operator_partial"
        )
        if not placed:
            return JSONResponse(
                status_code=409,
                content={
                    "status": "blocked",
                    "trade_id": trade_id,
                    "message": (
                        "Partial close was blocked — IBKR position mismatch or the "
                        "broker exit order failed. Trade unchanged. Check API logs."
                    ),
                },
            )
        return JSONResponse(
            status_code=202,
            content={
                "status": "partial_close_initiated",
                "trade_id": trade_id,
                "exit_reason": "operator_partial",
                "quantity_closing": quantity,
                "message": "Partial close initiated, awaiting IBKR fill confirmation",
            },
        )

    ticker = trade.get("ticker")
    if not ticker:
        raise ValueError(f"Trade {trade_id} missing required 'ticker' field")
    ticker_price = await get_ticker_price(db, ticker)
    if not ticker_price:
        raise QuoteNotAvailableError(symbol=ticker, reason="No price available")
    current_price = Decimal(str(ticker_price))

    # Backtest / no-bracket (sim) partial close — synchronous decrement, no
    # broker order (sim trades have no brackets to flatten).
    if quantity is not None and quantity < remaining:
        result = await engine.partial_close_trade(
            trade_uuid, quantity, float(current_price), "manual"
        )
        return {
            "status": "partial_close",
            "trade_id": trade_id,
            "exit_reason": "manual",
            "exit_price": float(current_price),
            "pnl_pct": 0,
            "pnl_dollars": float(result.get("pnl_dollars", 0)),
            "quantity_closed": quantity,
            "remaining_quantity": result.get("remaining_quantity", remaining - quantity),
        }

    # TradeClosedEvent is published internally by trade_service.close_trade()
    closed = await engine.close_trade(trade_uuid, current_price, "manual")

    if closed and closed.get("status") == "closing":
        return JSONResponse(
            status_code=202,
            content={
                "status": "closing",
                "trade_id": trade_id,
                "exit_reason": "manual",
                "message": "Close initiated, awaiting IBKR fill confirmation",
            },
        )

    # close_trade returns None when _cancel_broker_orders_for_trade fails:
    # the position-direction guard aborts a mismatched close, or the broker
    # exit retry is exhausted. Trade has been reverted to 'open'.
    if closed is None:
        return JSONResponse(
            status_code=409,
            content={
                "status": "blocked",
                "trade_id": trade_id,
                "message": (
                    "Close was blocked — most likely an IBKR position mismatch "
                    "detected by the position-direction guard, or the broker exit "
                    "order failed. Trade has been reverted to open. Check API logs "
                    "and reconciliation alerts."
                ),
            },
        )

    pnl_pct, pnl_dollars = _resolve_close_pnl(closed)
    return {
        "status": "closed",
        "trade_id": trade_id,
        "exit_reason": "manual",
        "exit_price": float(current_price),
        "pnl_pct": pnl_pct,
        "pnl_dollars": pnl_dollars,
    }


@router.post("/close-all", response_model=CloseAllResponse)
async def close_all_trades_manually(
    exclude_backtest: bool = Query(
        default=False,
        description="When true, close only non-backtest trades. When false, close latest backtest run's open trades if one exists.",
    ),
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
    repos: Repositories = Depends(get_repositories),
):
    """Manually close all open trades."""
    trades = await _get_scoped_open_trades(repos, engine.tz, exclude_backtest)

    if not trades:
        return {"status": "ok", "count": 0, "total_pnl_dollars": 0, "trades": []}

    closed_trades: list[dict[str, object]] = []

    for trade in trades:
        ticker = trade.get("ticker")
        if not ticker:
            log_error(f"Trade {trade['id']} missing ticker, skipping")
            continue
        ticker_price = await get_ticker_price(db, ticker)
        if not ticker_price:
            log_error(f"Failed to get price for {ticker}, skipping trade {trade['id']}")
            continue
        current_price = Decimal(str(ticker_price))

        # TradeClosedEvent is published internally by trade_service.close_trade()
        closed = await engine.close_trade(trade["id"], current_price, "manual")

        if closed and closed.get("status") == "closing":
            # IBKR trade entering closing state — will finalize on fill
            closed_trades.append(
                {
                    "trade_id": str(trade["id"]),
                    "exit_reason": "manual",
                    "pnl_pct": 0,
                    "pnl_dollars": 0,
                }
            )
        elif closed:
            pnl_pct, pnl_dollars = _resolve_close_pnl(closed)
            closed_trades.append(
                {
                    "trade_id": str(trade["id"]),
                    "exit_reason": "manual",
                    "pnl_pct": pnl_pct,
                    "pnl_dollars": pnl_dollars,
                }
            )

    total_pnl = sum(cast(float, t["pnl_dollars"]) for t in closed_trades)

    return {
        "status": "closed",
        "count": len(closed_trades),
        "total_pnl_dollars": round(total_pnl, 2),
        "trades": closed_trades,
    }


@router.get("/{trade_id}/logs", summary="Trade Logs", response_model=TradeLogsResponse)
async def get_trade_logs(
    trade_id: str,
    repos: Repositories = Depends(get_repositories),
) -> TradeLogsResponse:
    """
    Get all logs for a trade.

    Returns chronological log entries showing the trade's lifecycle:
    - Trade opened (with entry details)
    - Exit condition checks
    - Exit triggered events
    - Trade closed (with P&L)

    Useful for debugging why a trade exited at a specific price.
    """
    trade_uuid = parse_uuid(trade_id, "trade_id")

    # Verify trade exists
    trade = await repos.trades.get_trade_by_id(trade_uuid)
    if not trade:
        raise TradeNotFoundError(trade_id)

    logs = await repos.trade_logs.get_by_trade_id(trade_uuid)

    backtest_run_id = trade.get("backtest_run_id")

    log_items = []
    for log in logs:
        created_at = log.get("created_at")
        log_items.append(
            {
                "id": str(log["id"]),
                "log": log["log"],
                "context_time_at": log["context_time_at"].isoformat(),
                "created_at": created_at.isoformat() if created_at else "",
            }
        )
    return TradeLogsResponse(
        trade_id=trade_id,
        backtest_run_id=str(backtest_run_id) if backtest_run_id else None,
        logs=log_items,
    )


@router.get(
    "/{trade_id}/executions",
    summary="IBKR Executions for Trade",
    response_model=TradeExecutionsResponse,
)
async def get_trade_executions(
    trade_id: str,
    repos: Repositories = Depends(get_repositories),
) -> TradeExecutionsResponse:
    """Get IBKR execution/fill records linked to a trade."""
    trade_uuid = parse_uuid(trade_id, "trade_id")

    trade = await repos.trades.get_trade_by_id(trade_uuid)
    if not trade:
        raise TradeNotFoundError(trade_id)

    executions = await repos.ibkr_executions.get_by_trade_id(trade_uuid)

    items = []
    for ex in executions:
        trade_id_val = ex.get("keryx_trade_id")
        commission = ex.get("commission")
        realized_pnl = ex.get("realized_pnl")
        items.append(
            {
                "id": str(ex["id"]),
                "ibkr_exec_id": ex["ibkr_exec_id"],
                "ibkr_order_id": ex["ibkr_order_id"],
                "keryx_trade_id": str(trade_id_val) if trade_id_val else None,
                "ticker": ex["ticker"],
                "side": ex["side"],
                "quantity": float(ex["quantity"]),
                "price": float(ex["price"]),
                "avg_price": float(ex["avg_price"]),
                "exchange": ex["exchange"],
                "commission": float(commission) if commission is not None else None,
                "realized_pnl": float(realized_pnl) if realized_pnl is not None else None,
                "client_id": ex.get("client_id"),
                "executed_at": ex["executed_at"].isoformat(),
                "trade_direction": trade.get("direction"),
            }
        )

    return TradeExecutionsResponse(
        trade_id=trade_id,
        executions=items,
    )
