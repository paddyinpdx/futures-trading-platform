"""
Settings Router

Manages application settings that can be toggled at runtime.
Settings persist to the database (system_settings table).
"""

from fastapi import APIRouter, Depends

from repositories import Repositories
from schemas.confluence import ConfluenceConfig
from schemas.notifications import NotificationsConfig
from schemas.scenarios import ScenariosConfig
from services.confluence_settings import load_confluence_config, save_confluence_config
from services.notification_preferences import get_notification_preferences
from services.scenario_settings import load_scenarios_config, save_scenarios_config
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


@router.get("/scenarios")
async def get_scenarios_config(
    repos: Repositories = Depends(get_repositories),
) -> ScenariosConfig:
    """Get the native scenario detectors config (advisory TTS/push only)."""
    return await load_scenarios_config(repos.system_settings)


@router.put("/scenarios")
async def update_scenarios_config(
    config: ScenariosConfig,
    repos: Repositories = Depends(get_repositories),
) -> ScenariosConfig:
    """Replace the scenario detectors config. Body is the full validated object."""
    await save_scenarios_config(repos.system_settings, config)
    return await load_scenarios_config(repos.system_settings)


@router.get("/confluence/levels-catalog")
async def get_confluence_levels_catalog() -> list[dict[str, object]]:
    """The display-grouped level catalog (CONFLUENCE_LEVEL_GROUPS) that drives the per-level
    weight inputs on the Native Alerts → Confluences tab. Each level carries its own (source,
    name) — a display group may mix sources (VWAP = RVW + 2DVW) — plus its registry default
    weight so the UI shows the effective default until the operator overrides it."""
    from constants.levels import (
        CONFLUENCE_LEVEL_GROUPS,
        LEVEL_DEFAULT_WEIGHTS,
        LEVEL_DISPLAY_LABELS,
    )

    return [
        {
            "group": group,
            "levels": [
                {
                    "source": src,
                    "name": name,
                    "label": LEVEL_DISPLAY_LABELS.get(name, name),
                    "default_weight": LEVEL_DEFAULT_WEIGHTS.get(name, 1.0),
                }
                for src, name in levels
            ],
        }
        for group, levels in CONFLUENCE_LEVEL_GROUPS
    ]
