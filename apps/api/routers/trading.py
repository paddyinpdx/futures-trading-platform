"""
Trading Router

Handles trade CRUD operations, pending orders, and trade parameter updates.
"""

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
    parse_tp_order_ids,
)
from repositories import Repositories
from schemas.responses import (
    CancelTradeResponse,
    CloseAllResponse,
    ClosedTradesResponse,
    ManualTradeOpenedResponse,
    MarketDateCheckResponse,
    MarketStatusResponse,
    OnCompressionInfo,
    OpenTradesResponse,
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
from events import (
    TradePendingEvent,
    TradeSettingsChangedEvent,
    get_event_bus,
)
from utils.instruments import (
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
from utils.logger import log_debug, log_error, log_info
from services.prices import get_ticker_price
from services.trading.trade_logger import TradeLogger
from utils.transformers import transform_pending_trade
from utils.validation import parse_uuid

router = APIRouter(prefix="/trades", tags=["Trades"])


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
    Includes overnight compression classification when available.
    """
    if date is None:
        # Return current market status
        status = get_market_status(ticker)
        response = MarketStatusResponse(**status)

        # ON compression: read from subscriber cache first, fall back to DB query
        try:
            from subscribers.on_compression_subscriber import get_cached_on_range

            on_range = get_cached_on_range(ticker)
            if on_range is None:
                # Cache miss (e.g., first call before subscriber runs) — compute directly
                from services.detection.on_compression import OnCompressionDetector

                detector = OnCompressionDetector(ticker)
                from utils.time import today_pt

                on_range = await detector.compute_on_range(db, today_pt())

            if on_range is not None:
                response.on_compression = OnCompressionInfo(
                    ticker=ticker,
                    classification=on_range.classification,
                    depth=round(on_range.depth, 1),
                    high=round(on_range.high, 2),
                    low=round(on_range.low, 2),
                )
        except Exception as e:
            log_debug(f"ON compression unavailable for {ticker}: {e}")

        return response

    # Check specific date
    from datetime import datetime as dt

    try:
        check_date = dt.strptime(date, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid date format. Use YYYY-MM-DD.")

    is_tday, reason = is_trading_day(check_date, ticker)
    return MarketDateCheckResponse(is_closed=not is_tday, is_trading_day=is_tday, reason=reason)


# --- Trade-specific helpers ---


async def get_trade_or_error(
    repos: Repositories, trade_uuid: UUID, required_status: Optional[str] = None
) -> TradeRow:
    """
    Fetch a trade by UUID with optional status validation.
    Raises TradeNotFoundError if not found.
    Raises InvalidTradeOperationError if status doesn't match.
    """
    trade = await repos.trades.get_trade_by_id(trade_uuid)

    if not trade:
        raise TradeNotFoundError(str(trade_uuid))

    if required_status and trade["status"] != required_status:
        raise InvalidTradeOperationError(
            message=f"Trade is {trade['status']}, expected {required_status}",
            operation=f"require_{required_status}",
        )

    return trade


# --- Trade categorization helpers (shared by /stats and /closed) ---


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

    from utils.time import day_range_utc

    day_start, day_end = day_range_utc(target_date)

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
        remaining_qty = trade.get("remaining_quantity") or trade.get("quantity", 1)
        multiplier = get_contract_multiplier(ticker) if ticker else 1

        if direction == "long":
            pts = closing_price - entry_price
        else:
            pts = entry_price - closing_price

        total_pts += pts
        total_dollars += pts * multiplier * remaining_qty

    return last_prices, total_pts, total_dollars


# --- Endpoints ---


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
        compute_equity_curve_from_trades,
        compute_full_trade_stats,
        compute_equity_metrics,
    )

    from utils.time import today_pt

    target_date = _parse_date(date) if date else today_pt()

    parsed_run_id = parse_uuid(backtest_run_id) if backtest_run_id else None
    ctx = await _fetch_categorized_trades(
        repos, target_date, engine.tz, exclude_backtest, backtest_run_id=parsed_run_id
    )
    closed_carried_over, still_open_from_today, still_open_from_prior = _split_carried_trades(
        ctx.carried_over_raw, ctx.carried_in_from_prior
    )

    closed_trades = ctx.closed_trades
    latest_run = ctx.latest_run

    # Fetch exits for accurate exit breakdown (counts every individual exit)
    trade_ids = [t["id"] for t in closed_trades]
    exits_by_trade = await repos.trades.get_exits_for_trades(trade_ids)

    # Compute full stats using shared function
    stats = compute_full_trade_stats(closed_trades, exits_by_trade, display_tz=engine.tz)

    # Derive open count from carried-over data (single source of truth — no separate query)
    all_open = still_open_from_today + still_open_from_prior
    open_count = len(all_open)

    # Compute unrealized P&L from still-open trades (separate from realized)
    _, unrealized_pts, unrealized_dollars = await _compute_unrealized_pnl(
        repos, all_open, target_date
    )

    # Get alert stats: match the backtest context
    if ctx.backtest_run_id is not None:
        alert_stats = await repos.alerts.get_qualification_stats_for_run(
            ctx.backtest_run_id, day_start=ctx.day_start, day_end=ctx.day_end
        )
    else:
        alert_stats = await repos.alerts.get_qualification_stats_for_day(
            day_start=ctx.day_start, day_end=ctx.day_end
        )

    # Equity curve: prefer backtest tick-by-tick, fall back to trade-level steps
    equity_curve: list[list[float]] = []
    date_key = target_date.isoformat()
    if latest_run and ctx.backtest_run_id is not None:
        em = latest_run.get("equity_metrics")
        if isinstance(em, dict):
            day_data = em.get(date_key)
            if isinstance(day_data, dict):
                bt_curve = day_data.get("curve")
                if isinstance(bt_curve, list):
                    for p in bt_curve:
                        if isinstance(p, list) and len(p) == 2:
                            ts, eq = p[0], p[1]
                            if isinstance(ts, (int, float)) and isinstance(eq, (int, float)):
                                equity_curve.append([float(ts), float(eq)])

    if not equity_curve and closed_trades:
        equity_curve = compute_equity_curve_from_trades(closed_trades, exits_by_trade)

    # Determine dollar_per_point for points conversion in equity metrics
    dollar_per_point: float | None = None
    if closed_trades:
        first = closed_trades[0]
        ticker = first.get("ticker", "")
        qty = first.get("initial_quantity") or first.get("quantity", 1)
        multiplier = get_contract_multiplier(ticker) if ticker else 0
        if multiplier and qty:
            dollar_per_point = float(multiplier * qty)

    equity_metrics = compute_equity_metrics(equity_curve, dollar_per_point=dollar_per_point)

    # Build per-trade summaries for client-side cross-filtering
    trade_summaries = [
        TradeSummaryItem(
            alert_source=t.get("alert_source") or "Manual",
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
        equity_curve=equity_curve,
        max_profit=float(equity_metrics["max_profit"] or 0),
        max_profit_ts=float(equity_metrics["max_profit_ts"])
        if equity_metrics["max_profit_ts"] is not None
        else None,
        max_profit_points=float(v)
        if (v := equity_metrics.get("max_profit_points")) is not None
        else None,
        max_drawdown=float(equity_metrics["max_drawdown"] or 0),
        max_drawdown_ts=float(equity_metrics["max_drawdown_ts"])
        if equity_metrics["max_drawdown_ts"] is not None
        else None,
        max_drawdown_points=float(v)
        if (v := equity_metrics.get("max_drawdown_points")) is not None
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
        transform_partial_exit_fields,
        transform_target_fields,
    )

    trades = await _get_scoped_open_trades(repos, engine.tz, exclude_backtest)

    # Batch fetch partial exits for all trades
    trade_ids = [trade["id"] for trade in trades]
    exits_by_trade = await repos.trades.get_exits_for_trades(trade_ids)

    result_trades = []
    total_pnl_pct = 0.0
    total_pnl_dollars = 0.0

    for trade in trades:
        entry_price = float(trade["entry_price"])
        ticker = trade.get("ticker")
        if not ticker:
            raise ValueError(f"Trade {trade['id']} missing required 'ticker' field")

        # Get current price
        ticker_current_price = (
            (await engine.price_provider.get_price(ticker) if engine.price_provider else None)
            or await get_ticker_price(db, ticker)
            or entry_price
        )

        # P&L calculation (for remaining contracts)
        remaining_qty = trade.get("remaining_quantity") or trade.get("quantity", 1)
        pnl_pct = ((ticker_current_price - entry_price) / entry_price) * 100 if entry_price else 0
        if trade.get("direction") == "short":
            pnl_pct = -pnl_pct

        contract_multiplier = get_contract_multiplier(ticker)
        # Points (direction-adjusted price difference)
        price_diff = ticker_current_price - entry_price
        if trade.get("direction") == "short":
            price_diff = -price_diff
        # Unrealized P&L is for remaining contracts only
        unrealized_pnl_dollars = price_diff * contract_multiplier * remaining_qty

        # Get partial exits and calculate realized P&L
        partial_exits = exits_by_trade.get(trade["id"], [])
        realized_pnl_dollars = sum(
            float(e["pnl_points"]) * contract_multiplier * e["quantity"] for e in partial_exits
        )

        # Total P&L = realized + unrealized
        total_trade_pnl = realized_pnl_dollars + unrealized_pnl_dollars
        total_pnl_pct += pnl_pct
        total_pnl_dollars += total_trade_pnl

        # Peak/drawdown (already stored in points)
        peak_pnl_pts = float(trade.get("peak_pnl_pts", 0) or 0)
        max_drawdown_pts = float(trade.get("max_drawdown_pts", 0) or 0)
        if price_diff > peak_pnl_pts:
            peak_pnl_pts = price_diff

        peak_pnl_dollars = peak_pnl_pts * contract_multiplier * remaining_qty
        max_drawdown_dollars = max_drawdown_pts * contract_multiplier * remaining_qty

        # Build trade dict
        position = transform_base_trade_fields(trade)
        position["price_updated_at"] = datetime.now(pytz.UTC).isoformat()
        position["current_price"] = round(ticker_current_price, 2)
        position["points"] = round(price_diff, 2)
        position["pnl_pct"] = round(pnl_pct)
        position["pnl_dollars"] = round(unrealized_pnl_dollars, 2)
        position["peak_pnl_pts"] = round(peak_pnl_pts, 2)
        position["peak_pnl_dollars"] = round(peak_pnl_dollars, 2)
        position["max_drawdown_pts"] = round(max_drawdown_pts, 2)
        position["max_drawdown_dollars"] = round(max_drawdown_dollars, 2)
        position.update(transform_target_fields(trade))

        # Add partial exit fields
        position.update(transform_partial_exit_fields(trade, partial_exits))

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
        transform_closed_position,
        transform_partial_exit,
        transform_partial_exit_fields,
        transform_target_fields,
    )

    from utils.time import today_pt

    target_date = _parse_date(date) if date else today_pt()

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
    from utils.rollover_offset import get_price_offset_for_date

    _offset_cache: dict[str, float] = {}

    async def _get_offset(ticker: str) -> float:
        if ticker not in _offset_cache:
            _offset_cache[ticker] = await get_price_offset_for_date(repos.db, ticker, target_date)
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

    # Batch fetch exits for all trades (closed + carried-over + carried-in)
    trade_ids = [trade["id"] for trade in closed_trades]
    carried_ids = [t["id"] for t in ctx.carried_over_raw]
    carried_in_ids = [t["id"] for t in ctx.carried_in_from_prior]
    all_ids = trade_ids + carried_ids + carried_in_ids
    exits_by_trade = await repos.trades.get_exits_for_trades(all_ids)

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
            result["initial_quantity"] = trade.get("initial_quantity") or trade.get("quantity", 1)
            ticker = trade.get("ticker", "")
            mult = get_contract_multiplier(ticker) if ticker else 1
            result["exits"] = [transform_partial_exit(e, mult) for e in exits]
        return result

    trades = []
    for trade in closed_trades:
        result = _build_closed_result(trade)
        # Server-computed carry-over flag: opened before this day's start
        opened_at = trade.get("opened_at")
        result["is_carried_over"] = opened_at is not None and opened_at < ctx.day_start
        trades.append(result)

    # Transform carried-over trades (opened this date, closed on a later date)
    carried_over = []
    for trade in closed_carried_over:
        result = _build_closed_result(trade)
        result["is_carried_over"] = True
        carried_over.append(result)

    # Combine: trades opened today that are still open + trades carried in from prior days
    all_open = still_open_from_today + still_open_from_prior

    # Fetch last price of the day for each ticker (for unrealized P&L on historical open trades)
    last_prices: dict[str, float] = {}
    if all_open:
        open_tickers = {trade.get("ticker", "") for trade in all_open if trade.get("ticker")}
        for t in open_tickers:
            last_price = await repos.prices.get_last_price_for_date(t, target_date)
            if last_price is not None:
                last_prices[t] = last_price

    # Transform open positions (historical — use last price of day for unrealized P&L)
    open_positions = []
    for trade in all_open:
        position = transform_base_trade_fields(trade)
        position.update(transform_target_fields(trade))
        partial_exits = exits_by_trade.get(trade["id"], [])
        position.update(transform_partial_exit_fields(trade, partial_exits))

        ticker = trade.get("ticker", "")
        multiplier = get_contract_multiplier(ticker) if ticker else 1
        rem = trade.get("remaining_quantity")
        remaining_qty = rem if rem is not None else trade.get("quantity", 1)
        entry_price = float(trade.get("entry_price", 0))
        direction = trade.get("direction", "")

        # Compute unrealized P&L from last price of the day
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

        # peak/drawdown already stored in points
        peak_pts = float(trade.get("peak_pnl_pts", 0) or 0)
        dd_pts = float(trade.get("max_drawdown_pts", 0) or 0)
        position["peak_pnl_pts"] = round(peak_pts, 2)
        position["peak_pnl_dollars"] = round(peak_pts * multiplier * remaining_qty, 2)
        position["max_drawdown_pts"] = round(dd_pts, 2)
        position["max_drawdown_dollars"] = round(dd_pts * multiplier * remaining_qty, 2)

        open_positions.append(position)

    # Stuck closing trades (only for today, non-backtest)
    stuck_closing = []
    if exclude_backtest:
        stuck_closing_raw = await repos.trades.get_stuck_closing_trades(older_than_seconds=60)
        for trade in stuck_closing_raw:
            position = transform_base_trade_fields(trade)
            position.update(transform_target_fields(trade))
            partial_exits = exits_by_trade.get(trade["id"], [])
            position.update(transform_partial_exit_fields(trade, partial_exits))
            # Add P&L fields so PositionCard can render without crashing
            peak_pts = float(trade.get("peak_pnl_pts", 0) or 0)
            dd_pts = float(trade.get("max_drawdown_pts", 0) or 0)
            ticker = trade.get("ticker", "")
            multiplier = get_contract_multiplier(ticker) if ticker else 1
            rem = trade.get("remaining_quantity")
            remaining_qty = rem if rem is not None else trade.get("quantity", 1)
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
    from utils.time import today_start_utc

    today_start = today_start_utc()
    # Live context: show non-backtest pending trades only
    pending_raw = await repos.trades.get_pending_trades(today_start)
    pending = [transform_pending_trade(p) for p in pending_raw]
    return PendingTradesResponse(pending_trades=pending, count=len(pending))


@router.post("/{trade_id}/cancel", response_model=CancelTradeResponse)
async def cancel_pending_trade(
    trade_id: str, repos: Repositories = Depends(get_repositories)
) -> CancelTradeResponse:
    """Cancel a pending limit order."""
    trade_uuid = parse_uuid(trade_id, "trade_id")
    trade = await get_trade_or_error(repos, trade_uuid, required_status="pending")

    await repos.trades.cancel_trade(trade_uuid)

    limit_price_val = trade.get("limit_price")
    log_info(
        f"Cancelled pending {trade['direction']} order at ${float(limit_price_val) if limit_price_val else 0:.2f}"
    )
    return CancelTradeResponse(status="ok", message="Pending order cancelled")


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
    Update profit targets using unified targets[].

    Body options:
    - {"price_profit_target": 6050.00} - Single price target
    - {"targets": [{"points": 10, "quantity": 5, "level": "rvw_w"}]}
    """
    trade_uuid = parse_uuid(trade_id, "trade_id")
    trade = await get_trade_or_error(repos, trade_uuid, required_status="open")

    entry_price = float(trade.get("entry_price") or 0)
    direction = trade.get("direction", "long")
    remaining_qty = trade.get("remaining_quantity") or trade.get("quantity", 1)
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

    # Get old value for logging (from first manual target if exists)
    old_value = None
    existing_targets = cast(list[TargetDict], exit_settings_raw.get("targets", []))
    if isinstance(existing_targets, list) and existing_targets and entry_price:
        for et in existing_targets:
            if isinstance(et, dict) and et.get("origin") == "manual":
                pts = et.get("points", 0)
                first_pts = float(pts) if isinstance(pts, (int, float)) else 0.0
                old_value = entry_price + first_pts if is_long else entry_price - first_pts
                break

    # Build new manual targets from request
    new_manual: list[TargetDict] = []
    if body.targets is not None:
        for t in body.targets:
            new_manual.append(
                {
                    "points": t.points,
                    "quantity": t.quantity,
                    "level": t.level,
                    "origin": "manual",
                    "status": "pending",
                }
            )
        new_value = body.targets[0].points if body.targets else 0
        new_value_display = f"{len(body.targets)} tiered targets"
    else:
        target_price = float(body.price_profit_target)  # type: ignore[arg-type]
        points = target_price - entry_price if is_long else entry_price - target_price
        new_manual.append(
            {
                "points": round(points, 2),
                "quantity": remaining_qty,
                "level": "custom",
                "origin": "manual",
                "status": "pending",
            }
        )
        new_value = target_price
        new_value_display = str(target_price)

    # Preserve auto targets, replace manual targets
    auto_targets = [
        t for t in existing_targets if isinstance(t, dict) and t.get("origin") == "auto"
    ]
    manual_qty = sum(int(t.get("quantity", 0)) for t in new_manual if int(t.get("quantity", 0)) > 0)
    # If manual targets cover all remaining contracts, drop auto targets
    if manual_qty >= remaining_qty:
        auto_targets = []
    merged: list[TargetDict] = auto_targets + new_manual

    # Sort by points ascending
    merged.sort(key=lambda t: float(t.get("points", 0)))

    # Validate total non-zero quantity doesn't exceed remaining
    total_qty = sum(
        int(t.get("quantity", 0))
        for t in merged
        if int(t.get("quantity", 0)) > 0 and t.get("status") != "filled"
    )
    if total_qty > remaining_qty:
        raise HTTPException(
            status_code=422,
            detail=f"Total target quantity ({total_qty}) exceeds remaining contracts ({remaining_qty})",
        )

    updated = await repos.trades.update_trade_targets(trade_uuid, merged)

    # Update IBKR TP limit orders: cancel removed auto targets, keep remaining
    if engine and engine._ibkr and trade.get("entry_order_id"):
        tp_oids = parse_tp_order_ids(trade.get("tp_order_ids"))
        if tp_oids:
            # Find which auto target levels survived the merge
            surviving_levels = {
                t.get("level") for t in merged if isinstance(t, dict) and t.get("origin") == "auto"
            }
            new_tp_order_ids = dict(tp_oids)
            for oid, meta in tp_oids.items():
                level = meta.get("level") if isinstance(meta, dict) else None
                if level not in surviving_levels:
                    await engine._ibkr.cancel_order(int(oid))
                    del new_tp_order_ids[oid]
                    log_info(f"Cancelled TP order {oid} ({level}) — target removed by edit")
            if new_tp_order_ids != tp_oids:
                await repos.trades.update_tp_order_ids(trade_uuid, new_tp_order_ids)

    # Log the manual edit to trade_logs
    logger = TradeLogger(repos)
    await logger.log_target_edited(
        trade_id=trade_uuid,
        old_price=old_value,
        new_price=new_value if isinstance(new_value, (int, float)) else new_manual[0]["points"],
        context_time=datetime.now(pytz.UTC),
    )

    # Publish trade update event (triggers WebSocket broadcast)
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
    trade_id: str, body: PriceStopLossUpdate, repos: Repositories = Depends(get_repositories)
) -> TradeUpdateResponse:
    """Update price-based stop loss. Body: {"price_stop_loss": 6000.00}"""
    trade_uuid = parse_uuid(trade_id, "trade_id")
    trade = await get_trade_or_error(repos, trade_uuid, required_status="open")

    from utils.instruments import round_price_for_ticker

    new_price = round_price_for_ticker(float(body.price_stop_loss), trade.get("ticker", "MES"))

    # Read current stop price for logging the previous value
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

    # Look up zone TVID for FVG boundary stops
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

    # Log the manual edit to trade_logs
    logger = TradeLogger(repos)
    now = datetime.now(pytz.UTC)
    await logger.log_stop_edited(
        trade_id=trade_uuid,
        old_price=old_value,
        new_price=new_price,
        context_time=now,
    )

    # Modify broker stop order if IBKR connected
    from main import _get_ibkr_client

    ibkr = _get_ibkr_client()
    if ibkr and updated:
        stop_oid = updated.get("stop_order_id")
        if stop_oid:
            await logger.modify_broker_stop(
                ibkr, trade_uuid, int(stop_oid), new_price, "manual edit", context_time=now
            )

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


# --- Advanced Trade Operations (TTS + Broadcast) ---


@router.patch("/{trade_id}/pending")
async def update_pending_trade(
    trade_id: str,
    body: PendingTradeUpdate,
    repos: Repositories = Depends(get_repositories),
):
    """Update a pending limit order."""
    from domain.types import PendingTradeUpdateInput

    trade_uuid = parse_uuid(trade_id, "trade_id")
    await get_trade_or_error(repos, trade_uuid, required_status="pending")

    # Build updates for repository method
    updates = PendingTradeUpdateInput(
        direction=body.direction,
        limit_price=body.limit_price,
        entry_price=body.limit_price,  # Also update entry_price for pending orders
        price_stop_loss=body.price_stop_loss,
        price_profit_target=body.price_profit_target,
    )

    # Check if any updates provided
    has_updates = any(
        [
            body.direction is not None,
            body.limit_price is not None,
            body.price_stop_loss is not None,
            body.price_profit_target is not None,
        ]
    )
    if not has_updates:
        raise ValidationError("No updates provided", code="NO_UPDATES")

    updated_trade = await repos.trades.update_pending_trade_fields(trade_uuid, updates)

    if not updated_trade:
        raise TradeNotFoundError(str(trade_uuid))

    limit_price = updated_trade.get("limit_price")
    log_info(f"Updated pending order: limit=${float(limit_price) if limit_price else 0:.2f}")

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
) -> PendingTradeResponse | ManualTradeOpenedResponse:
    """
    Manually open a trade without an alert.
    Bypasses confidence threshold and max trades check.
    Does not create alert or confidence entries.
    """
    # Check if market is open (respects allow_extended_hours from active profile)
    allow_extended = False
    from services.profile_config import get_profile_config_service

    pcs = get_profile_config_service()
    if pcs:
        try:
            mgmt = await pcs.get_management_settings()
            if mgmt:
                allow_extended = mgmt.allow_opening_trades_during_extended_hours
        except Exception:  # noqa: BLE001 - graceful fallback
            log_debug("Failed to load extended hours setting, using default")
    if not is_market_open(body.ticker, allow_extended_hours=allow_extended):
        raise ValidationError(
            "Cannot open trades outside market hours",
            code="MARKET_CLOSED",
        )

    # Validate ticker matches active profile's position ticker
    if pcs:
        try:
            pos_settings = await pcs.get_position_settings()
            if pos_settings and pos_settings.ticker:
                profile_ticker = normalize_ticker(pos_settings.ticker)
                if normalize_ticker(body.ticker) != profile_ticker:
                    raise ValidationError(
                        f"Ticker {body.ticker} does not match profile ticker {pos_settings.ticker}",
                        code="INVALID_TICKER",
                        details={"ticker": body.ticker, "profile_ticker": pos_settings.ticker},
                    )
        except ValidationError:
            raise
        except Exception:  # noqa: BLE001 - graceful fallback
            log_debug("Failed to validate ticker against profile, allowing")

    # Manual trades don't create alert entries or confidence records
    alert_id = None
    trade_alert_qualification_id = None

    # Determine order type from explicit field (no more price-diff heuristic)
    is_limit_order = body.order_type == "limit"

    if is_limit_order:
        current_price = price_cache.get(body.ticker, {}).get("price")
        price_display = f"${current_price:.2f}" if current_price is not None else "N/A"
        log_info(
            f"Creating pending {body.direction} order for {body.ticker} at ${body.price} (current: {price_display})"
        )

        try:
            # TradePendingEvent is published internally by trade_service.create_pending_trade()
            pending_trade = await engine.create_pending_trade(
                alert_id,
                {
                    "ticker": body.ticker,
                    "direction": body.direction,
                    "price": body.price,
                },
                limit_price=body.price,
                trade_alert_qualification_id=trade_alert_qualification_id,
                ticker=body.ticker,
                targets=[
                    TargetDict(points=t.points, quantity=t.quantity, level=t.level)
                    for t in body.targets
                ]
                if body.targets
                else None,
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

    # Open the trade immediately (market order)
    try:
        trade = await engine.open_manual_trade(
            ticker=body.ticker,
            direction=body.direction,
            price=body.price,
            targets=[
                TargetDict(points=t.points, quantity=t.quantity, level=t.level)
                for t in body.targets
            ]
            if body.targets
            else None,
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

    # Validate quantity before fetching price
    remaining = trade.get("remaining_quantity", trade.get("quantity", 1))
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

    # Get current ticker price
    ticker = trade.get("ticker")
    if not ticker:
        raise ValueError(f"Trade {trade_id} missing required 'ticker' field")
    ticker_price = await get_ticker_price(db, ticker)
    if not ticker_price:
        raise QuoteNotAvailableError(symbol=ticker, reason="No price available")
    current_price = Decimal(str(ticker_price))

    # Partial close: quantity specified and less than remaining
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

    # Full close (quantity omitted or == remaining)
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

    return {
        "status": "closed",
        "trade_id": trade_id,
        "exit_reason": "manual",
        "exit_price": float(current_price),
        "pnl_pct": float(closed["pnl_pct"]),
        "pnl_dollars": float(closed["pnl_dollars"]),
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
        # Get current price for this trade's ticker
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
            closed_trades.append(
                {
                    "trade_id": str(trade["id"]),
                    "exit_reason": "manual",
                    "pnl_pct": float(closed["pnl_pct"]),
                    "pnl_dollars": float(closed["pnl_dollars"]),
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

    # Get backtest_run_id from trade (if it's a backtest trade)
    backtest_run_id = trade.get("backtest_run_id")

    # Build log items with safe datetime access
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

    executions = await repos.trade_executions_ibkr.get_by_trade_id(trade_uuid)

    items = []
    for ex in executions:
        trade_id_val = ex.get("trade_id")
        commission = ex.get("commission")
        realized_pnl = ex.get("realized_pnl")
        items.append(
            {
                "id": str(ex["id"]),
                "exec_id": ex["exec_id"],
                "order_id": ex["order_id"],
                "trade_id": str(trade_id_val) if trade_id_val else None,
                "ticker": ex["ticker"],
                "side": ex["side"],
                "quantity": float(ex["quantity"]),
                "price": float(ex["price"]),
                "avg_price": float(ex["avg_price"]),
                "exchange": ex["exchange"],
                "commission": float(commission) if commission is not None else None,
                "realized_pnl": float(realized_pnl) if realized_pnl is not None else None,
                "executed_at": ex["executed_at"].isoformat(),
                "trade_direction": trade.get("direction"),
            }
        )

    return TradeExecutionsResponse(
        trade_id=trade_id,
        executions=items,
    )
