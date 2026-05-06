"""
Centralized notification utility for Keryx.
Use from any component to send TTS notifications.
All notifications are throttled to prevent spam.
"""

import os
import threading
import time
from typing import Optional

import requests

from utils.logger import log_debug, log_error

WEBHOOK_URL = "http://localhost:8000/tts/announce"  # Use announce endpoint (no database storage)


class _NotificationThrottler:
    """Singleton to throttle all notifications."""

    _instance: Optional["_NotificationThrottler"] = None
    _lock: threading.Lock = threading.Lock()
    _last_notify_time: float
    _last_message: str
    _same_message_cooldown: int
    _any_message_cooldown: int

    def __new__(cls) -> "_NotificationThrottler":
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._last_notify_time = 0
                    cls._instance._last_message = ""
                    cls._instance._same_message_cooldown = 120  # 2 min for same message
                    cls._instance._any_message_cooldown = 10  # 10 sec for any message
        return cls._instance

    def is_allowed(self, message: str) -> bool:
        """Check if notification is allowed."""
        now = time.time()
        with self._lock:
            time_since_last = now - self._last_notify_time

            # Skip if any message too soon
            if time_since_last < self._any_message_cooldown:
                log_debug(f"Throttled (too soon): {message[:50]}")
                return False

            # Skip if same message within cooldown
            if message == self._last_message and time_since_last < self._same_message_cooldown:
                log_debug(f"Throttled (same): {message[:50]}")
                return False

            self._last_notify_time = now
            self._last_message = message
            return True


_throttler = _NotificationThrottler()


def _should_suppress() -> bool:
    """Bail out before the cross-process POST during tests / when TTS is off.

    notify() POSTs to the dev API (a different process), so checks inside
    tts_service._should_suppress_tts don't apply. PYTEST_CURRENT_TEST is set
    automatically by pytest, so the test runner doesn't need to export anything.
    """
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return True
    if os.environ.get("KERYX_ENVIRONMENT") == "test":
        return True
    if os.environ.get("DISABLE_TTS", "").lower() in ("true", "1", "yes"):
        return True
    return False


def notify(message: str, voice: Optional[str] = None) -> None:
    """
    Send a TTS notification via the webhook.
    Automatically throttled to prevent spam.

    Args:
        message: Text to speak
        voice: Optional voice override
    """
    if _should_suppress():
        return

    if not _throttler.is_allowed(message):
        return

    try:
        payload = {"message": message}
        if voice:
            payload["voice"] = voice
        requests.post(WEBHOOK_URL, json=payload, timeout=5)
    except requests.RequestException as e:
        log_error(f"Failed to send notification: {e}")
