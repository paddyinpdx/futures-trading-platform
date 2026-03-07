"""
Pushover Push Notification Service

Sends push notifications to the user's phone via Pushover API.
Used for trade lifecycle events (opened, closed, partial close).

Module-level singleton pattern (same as tts_service.py).
Graceful no-op if not configured.
"""

import httpx

from utils.logger import log_debug, log_error, log_info, log_warning

PUSHOVER_API_URL = "https://api.pushover.net/1/messages.json"

_app_token: str = ""
_user_key: str = ""
_configured: bool = False
_warned: bool = False


def configure(app_token: str, user_key: str) -> None:
    """Configure Pushover credentials. Called once at startup."""
    global _app_token, _user_key, _configured
    if app_token and user_key:
        _app_token = app_token
        _user_key = user_key
        _configured = True
        log_info("Pushover configured for trade notifications")
    else:
        log_warning("Pushover not configured (PUSHOVER_APP_TOKEN / PUSHOVER_USER_KEY missing)")


async def send_push(title: str, message: str) -> None:
    """Send a push notification via Pushover. No-op if not configured."""
    global _warned
    if not _configured:
        if not _warned:
            log_warning("Pushover not configured, skipping push notification")
            _warned = True
        return

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(
                PUSHOVER_API_URL,
                data={
                    "token": _app_token,
                    "user": _user_key,
                    "title": title,
                    "message": message,
                },
            )
            if resp.status_code == 200:
                log_debug(f"Push sent: {title}")
            else:
                log_error(f"Pushover API error: HTTP {resp.status_code} - {resp.text}")
    except Exception as e:  # noqa: BLE001 - never block trade processing
        log_error(f"Failed to send push notification: {e}")
