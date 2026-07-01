"""
Announcement Scheduler

Fires user-defined custom notification rules (time-of-day condition) from the
Notifications config. Each rule can speak (TTS) and/or push, at its own priority.
Holiday / early-close detection uses pandas_market_calendars (via utils/instruments).
"""

from __future__ import annotations

import asyncio
import traceback
from datetime import date, datetime

from constants.market import PT_TZ
from schemas.notifications import CustomRule, VoiceRole, resolve_priority
from services.notification_preferences import get_notification_preferences
from services.pushover_service import send_push
from services.tts_service import announce
from utils.instruments import is_trading_day
from utils.logger import log_debug, log_error, log_info

_DAY_MAP = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}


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


async def _fire_rule(rule: CustomRule, voices: dict[VoiceRole, str]) -> None:
    if rule.tts:
        voice = voices.get(rule.voice)
        announce(rule.message, voice=voice, icons="📢")
    if rule.push:
        priority, bypass = resolve_priority(rule.push_priority)
        await send_push(
            title=rule.name,
            message=rule.message,
            channel="alerts",
            priority=priority,
            bypass_quiet_downgrade=bypass,
        )


async def announcement_scheduler() -> None:
    """Poll every 30s and fire any custom rule whose time-of-day condition matches.

    Rules are read fresh each tick from the (cached) notification preferences, so
    operator edits take effect without a restart.
    """
    played_today: set[str] = set()
    cached_date: date | None = None
    is_holiday = False
    is_early = False

    while True:
        try:
            now = datetime.now(PT_TZ)
            current_time = now.time()
            today = now.date()
            weekday = now.weekday()

            if current_time.hour == 0 and current_time.minute == 0:
                played_today = set()

            if cached_date != today:
                is_tday, _ = is_trading_day(today, "SPX")
                is_holiday = not is_tday
                is_early = _is_early_close(today) if not is_holiday else False
                cached_date = today
                log_debug(
                    f"Announcement scheduler: date={today} holiday={is_holiday} early={is_early}"
                )

            prefs = get_notification_preferences()
            if prefs is None:
                await asyncio.sleep(30)
                continue

            config = await prefs.config()
            for rule in config.custom_rules:
                if not rule.enabled or rule.condition.type != "time_of_day":
                    continue
                if rule.id in played_today:
                    continue
                try:
                    hour, minute = map(int, rule.condition.time.split(":"))
                except (ValueError, AttributeError):
                    continue
                if current_time.hour != hour or current_time.minute != minute:
                    continue

                days = [_DAY_MAP[d.lower()] for d in rule.condition.days if d.lower() in _DAY_MAP]
                if weekday not in days:
                    continue
                if rule.condition.skip_holidays and is_holiday:
                    played_today.add(rule.id)
                    continue
                if rule.condition.early_close_only and not is_early:
                    played_today.add(rule.id)
                    continue
                if rule.condition.skip_early_close and is_early:
                    played_today.add(rule.id)
                    continue

                log_info(f"Firing custom notification: {rule.name}", "📢")
                await _fire_rule(rule, config.voices)
                played_today.add(rule.id)

        except Exception as e:  # noqa: BLE001 - scheduler loop boundary
            log_error(f"Announcement scheduler error: {e}")
            traceback.print_exc()

        await asyncio.sleep(30)
