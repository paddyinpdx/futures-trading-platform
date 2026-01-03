"""
Positions Router

Endpoints for viewing open, closed, and historical trading positions.
"""

from datetime import datetime, timedelta
from decimal import Decimal

import pytz
from fastapi import APIRouter, Depends

from core.pnl_calculator import calculate_pnl
from utils.dependencies import get_db, get_trading_engine, get_schwab_clients
from utils.logger import log_warning
from utils.prices import (
    get_current_spx_price,
    get_spx_open_price,
    get_spx_open_price_timestamp,
    get_reference_close_price,
    get_ticker_price,
)

router = APIRouter(prefix="/positions", tags=["Positions"])


@router.get("/open")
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
        return {"error": str(e)}

    current_time = datetime.now(engine.tz).time()

    trades = await engine.get_open_trades()
    positions = []

    total_pnl_pct = 0
    total_pnl_dollars = 0

    for trade in trades:
        entry_option = float(trade["entry_option_price"])
        strike = Decimal(str(trade["strike"]))
        option_type = trade["option_type"]

        # Get Schwab client for this trade's account
        trade_client = engine.schwab_clients.get(trade.get("schwab_account"))

        # Track when the price was updated
        price_updated_at = None

        # Initialize quote to None
        quote = None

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
                    trade_client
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
            current_delta = float(quote.delta) if hasattr(quote, 'delta') and quote.delta else None
            current_iv = float(quote.iv) if hasattr(quote, 'iv') and quote.iv else None
            current_gamma = float(quote.gamma) if hasattr(quote, 'gamma') and quote.gamma else None

        positions.append({
            "id": str(trade["id"]),
            "opened_at": trade["opened_at"].isoformat(),
            "price_updated_at": price_updated_at.isoformat() if price_updated_at else None,
            "ticker": trade.get("ticker", "SPX"),
            "schwab_account": trade.get("schwab_account", "Demo"),
            "direction": trade.get("direction", "bullish" if trade["option_type"] == "call" else "bearish"),
            "option_type": trade["option_type"],
            "strike": float(trade["strike"]),
            "entry_price": float(trade["entry_price"]),
            "entry_option_price": entry_option,
            "entry_delta": float(trade["entry_delta"]) if trade.get("entry_delta") else None,
            "entry_iv": float(trade["entry_iv"]) if trade.get("entry_iv") else None,
            "entry_gamma": float(trade["entry_gamma"]) if trade.get("entry_gamma") else None,
            "current_price": current_price,
            "current_option_price": round(current_option, 2),
            "current_delta": current_delta,
            "current_iv": current_iv,
            "current_gamma": current_gamma,
            "exit_iv": None,
            "exit_gamma": None,
            "pnl_pct": round(pnl_pct),
            "pnl_dollars": round(pnl_dollars, 2),
            "peak_pnl_pct": round(peak_pnl_pct),
            "peak_pnl_dollars": round(peak_pnl_dollars, 2),
            "max_drawdown_pct": round(max_drawdown_pct),
            "max_drawdown_dollars": round(max_drawdown_dollars, 2),
            "profit_target": float(trade["profit_target_pct"]) if trade["profit_target_pct"] is not None else None,
            "stop_loss": float(trade["stop_loss_pct"]) if trade["stop_loss_pct"] is not None else None,
            "breakeven_triggered": trade.get("breakeven_triggered", False),
            "management_mode": trade.get("management_mode"),
            "is_live": trade.get("is_live", False),
            "tags": trade.get("tags", ""),
            "manual": trade.get("manual", False),
            "raw_confidence": int(trade.get("raw_score")) if trade.get("raw_score") is not None else None,
            "qualified_confidence": int(trade.get("qualified_score")) if trade.get("qualified_score") is not None else None,
            "qualification_details": trade.get("qualification_details"),
            "price_source": trade.get("price_source", "live"),
            "target_mode": trade.get("target_mode", "option_pct"),
            "spx_profit_target": float(trade["spx_profit_target"]) if trade.get("spx_profit_target") else None,
            "spx_stop_loss": float(trade["spx_stop_loss"]) if trade.get("spx_stop_loss") else None,
            "breakeven_mode": trade.get("breakeven_mode", "option_pct"),
            "spx_breakeven_price": float(trade["spx_breakeven_price"]) if trade.get("spx_breakeven_price") else None
        })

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
            "SPX": {
                "current": current_price,
                "reference": spx_close,
                "reference_type": "close"
            },
            "MES1": {
                "current": mes_current,
                "reference": mes_close,
                "reference_type": "close"
            },
            "MNQ1": {
                "current": mnq_current,
                "reference": mnq_close,
                "reference_type": "close"
            }
        }
    }


