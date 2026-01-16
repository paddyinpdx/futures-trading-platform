"""
Positions Router

Endpoints for viewing open, closed, and historical trading positions.
"""

from datetime import datetime, timedelta
from decimal import Decimal

import pytz
from fastapi import APIRouter, Depends

from core.pnl_calculator import calculate_pnl
from repositories import Repositories
from utils.dependencies import (
    get_db,
    get_repositories,
    get_schwab_clients,
    get_trading_engine,
)
from utils.exceptions import QuoteNotAvailableError, ValidationError
from utils.logger import log_warning
from utils.prices import (
    get_current_spx_price,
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
    build_quote_source_metadata,
    transform_base_trade_fields,
    transform_closed_position,
    transform_history_position,
    transform_target_fields,
)

router = APIRouter(prefix="/positions", tags=["Positions"])


@router.get("/open", response_model=OpenPositionsResponse)
async def get_open_positions(
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
    schwab_clients=Depends(get_schwab_clients),
):
    """Get open positions with current P&L."""
    # Get current SPX price from Schwab (live data, not stale price_snapshots)
    try:
        current_price = await get_current_spx_price(db, engine)
    except ValueError as e:
        raise QuoteNotAvailableError(symbol="SPX", reason=str(e))

    current_time = datetime.now(engine.tz).time()

    # Only show today's trades on dashboard
    today_start = datetime.now(engine.tz).replace(hour=0, minute=0, second=0, microsecond=0)
    trades = await engine.get_open_trades(today_start=today_start)
    positions = []

    total_pnl_pct = 0
    total_pnl_dollars = 0

    for trade in trades:
        instrument_type = trade.get("instrument_type", "option")

        # Get Schwab client for this trade's account
        trade_client = engine.schwab_clients.get(trade.get("trading_account"))

        # Track when the price was updated
        price_updated_at = None

        # Initialize quote to None
        quote = None

        # Branch on instrument type for P&L calculation
        if instrument_type == "future":
            # Futures: P&L from underlying price change
            entry_price = float(trade["entry_price"])
            ticker = trade.get("ticker", "MES1")
            ticker_current_price = await get_ticker_price(db, ticker) or entry_price
            entry_option = entry_price  # Use entry_price for P&L calculation base
            current_option = ticker_current_price
            # P&L calculation: (current - entry) / entry * 100
            pnl_pct = ((ticker_current_price - entry_price) / entry_price) * 100
            if trade.get("direction") == "bearish":
                pnl_pct = -pnl_pct  # Reverse for shorts
            contract_multiplier = trade.get("contract_multiplier", 5)
            pnl_dollars = (ticker_current_price - entry_price) * contract_multiplier
            if trade.get("direction") == "bearish":
                pnl_dollars = -pnl_dollars
        else:
            # Options: original logic
            entry_option = float(trade["entry_option_price"])
            strike = Decimal(str(trade["strike"]))
            option_type = trade["option_type"]

            # For simulated/demo trades, just use entry option price (shows at entry state)
            if trade.get("price_source") == "simulated":
                # Demo/historical trade: show at entry state with P&L = 0
                current_option = entry_option
                price_updated_at = None  # Don't show age for simulated trades
            else:
                # Live trade: get current option price from live data
                try:
                    quote = await engine._get_option_quote(
                        Decimal(str(current_price)),
                        strike,
                        option_type,
                        current_time,
                        trade.get("option_symbol"),
                        trade_client,
                    )
                    current_option = float(quote.price)
                    price_updated_at = datetime.now(pytz.UTC)
                except (ValueError, Exception) as e:
                    log_warning(f"Failed to get live option price for trade {trade['id']}: {e}")
                    current_option = entry_option
                    price_updated_at = None

            _, pnl_pct, pnl_dollars = calculate_pnl(entry_option, current_option, use_decimal=False)

        total_pnl_pct += pnl_pct
        total_pnl_dollars += pnl_dollars

        # Calculate peak/drawdown in dollars
        peak_pnl_pct = float(trade.get("peak_pnl_pct", 0) or 0)
        max_drawdown_pct = float(trade.get("max_drawdown_pct", 0) or 0)

        # Current P&L might exceed stored peak (peak only updates on price snapshots)
        if pnl_pct > peak_pnl_pct:
            peak_pnl_pct = pnl_pct

        peak_pnl_dollars = (peak_pnl_pct / 100) * entry_option * 100
        max_drawdown_dollars = (max_drawdown_pct / 100) * entry_option * 100

        # Calculate current Greeks for live trades
        current_delta = None
        current_iv = None
        current_gamma = None

        if trade.get("price_source") != "simulated" and quote is not None:
            current_delta = float(quote.delta) if hasattr(quote, "delta") and quote.delta else None
            current_iv = float(quote.iv) if hasattr(quote, "iv") and quote.iv else None
            current_gamma = float(quote.gamma) if hasattr(quote, "gamma") and quote.gamma else None

        # Build position dict from base fields + open-specific fields
        position = transform_base_trade_fields(trade)
        position["entry_option_price"] = entry_option
        position["price_updated_at"] = price_updated_at.isoformat() if price_updated_at else None

        # Current price/quote fields (open positions only)
        position["current_price"] = current_price
        position["current_option_price"] = round(current_option, 2)
        position["current_delta"] = current_delta
        position["current_iv"] = current_iv
        position["current_gamma"] = current_gamma
        position["exit_iv"] = None
        position["exit_gamma"] = None

        # Quote source metadata
        position["current_quote_source"] = build_quote_source_metadata(quote)
        # entry_quote_source is already set by transform_base_trade_fields with safe_jsonb parsing
        position["exit_quote_source"] = None  # Open positions don't have exit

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

    # Get previous close prices from levels table for all tickers
    spx_close = await get_reference_close_price(db, "SPX")
    mes_current = await get_ticker_price(db, "MES1")
    mes_close = await get_reference_close_price(db, "MES1")
    mnq_current = await get_ticker_price(db, "MNQ1")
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
            "SPX": {"current": current_price, "reference": spx_close, "reference_type": "close"},
            "MES1": {"current": mes_current, "reference": mes_close, "reference_type": "close"},
            "MNQ1": {"current": mnq_current, "reference": mnq_close, "reference_type": "close"},
        },
    }


