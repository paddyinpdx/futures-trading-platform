"""
Trading Router

Handles trade CRUD operations, pending orders, and trade parameter updates.
"""

import asyncio
from datetime import datetime
from decimal import Decimal
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Request, HTTPException

from utils.dependencies import get_trading_engine, get_db, get_tts, get_config, get_price_cache
from utils.logger import log_info, log_error
from utils.broadcaster import broadcast_trade_update, broadcast_positions_snapshot
from utils.speech import select_voice, select_icons, process_and_broadcast_alert
from utils.prices import get_current_spx_price
from utils.validation import parse_uuid, parse_decimal, parse_float, safe_float

router = APIRouter(prefix="/trades", tags=["Trading"])


# --- Trade-specific helpers ---

async def get_trade(db, trade_uuid: UUID, required_status: Optional[str] = None) -> dict:
    """
    Fetch a trade by UUID with optional status validation.
    Raises HTTPException if not found or status doesn't match.
    """
    trade = await db.fetchrow("SELECT * FROM trades WHERE id = $1", trade_uuid)

    if not trade:
        raise HTTPException(status_code=404, detail="Trade not found")

    if required_status and trade["status"] != required_status:
        raise HTTPException(
            status_code=400,
            detail=f"Trade is not {required_status}",
            headers={"X-Trade-Status": trade["status"]}
        )

    return dict(trade)


async def update_trade_and_broadcast(db, trade_uuid: UUID, update_sql: str, *params) -> dict:
    """Execute update, fetch the updated trade, and broadcast to WebSocket clients."""
    await db.execute(update_sql, *params, trade_uuid)
    updated = await db.fetchrow("SELECT * FROM trades WHERE id = $1", trade_uuid)
    await broadcast_trade_update(dict(updated))
    return dict(updated)


# --- Endpoints ---

@router.get("")
async def get_trades(engine=Depends(get_trading_engine)):
    """Get open trades."""
    trades = await engine.get_open_trades()
    return {"open_trades": [dict(t) for t in trades], "count": len(trades)}


@router.get("/pending")
async def get_pending_trades(engine=Depends(get_trading_engine)):
    """Get pending limit orders."""
    pending = await engine.db.fetch("""
        SELECT t.*, c.raw_score, c.qualified_score, c.qualification_details
        FROM trades t
        LEFT JOIN confidences c ON t.confidence_id = c.id
        WHERE t.status = 'pending'
        ORDER BY t.opened_at DESC
    """)
    return {"pending_trades": [dict(t) for t in pending], "count": len(pending)}


@router.post("/{trade_id}/cancel")
async def cancel_pending_trade(trade_id: str, db=Depends(get_db)):
    """Cancel a pending limit order."""
    trade_uuid = parse_uuid(trade_id, "trade_id")
    trade = await get_trade(db, trade_uuid, required_status="pending")

    await db.execute(
        "UPDATE trades SET status = 'cancelled', closed_at = NOW() WHERE id = $1",
        trade_uuid
    )

    log_info(f"Cancelled pending {trade['direction']} order at ${float(trade['limit_price']):.2f}")
    return {"status": "ok", "message": "Pending order cancelled"}


@router.patch("/{trade_id}/stop-loss")
async def update_trade_stop_loss(trade_id: str, request: Request, db=Depends(get_db)):
    """Update stop loss percentage. Body: {"stop_loss_pct": 35}"""
    trade_uuid = parse_uuid(trade_id, "trade_id")
    trade = await get_trade(db, trade_uuid, required_status="open")

    data = await request.json()
    new_value = parse_float(data.get("stop_loss_pct"), "stop_loss_pct", min_val=5, max_val=100)

    await update_trade_and_broadcast(
        db, trade_uuid,
        "UPDATE trades SET stop_loss_pct = $1, breakeven_triggered = false WHERE id = $2",
        new_value
    )

    log_info(f"Trade {trade_id} stop loss changed to {new_value}%")
    return {
        "status": "ok",
        "trade_id": trade_id,
        "previous": safe_float(trade.get("stop_loss_pct")),
        "new_value": new_value
    }