@router.get("/closed")
async def get_closed_positions(
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
):
    """Get closed positions from today."""
    # Get today's closed trades
    today_start = datetime.now(engine.tz).replace(hour=0, minute=0, second=0, microsecond=0)

    closed_trades = await db.fetch("""
        SELECT
            t.id, t.opened_at, t.closed_at, t.ticker, t.schwab_account, t.direction, t.option_type,
            t.strike, t.entry_price, t.exit_price, t.entry_option_price, t.exit_option_price,
            t.entry_delta, t.entry_iv, t.entry_gamma, t.exit_iv, t.exit_gamma,
            t.option_pnl_pct, t.option_pnl_dollars, t.exit_reason, t.management_mode,
            t.is_live, t.tags, t.manual, t.breakeven_triggered,
            t.peak_pnl_pct, t.max_drawdown_pct, t.price_source,
            t.profit_target_pct, t.stop_loss_pct,
            t.stop_loss_option_price, t.profit_target_option_price,
            t.target_mode, t.spx_profit_target, t.spx_stop_loss, t.breakeven_mode, t.spx_breakeven_price,
            c.raw_score, c.qualified_score, c.qualification_details
        FROM trades t
        LEFT JOIN trade_alert_confidences c ON t.confidence_id = c.id
        WHERE t.status = 'closed'
        AND t.closed_at >= $1
        ORDER BY t.closed_at DESC
    """, today_start)

    positions = []
    for trade in closed_trades:
        positions.append({
            "id": str(trade["id"]),
            "opened_at": trade["opened_at"].isoformat(),
            "closed_at": trade["closed_at"].isoformat() if trade["closed_at"] else None,
            "ticker": trade.get("ticker", "SPX"),
            "schwab_account": trade.get("schwab_account", "Demo"),
            "direction": trade.get("direction", "bullish" if trade["option_type"] == "call" else "bearish"),
            "option_type": trade["option_type"],
            "strike": float(trade["strike"]),
            "entry_price": float(trade["entry_price"]),
            "exit_price": float(trade["exit_price"]) if trade["exit_price"] else None,
            "entry_option_price": float(trade["entry_option_price"]),
            "entry_delta": float(trade["entry_delta"]) if trade.get("entry_delta") else None,
            "entry_iv": float(trade["entry_iv"]) if trade.get("entry_iv") else None,
            "entry_gamma": float(trade["entry_gamma"]) if trade.get("entry_gamma") else None,
            "exit_option_price": float(trade["exit_option_price"]) if trade["exit_option_price"] else None,
            "exit_iv": float(trade["exit_iv"]) if trade.get("exit_iv") else None,
            "exit_gamma": float(trade["exit_gamma"]) if trade.get("exit_gamma") else None,
            "pnl_pct": round(float(trade["option_pnl_pct"])) if trade["option_pnl_pct"] else 0,
            "pnl_dollars": round(float(trade["option_pnl_dollars"]), 2) if trade["option_pnl_dollars"] else 0,
            "peak_pnl_pct": round(float(trade["peak_pnl_pct"])) if trade["peak_pnl_pct"] else 0,
            "max_drawdown_pct": round(float(trade["max_drawdown_pct"])) if trade["max_drawdown_pct"] else 0,
            "profit_target": float(trade["profit_target_pct"]) if trade["profit_target_pct"] is not None else None,
            "stop_loss": float(trade["stop_loss_pct"]) if trade["stop_loss_pct"] is not None else None,
            "stop_loss_option_price": float(trade["stop_loss_option_price"]) if trade.get("stop_loss_option_price") else None,
            "profit_target_option_price": float(trade["profit_target_option_price"]) if trade.get("profit_target_option_price") else None,
            "exit_reason": trade.get("exit_reason", ""),
            "management_mode": trade.get("management_mode"),
            "breakeven_triggered": trade.get("breakeven_triggered", False),
            "is_live": trade.get("is_live", False),
            "tags": trade.get("tags", ""),
            "manual": trade.get("manual", False),
            "raw_confidence": int(trade.get("raw_score")) if trade.get("raw_score") is not None else None,
            "qualified_confidence": int(trade.get("qualified_score")) if trade.get("qualified_score") is not None else None,
            "qualification_details": trade.get("qualification_details"),
            "price_source": trade.get("price_source", "live"),
            "target_mode": trade.get("target_mode", "option_pct"),
            "spx_profit_target": float(trade["spx_profit_target"]) if trade.get("spx_profit_target") else None,
            "spx_stop_loss": float(trade["spx_stop_loss"]) if trade.get("spx_stop_loss") else None,
            "breakeven_mode": trade.get("breakeven_mode", "option_pct"),
            "spx_breakeven_price": float(trade["spx_breakeven_price"]) if trade.get("spx_breakeven_price") else None
        })

    return {"positions": positions, "count": len(positions)}


