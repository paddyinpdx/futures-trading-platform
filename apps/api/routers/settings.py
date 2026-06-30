"""
Settings Router

Manages application settings that can be toggled at runtime.
Settings persist to the database (system_settings table).
"""

from fastapi import APIRouter, Depends, HTTPException

from repositories import Repositories
from schemas.confluence import ConfluenceConfig
from schemas.responses import TTSSettingsResponse, TTSUpdateRequest
from services.confluence_settings import load_confluence_config, save_confluence_config
from services.tts_preferences import TTS_DEFAULTS, get_tts_preferences
from utils.dependencies import get_repositories

router = APIRouter(prefix="/settings", tags=["Settings"])


@router.get("/tts")
async def get_tts_preferences_endpoint() -> TTSSettingsResponse:
    """Get all TTS preferences."""
    prefs = get_tts_preferences()
    if prefs:
        toggles = await prefs.get_all()
        return TTSSettingsResponse(toggles=toggles)
    return TTSSettingsResponse(toggles=dict(TTS_DEFAULTS))


@router.put("/tts")
async def update_tts_preferences(
    request: TTSUpdateRequest,
    repos: Repositories = Depends(get_repositories),
) -> TTSSettingsResponse:
    """Update TTS preferences. Accepts boolean toggle keys."""
    if request.toggles:
        invalid_keys = set(request.toggles.keys()) - set(TTS_DEFAULTS.keys())
        if invalid_keys:
            raise HTTPException(status_code=400, detail=f"Unknown TTS keys: {sorted(invalid_keys)}")
        for key, value in request.toggles.items():
            await repos.system_settings.set(key, value)

    prefs = get_tts_preferences()
    if prefs:
        prefs.invalidate()
        toggles = await prefs.get_all()
        return TTSSettingsResponse(toggles=toggles)
    return TTSSettingsResponse(toggles=dict(TTS_DEFAULTS))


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
