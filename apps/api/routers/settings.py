"""
Settings Router

Manages application settings that can be toggled at runtime.
Settings persist to the database (system_settings table).
"""

from fastapi import APIRouter, Depends

from repositories import Repositories
from schemas.confluence import ConfluenceConfig
from schemas.notifications import NotificationsConfig
from services.confluence_settings import load_confluence_config, save_confluence_config
from services.notification_preferences import get_notification_preferences
from services.notifications_settings import (
    load_notifications_config,
    save_notifications_config,
)
from utils.dependencies import get_repositories

router = APIRouter(prefix="/settings", tags=["Settings"])


@router.get("/notifications")
async def get_notifications_config(
    repos: Repositories = Depends(get_repositories),
) -> NotificationsConfig:
    """Get the full notifications config (event matrix, voices, custom rules, waking hours)."""
    return await load_notifications_config(repos.system_settings)


@router.put("/notifications")
async def update_notifications_config(
    config: NotificationsConfig,
    repos: Repositories = Depends(get_repositories),
) -> NotificationsConfig:
    """Replace the notifications config. Body is the full validated object. Waking
    hours are applied to the live pushover quiet window immediately (no restart)."""
    enabled, quiet_start, quiet_end = await save_notifications_config(repos.system_settings, config)

    from services.pushover_service import configure_quiet_downgrade

    configure_quiet_downgrade(enabled=enabled, start=quiet_start, end=quiet_end)

    prefs = get_notification_preferences()
    if prefs:
        prefs.invalidate()

    return await load_notifications_config(repos.system_settings)


@router.get("/notifications/phonetic-defaults")
async def get_phonetic_defaults() -> dict[str, dict[str, str]]:
    """Built-in TTS pronunciation defaults the Notifications tab seeds its editable
    tables from. Operator overrides in the config are merged OVER these."""
    from constants.phonetics import DEFAULT_ACRONYM_PHONETICS, DEFAULT_WORD_PHONETICS

    return {"acronyms": DEFAULT_ACRONYM_PHONETICS, "words": DEFAULT_WORD_PHONETICS}


@router.get("/confluence")
async def get_confluence_config(
    repos: Repositories = Depends(get_repositories),
) -> ConfluenceConfig:
    """Get the native confluence engine config (advisory TTS/push only)."""
    return await load_confluence_config(repos.system_settings)


@router.put("/confluence")
async def update_confluence_config(
    config: ConfluenceConfig,
    repos: Repositories = Depends(get_repositories),
) -> ConfluenceConfig:
    """Replace the confluence engine config. Body is the full validated object."""
    await save_confluence_config(repos.system_settings, config)
    return await load_confluence_config(repos.system_settings)


@router.get("/confluence/levels-catalog")
async def get_confluence_levels_catalog() -> list[dict[str, object]]:
    """The static source→levels catalog (from the LEVEL_SOURCES registry + label maps) that
    drives the per-level enable checkboxes on the Native Alerts → Confluences tab."""
    from constants.levels import (
        LEVEL_DISPLAY_LABELS,
        SOURCE_GROUP_LABELS,
        all_confluence_sources,
    )

    return [
        {
            "source": src,
            "label": SOURCE_GROUP_LABELS.get(src, src),
            "levels": [
                {"name": name, "label": LEVEL_DISPLAY_LABELS.get(name, name)} for name in names
            ],
        }
        for src, names in all_confluence_sources().items()
    ]
