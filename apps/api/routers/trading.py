"""
Trading Router

Handles trade CRUD operations, pending orders, and trade parameter updates.
"""

from datetime import datetime
from decimal import Decimal
from typing import Optional
from uuid import UUID

import pytz

from fastapi import APIRouter, Depends

from repositories import Repositories
from schemas.responses import (
    CancelTradeResponse,
    CloseAllResponse,
    ConfirmTradeResponse,
    FromAlertTradeResponse,
    ManualTradeOpenedResponse,
    OpenTradesResponse,
    PendingTradeResponse,
    PendingTradesResponse,
    TradeClosedResponse,
    TradeUpdateResponse,
)
from schemas.trading import (
    ConfirmTradeRequest,
    ManualTradeRequest,
    PendingTradeUpdate,
    PriceProfitTargetUpdate,
    PriceStopLossUpdate,
    ProfitTargetUpdate,
    StopLossUpdate,
)
from events import (
    TradeClosedEvent,
    TradeOpenedEvent,
    TradePendingEvent,
    TradeSettingsChangedEvent,
    get_event_bus,
)
from utils.instruments import (
    get_market_status,
    is_market_closed,
    is_market_hours_for_ticker,
    normalize_ticker,
)
from utils.dependencies import (
    get_db,
    get_price_cache,
    get_repositories,
    get_trading_engine,
)
from utils.exceptions import (
    AlertNotFoundError,
    ConflictError,
    InvalidTradeOperationError,
    QuoteNotAvailableError,
    ServiceUnavailableError,
    TradeNotFoundError,
    ValidationError,
)
from utils.logger import log_error, log_info
from utils.prices import get_ticker_price
from utils.transformers import transform_open_trade, transform_pending_trade
from utils.validation import parse_uuid, safe_float

router = APIRouter(prefix="/trades", tags=["Trades"])


@router.get("/market-status")
async def check_market_status(date: Optional[str] = None, ticker: str = "SPX"):
    """
    Get market status - either current status or for a specific date.

    This is the SINGLE SOURCE OF TRUTH for market open/closed status.
    Frontend should use this instead of local isMarketOpen() functions.

    Args:
        date: Optional date string in YYYY-MM-DD format. If not provided, returns current status.
        ticker: Symbol to check (default SPX). Affects holiday calendar (NYSE vs CME).

    Returns:
        Without date param (current status):
            is_open: True if market is open RIGHT NOW
            is_trading_day: True if today is a trading day
            market_open: ISO datetime when market opens/opened today
            market_close: ISO datetime when market closes/closed today
            reason: Reason for closure if closed (e.g., "Weekend", "Martin Luther King Jr. Day")

        With date param (date check):
            is_closed: True if market is closed on that date
            is_trading_day: True if that date is a trading day
            reason: Reason for closure if closed
    """
    if date is None:
        # Return current market status
        return get_market_status(ticker)

    # Check specific date (legacy behavior)
    from datetime import datetime as dt

    try:
        check_date = dt.strptime(date, "%Y-%m-%d").date()
    except ValueError:
        return {
            "is_closed": False,
            "is_trading_day": True,
            "reason": None,
            "error": "Invalid date format",
        }

    is_closed, reason = is_market_closed(check_date, ticker)
    return {"is_closed": is_closed, "is_trading_day": not is_closed, "reason": reason}


# --- Trade-specific helpers ---


async def get_trade_or_error(
    repos: Repositories, trade_uuid: UUID, required_status: Optional[str] = None
) -> dict:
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


# --- Endpoints ---


@router.get("", response_model=OpenTradesResponse)
async def get_trades(engine=Depends(get_trading_engine)) -> OpenTradesResponse:
    """Get open trades for today."""
    # Only show today's trades on dashboard
    today_start = datetime.now(engine.tz).replace(hour=0, minute=0, second=0, microsecond=0)
    trades = await engine.get_open_trades(today_start=today_start)
    return {"open_trades": [transform_open_trade(t) for t in trades], "count": len(trades)}


@router.get("/pending", response_model=PendingTradesResponse)
async def get_pending_trades(
    repos: Repositories = Depends(get_repositories),
    engine=Depends(get_trading_engine),
) -> PendingTradesResponse:
    """Get pending limit orders for today."""
    # Only show today's pending orders on dashboard
    today_start = datetime.now(engine.tz).replace(hour=0, minute=0, second=0, microsecond=0)
    pending_raw = await repos.trades.get_pending_trades(today_start=today_start)
    pending = [transform_pending_trade(p) for p in pending_raw]
    return {"pending_trades": pending, "count": len(pending)}


