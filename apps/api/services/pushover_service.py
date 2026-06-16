"""
Pushover Push Notification Service

Sends push notifications to the user's phone via Pushover API.
Used for trade lifecycle events (opened, closed, partial close) and
pre-trade alerts (TV pendings, contract rollover, approval-required).

Two-channel routing via separate Pushover applications:

- ``alerts``: pre-trade / informational. Things the operator may want to
  glance at, ignore, or silence independently. Configured via
  ``PUSHOVER_APP_TOKEN_ALERTS``.
- ``trades``: trade lifecycle + IBKR ops/safety. Things the operator
  generally wants louder and harder to miss. Configured via
  ``PUSHOVER_APP_TOKEN_TRADES``.

Each channel is a distinct Pushover application registered in
pushover.net, so the phone app shows them as separate rows with
independent mute / sound / quiet-hours settings.

Module-level singleton pattern (same as tts_service.py). Graceful no-op
if a channel is not configured.
"""

import os
from typing import Literal

import httpx

from utils.logger import log_debug, log_error, log_info, log_warning
from utils.time import now_pt

PUSHOVER_API_URL = "https://api.pushover.net/1/messages.json"

Channel = Literal["alerts", "trades"]

_app_tokens: dict[str, str] = {}
_user_key: str = ""
_warned_channels: set[str] = set()
_warned_unconfigured: bool = False

_quiet_enabled: bool = False
_quiet_start: str = ""
_quiet_end: str = ""


def configure_quiet_downgrade(*, enabled: bool, start: str, end: str) -> None:
    """Configure the night-time P1→P0 downgrade window. Called once at startup.

    Inside ``[start, end]`` PT (inclusive, wraps midnight when ``start > end``),
    priority-1 pushes are sent as priority-0 so they respect Pushover's per-app
    Quiet Hours instead of buzzing the operator. Emergency (P2) is never touched.
    """
    global _quiet_enabled, _quiet_start, _quiet_end
    _quiet_enabled = enabled
    _quiet_start = start
    _quiet_end = end
    if enabled:
        log_info(f"Pushover quiet-window downgrade active: P1→P0 {start}-{end} PT")


def _in_quiet_window(at_hhmm: str | None = None) -> bool:
    """Is the given (or current) PT time inside the quiet window? Inclusive
    bounds; wraps midnight when start > end (e.g. 22:00 → 05:30)."""
    if not _quiet_enabled or not _quiet_start or not _quiet_end:
        return False
    hhmm = at_hhmm if at_hhmm is not None else now_pt().strftime("%H:%M")
    if _quiet_start <= _quiet_end:
        return _quiet_start <= hhmm <= _quiet_end
    return hhmm >= _quiet_start or hhmm <= _quiet_end


def in_quiet_window(at_hhmm: str | None = None) -> bool:
    """Public view of the night-time quiet window — the condition under which a
    normal (priority-0) push would land silently on the device (Pushover's
    per-app Quiet Hours). Callers gate desk-side TTS on ``not in_quiet_window()``
    so they speak only when a P0 push would actually be heard. Returns False when
    the downgrade is disabled (window always "open")."""
    return _in_quiet_window(at_hhmm)


def _effective_priority(priority: int, at_hhmm: str | None = None) -> int:
    """Resolve the priority actually sent, applying the quiet-window downgrade.
    Only P1 is downgraded (to P0); P2 emergency and P0/P−1 pass through."""
    if priority == 1 and _in_quiet_window(at_hhmm):
        return 0
    return priority


def _send_priority(priority: int, *, bypass_quiet: bool, at_hhmm: str | None = None) -> int:
    """Priority actually sent: the quiet-window downgrade, unless ``bypass_quiet`` —
    in which case the raw priority passes through even inside the window (for the rare
    must-know P1, e.g. a deep-profit milestone)."""
    return priority if bypass_quiet else _effective_priority(priority, at_hhmm)


def configure(*, alerts_token: str, trades_token: str, user_key: str) -> None:
    """Configure Pushover credentials. Called once at startup.

    Either channel may be left blank — a missing channel just turns into
    a warn-and-skip at send time. The user key is shared across both
    apps because both apps belong to the same Pushover user account.
    """
    global _app_tokens, _user_key
    _user_key = user_key
    _app_tokens = {}
    if alerts_token:
        _app_tokens["alerts"] = alerts_token
    if trades_token:
        _app_tokens["trades"] = trades_token

    if not user_key:
        log_warning("Pushover not configured (PUSHOVER_USER_KEY missing)")
        return
    if not _app_tokens:
        log_warning(
            "Pushover not configured "
            "(PUSHOVER_APP_TOKEN_ALERTS / PUSHOVER_APP_TOKEN_TRADES both missing)"
        )
        return
    log_info(f"Pushover configured for channels: {sorted(_app_tokens.keys())}")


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
    channel: Channel,
    priority: int = 0,
    retry: int = 60,
    expire: int = 600,
    sound: str | None = None,
    bypass_quiet_downgrade: bool = False,
) -> None:
    """Send a push notification via Pushover. No-op if not configured.

    priority=2 (emergency) repeats the alert every `retry` seconds for up to
    `expire` seconds until the user acknowledges it in the Pushover app, and
    bypasses Do Not Disturb. Use for reconciliation/position-safety alerts
    that must wake the user at night.

    ``bypass_quiet_downgrade`` exempts THIS push from the night-time P1→P0
    quiet-window downgrade, so it fires at its raw priority even inside the
    window (every other caller still downgrades). Use for the rare must-know
    P1s — e.g. an open position crossing a deep-profit milestone.

    ``channel`` selects which Pushover application (and therefore which
    phone-side notification stream) the message is sent through. Required
    so every call site declares its bucket explicitly.
    """
    global _warned_unconfigured
    if _push_disabled():
        return
    if not _user_key or not _app_tokens:
        if not _warned_unconfigured:
            log_warning("Pushover not configured, skipping push notification")
            _warned_unconfigured = True
        return

    token = _app_tokens.get(channel)
    if not token:
        if channel not in _warned_channels:
            log_warning(
                f"Pushover channel '{channel}' has no app token configured; dropping push: {title}"
            )
            _warned_channels.add(channel)
        return

    resolved = _send_priority(priority, bypass_quiet=bypass_quiet_downgrade)
    if resolved != priority:
        log_debug(f"Quiet window: downgrading P{priority}→P{resolved} [{channel}]: {title}")
        priority = resolved

    payload: dict[str, str | int] = {
        "token": token,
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
                log_debug(f"Push sent [{channel}]: {title} (priority={priority})")
            else:
                log_error(f"Pushover API error: HTTP {resp.status_code} - {resp.text}")
    except Exception as e:  # noqa: BLE001 - never block trade processing
        log_error(f"Failed to send push notification: {e}")
