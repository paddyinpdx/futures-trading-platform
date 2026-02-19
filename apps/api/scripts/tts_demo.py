"""
TTS Demo Script - plays every type of voice message via the Keryx API.

Usage: python apps/api/scripts/tts_demo.py
       python apps/api/scripts/tts_demo.py --fast   # skip pauses between messages

Requires: Keryx API running on localhost:8000 with TTS enabled.
No extra dependencies needed (uses urllib from stdlib).
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.request
import urllib.error

# Add apps/api to path for formatter imports
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from utils.tts_formatters import (
    format_pending_trade_for_tts,
    format_qualification_result_for_tts,
    format_scale_out_for_tts,
    format_trade_alert_for_tts,
)

API_BASE = os.environ.get("KERYX_API_URL", "http://localhost:8000")
API_KEY = os.environ.get("KERYX_API_KEY", "")


def announce(message: str, voice: str | None = None, icon: str | None = None) -> None:
    """Send a TTS announcement via the Keryx API."""
    payload: dict[str, str | None] = {"message": message}
    if voice:
        payload["voice"] = voice
    if icon:
        payload["icon"] = icon

    data = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if API_KEY:
        headers["Authorization"] = f"Bearer {API_KEY}"

    req = urllib.request.Request(f"{API_BASE}/tts/announce", data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:  # nosec B310 - local API only
            result = json.loads(resp.read())
            status = result.get("status", "?")
            print(f"  -> {status}")
    except urllib.error.HTTPError as e:
        print(f"  -> HTTP {e.code}: {e.read().decode()[:100]}")
    except urllib.error.URLError as e:
        print(f"  -> Connection error: {e.reason}")
        print(f"     Is the API running at {API_BASE}?")


def demo_message(
    message: str, pause: float, voice: str | None = None, icon: str | None = None
) -> None:
    """Print and announce a message."""
    print(f"  Message: {message}")
    announce(message, voice=voice, icon=icon)
    time.sleep(pause)


def main() -> None:
    fast = "--fast" in sys.argv
    pause = 1.0 if not fast else 0.2

    print("=" * 60)
    print("Keryx TTS Demo")
    print(f"API: {API_BASE}")
    print("=" * 60)

    # --- Trade Alerts ---
    print("\n--- Trade Alerts ---\n")

    alerts = [
        ("REV", "MES1", "bullish", 6935.25, "REV|MES1|bullish|Pin Bar|78|6935.25"),
        ("REV", "MES1", "bearish", 6935.75, "REV|MES1|bearish|Engulfing|82|6935.75"),
        ("REVM", "MES1", "bullish", 6950.0, "REVM|MES1|bullish"),
        ("MAC", "MES1", "bullish", 6911.0, "MAC|MES1|bullish|6911"),
        ("ORB", "MES1", "bullish", 6060.0, "ORB|MES1|bullish|6060"),
        ("FVGREV", "MES1", "bullish", 6911.0, "FVGREV|MES1|bullish|6911"),
        ("FVGMO", "MES1", "bullish", 6050.0, "FVGMO|MES1|bullish|6050"),
        ("HLS", "MES1", "bullish", 6950.25, "HLS|MES1|bullish|PrevHigh|6950.25"),
        ("HLS", "MES1", "bearish", 6040.0, "HLS|MES1|bearish|PrevLow|6040"),
    ]

    for source, ticker, direction, price, raw_msg in alerts:
        msg = format_trade_alert_for_tts(source, ticker, direction, price, raw_msg)
        demo_message(msg, pause)

    # --- Qualification Results ---
    print("\n--- Qualification Results ---\n")

    demo_message(
        format_qualification_result_for_tts("REV", "bullish", "", qualified=True),
        pause,
    )
    for reason in [
        "ranging_market",
        "opposing_zone_wall",
        "freight_train",
        "outside_allowed_window:09:15",
    ]:
        msg = format_qualification_result_for_tts("REV", "bearish", reason, qualified=False)
        demo_message(msg, pause)

    # --- Trade Lifecycle ---
    print("\n--- Trade Lifecycle ---\n")

    demo_message("Opened MES1 bullish at 6935.", pause, icon="🎯")
    demo_message(format_pending_trade_for_tts("MES1", "bullish", 6935.25), pause, icon="⏳")
    demo_message("Closed MES1 bullish. target hit. 7.0 points. 35 dollar profit.", pause)
    demo_message("Closed MES1 bearish. stop loss. 3.5 points. 18 dollar loss.", pause)
    demo_message(
        format_scale_out_for_tts("MES1", "long", 2, 3, "remainder_tp", 7.0, 70.0),
        pause,
        icon="📤",
    )

    # --- Profile Change ---
    print("\n--- Profile Change ---\n")

    demo_message("Trading profile changed to aggressive-scalp", pause, icon="⚙️")

    # --- Scheduled Announcements ---
    print("\n--- Scheduled Announcements ---\n")

    for msg in [
        "Ding ding ding! Market is now open.",
        "First hour is over. Look at Initial Balance Range.",
        "Five minutes until market close.",
    ]:
        demo_message(msg, pause, icon="📢")

    # --- Auth Warnings ---
    print("\n--- Auth Warnings ---\n")

    demo_message(
        "Warning: Schwab authentication token is missing. Please re-authenticate to continue trading.",
        pause,
        icon="⚠️",
    )

    print("\n" + "=" * 60)
    print("Demo complete!")
    print("=" * 60)


if __name__ == "__main__":
    main()