@router.patch("/{trade_id}/profit-target")
async def update_trade_profit_target(trade_id: str, request: Request, db=Depends(get_db)):
    """Update profit target percentage. Body: {"profit_target_pct": 50}"""
    trade_uuid = parse_uuid(trade_id, "trade_id")
    trade = await get_trade(db, trade_uuid, required_status="open")

    data = await request.json()
    new_value = parse_float(data.get("profit_target_pct"), "profit_target_pct", min_val=10, max_val=500)

    await update_trade_and_broadcast(
        db, trade_uuid,
        "UPDATE trades SET profit_target_pct = $1 WHERE id = $2",
        new_value
    )

    log_info(f"Trade {trade_id} profit target changed to {new_value}%")
    return {
        "status": "ok",
        "trade_id": trade_id,
        "previous": safe_float(trade.get("profit_target_pct")),
        "new_value": new_value
    }


@router.patch("/{trade_id}/spx-profit-target")
async def update_trade_spx_profit_target(trade_id: str, request: Request, db=Depends(get_db)):
    """Update SPX price profit target. Body: {"spx_profit_target": 6050.00}"""
    trade_uuid = parse_uuid(trade_id, "trade_id")
    trade = await get_trade(db, trade_uuid, required_status="open")

    data = await request.json()
    new_value = parse_decimal(data.get("spx_profit_target"), "spx_profit_target")

    await update_trade_and_broadcast(
        db, trade_uuid,
        "UPDATE trades SET spx_profit_target = $1, target_mode = 'spx_level' WHERE id = $2",
        new_value
    )

    log_info(f"Trade {trade_id} SPX profit target set to {new_value}")
    return {
        "status": "ok",
        "trade_id": trade_id,
        "previous": safe_float(trade.get("spx_profit_target")),
        "new_value": float(new_value),
        "target_mode": "spx_level"
    }


@router.patch("/{trade_id}/spx-stop-loss")
async def update_trade_spx_stop_loss(trade_id: str, request: Request, db=Depends(get_db)):
    """Update SPX price stop loss. Body: {"spx_stop_loss": 6000.00}"""
    trade_uuid = parse_uuid(trade_id, "trade_id")
    trade = await get_trade(db, trade_uuid, required_status="open")

    data = await request.json()
    new_value = parse_decimal(data.get("spx_stop_loss"), "spx_stop_loss")

    await update_trade_and_broadcast(
        db, trade_uuid,
        "UPDATE trades SET spx_stop_loss = $1, breakeven_triggered = false WHERE id = $2",
        new_value
    )

    log_info(f"Trade {trade_id} SPX stop loss set to {new_value}")
    return {
        "status": "ok",
        "trade_id": trade_id,
        "previous": safe_float(trade.get("spx_stop_loss")),
        "new_value": float(new_value)
    }


@router.patch("/{trade_id}/option-price-stop")
async def update_trade_option_price_stop(trade_id: str, request: Request, db=Depends(get_db)):
    """Update option price stop. Body: {"option_price_stop": 1.50}"""
    trade_uuid = parse_uuid(trade_id, "trade_id")
    trade = await get_trade(db, trade_uuid, required_status="open")

    data = await request.json()
    new_value = parse_decimal(data.get("option_price_stop"), "option_price_stop", min_val=0.01)

    await update_trade_and_broadcast(
        db, trade_uuid,
        "UPDATE trades SET option_price_stop = $1, breakeven_triggered = false WHERE id = $2",
        new_value
    )

    log_info(f"Trade {trade_id} option price stop set to ${new_value}")
    return {
        "status": "ok",
        "trade_id": trade_id,
        "previous": safe_float(trade.get("option_price_stop")),
        "new_value": float(new_value)
    }


@router.patch("/{trade_id}/option-price-target")
async def update_trade_option_price_target(trade_id: str, request: Request, db=Depends(get_db)):
    """Update option price target. Body: {"option_price_target": 5.00}"""
    trade_uuid = parse_uuid(trade_id, "trade_id")
    trade = await get_trade(db, trade_uuid, required_status="open")

    data = await request.json()
    new_value = parse_decimal(data.get("option_price_target"), "option_price_target", min_val=0.01)

    await update_trade_and_broadcast(
        db, trade_uuid,
        "UPDATE trades SET option_price_target = $1, target_mode = 'option_price' WHERE id = $2",
        new_value
    )

    log_info(f"Trade {trade_id} option price target set to ${new_value}")
    return {
        "status": "ok",
        "trade_id": trade_id,
        "previous": safe_float(trade.get("option_price_target")),
        "new_value": float(new_value),
        "target_mode": "option_price"
    }


