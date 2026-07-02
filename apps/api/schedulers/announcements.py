"""
Announcement Schedulers

Two TTS-only schedulers driven by the Notifications config:

- ``announcement_scheduler`` fires Scheduled Messages (a time-of-day condition).
- ``random_message_scheduler`` spreads each Random Message ``qty_per_session`` times
  across random moments of the RTH session (from ``get_rth_session``, so early-close
  days use the real early close and holidays are skipped).

Both read the config fresh each tick from the cached notification preferences (the
cache is invalidated on save), so operator edits take effect without a restart.
Holiday / early-close detection uses pandas_market_calendars (via utils/instruments).
"""

from __future__ import annotations

import asyncio
import random
import traceback
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from constants.market import PT_TZ
from schemas.notifications import CustomRule, RandomMessage, VoiceRole
from services.notification_preferences import get_notification_preferences
from services.tts_service import announce
from utils.instruments import get_rth_session, is_trading_day
from utils.logger import log_debug, log_error, log_info
from utils.time import now_pt

_DAY_MAP = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
_TICK_SECONDS = 30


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


def _fire_rule(rule: CustomRule, voices: dict[VoiceRole, str]) -> None:
    announce(rule.message, voice=voices.get(rule.voice), icons="📢")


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

                log_info(f"Firing scheduled message: {rule.name}", "📢")
                _fire_rule(rule, config.voices)
                played_today.add(rule.id)

        except Exception as e:  # noqa: BLE001 - scheduler loop boundary
            log_error(f"Announcement scheduler error: {e}")
            traceback.print_exc()

        await asyncio.sleep(_TICK_SECONDS)


@dataclass
class _RandomPlan:
    """Per-session firing plan for one Random Message. ``qty`` is the value the plan was
    built for, so a mid-session qty edit triggers a re-plan of the remaining plays."""

    times: list[datetime]
    fired: int
    qty: int


def _random_fire_times(start: datetime, end: datetime, qty: int) -> list[datetime]:
    """``qty`` random instants in [start, end], sorted ascending."""
    if qty <= 0 or end <= start:
        return []
    span = (end - start).total_seconds()
    # random.uniform is fine here: announcement timing, not a security/crypto context.
    offsets = [random.uniform(0, span) for _ in range(qty)]  # nosec B311
    return sorted(start + timedelta(seconds=o) for o in offsets)


async def random_message_scheduler() -> None:
    """Speak each enabled Random Message ``qty_per_session`` times at random moments in
    the RTH session. Adding a message mid-session schedules its remaining plays across
    the rest of the session; deleting/disabling it (or a qty change) re-plans on the
    next tick from the freshly-read config."""
    session_date: date | None = None
    session_hours: tuple[time, time] | None = None
    plans: dict[str, _RandomPlan] = {}

    while True:
        try:
            now = now_pt()
            today = now.date()

            if session_date != today:
                # None on a holiday/weekend; the tuple carries the calendar's real
                # close, so early-close days need no special handling here.
                session_hours = get_rth_session(today, "SPX")
                session_date = today
                plans = {}

            prefs = get_notification_preferences()
            if prefs is None or session_hours is None:
                await asyncio.sleep(_TICK_SECONDS)
                continue

            open_t, close_t = session_hours
            session_open = PT_TZ.localize(datetime.combine(today, open_t))
            session_end = PT_TZ.localize(datetime.combine(today, close_t))
            if now < session_open or now >= session_end:
                await asyncio.sleep(_TICK_SECONDS)
                continue

            config = await prefs.config()
            enabled = [m for m in config.random_messages if m.enabled and m.message.strip()]
            live_ids = {m.id for m in enabled}
            for gone in [mid for mid in plans if mid not in live_ids]:
                del plans[gone]

            for msg in enabled:
                plan = plans.get(msg.id)
                if plan is None or plan.qty != msg.qty_per_session:
                    fired = plan.fired if plan else 0
                    plan = _RandomPlan(
                        times=_random_fire_times(now, session_end, msg.qty_per_session - fired),
                        fired=fired,
                        qty=msg.qty_per_session,
                    )
                    plans[msg.id] = plan

                due = [t for t in plan.times if t <= now]
                if not due:
                    continue
                plan.times = [t for t in plan.times if t > now]
                for _ in due:
                    plan.fired += 1
                    log_info(f"Firing random message: {msg.name}", "🎲")
                    _fire_random(msg, config.voices)

        except Exception as e:  # noqa: BLE001 - scheduler loop boundary
            log_error(f"Random message scheduler error: {e}")
            traceback.print_exc()

        await asyncio.sleep(_TICK_SECONDS)


def _fire_random(msg: RandomMessage, voices: dict[VoiceRole, str]) -> None:
    announce(msg.message, voice=voices.get(msg.voice), icons="🎲")