@router.post("/{trade_id}/cancel", response_model=CancelTradeResponse)
async def cancel_pending_trade(
    trade_id: str, repos: Repositories = Depends(get_repositories)
) -> CancelTradeResponse:
    """Cancel a pending limit order."""
    trade_uuid = parse_uuid(trade_id, "trade_id")
    trade = await get_trade_or_error(repos, trade_uuid, required_status="pending")

    await repos.trades.cancel_trade(trade_uuid)

    log_info(f"Cancelled pending {trade['direction']} order at ${float(trade['limit_price']):.2f}")
    return {"status": "ok", "message": "Pending order cancelled"}


@router.patch("/{trade_id}/stop-loss", response_model=TradeUpdateResponse)
async def update_trade_stop_loss(
    trade_id: str, body: StopLossUpdate, repos: Repositories = Depends(get_repositories)
):
    """Update stop loss percentage."""
    trade_uuid = parse_uuid(trade_id, "trade_id")
    trade = await get_trade_or_error(repos, trade_uuid, required_status="open")

    updated = await repos.trades.update_trade_stop_loss(trade_uuid, body.stop_loss_pct)

    # Publish trade update event (triggers WebSocket broadcast)
    await get_event_bus().publish(
        "TradeSettingsChangedEvent",
        TradeSettingsChangedEvent(trade=dict(updated), timestamp=datetime.now(pytz.UTC)),
    )

    log_info(f"Trade {trade_id} stop loss changed to {body.stop_loss_pct}%")
    return {
        "status": "ok",
        "trade_id": trade_id,
        "previous": safe_float(trade.get("stop_loss_pct")),
        "new_value": body.stop_loss_pct,
    }


@router.patch("/{trade_id}/profit-target", response_model=TradeUpdateResponse)
async def update_trade_profit_target(
    trade_id: str, body: ProfitTargetUpdate, repos: Repositories = Depends(get_repositories)
):
    """Update profit target percentage."""
    trade_uuid = parse_uuid(trade_id, "trade_id")
    trade = await get_trade_or_error(repos, trade_uuid, required_status="open")

    updated = await repos.trades.update_trade_profit_target(trade_uuid, body.profit_target_pct)

    # Publish trade update event (triggers WebSocket broadcast)
    await get_event_bus().publish(
        "TradeSettingsChangedEvent",
        TradeSettingsChangedEvent(trade=dict(updated), timestamp=datetime.now(pytz.UTC)),
    )

    log_info(f"Trade {trade_id} profit target changed to {body.profit_target_pct}%")
    return {
        "status": "ok",
        "trade_id": trade_id,
        "previous": safe_float(trade.get("profit_target_pct")),
        "new_value": body.profit_target_pct,
    }


@router.patch("/{trade_id}/price-profit-target", response_model=TradeUpdateResponse)
async def update_trade_price_profit_target(
    trade_id: str, body: PriceProfitTargetUpdate, repos: Repositories = Depends(get_repositories)
) -> TradeUpdateResponse:
    """Update price-based profit target. Body: {"price_profit_target": 6050.00}"""
    trade_uuid = parse_uuid(trade_id, "trade_id")
    trade = await get_trade_or_error(repos, trade_uuid, required_status="open")

    updated = await repos.trades.update_trade_price_profit_target(
        trade_uuid, body.price_profit_target
    )

    # Publish trade update event (triggers WebSocket broadcast)
    await get_event_bus().publish(
        "TradeSettingsChangedEvent",
        TradeSettingsChangedEvent(trade=dict(updated), timestamp=datetime.now(pytz.UTC)),
    )

    log_info(f"Trade {trade_id} price profit target set to {body.price_profit_target}")
    return {
        "status": "ok",
        "trade_id": trade_id,
        "previous": safe_float(trade.get("price_profit_target")),
        "new_value": float(body.price_profit_target),
    }


