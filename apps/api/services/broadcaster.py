"""
WebSocket Broadcaster - Low-level WebSocket connection management.

This module provides ONLY the plumbing for WebSocket communication:
- Connection management (add/remove/count)
- Broadcast suppression during backtests/tests
- Core send functionality

Business logic for WHAT to send and WHEN to send lives in event subscribers
(subscribers/price_subscriber.py). This module does not import repositories
or services - it's pure WebSocket infrastructure.

Usage:
    # In subscribers, use send_to_frontend() to send messages:
    from services.broadcaster import send_to_frontend

    async def handle(self, event: TradeOpenedEvent):
        await send_to_frontend("TradeOpenedEvent", {"trade": event.trade, ...})
"""

import asyncio
import json
import os
from typing import Set

from websockets.legacy.server import WebSocketServerProtocol

from domain.types import JsonValue

# Active WebSocket connections
_active_websockets: Set[WebSocketServerProtocol] = set()


def should_suppress_broadcast() -> bool:
    """
    Check if broadcasts should be suppressed.

    Returns True if:
    - A backtest is currently running
    - Running in test environment (KERYX_ENVIRONMENT=test)

    Subscribers should check this before sending to frontend.
    """
    # Import here to avoid circular imports
    from services.backtesting import is_backtest_running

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
    from utils.logger import log_info

    _active_websockets.add(ws)
    log_info(f"WebSocket client connected. Total: {len(_active_websockets)}")


def remove_websocket(ws: WebSocketServerProtocol) -> None:
    """Remove a websocket connection."""
    from utils.logger import log_info

    _active_websockets.discard(ws)
    log_info(f"WebSocket client disconnected. Total: {len(_active_websockets)}")


def websocket_count() -> int:
    """Get number of connected clients."""
    return len(_active_websockets)


async def send_to_frontend(event_type: str, data: dict[str, JsonValue]) -> None:
    """
    Send a message to all connected WebSocket clients.

    This is the single function that subscribers use to send data to the frontend.
    It handles:
    - Checking if any clients are connected
    - Formatting the message as {type, data}
    - Broadcasting to all clients

    Args:
        event_type: Message type for frontend routing (e.g., "TradeUpdate", "Alert")
        data: Message payload
    """
    if not _active_websockets:
        return

    message = {"type": event_type, "data": data}
    payload = json.dumps(message).encode("utf-8")
    results = await asyncio.gather(
        *[ws.send(payload) for ws in _active_websockets], return_exceptions=True
    )
    # Log errors if any sends failed
    for result in results:
        if isinstance(result, Exception):
            from utils.logger import log_error

            log_error(f"WebSocket send failed: {result}")