# --- Advanced Trade Operations (TTS + Broadcast) ---

@router.patch("/{trade_id}/pending")
async def update_pending_trade(
    trade_id: str,
    request: Request,
    db=Depends(get_db),
    engine=Depends(get_trading_engine)
):
    """Update a pending limit order."""
    trade_uuid = parse_uuid(trade_id, "trade_id")
    trade = await get_trade(db, trade_uuid, required_status="pending")

    data = await request.json()

    # Build update query dynamically
    updates = []
    params = []
    param_idx = 1

    if "direction" in data:
        updates.append(f"direction = ${param_idx}")
        params.append(data["direction"])
        param_idx += 1
        # Also update option_type based on direction
        option_type = "call" if data["direction"] == "bullish" else "put"
        updates.append(f"option_type = ${param_idx}")
        params.append(option_type)
        param_idx += 1

    if "limit_price" in data:
        updates.append(f"limit_price = ${param_idx}")
        params.append(Decimal(str(data["limit_price"])))
        param_idx += 1
        # Also update entry_price for pending orders
        updates.append(f"entry_price = ${param_idx}")
        params.append(Decimal(str(data["limit_price"])))
        param_idx += 1

    if "spx_stop_loss" in data:
        updates.append(f"spx_stop_loss = ${param_idx}")
        params.append(Decimal(str(data["spx_stop_loss"])) if data["spx_stop_loss"] else None)
        param_idx += 1

    if "spx_profit_target" in data:
        updates.append(f"spx_profit_target = ${param_idx}")
        params.append(Decimal(str(data["spx_profit_target"])) if data["spx_profit_target"] else None)
        param_idx += 1

    if "spx_breakeven_price" in data:
        updates.append(f"spx_breakeven_price = ${param_idx}")
        params.append(Decimal(str(data["spx_breakeven_price"])) if data["spx_breakeven_price"] else None)
        param_idx += 1

    if not updates:
        return {"error": "No updates provided"}

    # Add trade_id as final param
    params.append(trade_uuid)

    query = f"""
        UPDATE trades
        SET {', '.join(updates)}
        WHERE id = ${param_idx}
        RETURNING *
    """

    updated_trade = await db.fetchrow(query, *params)

    log_info(f"Updated pending order: limit=${float(updated_trade['limit_price']):.2f}")

    # Broadcast positions update
    await broadcast_positions_snapshot(db, engine)

    return {"status": "ok", "trade": dict(updated_trade)}


@router.post("/from-alert/{alert_id}")
async def open_trade_from_alert(
    alert_id: str,
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
    tts=Depends(get_tts)
):
    """
    Manually trigger a trade from an existing alert.
    Bypasses confidence threshold and max trades check.
    """
    alert_uuid = parse_uuid(alert_id, "alert_id")

    # Fetch the alert
    alert = await db.fetchrow("SELECT * FROM alerts WHERE id = $1", alert_uuid)

    if not alert:
        return {"error": "Alert not found"}

    if not alert["direction"]:
        return {"error": "Alert has no direction (not a signal alert)"}

    if not alert["price"]:
        return {"error": "Alert has no price"}

    # Check if trade already exists for this alert
    existing = await db.fetchrow("SELECT id FROM trades WHERE alert_id = $1", alert_uuid)

    if existing:
        return {"error": "Trade already exists for this alert", "trade_id": str(existing["id"])}

    # Open the trade
    trade = await engine.open_trade(alert_uuid, {
        "ticker": alert["ticker"],
        "direction": alert["direction"],
        "price": float(alert["price"]),
        "confidence": alert["confidence"] or 0
    })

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
        "entry_option_price": float(trade["entry_option_price"])
    }


