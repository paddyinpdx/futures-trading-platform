"""
Pushover Push Notification Service

Sends push notifications to the user's phone via Pushover API.
Used for trade lifecycle events (opened, closed, partial close).

Module-level singleton pattern (same as tts_service.py).
Graceful no-op if not configured.
"""

import os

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


def _push_disabled() -> bool:
    """True when push delivery is explicitly turned off.

    Push on/off is an orthogonal concern from the environment name or
    broker mode — controlled by one explicit flag so manual and automated
    runs can share the same environment and differ only by flags:

    - Manual local fake-broker sim → flag UNSET → push ON (prod-like; the
      operator confirms the trade lifecycle on their phone).
    - Automated test runs → ``KERYX_DISABLE_PUSH=1`` → push OFF.

    ``PYTEST_CURRENT_TEST`` is kept as a belt-and-suspenders backstop so a
    test that forgets the flag still can't page the operator.
    """
    return os.environ.get("KERYX_DISABLE_PUSH") == "1" or bool(
        os.environ.get("PYTEST_CURRENT_TEST")
    )


async def send_push(
    title: str,
    message: str,
    *,
    priority: int = 0,
    retry: int = 60,
    expire: int = 600,
    sound: str | None = None,
) -> None:
    """Send a push notification via Pushover. No-op if not configured.

    priority=2 (emergency) repeats the alert every `retry` seconds for up to
    `expire` seconds until the user acknowledges it in the Pushover app, and
    bypasses Do Not Disturb. Use for reconciliation/position-safety alerts
    that must wake the user at night.
    """
    global _warned
    if _push_disabled():
        return
    if not _configured:
        if not _warned:
            log_warning("Pushover not configured, skipping push notification")
            _warned = True
        return

    payload: dict[str, str | int] = {
        "token": _app_token,
        "user": _user_key,
        "title": title,
        "message": message,
    }
    if priority != 0:
        payload["priority"] = priority
    if priority == 2:
        # Pushover requires retry and expire for emergency priority.
        # Limits per Pushover API: retry ≥ 30s, expire ≤ 10800s (3h).
        payload["retry"] = max(30, retry)
        payload["expire"] = min(10800, expire)
    if sound:
        payload["sound"] = sound

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(PUSHOVER_API_URL, data=payload)
            if resp.status_code == 200:
                log_debug(f"Push sent: {title} (priority={priority})")
            else:
                log_error(f"Pushover API error: HTTP {resp.status_code} - {resp.text}")
    except Exception as e:  # noqa: BLE001 - never block trade processing
        log_error(f"Failed to send push notification: {e}")