@router.patch("/{trade_id}/price-stop-loss", response_model=TradeUpdateResponse)
async def update_trade_price_stop_loss(
    trade_id: str, body: PriceStopLossUpdate, repos: Repositories = Depends(get_repositories)
) -> TradeUpdateResponse:
    """Update price-based stop loss. Body: {"price_stop_loss": 6000.00}"""
    trade_uuid = parse_uuid(trade_id, "trade_id")
    trade = await get_trade_or_error(repos, trade_uuid, required_status="open")

    updated = await repos.trades.update_trade_price_stop_loss(trade_uuid, body.price_stop_loss)

    # Publish trade update event (triggers WebSocket broadcast)
    await get_event_bus().publish(
        "TradeSettingsChangedEvent",
        TradeSettingsChangedEvent(trade=dict(updated), timestamp=datetime.now(pytz.UTC)),
    )

    log_info(f"Trade {trade_id} price stop loss set to {body.price_stop_loss}")
    return {
        "status": "ok",
        "trade_id": trade_id,
        "previous": safe_float(trade.get("price_stop_loss")),
        "new_value": float(body.price_stop_loss),
    }


# --- Advanced Trade Operations (TTS + Broadcast) ---


@router.patch("/{trade_id}/pending")
async def update_pending_trade(
    trade_id: str,
    body: PendingTradeUpdate,
    repos: Repositories = Depends(get_repositories),
):
    """Update a pending limit order."""
    trade_uuid = parse_uuid(trade_id, "trade_id")
    await get_trade_or_error(repos, trade_uuid, required_status="pending")

    # Build updates dict for repository method
    updates = {}

    if body.direction is not None:
        updates["direction"] = body.direction

    if body.limit_price is not None:
        updates["limit_price"] = body.limit_price
        # Also update entry_price for pending orders
        updates["entry_price"] = body.limit_price

    if body.price_stop_loss is not None:
        updates["price_stop_loss"] = body.price_stop_loss

    if body.price_profit_target is not None:
        updates["price_profit_target"] = body.price_profit_target

    if body.price_breakeven is not None:
        updates["price_breakeven"] = body.price_breakeven

    if not updates:
        raise ValidationError("No updates provided", code="NO_UPDATES")

    updated_trade = await repos.trades.update_pending_trade_fields(trade_uuid, updates)

    log_info(f"Updated pending order: limit=${float(updated_trade['limit_price']):.2f}")

    # Publish pending trade update event (triggers positions broadcast)
    await get_event_bus().publish(
        "TradePendingEvent",
        TradePendingEvent(trade=dict(updated_trade), timestamp=datetime.now(pytz.UTC)),
    )

    return {"status": "ok", "trade": dict(updated_trade)}