@router.post("/manual")
async def open_manual_trade(
    request: Request,
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
    tts=Depends(get_tts),
    price_cache=Depends(get_price_cache)
):
    """
    Manually open a trade without an alert.
    Bypasses confidence threshold and max trades check.
    Does not create alert or confidence entries.

    Body: {
        "ticker": "SPX" | "SPY",
        "account": "Demo" | "Brokerage" | "Roth IRA",
        "direction": "bullish" | "bearish",
        "price": 5950.25,
        "target_mode": "spx_price" | "option_pct",
        "spx_profit_target": 6050.0,
        "spx_stop_loss": 6020.0,
        "breakeven_mode": "option_pct" | "spx_price",
        "spx_breakeven_price": 6040.0
    }
    """
    # Check if market is open
    if not engine.is_market_hours():
        return {
            "error": "Market is closed",
            "message": "Cannot open trades outside market hours (9:30 AM - 4:00 PM ET)"
        }

    data = await request.json()
    ticker = data.get("ticker", "SPX")
    account_name = data.get("account")
    direction = data.get("direction")
    price = data.get("price")
    entry_price_mode = data.get("entry_price_mode", "option")

    # SPX price management parameters
    target_mode = data.get("target_mode", "option_pct")
    spx_profit_target = data.get("spx_profit_target")
    spx_stop_loss = data.get("spx_stop_loss")
    breakeven_mode = data.get("breakeven_mode", "option_pct")
    spx_breakeven_price = data.get("spx_breakeven_price")

    if not direction:
        return {"error": "direction is required (bullish or bearish)"}

    if direction not in ["bullish", "bearish"]:
        return {"error": "direction must be 'bullish' or 'bearish'"}

    if not price:
        return {"error": "price is required"}

    # Validate SPX price mode
    if target_mode == "spx_price":
        if not spx_stop_loss:
            return {"error": "spx_stop_loss required when target_mode = 'spx_price'"}

        # Direction-specific validation
        if direction == "bullish":
            if spx_stop_loss >= price:
                return {"error": "For calls, spx_stop_loss must be below current price"}
            if spx_profit_target and spx_profit_target <= price:
                return {"error": "For calls, spx_profit_target must be above current price"}
        else:
            if spx_stop_loss <= price:
                return {"error": "For puts, spx_stop_loss must be above current price"}
            if spx_profit_target and spx_profit_target >= price:
                return {"error": "For puts, spx_profit_target must be below current price"}

    # Validate account if specified
    if account_name:
        account = engine.trading_config.get_account(account_name)
        if not account:
            return {"error": f"Unknown account: {account_name}"}
        if not account.enabled:
            return {"error": f"Account disabled: {account_name}"}

    # Validate ticker
    allowed_tickers = engine.config.get("allowed_tickers", [])
    if ticker not in allowed_tickers:
        return {"error": f"Ticker {ticker} not in allowed list: {allowed_tickers}"}

    # Manual trades don't create alert entries or confidence records
    alert_id = None
    confidence_id = None

    # Check if this should be a pending limit order
    current_spx_price = price_cache.get(ticker)

    # Determine if this is a limit order (price differs from current by more than $0.25)
    is_limit_order = False
    if entry_price_mode == "spx" and current_spx_price:
        price_diff = abs(float(price) - current_spx_price)
        is_limit_order = price_diff > 0.25

    if is_limit_order:
        log_info(f"Creating pending {direction} order for {ticker} at SPX ${price} (current: ${current_spx_price:.2f})")

        pending_trade = await engine.create_pending_trade(
            alert_id,
            {
                "ticker": ticker,
                "direction": direction,
                "price": float(price),
            },
            limit_price=float(price),
            entry_price_mode="limit_spx",
            confidence_id=confidence_id,
            account_name=account_name,
            ticker=ticker,
            target_mode=target_mode,
            spx_profit_target=spx_profit_target,
            spx_stop_loss=spx_stop_loss,
            breakeven_mode=breakeven_mode,
            spx_breakeven_price=spx_breakeven_price
        )

        # Announce pending order
        option_type = "call" if direction == "bullish" else "put"
        msg = f"Pending {ticker} {option_type} order at {price:.2f}. Current {current_spx_price:.2f}."
        voice = select_voice(msg)
        asyncio.create_task(process_and_broadcast_alert(tts, msg, voice, "⏳"))

        return {
            "status": "pending",
            "trade_id": str(pending_trade["id"]),
            "direction": direction,
            "limit_price": float(price),
            "current_price": current_spx_price,
            "ticker": ticker,
            "message": f"Pending {ticker} {option_type} order created at SPX ${price}"
        }

    # Open the trade immediately (market order)
    trade = await engine.open_trade(
        alert_id,
        {
            "ticker": ticker,
            "direction": direction,
            "price": float(price),
        },
        confidence_id=confidence_id,
        account_name=account_name,
        ticker=ticker,
        target_mode=target_mode,
        spx_profit_target=spx_profit_target,
        spx_stop_loss=spx_stop_loss,
        breakeven_mode=breakeven_mode,
        spx_breakeven_price=spx_breakeven_price
    )

    # Announce via TTS
    msg = await engine.format_trade_open_for_tts(trade)
    voice = select_voice(msg)
    asyncio.create_task(process_and_broadcast_alert(tts, msg, voice, "🎯"))

    return {
        "status": "opened",
        "trade_id": str(trade["id"]),
        "direction": direction,
        "strike": float(trade["strike"]),
        "entry_option_price": float(trade["entry_option_price"]),
        "ticker": ticker,
        "target_mode": target_mode,
        "spx_profit_target": spx_profit_target,
        "spx_stop_loss": spx_stop_loss,
        "breakeven_mode": breakeven_mode,
        "spx_breakeven_price": spx_breakeven_price
    }


