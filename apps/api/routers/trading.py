"""
Trading Router

Handles trade CRUD operations, pending orders, and trade parameter updates.
"""

from typing import Optional
from fastapi import APIRouter, Depends, Request, HTTPException
from uuid import UUID

from utils.dependencies import get_trading_engine, get_db
from utils.logger import log_info
from utils.broadcaster import broadcast_trade_update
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