@router.get("/history")
async def get_position_history(
    date: str = None,
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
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
            return {"error": "Invalid date format. Use YYYY-MM-DD"}
    else:
        # Last 30 days
        date_end = datetime.now(engine.tz)
        date_start = date_end - timedelta(days=30)

    closed_trades = await db.fetch("""
        SELECT
            t.id, t.opened_at, t.closed_at, t.ticker, t.schwab_account, t.direction, t.option_type,
            t.strike, t.entry_price, t.exit_price, t.entry_option_price, t.exit_option_price,
            t.entry_delta, t.entry_iv, t.entry_gamma, t.exit_iv, t.exit_gamma,
            t.option_pnl_pct, t.option_pnl_dollars, t.exit_reason, t.management_mode,
            t.is_live, t.tags, t.manual, t.breakeven_triggered,
            t.peak_pnl_pct, t.max_drawdown_pct, t.price_source,
            c.raw_score, c.qualified_score, c.qualification_details
        FROM trades t
        LEFT JOIN trade_alert_confidences c ON t.confidence_id = c.id
        WHERE t.status = 'closed'
        AND t.closed_at >= $1
        AND t.closed_at <= $2
        ORDER BY t.closed_at DESC
    """, date_start, date_end)

    positions = []
    for trade in closed_trades:
        entry_option = float(trade["entry_option_price"])
        peak_pnl_pct = float(trade["peak_pnl_pct"]) if trade["peak_pnl_pct"] else 0
        max_drawdown_pct = float(trade["max_drawdown_pct"]) if trade["max_drawdown_pct"] else 0

        # Calculate dollar values from percentages
        peak_pnl_dollars = (peak_pnl_pct / 100) * entry_option * 100
        max_drawdown_dollars = (max_drawdown_pct / 100) * entry_option * 100

        positions.append({
            "id": str(trade["id"]),
            "opened_at": trade["opened_at"].isoformat(),
            "closed_at": trade["closed_at"].isoformat() if trade["closed_at"] else None,
            "ticker": trade.get("ticker", "SPX"),
            "schwab_account": trade.get("schwab_account", "Demo"),
            "direction": trade.get("direction", "bullish" if trade["option_type"] == "call" else "bearish"),
            "option_type": trade["option_type"],
            "strike": float(trade["strike"]),
            "entry_price": float(trade["entry_price"]),
            "exit_price": float(trade["exit_price"]) if trade["exit_price"] else None,
            "entry_option_price": entry_option,
            "entry_delta": float(trade["entry_delta"]) if trade.get("entry_delta") else None,
            "entry_iv": float(trade["entry_iv"]) if trade.get("entry_iv") else None,
            "entry_gamma": float(trade["entry_gamma"]) if trade.get("entry_gamma") else None,
            "exit_option_price": float(trade["exit_option_price"]) if trade["exit_option_price"] else None,
            "exit_iv": float(trade["exit_iv"]) if trade.get("exit_iv") else None,
            "exit_gamma": float(trade["exit_gamma"]) if trade.get("exit_gamma") else None,
            "pnl_pct": round(float(trade["option_pnl_pct"])) if trade["option_pnl_pct"] else 0,
            "pnl_dollars": round(float(trade["option_pnl_dollars"]), 2) if trade["option_pnl_dollars"] else 0,
            "peak_pnl_pct": round(peak_pnl_pct),
            "peak_pnl_dollars": round(peak_pnl_dollars, 2),
            "max_drawdown_pct": round(max_drawdown_pct),
            "max_drawdown_dollars": round(max_drawdown_dollars, 2),
            "exit_reason": trade.get("exit_reason", ""),
            "management_mode": trade.get("management_mode"),
            "breakeven_triggered": trade.get("breakeven_triggered", False),
            "is_live": trade.get("is_live", False),
            "tags": trade.get("tags", ""),
            "manual": trade.get("manual", False),
            "raw_confidence": int(trade.get("raw_score")) if trade.get("raw_score") is not None else None,
            "qualified_confidence": int(trade.get("qualified_score")) if trade.get("qualified_score") is not None else None,
            "qualification_details": trade.get("qualification_details"),
            "price_source": trade.get("price_source", "live"),
        })

    return {"positions": positions, "count": len(positions)}


@router.get("/summary")
async def get_positions_summary(
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
    schwab_clients=Depends(get_schwab_clients),
):
    """Get position summary stats for dashboard."""
    # Get current SPX price from Schwab (live data, not stale price_snapshots)
    try:
        current_price = await get_current_spx_price(db, engine)
    except ValueError as e:
        return {"error": str(e)}

    current_time = datetime.now(engine.tz).time()

    # Get open trades
    trades = await engine.get_open_trades()

    total_pnl_dollars = 0
    breakeven_count = 0

    # Calculate P&L for open positions
    for trade in trades:
        entry_option = float(trade["entry_option_price"])
        strike = Decimal(str(trade["strike"]))
        option_type = trade["option_type"]

        if trade.get("breakeven_triggered", False):
            breakeven_count += 1

        # For simulated/demo trades, use entry price (P&L = 0)
        if trade.get("price_source") == "simulated":
            current_option = entry_option
        else:
            # Get the Schwab client for this trade's account
            account_name = trade.get("schwab_account", "Demo")
            trade_client = schwab_clients.get(account_name)

            try:
                quote = await engine._get_option_quote(
                    Decimal(str(current_price)),
                    strike,
                    option_type,
                    current_time,
                    option_symbol=trade.get("option_symbol"),
                    schwab_client=trade_client
                )
                current_option = float(quote.price)
            except (ValueError, Exception) as e:
                # If we can't get live price (e.g., Schwab auth error), use entry price
                log_warning(f"Failed to get live option price for summary: {e}")
                current_option = entry_option

        pnl_dollars = (current_option - entry_option) * 100
        total_pnl_dollars += pnl_dollars

    # Add P&L from closed trades today
    today_start = datetime.now(engine.tz).replace(hour=0, minute=0, second=0, microsecond=0)
    closed_trades = await db.fetch("""
        SELECT option_pnl_dollars
        FROM trades
        WHERE status = 'closed'
        AND closed_at >= $1
    """, today_start)

    closed_count = len(closed_trades)
    for trade in closed_trades:
        if trade["option_pnl_dollars"] is not None:
            total_pnl_dollars += float(trade["option_pnl_dollars"])

    return {
        "open_count": len(trades),
        "closed_count": closed_count,
        "breakeven_count": breakeven_count,
        "total_pnl_dollars": round(total_pnl_dollars, 2)
    }