@router.post("/confirm")
async def confirm_trade(
    request: Request,
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
    tts=Depends(get_tts)
):
    """
    Confirm or decline a trade that requires confirmation (e.g., past last entry time).

    Body: {
        "alert_id": "uuid",
        "action": "confirm" | "decline",
        "alert": {...},
        "confidence_id": "uuid",
        "qualification_tags": [...]
    }
    """
    data = await request.json()
    alert_id = data.get("alert_id")
    action = data.get("action")

    if not alert_id or not action:
        return {"error": "alert_id and action required"}

    if action not in ["confirm", "decline"]:
        return {"error": "action must be 'confirm' or 'decline'"}

    if action == "decline":
        log_info(f"Trade declined by user: {alert_id}")
        return {"status": "declined", "alert_id": alert_id}

    # User confirmed - open the trade
    alert = data.get("alert", {})
    confidence_id_str = data.get("confidence_id")
    qualification_tags = data.get("qualification_tags", [])

    confidence_id = UUID(confidence_id_str) if confidence_id_str else None

    try:
        trade = await engine.open_trade(
            UUID(alert_id),
            alert,
            confidence_id=confidence_id,
            qualification_tags=qualification_tags
        )

        await broadcast_trade_update(trade)
        await broadcast_positions_snapshot(db, engine)

        # Announce via TTS
        msg = await engine.format_trade_open_for_tts(trade)
        voice = select_voice(msg)
        asyncio.create_task(process_and_broadcast_alert(tts, msg, voice, "🎯"))

        log_info(f"Trade confirmed and opened: {trade['id']}")

        return {
            "status": "confirmed",
            "trade_id": str(trade["id"]),
            "alert_id": alert_id
        }
    except Exception as e:
        log_error(f"Failed to open confirmed trade: {e}")
        return {"error": str(e)}


@router.patch("/{trade_id}/mode")
async def update_trade_mode(
    trade_id: str,
    request: Request,
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
    config=Depends(get_config)
):
    """
    Change management mode of an open trade.

    Body: {"mode": "runner"} or {"mode": "scalper"} etc.
    """
    trade_uuid = parse_uuid(trade_id, "trade_id")

    data = await request.json()
    new_mode = data.get("mode")

    if not new_mode:
        return {"error": "mode is required"}

    # Validate mode exists in config
    available_modes = config.get("trading", {}).get("modes", {}).keys()
    if new_mode not in available_modes:
        return {"error": f"Invalid mode. Available: {list(available_modes)}"}

    trade = await get_trade(db, trade_uuid, required_status="open")

    # Update mode
    await db.execute(
        "UPDATE trades SET management_mode = $1 WHERE id = $2",
        new_mode, trade_uuid
    )

    log_info(f"Trade {trade_id} mode changed to {new_mode}")

    # Fetch updated trade and broadcast
    updated_trade = await db.fetchrow("SELECT * FROM trades WHERE id = $1", trade_uuid)
    await broadcast_trade_update(dict(updated_trade))

    return {
        "status": "ok",
        "trade_id": trade_id,
        "previous_mode": trade.get("management_mode"),
        "new_mode": new_mode
    }


