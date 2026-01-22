"""
Positions Router

Endpoints for viewing open, closed, and historical trading positions.
"""

from datetime import datetime

import pytz
from fastapi import APIRouter, Depends

from repositories import Repositories
from utils.dependencies import (
    get_db,
    get_repositories,
    get_trading_engine,
)
from utils.exceptions import ValidationError
from utils.prices import (
    get_reference_close_price,
    get_spx_open_price,
    get_spx_open_price_timestamp,
    get_ticker_price,
)
from schemas.responses import (
    ClosedPositionsResponse,
    OpenPositionsResponse,
    PositionHistoryResponse,
    PositionsSummaryResponse,
)
from utils.transformers import (
    transform_base_trade_fields,
    transform_closed_position,
    transform_history_position,
    transform_target_fields,
)

router = APIRouter(prefix="/positions", tags=["Positions"])


@router.get("/open", response_model=OpenPositionsResponse, summary="Open Positions")
async def get_open_positions(
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
    repos: Repositories = Depends(get_repositories),
):
    """Open positions with current P&L."""
    # Only show today's trades on dashboard
    today_start = datetime.now(engine.tz).replace(hour=0, minute=0, second=0, microsecond=0)
    today_date = today_start.date()

    # Apply backtest run filtering (same logic as closed trades):
    # - If a backtest run exists for today, show only open trades from that run
    # - Otherwise, show only non-backtest open trades (live/sim)
    latest_run = await repos.backtest_runs.get_latest_for_date(today_date)

    if latest_run:
        trades = await repos.trades.get_open_trades_by_run_id(
            latest_run["id"], today_start=today_start
        )
    else:
        trades = await repos.trades.get_open_trades_non_backtest(today_start=today_start)

    positions = []

    total_pnl_pct = 0
    total_pnl_dollars = 0

    # Get a reference price for the header (use MES1 as default)
    current_price = (
        (await engine.price_provider.get_price("MES1") if engine.price_provider else None)
        or await get_ticker_price(db, "MES1")
        or 0
    )

    for trade in trades:
        # P&L from underlying price change
        entry_price = float(trade["entry_price"])
        ticker = trade.get("ticker", "MES1")
        # Get current price from DB
        ticker_current_price = (
            (await engine.price_provider.get_price(ticker) if engine.price_provider else None)
            or await get_ticker_price(db, ticker)
            or entry_price
        )

        # P&L calculation: (current - entry) / entry * 100
        pnl_pct = ((ticker_current_price - entry_price) / entry_price) * 100 if entry_price else 0
        if trade.get("direction") == "short":
            pnl_pct = -pnl_pct  # Reverse for shorts

        from utils.instruments import get_contract_multiplier

        contract_multiplier = get_contract_multiplier(ticker)
        pnl_dollars = (ticker_current_price - entry_price) * contract_multiplier
        if trade.get("direction") == "short":
            pnl_dollars = -pnl_dollars

        total_pnl_pct += pnl_pct
        total_pnl_dollars += pnl_dollars

        # Calculate peak/drawdown in dollars
        peak_pnl_pct = float(trade.get("peak_pnl_pct", 0) or 0)
        max_drawdown_pct = float(trade.get("max_drawdown_pct", 0) or 0)

        # Current P&L might exceed stored peak (peak only updates on price snapshots)
        if pnl_pct > peak_pnl_pct:
            peak_pnl_pct = pnl_pct

        peak_pnl_dollars = (peak_pnl_pct / 100) * entry_price * contract_multiplier
        max_drawdown_dollars = (max_drawdown_pct / 100) * entry_price * contract_multiplier

        # Build position dict from base fields + open-specific fields
        position = transform_base_trade_fields(trade)
        position["price_updated_at"] = datetime.now(pytz.UTC).isoformat()

        # Current price
        position["current_price"] = round(ticker_current_price, 2)

        # Calculated P&L fields
        position["pnl_pct"] = round(pnl_pct)
        position["pnl_dollars"] = round(pnl_dollars, 2)
        position["peak_pnl_pct"] = round(peak_pnl_pct)
        position["peak_pnl_dollars"] = round(peak_pnl_dollars, 2)
        position["max_drawdown_pct"] = round(max_drawdown_pct)
        position["max_drawdown_dollars"] = round(max_drawdown_dollars, 2)

        # Target/stop fields
        position.update(transform_target_fields(trade))

        positions.append(position)

    # Get opening price (cached, fetched only once per day)
    open_price = get_spx_open_price(engine)
    open_price_timestamp = get_spx_open_price_timestamp()

    # Get current prices from DB, previous close from levels table
    async def get_live_price(ticker: str):
        return await engine.price_provider.get_price(ticker) if engine.price_provider else None

    spx_current = await get_live_price("SPX") or await get_ticker_price(db, "SPX")
    spx_close = await get_reference_close_price(db, "SPX")
    mes_current = await get_live_price("MES1") or await get_ticker_price(db, "MES1")
    mes_close = await get_reference_close_price(db, "MES1")
    mnq_current = await get_live_price("MNQ1") or await get_ticker_price(db, "MNQ1")
    mnq_close = await get_reference_close_price(db, "MNQ1")

    return {
        "current_price": current_price,
        "open_price": open_price,
        "open_price_timestamp": open_price_timestamp.isoformat() if open_price_timestamp else None,
        "price_time": datetime.now(pytz.UTC).isoformat(),
        "open_positions": len(positions),
        "positions": positions,
        "total_pnl_pct": round(total_pnl_pct),
        "total_pnl_dollars": round(total_pnl_dollars, 2),
        "ticker_prices": {
            "SPX": {"current": spx_current, "reference": spx_close, "reference_type": "close"},
            "MES1": {"current": mes_current, "reference": mes_close, "reference_type": "close"},
            "MNQ1": {"current": mnq_current, "reference": mnq_close, "reference_type": "close"},
        },
    }


