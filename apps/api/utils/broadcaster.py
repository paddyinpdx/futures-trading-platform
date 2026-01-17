"""
WebSocket Broadcaster

Manages WebSocket connections and provides broadcast functions for
real-time updates to connected clients.

Broadcast Suppression:
  Broadcasts are automatically suppressed during backtests and tests.
  This keeps TradeManager time-agnostic - it always calls broadcast functions,
  and the suppression logic lives here at the broadcast layer.
"""

import asyncio
import json
import os
from datetime import datetime
from typing import Set

import pytz
from websockets import WebSocketServerProtocol

from utils.transformers import format_tags, safe_jsonb

# Active WebSocket connections
_active_websockets: Set[WebSocketServerProtocol] = set()


def _should_suppress_broadcast() -> bool:
    """
    Check if broadcasts should be suppressed.

    Returns True if:
    - A backtest is currently running
    - Running in test environment (KERYX_ENVIRONMENT=test)

    This keeps TradeManager time-agnostic - it always calls broadcast functions,
    and the suppression logic lives here at the broadcast layer.
    """
    # Import here to avoid circular imports
    from core.backtester import is_backtest_running

    if is_backtest_running():
        return True
    if os.environ.get("KERYX_ENVIRONMENT") == "test":
        return True
    return False


def get_websockets() -> Set[WebSocketServerProtocol]:
    """Get the set of active websockets."""
    return _active_websockets


def add_websocket(ws: WebSocketServerProtocol) -> None:
    """Add a websocket connection."""
    _active_websockets.add(ws)


def remove_websocket(ws: WebSocketServerProtocol) -> None:
    """Remove a websocket connection."""
    _active_websockets.discard(ws)


def websocket_count() -> int:
    """Get number of connected clients."""
    return len(_active_websockets)


async def _broadcast(message: dict) -> None:
    """Internal broadcast helper."""
    if not _active_websockets:
        return
    payload = json.dumps(message).encode("utf-8")
    await asyncio.gather(*[ws.send(payload) for ws in _active_websockets], return_exceptions=True)


async def broadcast_trade_update(trade: dict) -> None:
    """Notify all WebSocket clients of trade state change."""
    # Suppress during backtests/tests (keeps TradeManager time-agnostic)
    if _should_suppress_broadcast():
        return

    message = {
        "type": "trade_update",
        "data": {
            "id": str(trade["id"]),
            "status": trade.get("status", "open"),
            "pnl_pct": float(trade.get("pnl_pct", 0)) if trade.get("pnl_pct") else 0,
            "pnl_dollars": float(trade.get("pnl_dollars", 0)) if trade.get("pnl_dollars") else 0,
            "exit_reason": trade.get("exit_reason"),
            "stop_loss_pct": float(trade.get("stop_loss_pct"))
            if trade.get("stop_loss_pct")
            else None,
            "profit_target_pct": float(trade.get("profit_target_pct"))
            if trade.get("profit_target_pct")
            else None,
            "spx_stop_loss": float(trade.get("spx_stop_loss"))
            if trade.get("spx_stop_loss")
            else None,
            "spx_profit_target": float(trade.get("spx_profit_target"))
            if trade.get("spx_profit_target")
            else None,
            "option_price_stop": float(trade.get("option_price_stop"))
            if trade.get("option_price_stop")
            else None,
            "option_price_target": float(trade.get("option_price_target"))
            if trade.get("option_price_target")
            else None,
            "target_mode": trade.get("target_mode"),
            "breakeven_triggered": trade.get("breakeven_triggered", False),
        },
    }
    await _broadcast(message)


async def broadcast_position_update(position: dict) -> None:
    """Notify all WebSocket clients of position P&L update."""
    message = {
        "type": "position_update",
        "data": {
            "id": str(position["id"]),
            "current_option_price": float(position.get("current_option_price", 0)),
            "pnl_pct": float(position.get("pnl_pct", 0)),
            "pnl_dollars": float(position.get("pnl_dollars", 0)),
            "peak_pnl_pct": float(position.get("peak_pnl_pct", 0)),
            "max_drawdown_pct": float(position.get("max_drawdown_pct", 0)),
            "price_updated_at": datetime.now(pytz.UTC).isoformat(),
        },
    }
    await _broadcast(message)


async def broadcast_price_update(ticker: str, price: float) -> None:
    """Notify all WebSocket clients of price tick."""
    message = {
        "type": "price_update",
        "data": {"ticker": ticker, "price": float(price), "timestamp": datetime.now().isoformat()},
    }
    await _broadcast(message)