@router.post("/from-alert/{alert_id}", response_model=FromAlertTradeResponse)
async def open_trade_from_alert(
    alert_id: str,
    engine=Depends(get_trading_engine),
    repos: Repositories = Depends(get_repositories),
) -> FromAlertTradeResponse:
    """
    Manually trigger a trade from an existing alert.
    Bypasses confidence threshold and max trades check.
    """
    alert_uuid = parse_uuid(alert_id, "alert_id")

    # Fetch the alert from trade_alerts
    alert = await repos.alerts.get_alert_by_id(alert_uuid)

    if not alert:
        raise AlertNotFoundError(alert_id)

    # Check if trade already exists for this alert (via confidence record)
    existing = await repos.trades.get_trade_by_alert_id(alert_uuid)

    if existing:
        raise ConflictError(
            "Trade already exists for this alert",
            code="TRADE_EXISTS",
            details={"trade_id": str(existing["id"])},
        )

    try:
        # Open the trade
        trade = await engine.open_trade(
            alert_uuid,
            {
                "ticker": alert["ticker"],
                "direction": alert["direction"],
                "price": float(alert["price"]),
                "confidence": alert["confidence"],
            },
        )

        # Publish trade opened event (triggers broadcast + TTS)
        await get_event_bus().publish(
            "TradeOpenedEvent",
            TradeOpenedEvent(trade=dict(trade), timestamp=datetime.now(pytz.UTC)),
        )

        return {
            "status": "opened",
            "trade_id": str(trade["id"]),
            "alert_id": alert_id,
            "direction": alert["direction"],
            "entry_price": float(trade["entry_price"]),
        }
    except Exception as e:
        log_error(f"Failed to open trade from alert {alert_id}: {e}")
        raise ServiceUnavailableError(f"Failed to open trade: {e}", code="TRADE_OPEN_FAILED")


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
    # Check if market is open (ticker-aware: futures have extended hours)
    if not is_market_hours_for_ticker(body.ticker):
        raise ValidationError(
            "Cannot open trades outside market hours",
            code="MARKET_CLOSED",
        )

    # Validate account if specified
    if body.account:
        account = engine.trading_config.get_account(body.account)
        if not account:
            raise ValidationError(
                f"Unknown account: {body.account}",
                code="INVALID_ACCOUNT",
                details={"account": body.account},
            )
        if not account.enabled:
            raise ValidationError(
                f"Account disabled: {body.account}",
                code="ACCOUNT_DISABLED",
                details={"account": body.account},
            )

    # Validate ticker (normalize to handle MES1 vs MES1! variants)
    allowed_tickers = engine.config.get("allowed_tickers", [])
    normalized_allowed = [normalize_ticker(t) for t in allowed_tickers]
    normalized_ticker = normalize_ticker(body.ticker)
    if normalized_ticker not in normalized_allowed:
        raise ValidationError(
            f"Ticker {body.ticker} not in allowed list",
            code="INVALID_TICKER",
            details={"ticker": body.ticker, "allowed": allowed_tickers},
        )

    # Manual trades don't create alert entries or confidence records
    alert_id = None
    confidence_id = None

    # Check if this should be a pending limit order
    current_price = price_cache.get(body.ticker, {}).get("price")

    # Determine if this is a limit order (price differs from current by more than $0.25)
    is_limit_order = False
    if current_price:
        price_diff = abs(body.price - current_price)
        is_limit_order = price_diff > 0.25

    if is_limit_order:
        log_info(
            f"Creating pending {body.direction} order for {body.ticker} at ${body.price} (current: ${current_price:.2f})"
        )

        pending_trade = await engine.create_pending_trade(
            alert_id,
            {
                "ticker": body.ticker,
                "direction": body.direction,
                "price": body.price,
            },
            limit_price=body.price,
            confidence_id=confidence_id,
            account_name=body.account,
            ticker=body.ticker,
            price_profit_target=body.price_profit_target,
            price_stop_loss=body.price_stop_loss,
            breakeven_mode=body.breakeven_mode,
            price_breakeven=body.price_breakeven,
        )

        # Publish pending order event (triggers positions broadcast + TTS)
        await get_event_bus().publish(
            "TradePendingEvent",
            TradePendingEvent(trade=dict(pending_trade), timestamp=datetime.now(pytz.UTC)),
        )

        return {
            "status": "pending",
            "trade_id": str(pending_trade["id"]),
            "direction": body.direction,
            "limit_price": body.price,
            "current_price": current_price,
            "ticker": body.ticker,
            "message": f"Pending {body.ticker} {body.direction} order created at ${body.price}",
        }

    # Open the trade immediately (market order)
    try:
        trade = await engine.open_trade(
            alert_id,
            {
                "ticker": body.ticker,
                "direction": body.direction,
                "price": body.price,
            },
            confidence_id=confidence_id,
            account_name=body.account,
            ticker=body.ticker,
            price_profit_target=body.price_profit_target,
            price_stop_loss=body.price_stop_loss,
            breakeven_mode=body.breakeven_mode,
            price_breakeven=body.price_breakeven,
        )
    except ValueError as e:
        raise ValidationError(
            f"Cannot open trade: {e}",
            code="TRADE_OPEN_FAILED",
        )
    except Exception as e:
        log_error(f"Failed to open manual trade: {e}")
        raise ServiceUnavailableError(f"Failed to open trade: {e}", code="TRADE_OPEN_FAILED")

    # Publish trade opened event (triggers broadcast + TTS)
    await get_event_bus().publish(
        "TradeOpenedEvent",
        TradeOpenedEvent(trade=dict(trade), timestamp=datetime.now(pytz.UTC)),
    )

    return {
        "status": "opened",
        "trade_id": str(trade["id"]),
        "direction": body.direction,
        "entry_price": float(trade["entry_price"]),
        "ticker": body.ticker,
        "price_profit_target": body.price_profit_target,
        "price_stop_loss": body.price_stop_loss,
        "breakeven_mode": body.breakeven_mode,
        "price_breakeven": body.price_breakeven,
    }


