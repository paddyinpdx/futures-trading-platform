"""
Centralized notification utility for Keryx.
Use from any component to send TTS notifications.
"""

import requests
import logging
import threading

logger = logging.getLogger("keryx.notify")

WEBHOOK_URL = "http://localhost:8000/webhook/alert"

def notify(message: str, voice: str = None):
    """Send a TTS notification via the webhook (non-blocking)."""

    def _send():
        try:
            payload = {"message": message}
            if voice:
                payload["voice"] = voice
            requests.post(WEBHOOK_URL, json=payload, timeout=30)
        except Exception as e:
            logger.error(f"Failed to send notification: {e}")

    threading.Thread(target=_send, daemon=True).start()