@router.get("/closed", response_model=ClosedPositionsResponse)
async def get_closed_positions(
    engine=Depends(get_trading_engine),
    repos: Repositories = Depends(get_repositories),
):
    """
    Get closed positions from today.

    Uses Repositories.get_closed_trades_for_dashboard() which applies the rule:
    - If a backtest run exists for today, show only trades from the LATEST run
    - Otherwise, show all closed trades from today
    """
    today = datetime.now(engine.tz).date()
    today_start = datetime.now(engine.tz).replace(hour=0, minute=0, second=0, microsecond=0)

    closed_trades = await repos.get_closed_trades_for_dashboard(today, today_start)
    positions = [transform_closed_position(trade) for trade in closed_trades]

    return {"positions": positions, "count": len(positions)}


@router.get("/history", response_model=PositionHistoryResponse)
async def get_position_history(
    date: str = None,
    engine=Depends(get_trading_engine),
    repos: Repositories = Depends(get_repositories),
):
    """
    Get historical closed positions by date.

    Query params:
        date: Date to fetch trades from (YYYY-MM-DD format). If not provided, returns last 30 days.

    Returns:
        {"positions": [...], "count": N}
    """
    # Parse date or use last 30 days
    if date:
        try:
            target_date = datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=engine.tz)
            date_start = target_date.replace(hour=0, minute=0, second=0, microsecond=0)
            date_end = target_date.replace(hour=23, minute=59, second=59, microsecond=999999)
        except ValueError:
            raise ValidationError(
                "Invalid date format. Use YYYY-MM-DD",
                code="INVALID_DATE_FORMAT",
                details={"field": "date", "value": date},
            )
    else:
        # Last 30 days
        date_end = datetime.now(engine.tz)
        date_start = date_end - timedelta(days=30)

    closed_trades = await repos.trades.get_closed_trades_by_date_range(date_start, date_end)

    positions = []
    for trade in closed_trades:
        instrument_type = trade.get("instrument_type", "option")
        peak_pnl_pct = float(trade["peak_pnl_pct"]) if trade["peak_pnl_pct"] else 0
        max_drawdown_pct = float(trade["max_drawdown_pct"]) if trade["max_drawdown_pct"] else 0

        # Calculate dollar values from percentages based on instrument type
        if instrument_type == "future":
            # Futures: use entry_price and contract_multiplier
            entry_price = float(trade["entry_price"])
            contract_multiplier = trade.get("contract_multiplier", 5)
            peak_pnl_dollars = (peak_pnl_pct / 100) * entry_price * contract_multiplier
            max_drawdown_dollars = (max_drawdown_pct / 100) * entry_price * contract_multiplier
        else:
            # Options: use entry_option_price * 100 (contract size)
            entry_option = float(trade["entry_option_price"])
            peak_pnl_dollars = (peak_pnl_pct / 100) * entry_option * 100
            max_drawdown_dollars = (max_drawdown_pct / 100) * entry_option * 100

        positions.append(
            transform_history_position(
                trade, peak_pnl_pct, peak_pnl_dollars, max_drawdown_pct, max_drawdown_dollars
            )
        )

    return {"positions": positions, "count": len(positions)}


