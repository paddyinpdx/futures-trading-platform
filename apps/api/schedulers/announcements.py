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
from typing import Any

from constants.market import PT_TZ
from utils.instruments import is_trading_day
from utils.logger import log_debug, log_error, log_info
from services.tts_service import announce


def _is_early_close(check_date: date) -> bool:
    """Check if the given date is an early close day using pandas_market_calendars."""
    import pandas_market_calendars as mcal

    try:
        calendar = mcal.get_calendar("NYSE")
        schedule = calendar.schedule(
            start_date=check_date.isoformat(), end_date=check_date.isoformat()
        )
        if schedule.empty:
            return False
        early = calendar.early_closes(schedule)
        return not early.empty
    except Exception:  # noqa: BLE001 - fallback to not early close
        return False


async def announcement_scheduler(  # type: ignore[explicit-any]  # YAML config
    voice_config: dict[str, Any],
) -> None:
    """
    Triggers scheduled announcements from voice.yml.

    Holiday and early close detection uses pandas_market_calendars
    (via utils/instruments.py) instead of YAML-maintained date lists.

    Args:
        voice_config: Voice configuration dict
    """
    if not voice_config or not voice_config.get("announcements"):
        log_info("Announcement scheduler: No announcements configured")
        return

    announcements = voice_config.get("announcements", [])
    day_map = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}

    log_info(f"Announcement scheduler: Loaded {len(announcements)} announcements")

    played_today: set[int] = set()
    # Per-day cache so we only call pandas once per day
    cached_date: date | None = None
    is_holiday = False
    is_early = False

    while True:
        now = datetime.now(PT_TZ)
        current_time = now.time()
        today = now.date()
        weekday = now.weekday()

        # Reset at midnight
        if current_time.hour == 0 and current_time.minute == 0:
            played_today = set()
            log_debug("Announcement scheduler: Reset played_today for new day")

        # Refresh holiday/early-close status once per day
        if cached_date != today:
            is_tday, _ = is_trading_day(today, "SPX")
            is_holiday = not is_tday
            is_early = _is_early_close(today) if not is_holiday else False
            cached_date = today
            log_debug(
                f"Announcement scheduler: date={today} holiday={is_holiday} early_close={is_early}"
            )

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
                    if item.get("skip_holidays", False) and is_holiday:
                        log_debug(f"Skipping announcement (holiday): {item['message'][:30]}...")
                        played_today.add(i)
                        continue

                    # Check early close conditions
                    if item.get("early_close_only", False) and not is_early:
                        played_today.add(i)
                        continue

                    if item.get("skip_early_close", False) and is_early:
                        log_debug(f"Skipping announcement (early close): {item['message'][:30]}...")
                        played_today.add(i)
                        continue

                    # All conditions met - send announcement
                    message = item["message"]
                    voice = voice_config.get("voices", {}).get("scheduled")

                    log_info(f"Triggering scheduled announcement: {message[:50]}...", "📢")
                    announce(message, voice=voice, icons="📢")

                    played_today.add(i)

            except Exception as e:  # noqa: BLE001 - scheduler loop boundary
                log_error(f"Error processing announcement {i}: {e}")
                traceback.print_exc()

        await asyncio.sleep(30)