@router.post("/{trade_id}/close")
async def close_trade_manually(
    trade_id: str,
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
    tts=Depends(get_tts)
):
    """Manually close an open trade."""
    trade_uuid = parse_uuid(trade_id, "trade_id")
    trade = await get_trade(db, trade_uuid, required_status="open")

    # Get current price from Schwab (not stale price_snapshots)
    try:
        current_price = Decimal(str(await get_current_spx_price(db, engine)))
    except ValueError as e:
        return {"error": str(e)}

    current_time = engine._current_time()

    # Get exit quote - handle both simulated and live trades
    try:
        if trade.get("price_source") == "simulated":
            exit_quote = await engine._get_option_quote(
                current_price,
                trade["strike"],
                trade["option_type"],
                current_time,
                simulation_timestamp=datetime.now(engine.tz)
            )
        else:
            trade_client = engine.schwab_clients.get(trade.get("schwab_account"))
            exit_quote = await engine._get_option_quote(
                current_price,
                trade["strike"],
                trade["option_type"],
                current_time,
                option_symbol=trade.get("option_symbol"),
                schwab_client=trade_client
            )
    except (ValueError, Exception) as e:
        log_error(f"Failed to get exit quote for manual close: {e}")
        return {"error": f"Cannot get exit price: {str(e)}. Check Schwab authentication."}

    # Close the trade
    closed = await engine.close_trade(trade_uuid, current_price, exit_quote, "manual")

    await broadcast_trade_update(closed)
    await broadcast_positions_snapshot(db, engine)

    # Announce via TTS
    msg = engine.format_trade_close_for_tts(closed)
    voice = select_voice(msg)
    asyncio.create_task(process_and_broadcast_alert(tts, msg, voice, select_icons(msg)))

    return {
        "status": "closed",
        "trade_id": trade_id,
        "exit_reason": "manual",
        "exit_price": float(current_price),
        "exit_option_price": float(exit_quote.price),
        "pnl_pct": float(closed["option_pnl_pct"]),
        "pnl_dollars": float(closed["option_pnl_dollars"])
    }


@router.post("/close-all")
async def close_all_trades_manually(
    db=Depends(get_db),
    engine=Depends(get_trading_engine),
    tts=Depends(get_tts)
):
    """Manually close all open trades."""
    # Get current SPX price from Schwab (live data)
    try:
        current_price = Decimal(str(await get_current_spx_price(db, engine)))
    except ValueError as e:
        return {"error": str(e)}

    current_time = engine._current_time()

    # Get all open trades
    trades = await engine.get_open_trades()

    if not trades:
        return {"status": "ok", "message": "No open trades", "closed": 0}

    closed_trades = []

    for trade in trades:
        trade_client = engine.schwab_clients.get(trade.get("schwab_account"))

        # Get exit quote with appropriate parameters based on trade type
        if trade.get("price_source") == "simulated":
            exit_quote = await engine._get_option_quote(
                current_price,
                trade["strike"],
                trade["option_type"],
                current_time,
                simulation_timestamp=datetime.now(engine.tz)
            )
        else:
            exit_quote = await engine._get_option_quote(
                current_price,
                trade["strike"],
                trade["option_type"],
                current_time,
                option_symbol=trade.get("option_symbol"),
                schwab_client=trade_client
            )

        # Close the trade
        closed = await engine.close_trade(trade["id"], current_price, exit_quote, "manual")

        await broadcast_trade_update(closed)

        closed_trades.append({
            "trade_id": str(trade["id"]),
            "option_type": trade["option_type"],
            "strike": float(trade["strike"]),
            "pnl_pct": float(closed["option_pnl_pct"]),
            "pnl_dollars": float(closed["option_pnl_dollars"])
        })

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
        "trades": closed_trades
    }