@router.get("/summary", response_model=PositionsSummaryResponse)
async def get_positions_summary(
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
    schwab_clients=Depends(get_schwab_clients),
    repos: Repositories = Depends(get_repositories),
):
    """Get position summary stats for dashboard."""
    # Get current SPX price from Schwab (live data, not stale price_snapshots)
    try:
        current_price = await get_current_spx_price(db, engine)
    except ValueError as e:
        raise QuoteNotAvailableError(symbol="SPX", reason=str(e))

    current_time = datetime.now(engine.tz).time()

    # Only show today's trades on dashboard
    today_start = datetime.now(engine.tz).replace(hour=0, minute=0, second=0, microsecond=0)

    # Get open trades
    trades = await engine.get_open_trades(today_start=today_start)

    total_pnl_dollars = 0
    breakeven_count = 0

    # Calculate P&L for open positions
    for trade in trades:
        instrument_type = trade.get("instrument_type", "option")

        if trade.get("breakeven_triggered", False):
            breakeven_count += 1

        # Branch on instrument type for P&L calculation
        if instrument_type == "future":
            # Futures: P&L from underlying price change
            entry_price = float(trade["entry_price"])
            ticker = trade.get("ticker", "MES1")
            ticker_current_price = await get_ticker_price(db, ticker) or entry_price
            contract_multiplier = trade.get("contract_multiplier", 5)
            pnl_dollars = (ticker_current_price - entry_price) * contract_multiplier
            if trade.get("direction") == "bearish":
                pnl_dollars = -pnl_dollars
        else:
            # Options: original logic
            entry_option = float(trade["entry_option_price"])
            strike = Decimal(str(trade["strike"]))
            option_type = trade["option_type"]

            # For simulated/demo trades, use entry price (P&L = 0)
            if trade.get("price_source") == "simulated":
                current_option = entry_option
            else:
                # Get the Schwab client for this trade's account
                account_name = trade["trading_account"]
                trade_client = schwab_clients.get(account_name)

                try:
                    quote = await engine._get_option_quote(
                        Decimal(str(current_price)),
                        strike,
                        option_type,
                        current_time,
                        option_symbol=trade.get("option_symbol"),
                        schwab_client=trade_client,
                    )
                    current_option = float(quote.price)
                except (ValueError, Exception) as e:
                    # If we can't get live price (e.g., Schwab auth error), use entry price
                    log_warning(f"Failed to get live option price for summary: {e}")
                    current_option = entry_option

            pnl_dollars = (current_option - entry_option) * 100

        total_pnl_dollars += pnl_dollars

    # Add P&L from closed trades today (using single source of truth for backtest filtering)
    today_date = datetime.now(engine.tz).date()
    closed_trades = await repos.get_closed_trades_for_dashboard(today_date, today_start)

    closed_count = len(closed_trades)
    for trade in closed_trades:
        if trade.get("pnl_dollars") is not None:
            total_pnl_dollars += float(trade["pnl_dollars"])

    return {
        "open_count": len(trades),
        "closed_count": closed_count,
        "breakeven_count": breakeven_count,
        "total_pnl_dollars": round(total_pnl_dollars, 2),
    }
