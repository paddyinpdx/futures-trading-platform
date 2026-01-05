"""
Centralized notification utility for Keryx.
Use from any component to send TTS notifications.
All notifications are throttled to prevent spam.
"""

import logging
import threading
import time

import requests

logger = logging.getLogger("keryx.notify")

WEBHOOK_URL = "http://localhost:8000/tts/announce"  # Use announce endpoint (no database storage)


class _NotificationThrottler:
    """Singleton to throttle all notifications."""

    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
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
                logger.debug(f"Throttled (too soon): {message[:50]}")
                return False

            # Skip if same message within cooldown
            if message == self._last_message and time_since_last < self._same_message_cooldown:
                logger.debug(f"Throttled (same): {message[:50]}")
                return False

            self._last_notify_time = now
            self._last_message = message
            return True


_throttler = _NotificationThrottler()


def notify(message: str, voice: str = None):
    """
    Send a TTS notification via the webhook.
    Automatically throttled to prevent spam.

    Args:
        message: Text to speak
        voice: Optional voice override
    """
    if not _throttler.is_allowed(message):
        return

    try:
        payload = {"message": message}
        if voice:
            payload["voice"] = voice
        requests.post(WEBHOOK_URL, json=payload, timeout=5)
    except Exception as e:
        logger.error(f"Failed to send notification: {e}")