@router.get("/closed", response_model=ClosedPositionsResponse, summary="Closed Positions")
async def get_closed_positions(
    engine=Depends(get_trading_engine),
    repos: Repositories = Depends(get_repositories),
):
    """
    Closed positions from today.

    Uses Repositories.get_closed_trades_for_dashboard() which applies the rule:
    - If a backtest run exists for today, show only trades from the LATEST run
    - Otherwise, show all closed trades from today
    """
    today = datetime.now(engine.tz).date()
    today_start = datetime.now(engine.tz).replace(hour=0, minute=0, second=0, microsecond=0)

    closed_trades = await repos.get_closed_trades_for_dashboard(today, today_start)
    positions = [transform_closed_position(trade) for trade in closed_trades]

    return {"positions": positions, "count": len(positions)}


@router.get("/history", response_model=PositionHistoryResponse, summary="Position History")
async def get_position_history(
    date: str = None,
    engine=Depends(get_trading_engine),
    repos: Repositories = Depends(get_repositories),
):
    """
    Historical closed positions by date.

    Uses the same "latest backtest run only" logic as /positions/closed:
    - If a backtest run exists for the requested date, show only trades from the latest run
    - Otherwise, show all closed trades from that date

    Query params:
        date: Date to fetch trades from (YYYY-MM-DD format). Required.

    Returns:
        {"positions": [...], "count": N}
    """
    if not date:
        raise ValidationError(
            "Date parameter is required. Use YYYY-MM-DD format.",
            code="MISSING_DATE",
            details={"field": "date"},
        )

    try:
        target_date = datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=engine.tz)
        date_start = target_date.replace(hour=0, minute=0, second=0, microsecond=0)
    except ValueError:
        raise ValidationError(
            "Invalid date format. Use YYYY-MM-DD",
            code="INVALID_DATE_FORMAT",
            details={"field": "date", "value": date},
        )

    # Use the same logic as /positions/closed: latest backtest run only
    closed_trades = await repos.get_closed_trades_for_date(target_date.date(), date_start)

    positions = []
    for trade in closed_trades:
        peak_pnl_pct = float(trade["peak_pnl_pct"]) if trade["peak_pnl_pct"] else 0
        max_drawdown_pct = float(trade["max_drawdown_pct"]) if trade["max_drawdown_pct"] else 0

        # Calculate dollar values from percentages
        entry_price = float(trade["entry_price"]) if trade.get("entry_price") else 0
        ticker = trade.get("ticker", "MES1")
        from utils.instruments import get_contract_multiplier

        contract_multiplier = get_contract_multiplier(ticker)
        peak_pnl_dollars = (peak_pnl_pct / 100) * entry_price * contract_multiplier
        max_drawdown_dollars = (max_drawdown_pct / 100) * entry_price * contract_multiplier

        positions.append(
            transform_history_position(
                trade, peak_pnl_pct, peak_pnl_dollars, max_drawdown_pct, max_drawdown_dollars
            )
        )

    return {"positions": positions, "count": len(positions)}