@router.post("/confirm", response_model=ConfirmTradeResponse)
async def confirm_trade(
    body: ConfirmTradeRequest,
    engine=Depends(get_trading_engine),
    repos: Repositories = Depends(get_repositories),
):
    """
    Confirm or decline a trade that requires confirmation (e.g., past last entry time).
    """
    if body.action == "decline":
        log_info(f"Trade declined by user: {body.alert_id}")
        return {"status": "declined", "alert_id": body.alert_id}

    # Validate UUIDs
    alert_uuid = parse_uuid(body.alert_id, "alert_id")
    confidence_uuid = (
        parse_uuid(body.confidence_id, "confidence_id") if body.confidence_id else None
    )

    # Get alert details - use provided or fetch from database
    alert = body.alert
    if not alert:
        db_alert = await repos.alerts.get_alert_by_id(alert_uuid)
        if not db_alert:
            raise AlertNotFoundError(body.alert_id)
        alert = {
            "ticker": db_alert["ticker"],
            "direction": db_alert["direction"],
            "price": float(db_alert["price"]),
            "confidence": db_alert["confidence"],
        }

    try:
        trade = await engine.open_trade(
            alert_uuid,
            alert,
            confidence_id=confidence_uuid,
            qualification_tags=body.qualification_tags,
        )

        # Publish trade opened event (triggers broadcast + TTS)
        await get_event_bus().publish(
            "TradeOpenedEvent",
            TradeOpenedEvent(trade=dict(trade), timestamp=datetime.now(pytz.UTC)),
        )

        log_info(f"Trade confirmed and opened: {trade['id']}")

        return {"status": "confirmed", "trade_id": str(trade["id"]), "alert_id": body.alert_id}
    except Exception as e:
        log_error(f"Failed to open confirmed trade: {e}")
        raise ServiceUnavailableError(
            f"Failed to open confirmed trade: {e}", code="TRADE_CONFIRM_FAILED"
        )


@router.post("/{trade_id}/close", response_model=TradeClosedResponse)
async def close_trade_manually(
    trade_id: str,
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
    repos: Repositories = Depends(get_repositories),
):
    """Manually close an open trade."""
    trade_uuid = parse_uuid(trade_id, "trade_id")
    trade = await get_trade_or_error(repos, trade_uuid, required_status="open")

    # Get current ticker price
    ticker = trade.get("ticker", "MES1")
    ticker_price = await get_ticker_price(db, ticker)
    if not ticker_price:
        raise QuoteNotAvailableError(symbol=ticker, reason="No price available")
    current_price = Decimal(str(ticker_price))

    # Close the trade
    closed = await engine.close_trade(trade_uuid, current_price, "manual")

    # Publish trade closed event (triggers broadcast + TTS)
    await get_event_bus().publish(
        "TradeClosedEvent",
        TradeClosedEvent(
            trade=dict(closed),
            exit_reason="manual",
            timestamp=datetime.now(pytz.UTC),
        ),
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
async def close_all_trades_manually(db=Depends(get_db), engine=Depends(get_trading_engine)):
    """Manually close all open trades."""
    # Get all open trades
    trades = await engine.get_open_trades()

    if not trades:
        return {"status": "ok", "count": 0, "total_pnl_dollars": 0, "trades": []}

    closed_trades = []
    event_bus = get_event_bus()

    for trade in trades:
        # Get current price for this trade's ticker
        ticker = trade.get("ticker", "MES1")
        ticker_price = await get_ticker_price(db, ticker)
        if not ticker_price:
            log_error(f"Failed to get price for {ticker}, skipping trade {trade['id']}")
            continue
        current_price = Decimal(str(ticker_price))

        # Close the trade
        closed = await engine.close_trade(trade["id"], current_price, "manual")

        closed_trades.append(
            {
                "trade_id": str(trade["id"]),
                "exit_reason": "manual",
                "pnl_pct": float(closed["pnl_pct"]),
                "pnl_dollars": float(closed["pnl_dollars"]),
            }
        )

        # Publish trade closed event (triggers broadcast + TTS)
        await event_bus.publish(
            "TradeClosedEvent",
            TradeClosedEvent(
                trade=dict(closed),
                exit_reason="manual",
                timestamp=datetime.now(pytz.UTC),
            ),
        )

    total_pnl = sum(t["pnl_dollars"] for t in closed_trades)

    return {
        "status": "closed",
        "count": len(closed_trades),
        "total_pnl_dollars": round(total_pnl, 2),
        "trades": closed_trades,
    }
