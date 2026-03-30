"""
Settings Router

Manages application settings that can be toggled at runtime.
Settings persist to the database (system_settings table).
"""

from fastapi import APIRouter, Depends, HTTPException

from repositories import Repositories
from schemas.responses import TTSPreferencesResponse
from services.tts_preferences import TTS_DEFAULTS, get_tts_preferences
from utils.dependencies import get_repositories

router = APIRouter(prefix="/settings", tags=["Settings"])


@router.get("/tts", response_model=TTSPreferencesResponse)
async def get_tts_preferences_endpoint() -> dict[str, bool]:
    """Get all TTS preference toggles."""
    prefs = get_tts_preferences()
    if prefs:
        return await prefs.get_all()
    return dict(TTS_DEFAULTS)


@router.put("/tts", response_model=TTSPreferencesResponse)
async def update_tts_preferences(
    updates: dict[str, bool],
    repos: Repositories = Depends(get_repositories),
) -> dict[str, bool]:
    """Update one or more TTS preference toggles. Only known keys accepted."""
    invalid_keys = set(updates.keys()) - set(TTS_DEFAULTS.keys())
    if invalid_keys:
        raise HTTPException(status_code=400, detail=f"Unknown TTS keys: {sorted(invalid_keys)}")

    for key, value in updates.items():
        await repos.system_settings.set(key, value)

    prefs = get_tts_preferences()
    if prefs:
        prefs.invalidate()
        return await prefs.get_all()
    return dict(TTS_DEFAULTS)
