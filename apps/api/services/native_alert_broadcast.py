"""
Broadcast a freshly-stored native (Keryx-generated) advisory alert to the frontend.

Native alerts (CONF, scenarios) are stored with ``publish_event=False`` so they never
touch the trade pipeline — which means nothing on the event bus pushes them to the UI.
This helper is the live-push path: after a detector stores its advisory alert it calls
``broadcast_native_alert`` so the Native Alerts feed updates instantly (no re-fetch).

The payload mirrors ``_format_trade_alert`` (routers/alerts.py) so the shared AlertCard
renders a pushed row identically to a fetched one.
"""

from datetime import datetime

from domain.types import JsonValue


async def broadcast_native_alert(
    *,
    alert_id: object,
    ticker: str,
    source: str,
    price: float,
    message: str,
    icons: str,
    direction: str,
    timestamp: datetime,
) -> None:
    from services.broadcaster import send_to_frontend, should_suppress_broadcast

    if should_suppress_broadcast():
        return

    payload: dict[str, JsonValue] = {
        "id": str(alert_id),
        "timestamp": timestamp.isoformat(),
        "ticker": ticker,
        "source": source,
        "price": price,
        "message": message,
        "icons": icons,
        "direction": direction,
        "bias": direction,
        "alert_type": "trade",
        "has_trade": False,
        "pending_approval": False,
        "pending_entry": False,
        "cancelled": False,
    }
    await send_to_frontend("NativeAlertStoredEvent", payload)