@router.get("/summary", response_model=PositionsSummaryResponse, summary="Positions Summary")
async def get_positions_summary(
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
    repos: Repositories = Depends(get_repositories),
):
    """Position summary stats for dashboard."""
    # Only show today's trades on dashboard
    today_start = datetime.now(engine.tz).replace(hour=0, minute=0, second=0, microsecond=0)

    # Get open trades
    trades = await engine.get_open_trades(today_start=today_start)

    total_pnl_dollars = 0
    breakeven_count = 0

    # Calculate P&L for open positions
    for trade in trades:
        if trade.get("breakeven_triggered", False):
            breakeven_count += 1

        # P&L from underlying price change
        entry_price = float(trade["entry_price"])
        ticker = trade.get("ticker", "MES1")
        # Get current price from DB
        ticker_current_price = (
            (await engine.price_provider.get_price(ticker) if engine.price_provider else None)
            or await get_ticker_price(db, ticker)
            or entry_price
        )
        from utils.instruments import get_contract_multiplier

        contract_multiplier = get_contract_multiplier(ticker)
        pnl_dollars = (ticker_current_price - entry_price) * contract_multiplier
        if trade.get("direction") == "short":
            pnl_dollars = -pnl_dollars

        total_pnl_dollars += pnl_dollars

    # Get closed trades for display (uses latest backtest run logic)
    today_date = datetime.now(engine.tz).date()
    closed_trades = await repos.get_closed_trades_for_dashboard(today_date, today_start)
    closed_count = len(closed_trades)

    # Calculate P&L from closed trades (includes backtest trades from grid)
    max_closed_at = None
    has_backtest_trades = False
    for trade in closed_trades:
        if trade.get("pnl_dollars") is not None:
            total_pnl_dollars += float(trade["pnl_dollars"])
        # Track if these are backtest trades and find max closed_at
        if trade.get("backtest_run_id"):
            has_backtest_trades = True
            closed_at = trade.get("closed_at")
            if closed_at and (max_closed_at is None or closed_at > max_closed_at):
                max_closed_at = closed_at

    # If there were backtest trades, also include any non-backtest trades
    # created AFTER the backtest completed (to capture live trades that followed)
    if has_backtest_trades and max_closed_at:
        additional_trades = await repos.trades.get_non_backtest_closed_pnl_after(
            max_closed_at, today_start
        )
        for trade in additional_trades:
            if trade.get("pnl_dollars") is not None:
                total_pnl_dollars += float(trade["pnl_dollars"])

    return {
        "open_count": len(trades),
        "closed_count": closed_count,
        "breakeven_count": breakeven_count,
        "total_pnl_dollars": round(total_pnl_dollars, 2),
    }


@router.get("/summary/historical", summary="Historical Summary")
async def get_historical_summary(
    date: str,
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
    repos: Repositories = Depends(get_repositories),
):
    """
    Position summary for a historical date.

    Used by the UI when viewing historical data (time travel mode).

    Args:
        date: Date in YYYY-MM-DD format

    Returns:
        P&L summary for that date
    """
    try:
        target_date = datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=engine.tz)
    except ValueError:
        raise ValidationError(
            "Invalid date format. Use YYYY-MM-DD",
            code="INVALID_DATE_FORMAT",
            details={"field": "date", "value": date},
        )

    date_start = target_date.replace(hour=0, minute=0, second=0, microsecond=0)

    # Get closed trades for this date (uses latest backtest run only logic)
    closed_trades = await repos.get_closed_trades_for_date(target_date.date(), date_start)

    total_pnl_dollars = 0
    wins = 0
    losses = 0

    for trade in closed_trades:
        pnl = float(trade.get("pnl_dollars") or 0)
        total_pnl_dollars += pnl
        if pnl >= 0:
            wins += 1
        else:
            losses += 1

    return {
        "date": date,
        "closed_count": len(closed_trades),
        "wins": wins,
        "losses": losses,
        "total_pnl_dollars": round(total_pnl_dollars, 2),
    }


@router.get("/prices/closing", summary="Closing Prices")
async def get_closing_prices(
    date: str,
    tickers: str = "SPX,MES1,MNQ1",
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
):
    """
    Closing prices for a historical date.

    Used by the UI header when viewing historical data.

    Args:
        date: Date in YYYY-MM-DD format
        tickers: Comma-separated list of tickers (default: SPX,MES1,MNQ1)

    Returns:
        Dict of ticker -> closing price
    """
    try:
        target_date = datetime.strptime(date, "%Y-%m-%d").date()
    except ValueError:
        raise ValidationError(
            "Invalid date format. Use YYYY-MM-DD",
            code="INVALID_DATE_FORMAT",
            details={"field": "date", "value": date},
        )

    ticker_list = [t.strip() for t in tickers.split(",")]
    results = {}

    for ticker in ticker_list:
        # Get last price of the day from prices table
        row = await db.fetchrow(
            """
            SELECT price, created_at
            FROM prices
            WHERE ticker = $1
              AND DATE(created_at AT TIME ZONE $2) = $3
            ORDER BY created_at DESC
            LIMIT 1
            """,
            ticker,
            str(engine.tz),
            target_date,
        )

        if row:
            results[ticker] = {
                "close": float(row["price"]),
                "timestamp": row["created_at"].isoformat(),
            }
        else:
            results[ticker] = {
                "close": None,
                "timestamp": None,
            }

    return {
        "date": date,
        "prices": results,
    }
