"""
Trading Router

Handles trade CRUD operations, pending orders, and trade parameter updates.
"""

import asyncio
from datetime import datetime
from decimal import Decimal
from typing import Optional
from uuid import UUID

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
    OptionPriceStopUpdate,
    OptionPriceTargetUpdate,
    PendingTradeUpdate,
    ProfitTargetUpdate,
    SpxProfitTargetUpdate,
    SpxStopLossUpdate,
    StopLossUpdate,
)
from utils.broadcaster import broadcast_positions_snapshot, broadcast_trade_update
from utils.instruments import is_market_hours_for_ticker, normalize_ticker
from utils.dependencies import (
    get_db,
    get_price_cache,
    get_repositories,
    get_trading_engine,
    get_tts,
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
from utils.prices import get_current_spx_price, get_ticker_price
from utils.speech import process_and_broadcast_alert, select_icons, select_voice
from utils.transformers import transform_open_trade, transform_pending_trade
from utils.validation import parse_uuid, safe_float

router = APIRouter(prefix="/trades", tags=["Trades"])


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
    await broadcast_trade_update(updated)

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
    await broadcast_trade_update(updated)

    log_info(f"Trade {trade_id} profit target changed to {body.profit_target_pct}%")
    return {
        "status": "ok",
        "trade_id": trade_id,
        "previous": safe_float(trade.get("profit_target_pct")),
        "new_value": body.profit_target_pct,
    }


@router.patch("/{trade_id}/spx-profit-target", response_model=TradeUpdateResponse)
async def update_trade_spx_profit_target(
    trade_id: str, body: SpxProfitTargetUpdate, repos: Repositories = Depends(get_repositories)
) -> TradeUpdateResponse:
    """Update SPX price profit target. Body: {"spx_profit_target": 6050.00}"""
    trade_uuid = parse_uuid(trade_id, "trade_id")
    trade = await get_trade_or_error(repos, trade_uuid, required_status="open")

    updated = await repos.trades.update_trade_spx_profit_target(trade_uuid, body.spx_profit_target)
    await broadcast_trade_update(updated)

    log_info(f"Trade {trade_id} SPX profit target set to {body.spx_profit_target}")
    return {
        "status": "ok",
        "trade_id": trade_id,
        "previous": safe_float(trade.get("spx_profit_target")),
        "new_value": float(body.spx_profit_target),
        "target_mode": "spx_level",
    }


@router.patch("/{trade_id}/spx-stop-loss", response_model=TradeUpdateResponse)
async def update_trade_spx_stop_loss(
    trade_id: str, body: SpxStopLossUpdate, repos: Repositories = Depends(get_repositories)
) -> TradeUpdateResponse:
    """Update SPX price stop loss. Body: {"spx_stop_loss": 6000.00}"""
    trade_uuid = parse_uuid(trade_id, "trade_id")
    trade = await get_trade_or_error(repos, trade_uuid, required_status="open")

    updated = await repos.trades.update_trade_spx_stop_loss(trade_uuid, body.spx_stop_loss)
    await broadcast_trade_update(updated)

    log_info(f"Trade {trade_id} SPX stop loss set to {body.spx_stop_loss}")
    return {
        "status": "ok",
        "trade_id": trade_id,
        "previous": safe_float(trade.get("spx_stop_loss")),
        "new_value": float(body.spx_stop_loss),
    }


@router.patch("/{trade_id}/option-price-stop", response_model=TradeUpdateResponse)
async def update_trade_option_price_stop(
    trade_id: str, body: OptionPriceStopUpdate, repos: Repositories = Depends(get_repositories)
) -> TradeUpdateResponse:
    """Update option price stop. Body: {"option_price_stop": 1.50}"""
    trade_uuid = parse_uuid(trade_id, "trade_id")
    trade = await get_trade_or_error(repos, trade_uuid, required_status="open")

    updated = await repos.trades.update_trade_option_price_stop(trade_uuid, body.option_price_stop)
    await broadcast_trade_update(updated)

    log_info(f"Trade {trade_id} option price stop set to ${body.option_price_stop}")
    return {
        "status": "ok",
        "trade_id": trade_id,
        "previous": safe_float(trade.get("stop_loss_option_price")),
        "new_value": float(body.option_price_stop),
    }


@router.patch("/{trade_id}/option-price-target", response_model=TradeUpdateResponse)
async def update_trade_option_price_target(
    trade_id: str, body: OptionPriceTargetUpdate, repos: Repositories = Depends(get_repositories)
) -> TradeUpdateResponse:
    """Update option price target. Body: {"option_price_target": 5.00}"""
    trade_uuid = parse_uuid(trade_id, "trade_id")
    trade = await get_trade_or_error(repos, trade_uuid, required_status="open")

    updated = await repos.trades.update_trade_option_price_target(
        trade_uuid, body.option_price_target
    )
    await broadcast_trade_update(updated)

    log_info(f"Trade {trade_id} option price target set to ${body.option_price_target}")
    return {
        "status": "ok",
        "trade_id": trade_id,
        "previous": safe_float(trade.get("profit_target_option_price")),
        "new_value": float(body.option_price_target),
    }


# --- Advanced Trade Operations (TTS + Broadcast) ---


@router.patch("/{trade_id}/pending")
async def update_pending_trade(
    trade_id: str,
    body: PendingTradeUpdate,
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
    repos: Repositories = Depends(get_repositories),
):
    """Update a pending limit order."""
    trade_uuid = parse_uuid(trade_id, "trade_id")
    await get_trade_or_error(repos, trade_uuid, required_status="pending")

    # Build updates dict for repository method
    updates = {}

    if body.direction is not None:
        updates["direction"] = body.direction
        # Also update option_type based on direction
        updates["option_type"] = "call" if body.direction == "bullish" else "put"

    if body.limit_price is not None:
        updates["limit_price"] = body.limit_price
        # Also update entry_price for pending orders
        updates["entry_price"] = body.limit_price

    if body.spx_stop_loss is not None:
        updates["spx_stop_loss"] = body.spx_stop_loss

    if body.spx_profit_target is not None:
        updates["spx_profit_target"] = body.spx_profit_target

    if body.spx_breakeven_price is not None:
        updates["spx_breakeven_price"] = body.spx_breakeven_price

    if not updates:
        raise ValidationError("No updates provided", code="NO_UPDATES")

    updated_trade = await repos.trades.update_pending_trade_fields(trade_uuid, updates)

    log_info(f"Updated pending order: limit=${float(updated_trade['limit_price']):.2f}")

    # Broadcast positions update
    await broadcast_positions_snapshot(db, engine)

    return {"status": "ok", "trade": dict(updated_trade)}


@router.post("/from-alert/{alert_id}", response_model=FromAlertTradeResponse)
async def open_trade_from_alert(
    alert_id: str,
    engine=Depends(get_trading_engine),
    tts=Depends(get_tts),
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

        # Announce via TTS
        msg = await engine.format_trade_open_for_tts(trade)
        voice = select_voice(msg)
        asyncio.create_task(process_and_broadcast_alert(tts, msg, voice, "🎯"))

        return {
            "status": "opened",
            "trade_id": str(trade["id"]),
            "alert_id": alert_id,
            "direction": alert["direction"],
            "strike": float(trade["strike"]),
            "entry_option_price": float(trade["entry_option_price"]),
        }
    except Exception as e:
        log_error(f"Failed to open trade from alert {alert_id}: {e}")
        raise ServiceUnavailableError(f"Failed to open trade: {e}", code="TRADE_OPEN_FAILED")


@router.post("/manual", response_model=PendingTradeResponse | ManualTradeOpenedResponse)
async def open_manual_trade(
    body: ManualTradeRequest,
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
    tts=Depends(get_tts),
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

    # SPX level validation is handled by Pydantic model validator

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
    current_spx_price = price_cache.get(body.ticker, {}).get("price")

    # Determine if this is a limit order (price differs from current by more than $0.25)
    is_limit_order = False
    if body.entry_price_mode == "spx" and current_spx_price:
        price_diff = abs(body.price - current_spx_price)
        is_limit_order = price_diff > 0.25

    if is_limit_order:
        log_info(
            f"Creating pending {body.direction} order for {body.ticker} at SPX ${body.price} (current: ${current_spx_price:.2f})"
        )

        pending_trade = await engine.create_pending_trade(
            alert_id,
            {
                "ticker": body.ticker,
                "direction": body.direction,
                "price": body.price,
            },
            limit_price=body.price,
            entry_price_mode="limit_spx",
            confidence_id=confidence_id,
            account_name=body.account,
            ticker=body.ticker,
            target_mode=body.target_mode,
            spx_profit_target=body.spx_profit_target,
            spx_stop_loss=body.spx_stop_loss,
            breakeven_mode=body.breakeven_mode,
            spx_breakeven_price=body.spx_breakeven_price,
        )

        # Broadcast positions update so frontend shows the new pending order
        await broadcast_positions_snapshot(db, engine)

        # Announce pending order
        option_type = "call" if body.direction == "bullish" else "put"
        msg = f"Pending {body.ticker} {option_type} order at {body.price:.2f}. Current {current_spx_price:.2f}."
        voice = select_voice(msg)
        asyncio.create_task(process_and_broadcast_alert(tts, msg, voice, "⏳"))

        return {
            "status": "pending",
            "trade_id": str(pending_trade["id"]),
            "direction": body.direction,
            "limit_price": body.price,
            "current_price": current_spx_price,
            "ticker": body.ticker,
            "message": f"Pending {body.ticker} {option_type} order created at SPX ${body.price}",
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
            target_mode=body.target_mode,
            spx_profit_target=body.spx_profit_target,
            spx_stop_loss=body.spx_stop_loss,
            breakeven_mode=body.breakeven_mode,
            spx_breakeven_price=body.spx_breakeven_price,
        )
    except ValueError as e:
        # Option pricing unavailable (no live quotes, Schwab auth, etc.)
        raise ValidationError(
            f"Cannot open trade: {e}",
            code="OPTION_PRICING_UNAVAILABLE",
        )
    except Exception as e:
        log_error(f"Failed to open manual trade: {e}")
        raise ServiceUnavailableError(f"Failed to open trade: {e}", code="TRADE_OPEN_FAILED")

    # Announce via TTS
    msg = await engine.format_trade_open_for_tts(trade)
    voice = select_voice(msg)
    asyncio.create_task(process_and_broadcast_alert(tts, msg, voice, "🎯"))

    # Handle both options (with strike, entry_option_price) and futures (without)
    instrument_type = trade.get("instrument_type", "option")
    strike = float(trade["strike"]) if trade.get("strike") else None
    entry_option_price = (
        float(trade["entry_option_price"]) if trade.get("entry_option_price") else None
    )

    return {
        "status": "opened",
        "trade_id": str(trade["id"]),
        "direction": body.direction,
        "instrument_type": instrument_type,
        "strike": strike,
        "entry_option_price": entry_option_price,
        "entry_price": float(trade["entry_price"]),
        "ticker": body.ticker,
        "target_mode": body.target_mode,
        "spx_profit_target": body.spx_profit_target,
        "spx_stop_loss": body.spx_stop_loss,
        "breakeven_mode": body.breakeven_mode,
        "spx_breakeven_price": body.spx_breakeven_price,
    }


@router.post("/confirm", response_model=ConfirmTradeResponse)
async def confirm_trade(
    body: ConfirmTradeRequest,
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
    tts=Depends(get_tts),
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

        await broadcast_trade_update(trade)
        await broadcast_positions_snapshot(db, engine)

        # Announce via TTS
        msg = await engine.format_trade_open_for_tts(trade)
        voice = select_voice(msg)
        asyncio.create_task(process_and_broadcast_alert(tts, msg, voice, "🎯"))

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
    tts=Depends(get_tts),
    repos: Repositories = Depends(get_repositories),
):
    """Manually close an open trade."""
    trade_uuid = parse_uuid(trade_id, "trade_id")
    trade = await get_trade_or_error(repos, trade_uuid, required_status="open")

    instrument_type = trade.get("instrument_type", "option")
    current_time = engine._current_time()

    if instrument_type == "future":
        # Futures: get current ticker price, no option quote needed
        ticker = trade.get("ticker", "MES1")
        ticker_price = await get_ticker_price(db, ticker)
        if not ticker_price:
            raise QuoteNotAvailableError(symbol=ticker, reason="No price available")
        current_price = Decimal(str(ticker_price))
        exit_quote = None  # No option quote for futures
    else:
        # Options: get SPX price and option quote
        try:
            current_price = Decimal(str(await get_current_spx_price(db, engine)))
        except ValueError as e:
            raise QuoteNotAvailableError(symbol="SPX", reason=str(e))

        # Get exit quote - handle both simulated and live trades
        try:
            if trade.get("price_source") == "simulated":
                exit_quote = await engine._get_option_quote(
                    current_price,
                    trade["strike"],
                    trade["option_type"],
                    current_time,
                    simulation_timestamp=datetime.now(engine.tz),
                )
            else:
                trade_client = engine.schwab_clients.get(trade.get("trading_account"))
                exit_quote = await engine._get_option_quote(
                    current_price,
                    trade["strike"],
                    trade["option_type"],
                    current_time,
                    option_symbol=trade.get("option_symbol"),
                    schwab_client=trade_client,
                )
        except (ValueError, Exception) as e:
            log_error(f"Failed to get exit quote for manual close: {e}")
            raise QuoteNotAvailableError(
                symbol=trade.get("option_symbol"), reason=f"{e}. Check Schwab authentication."
            )

    # Close the trade
    closed = await engine.close_trade(trade_uuid, current_price, exit_quote, "manual")

    await broadcast_trade_update(closed)
    await broadcast_positions_snapshot(db, engine)

    # Announce via TTS
    msg = engine.format_trade_close_for_tts(closed)
    voice = select_voice(msg)
    asyncio.create_task(process_and_broadcast_alert(tts, msg, voice, select_icons(msg)))

    exit_option_price = float(exit_quote.price) if exit_quote else None
    return {
        "status": "closed",
        "trade_id": trade_id,
        "exit_reason": "manual",
        "exit_price": float(current_price),
        "exit_option_price": exit_option_price,
        "pnl_pct": float(closed["option_pnl_pct"]),
        "pnl_dollars": float(closed["option_pnl_dollars"]),
    }


@router.post("/close-all", response_model=CloseAllResponse)
async def close_all_trades_manually(
    db=Depends(get_db), engine=Depends(get_trading_engine), tts=Depends(get_tts)
):
    """Manually close all open trades."""
    # Get current SPX price from Schwab (live data)
    try:
        current_price = Decimal(str(await get_current_spx_price(db, engine)))
    except ValueError as e:
        raise QuoteNotAvailableError(symbol="SPX", reason=str(e))

    current_time = engine._current_time()

    # Get all open trades
    trades = await engine.get_open_trades()

    if not trades:
        return {"status": "ok", "message": "No open trades", "closed": 0}

    closed_trades = []

    for trade in trades:
        trade_client = engine.schwab_clients.get(trade.get("trading_account"))

        # Get exit quote with appropriate parameters based on trade type
        try:
            if trade.get("price_source") == "simulated":
                exit_quote = await engine._get_option_quote(
                    current_price,
                    trade["strike"],
                    trade["option_type"],
                    current_time,
                    simulation_timestamp=datetime.now(engine.tz),
                )
            else:
                exit_quote = await engine._get_option_quote(
                    current_price,
                    trade["strike"],
                    trade["option_type"],
                    current_time,
                    option_symbol=trade.get("option_symbol"),
                    schwab_client=trade_client,
                )
        except (ValueError, Exception) as e:
            log_error(f"Failed to get exit quote for trade {trade['id']}: {e}")
            raise QuoteNotAvailableError(
                symbol=trade.get("option_symbol"), reason=f"{e}. Check Schwab authentication."
            )

        # Close the trade
        closed = await engine.close_trade(trade["id"], current_price, exit_quote, "manual")

        await broadcast_trade_update(closed)

        closed_trades.append(
            {
                "trade_id": str(trade["id"]),
                "option_type": trade["option_type"],
                "strike": float(trade["strike"]),
                "pnl_pct": float(closed["option_pnl_pct"]),
                "pnl_dollars": float(closed["option_pnl_dollars"]),
            }
        )

        # Announce via TTS
        msg = engine.format_trade_close_for_tts(closed)
        voice = select_voice(msg)
        asyncio.create_task(process_and_broadcast_alert(tts, msg, voice, select_icons(msg)))

    # Broadcast complete positions snapshot after all trades closed
    await broadcast_positions_snapshot(db, engine)

    total_pnl = sum(t["pnl_dollars"] for t in closed_trades)

    return {
        "status": "closed",
        "count": len(closed_trades),
        "total_pnl_dollars": round(total_pnl, 2),
        "trades": closed_trades,
    }
