"""
Load / save the Notifications configuration.

The event matrix, voices, and custom rules live in one JSONB blob under
``notifications_config`` in system_settings. Waking Hours live in the existing
``push_quiet_*`` keys (the pushover runtime reads them there); this module converts
between the two representations so the API always hands out / accepts a whole
``NotificationsConfig``.
"""

from __future__ import annotations

import json
from typing import Any, Optional
from uuid import uuid4

from pydantic import ValidationError

from repositories.system_settings import SystemSettingsRepository
from schemas.notifications import (
    EVENT_DEFAULTS,
    CustomRule,
    NotificationsConfig,
    TimeCondition,
    WakingHours,
)
from utils.logger import log_info, log_warning

NOTIFICATIONS_CONFIG_KEY = "notifications_config"
_VOICE_ROLES = {"scheduled", "bullish", "bearish", "default"}


def _merge_events(config: NotificationsConfig) -> NotificationsConfig:
    """Fill any built-in event missing from the stored blob with its default."""
    merged = {**{k: v.model_copy() for k, v in EVENT_DEFAULTS.items()}, **config.events}
    config.events = merged
    return config


def _parse_blob(raw: object) -> NotificationsConfig:
    data: Optional[dict[str, object]] = None
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                data = parsed
        except (ValueError, TypeError):
            data = None
    elif isinstance(raw, dict):
        data = raw
    if data is None:
        if raw is not None:
            log_warning(f"Invalid stored notifications_config ({raw!r}); using defaults.")
        return _merge_events(NotificationsConfig())
    try:
        return _merge_events(NotificationsConfig.model_validate(data))
    except ValidationError as e:
        log_warning(f"notifications_config failed validation; using defaults: {e}")
        return _merge_events(NotificationsConfig())


def waking_to_quiet(wh: WakingHours) -> tuple[bool, str, str]:
    """(downgrade_enabled, quiet_start, quiet_end). The quiet window is the
    complement of waking hours: it starts when waking ends and ends when waking
    starts."""
    return wh.enabled, wh.end, wh.start


def quiet_to_waking(enabled: bool, quiet_start: str, quiet_end: str) -> WakingHours:
    return WakingHours(enabled=enabled, start=quiet_end, end=quiet_start)


async def load_notifications_blob(repo: SystemSettingsRepository) -> NotificationsConfig:
    """Blob only (events/voices/custom_rules), defaults filled. Waking hours are left
    at model defaults — hot-path callers (the preferences cache) don't need them."""
    raw = await repo.get(NOTIFICATIONS_CONFIG_KEY, default=None)
    return _parse_blob(raw)


async def load_notifications_config(repo: SystemSettingsRepository) -> NotificationsConfig:
    """Full DTO for the settings endpoint: blob + waking hours read from push_quiet_*."""
    config = await load_notifications_blob(repo)
    enabled = await repo.get_bool("push_quiet_downgrade_enabled", default=True)
    quiet_start = await repo.get("push_quiet_start", default="22:00")
    quiet_end = await repo.get("push_quiet_end", default="05:30")
    config.waking_hours = quiet_to_waking(enabled, str(quiet_start), str(quiet_end))
    return config


async def save_notifications_config(
    repo: SystemSettingsRepository, config: NotificationsConfig
) -> tuple[bool, str, str]:
    """Persist the blob and the derived quiet window. Returns the
    (downgrade_enabled, quiet_start, quiet_end) tuple so the caller can push it into
    the live pushover service."""
    blob = config.model_dump(include={"voices", "events", "custom_rules", "random_messages"})
    await repo.set(NOTIFICATIONS_CONFIG_KEY, blob)

    enabled, quiet_start, quiet_end = waking_to_quiet(config.waking_hours)
    await repo.set("push_quiet_downgrade_enabled", enabled)
    await repo.set("push_quiet_start", quiet_start)
    await repo.set("push_quiet_end", quiet_end)
    return enabled, quiet_start, quiet_end


async def import_voice_yml_if_absent(  # type: ignore[explicit-any]  # YAML config
    repo: SystemSettingsRepository,
    voice_config: dict[str, Any] | None,
) -> None:
    """One-time migration: seed notifications_config from config/voice.yml the first
    time we run without a stored blob. Scheduled ``announcements`` become custom
    rules and ``voices`` become the role→VoiceId map. No-op once the key exists, so
    later operator edits are never clobbered."""
    existing = await repo.get(NOTIFICATIONS_CONFIG_KEY, default=None)
    if existing is not None:
        return

    rules: list[CustomRule] = []
    for item in (voice_config or {}).get("announcements", []):
        try:
            condition = TimeCondition(
                time=item["time"],
                days=item.get("days", ["mon", "tue", "wed", "thu", "fri"]),
                skip_holidays=item.get("skip_holidays", False),
                early_close_only=item.get("early_close_only", False),
                skip_early_close=item.get("skip_early_close", False),
            )
        except (KeyError, ValidationError):
            continue
        message = item["message"]
        rules.append(
            CustomRule(
                id=str(uuid4()),
                name=item.get("name") or message[:40],
                message=message,
                condition=condition,
            )
        )

    voices = {"scheduled": "Ruth", "bullish": "Ruth", "bearish": "Matthew", "default": "Ruth"}
    for role, vid in (voice_config or {}).get("voices", {}).items():
        if role in _VOICE_ROLES and isinstance(vid, str):
            voices[role] = vid

    config = NotificationsConfig(
        voices=voices,
        events={k: v.model_copy() for k, v in EVENT_DEFAULTS.items()},
        custom_rules=rules,
    )
    await repo.set(
        NOTIFICATIONS_CONFIG_KEY,
        config.model_dump(include={"voices", "events", "custom_rules", "random_messages"}),
    )
    log_info(f"Seeded notifications_config from voice.yml ({len(rules)} custom rules).")
