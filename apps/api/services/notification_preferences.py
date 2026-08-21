"""
Notification Preferences Service

Cached singleton (10s TTL) that reads the notifications_config blob and answers the
per-event questions call sites ask on every price tick / alert:
  - tts_enabled(event_id)
  - push_enabled(event_id)
  - push_target(event_id)  -> (channel, priority, bypass_quiet) or None

Fail-open policy: if the singleton isn't initialized, or an event id is unknown, TTS
defaults to on and push to off (an unrecognized trade-alert source still speaks, but
never silently starts pushing). Known events fall back to EVENT_DEFAULTS.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Callable, Literal, Optional

from schemas.notifications import (
    EVENT_DEFAULTS,
    EventNotify,
    NotificationsConfig,
    channel_for,
    range_bias_ticker_root,
    resolve_priority,
)
from utils.logger import log_debug

if TYPE_CHECKING:
    import asyncpg

_CACHE_TTL = 10.0  # seconds


class NotificationPreferences:
    def __init__(self, get_db_pool: Callable[[], Optional["asyncpg.Pool"]]) -> None:
        self._get_db_pool = get_db_pool
        self._cache: NotificationsConfig | None = None
        self._cache_loaded_at: float = 0.0

    async def _load(self) -> NotificationsConfig:
        now = time.monotonic()
        if self._cache is not None and (now - self._cache_loaded_at) < _CACHE_TTL:
            return self._cache

        from schemas.notifications import default_notifications_config

        config = default_notifications_config()
        pool = self._get_db_pool()
        if pool:
            try:
                from repositories.system_settings import SystemSettingsRepository
                from services.notifications_settings import load_notifications_blob

                config = await load_notifications_blob(SystemSettingsRepository(pool))
            except Exception as e:  # noqa: BLE001
                log_debug(f"Notification preferences: DB load failed, using defaults: {e}")

        self._cache = config
        self._cache_loaded_at = time.monotonic()
        return config

    async def _event(self, event_id: str) -> EventNotify | None:
        config = await self._load()
        return config.events.get(event_id) or EVENT_DEFAULTS.get(event_id)

    async def tts_enabled(self, event_id: str) -> bool:
        ev = await self._event(event_id)
        return ev.tts if ev is not None else True

    async def push_enabled(self, event_id: str) -> bool:
        ev = await self._event(event_id)
        return ev.push if ev is not None else False

    async def push_target(
        self, event_id: str
    ) -> tuple[Literal["alerts", "trades"], int, bool] | None:
        """(channel, pushover_priority, bypass_quiet_downgrade) or None if push off."""
        ev = await self._event(event_id)
        if ev is None or not ev.push:
            return None
        priority, bypass = resolve_priority(ev.push_priority)
        return channel_for(event_id), priority, bypass

    async def range_bias_ticker_enabled(self, group: Literal["flip", "align"], ticker: str) -> bool:
        """Per-ticker mute for the range-bias sections. Maps the incoming contract ticker to
        its root and returns its toggle; fail-open (True) for an off-list ticker."""
        config = await self._load()
        m = config.range_bias_flip_tickers if group == "flip" else config.range_bias_align_tickers
        return m.get(range_bias_ticker_root(ticker), True)

    async def config(self) -> NotificationsConfig:
        return await self._load()

    def phonetics(self) -> tuple[dict[str, str], dict[str, str]]:
        """Sync accessor: (acronym, word) phonetic maps — config overrides merged over the
        constants/phonetics.py defaults, from whatever config is currently cached. Used by
        the synchronous TTS normalizer; a fresh edit lands within the cache TTL like every
        other pref. Falls back to defaults when nothing is cached yet."""
        from constants.phonetics import DEFAULT_ACRONYM_PHONETICS, DEFAULT_WORD_PHONETICS

        acronyms = dict(DEFAULT_ACRONYM_PHONETICS)
        words = dict(DEFAULT_WORD_PHONETICS)
        cfg = self._cache
        if cfg is not None:
            acronyms.update(cfg.phonetics)
            words.update(cfg.word_phonetics)
        return acronyms, words

    def invalidate(self) -> None:
        self._cache = None
        self._cache_loaded_at = 0.0


_instance: NotificationPreferences | None = None


def init_notification_preferences(get_db_pool: Callable[[], Optional["asyncpg.Pool"]]) -> None:
    global _instance  # noqa: PLW0603
    _instance = NotificationPreferences(get_db_pool)


def get_notification_preferences() -> NotificationPreferences | None:
    return _instance


async def tts_enabled(event_id: str) -> bool:
    """Fail-open TTS gate for a built-in event."""
    prefs = _instance
    if prefs is None:
        ev = EVENT_DEFAULTS.get(event_id)
        return ev.tts if ev is not None else True
    return await prefs.tts_enabled(event_id)


async def push_enabled(event_id: str) -> bool:
    prefs = _instance
    if prefs is None:
        ev = EVENT_DEFAULTS.get(event_id)
        return ev.push if ev is not None else False
    return await prefs.push_enabled(event_id)


async def push_target(event_id: str) -> tuple[Literal["alerts", "trades"], int, bool] | None:
    """(channel, priority, bypass_quiet) for a built-in event, or None if push off."""
    prefs = _instance
    if prefs is None:
        ev = EVENT_DEFAULTS.get(event_id)
        if ev is None or not ev.push:
            return None
        priority, bypass = resolve_priority(ev.push_priority)
        return channel_for(event_id), priority, bypass
    return await prefs.push_target(event_id)


async def range_bias_ticker_enabled(group: Literal["flip", "align"], ticker: str) -> bool:
    """Fail-open per-ticker mute gate for the range-bias sections (RBFLIP/RBALIGN)."""
    prefs = _instance
    if prefs is None:
        return True
    return await prefs.range_bias_ticker_enabled(group, ticker)


async def send_event_push(event_id: str, title: str, body: str) -> None:
    """Push for a built-in event iff push is enabled for it, at its configured
    channel + priority. No-op when push is off. The single push-dispatch chokepoint
    every subscriber shares — add mute/rate policy here, not at call sites."""
    target = await push_target(event_id)
    if target is None:
        return
    channel, priority, bypass = target
    from services.pushover_service import send_push

    await send_push(title, body, channel=channel, priority=priority, bypass_quiet_downgrade=bypass)