async def broadcast_alert_update(alert: dict) -> None:
    """Notify all WebSocket clients of new alert."""
    # Handle timestamp - could be string, datetime, or None
    ts = alert.get("timestamp")
    if ts is None:
        ts = datetime.now().isoformat()
    elif hasattr(ts, "isoformat"):
        ts = ts.isoformat()

    message = {
        "type": "alert",
        "data": {
            "id": str(alert.get("id")),
            "ticker": alert.get("ticker"),
            "source": alert.get("source"),
            "message": alert.get("message"),
            "direction": alert.get("direction"),
            "confidence": alert.get("confidence"),
            "price": float(alert.get("price")) if alert.get("price") else None,
            "alert_type": alert.get("alert_type", "trade_alert"),
            "icons": alert.get("icons", "ℹ️"),
            "timestamp": ts,
            "raw_score": alert.get("raw_score"),
            "qualified_score": alert.get("qualified_score"),
            "qualification_details": alert.get("qualification_details"),
            "has_trade": alert.get("traded", False),
        },
    }
    await _broadcast(message)


async def broadcast_error(error_message: str) -> None:
    """Notify all WebSocket clients of server error."""
    message = {
        "type": "error",
        "data": {"message": error_message, "timestamp": datetime.now().isoformat()},
    }
    await _broadcast(message)


async def broadcast_gap_detected(gap_data: dict) -> None:
    """Notify all WebSocket clients of gap detection."""
    message = {"type": "gap_detected", "data": gap_data}
    await _broadcast(message)


async def broadcast_conditions_update(conditions_data: dict) -> None:
    """Notify all WebSocket clients of market conditions update."""
    message = {"type": "conditions_update", "data": conditions_data}
    await _broadcast(message)


async def broadcast_replay_message(message: dict) -> None:
    """Broadcast a replay-specific message."""
    await _broadcast(message)


async def broadcast_json(data: dict) -> None:
    """
    Broadcast arbitrary JSON data to all WebSocket clients.

    Use this for custom messages that don't fit the standard broadcast types.
    The data dict should include a 'type' field for client-side routing.
    """
    await _broadcast(data)


