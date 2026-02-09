"""
Announcement Schedulers

Time-based announcements:
- announcement_scheduler: Scheduled announcements from voice.yml
"""

from __future__ import annotations

import asyncio
import traceback
from datetime import date, datetime
from datetime import time as dt_time
from typing import TYPE_CHECKING, Any, Callable

import pytz

from utils.logger import log_debug, log_error, log_info
from services.tts_service import DEFAULT_VOICE, process_and_broadcast_alert

if TYPE_CHECKING:
    from utils.tts import Kokoro


async def announcement_scheduler(  # type: ignore[explicit-any]  # YAML config
    voice_config: dict[str, Any], get_kokoro_tts: Callable[[], Kokoro | None]
) -> None:
    """
    Triggers scheduled announcements from voice.yml.

    Args:
        voice_config: Voice configuration dict
        get_kokoro_tts: Function that returns Kokoro TTS instance
    """
    if not voice_config or not voice_config.get("announcements"):
        log_info("Announcement scheduler: No announcements configured")
        return

    announcements = voice_config.get("announcements", [])
    holidays = set()
    early_close = set()

    # Parse holidays
    for d in voice_config.get("holidays", []):
        if isinstance(d, date):
            holidays.add(d)
        else:
            try:
                holidays.add(date.fromisoformat(str(d)))
            except ValueError:
                pass

    # Parse early close days
    for d in voice_config.get("early_close", []):
        if isinstance(d, date):
            early_close.add(d)
        else:
            try:
                early_close.add(date.fromisoformat(str(d)))
            except ValueError:
                pass

    day_map = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}

    log_info(
        f"Announcement scheduler: Loaded {len(announcements)} announcements, "
        f"{len(holidays)} holidays, {len(early_close)} early close days"
    )

    played_today: set[int] = set()

    while True:
        now = datetime.now(pytz.timezone("America/Los_Angeles"))
        current_time = now.time()
        today = now.date()
        weekday = now.weekday()

        # Reset at midnight
        if current_time.hour == 0 and current_time.minute == 0:
            played_today = set()
            log_debug("Announcement scheduler: Reset played_today for new day")

        kokoro_tts = get_kokoro_tts()

        # Check each scheduled announcement
        for i, item in enumerate(announcements):
            try:
                # Parse time
                hour, minute = map(int, item["time"].split(":"))
                announcement_time = dt_time(hour, minute)

                # Check if it's time and not already played
                if (
                    current_time.hour == announcement_time.hour
                    and current_time.minute == announcement_time.minute
                    and i not in played_today
                ):
                    # Parse days
                    days = [
                        day_map[d.lower()]
                        for d in item.get("days", ["mon", "tue", "wed", "thu", "fri"])
                    ]

                    # Check if today is a scheduled day
                    if weekday not in days:
                        continue

                    # Check holiday skip
                    if item.get("skip_holidays", False) and today in holidays:
                        log_debug(f"Skipping announcement (holiday): {item['message'][:30]}...")
                        played_today.add(i)
                        continue

                    # Check early close conditions
                    is_early = today in early_close

                    if item.get("early_close_only", False) and not is_early:
                        played_today.add(i)
                        continue

                    if item.get("skip_early_close", False) and is_early:
                        log_debug(f"Skipping announcement (early close): {item['message'][:30]}...")
                        played_today.add(i)
                        continue

                    # All conditions met - send announcement
                    message = item["message"]
                    voice = voice_config.get("voices", {}).get("scheduled", DEFAULT_VOICE)

                    log_info(f"Triggering scheduled announcement: {message[:50]}...", "📢")
                    asyncio.create_task(
                        process_and_broadcast_alert(kokoro_tts, message, voice, "📢")
                    )

                    played_today.add(i)

            except Exception as e:  # noqa: BLE001 - scheduler loop boundary
                log_error(f"Error processing announcement {i}: {e}")
                traceback.print_exc()

        await asyncio.sleep(30)