async def broadcast_positions_snapshot(db_pool, trading_engine) -> None:
    """
    Broadcast complete positions snapshot to all WebSocket clients.

    This is called after trades open/close to push full position data
    to the frontend, eliminating the need for polling.

    Args:
        db_pool: Database connection pool
        trading_engine: Trading engine instance
    """
    # Suppress during backtests/tests (keeps TradeManager time-agnostic)
    if _should_suppress_broadcast():
        return

    if not _active_websockets:
        return
    if not trading_engine:
        return

    try:
        today_start = datetime.now(trading_engine.tz).replace(
            hour=0, minute=0, second=0, microsecond=0
        )

        # Get open positions
        trades = await trading_engine.get_open_trades()
        open_positions = []

        for trade in trades:
            instrument_type = trade.get("instrument_type", "future")
            contract_multiplier = trade.get("contract_multiplier", 1)

            # P&L calculation from underlying price change
            entry_price = float(trade["entry_price"])
            ticker = trade.get("ticker", "MES1")
            ticker_current_price = trading_engine.price_provider.get_price(ticker) or entry_price

            # P&L calculation
            price_diff = ticker_current_price - entry_price
            if trade.get("direction") == "bearish":
                price_diff = -price_diff  # Reverse for shorts
            pnl_pct = (price_diff / entry_price) * 100
            pnl_dollars = price_diff * contract_multiplier * trade.get("quantity", 1)

            peak_pnl_pct = float(trade.get("peak_pnl_pct", 0) or 0)
            max_drawdown_pct = float(trade.get("max_drawdown_pct", 0) or 0)

            if pnl_pct > peak_pnl_pct:
                peak_pnl_pct = pnl_pct

            peak_pnl_dollars = (peak_pnl_pct / 100) * entry_price * contract_multiplier
            max_drawdown_dollars = (max_drawdown_pct / 100) * entry_price * contract_multiplier

            direction = trade.get("direction", "bullish")

            open_positions.append(
                {
                    "id": str(trade["id"]),
                    "opened_at": trade["opened_at"].isoformat(),
                    "ticker": trade.get("ticker", "MES1"),
                    "trading_account": trade["trading_account"],
                    "direction": direction,
                    "entry_price": float(trade["entry_price"]),
                    "current_price": ticker_current_price,
                    "pnl_pct": round(pnl_pct),
                    "pnl_dollars": round(pnl_dollars, 2),
                    "peak_pnl_pct": round(peak_pnl_pct),
                    "peak_pnl_dollars": round(peak_pnl_dollars, 2),
                    "max_drawdown_pct": round(max_drawdown_pct),
                    "max_drawdown_dollars": round(max_drawdown_dollars, 2),
                    "profit_target": float(trade["profit_target_pct"])
                    if trade["profit_target_pct"] is not None
                    else None,
                    "stop_loss": float(trade["stop_loss_pct"])
                    if trade["stop_loss_pct"] is not None
                    else None,
                    "breakeven_triggered": trade.get("breakeven_triggered", False),
                    "management_mode": trade.get("management_mode"),
                    "is_live": trade.get("live", False),
                    "tags": format_tags(trade.get("tags")),
                    "manual": trade.get("manual", False),
                    "raw_confidence": int(trade.get("raw_score"))
                    if trade.get("raw_score") is not None
                    else None,
                    "qualified_confidence": int(trade.get("qualified_score"))
                    if trade.get("qualified_score") is not None
                    else None,
                    "qualification_details": safe_jsonb(trade.get("qualification_details")),
                    "price_source": trade.get("price_source", "live"),
                    "target_mode": trade.get("target_mode", "price_pct"),
                    "price_profit_target": float(trade["price_profit_target"])
                    if trade.get("price_profit_target")
                    else None,
                    "price_stop_loss": float(trade["price_stop_loss"])
                    if trade.get("price_stop_loss")
                    else None,
                    "breakeven_mode": trade.get("breakeven_mode", "price_pct"),
                    "price_breakeven": float(trade["price_breakeven"])
                    if trade.get("price_breakeven")
                    else None,
                    "instrument_type": instrument_type,
                    "contract_multiplier": contract_multiplier,
                    "quantity": trade.get("quantity", 1),
                }
            )

        # Use repository for all database queries
        from repositories import Repositories

        repos = Repositories.create(db_pool)

        # Get pending orders using repository (includes confidence data)
        pending_orders_raw = await repos.trades.get_pending_trades(today_start)

        pending_orders = []
        for order in pending_orders_raw:
            pending_orders.append(
                {
                    "id": str(order["id"]),
                    "opened_at": order["opened_at"].isoformat(),
                    "ticker": order.get("ticker", "MES1"),
                    "direction": order.get("direction", "bullish"),
                    "limit_price": float(order["limit_price"]) if order.get("limit_price") else 0,
                    "entry_price_mode": order.get("entry_price_mode", "limit_price"),
                    "trading_account": order["trading_account"],
                    "target_mode": order.get("target_mode"),
                    "price_profit_target": float(order["price_profit_target"])
                    if order.get("price_profit_target")
                    else None,
                    "price_stop_loss": float(order["price_stop_loss"])
                    if order.get("price_stop_loss")
                    else None,
                    "breakeven_mode": order.get("breakeven_mode"),
                    "price_breakeven": float(order["price_breakeven"])
                    if order.get("price_breakeven")
                    else None,
                    # Include confidence data (now available from repository)
                    "raw_score": int(order.get("raw_score"))
                    if order.get("raw_score") is not None
                    else None,
                    "qualified_score": int(order.get("qualified_score"))
                    if order.get("qualified_score") is not None
                    else None,
                    "is_live": order.get("live", False),
                    "approval_required": order.get("approval_required", False),
                }
            )

        # Get closed trades using single source of truth (applies backtest run filtering)
        today_date = datetime.now(trading_engine.tz).date()
        closed_trades_raw = await repos.get_closed_trades_for_dashboard(today_date, today_start)

        closed_positions = []
        closed_pnl_total = 0.0
        for trade in closed_trades_raw:
            pnl_dollars = float(trade["pnl_dollars"] or 0)
            closed_pnl_total += pnl_dollars
            closed_positions.append(
                {
                    "id": str(trade["id"]),
                    "opened_at": trade["opened_at"].isoformat(),
                    "closed_at": trade["closed_at"].isoformat() if trade["closed_at"] else None,
                    "ticker": trade.get("ticker", "MES1"),
                    "trading_account": trade["trading_account"],
                    "direction": trade.get("direction", "bullish"),
                    "instrument_type": trade.get("instrument_type", "future"),
                    "entry_price": float(trade["entry_price"]) if trade.get("entry_price") else 0,
                    "exit_price": float(trade["exit_price"]) if trade.get("exit_price") else 0,
                    "pnl_pct": round(float(trade["pnl_pct"] or 0), 2),
                    "pnl_dollars": round(pnl_dollars, 2),
                    "peak_pnl_pct": round(float(trade["peak_pnl_pct"] or 0), 2),
                    "max_drawdown_pct": round(float(trade["max_drawdown_pct"] or 0), 2),
                    "exit_reason": trade.get("exit_reason"),
                    "tags": format_tags(trade.get("tags")),
                    "manual": trade.get("manual", False),
                    "raw_confidence": int(trade.get("raw_score"))
                    if trade.get("raw_score") is not None
                    else None,
                    "qualified_confidence": int(trade.get("qualified_score"))
                    if trade.get("qualified_score") is not None
                    else None,
                    "qualification_details": safe_jsonb(trade.get("qualification_details")),
                }
            )

        # Calculate summary
        open_pnl_total = sum(pos["pnl_dollars"] for pos in open_positions)
        breakeven_count = sum(1 for pos in open_positions if pos.get("breakeven_triggered"))
        summary = {
            "open_count": len(open_positions),
            "closed_count": len(closed_positions),
            "breakeven_count": breakeven_count,
            "total_pnl_dollars": round(open_pnl_total + closed_pnl_total, 2),
        }

        # Broadcast to all clients
        message = {
            "type": "positions_snapshot",
            "data": {
                "open_positions": open_positions,
                "closed_positions": closed_positions,
                "pending_orders": pending_orders,
                "summary": summary,
            },
        }
        await _broadcast(message)

    except Exception as e:
        # Log but don't let broadcast errors propagate
        import traceback
        from utils.logger import log_error

        log_error(f"broadcast_positions_snapshot failed: {e}")
        traceback.print_exc()
