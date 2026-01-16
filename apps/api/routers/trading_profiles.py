"""
Trading Profiles Router

Handles CRUD operations for trading profiles.
"""

from asyncpg.exceptions import UniqueViolationError
from fastapi import APIRouter, Depends, HTTPException, Request

from repositories import Repositories
from schemas.trading_profiles import (
    TradingProfileCreate,
    TradingProfileDuplicate,
    TradingProfileListResponse,
    TradingProfileResponse,
    TradingProfileUpdate,
)
from services.profile_config import ProfileConfigService
from utils.dependencies import get_repositories
from utils.logger import log_info

router = APIRouter(prefix="/trading-profiles", tags=["TradingProfiles"])


def get_profile_config_service(request: Request) -> ProfileConfigService:
    """Get ProfileConfigService from app state."""
    service = getattr(request.app.state, "profile_config_service", None)
    if not service:
        raise HTTPException(status_code=503, detail="Profile config service not initialized")
    return service


@router.get("", response_model=TradingProfileListResponse)
async def list_profiles(repos: Repositories = Depends(get_repositories)):
    """
    List all trading profiles.

    Returns profiles ordered with DEFAULT first, then alphabetically.
    """
    profiles = await repos.trading_profiles.get_all()
    return {"profiles": profiles, "total": len(profiles)}


@router.get("/active", response_model=TradingProfileResponse)
async def get_active_profile(repos: Repositories = Depends(get_repositories)):
    """
    Get the currently active trading profile.

    Only one profile can be active at a time.
    The active profile contains position, entry, and exit settings.
    """
    profile = await repos.trading_profiles.get_active()
    if not profile:
        raise HTTPException(status_code=404, detail="No active profile found")
    return profile


@router.get("/{name}", response_model=TradingProfileResponse)
async def get_profile(name: str, repos: Repositories = Depends(get_repositories)):
    """
    Get a trading profile by name.

    Profile names are case-insensitive.
    """
    profile = await repos.trading_profiles.get_by_name(name)
    if not profile:
        raise HTTPException(status_code=404, detail=f"Profile '{name}' not found")
    return profile


@router.post("", response_model=TradingProfileResponse, status_code=201)
async def create_profile(
    request: TradingProfileCreate,
    repos: Repositories = Depends(get_repositories),
):
    """
    Create a new trading profile.

    Profile names must be unique (case-insensitive).
    A profile contains:
    - Position settings (what to trade)
    - Entry settings (qualification + restrictions)
    - Exit settings (long/short exit conditions)
    """
    try:
        profile = await repos.trading_profiles.create(
            name=request.name,
            settings=request.settings.model_dump(),
            description=request.description,
        )
        return profile
    except UniqueViolationError:
        raise HTTPException(
            status_code=409,
            detail=f"Profile '{request.name}' already exists",
        )


@router.patch("/{name}", response_model=TradingProfileResponse)
async def update_profile(
    name: str,
    request: TradingProfileUpdate,
    repos: Repositories = Depends(get_repositories),
):
    """
    Update a trading profile's settings and/or description.

    All profiles can be updated, including DEFAULT.
    """
    # Check if profile exists
    existing = await repos.trading_profiles.get_by_name(name)
    if not existing:
        raise HTTPException(status_code=404, detail=f"Profile '{name}' not found")

    profile = await repos.trading_profiles.update(
        name=name,
        settings=request.settings.model_dump(),
        description=request.description,
    )
    return profile


@router.delete("/{name}", status_code=204)
async def delete_profile(name: str, repos: Repositories = Depends(get_repositories)):
    """
    Delete a trading profile.

    The DEFAULT profile and the currently active profile cannot be deleted.
    """
    existing = await repos.trading_profiles.get_by_name(name)
    if not existing:
        raise HTTPException(status_code=404, detail=f"Profile '{name}' not found")
    if existing["name"].upper() == "DEFAULT":
        raise HTTPException(
            status_code=403,
            detail="The DEFAULT profile cannot be deleted",
        )
    if existing["is_active"]:
        raise HTTPException(
            status_code=403,
            detail=f"Cannot delete active profile '{name}'. Activate another profile first.",
        )

    await repos.trading_profiles.delete(name)


@router.post("/{name}/activate", response_model=TradingProfileResponse)
async def activate_profile(
    name: str,
    repos: Repositories = Depends(get_repositories),
    config_service: ProfileConfigService = Depends(get_profile_config_service),
):
    """
    Set a profile as active for live trading.

    Only one profile can be active at a time. Activating a profile
    deactivates any previously active profile.
    """
    profile = await repos.trading_profiles.activate(name)
    if not profile:
        raise HTTPException(status_code=404, detail=f"Profile '{name}' not found")

    # Reload config service to pick up new active profile
    await config_service.reload()
    log_info(f"Activated profile '{name}' and reloaded trading configuration")

    return profile


@router.post("/{name}/duplicate", response_model=TradingProfileResponse, status_code=201)
async def duplicate_profile(
    name: str,
    request: TradingProfileDuplicate,
    repos: Repositories = Depends(get_repositories),
):
    """
    Create a copy of an existing profile with a new name.

    The new profile is created as non-active and non-system.
    """
    try:
        profile = await repos.trading_profiles.duplicate(
            source_name=name,
            new_name=request.new_name,
            description=request.description,
        )
        if not profile:
            raise HTTPException(status_code=404, detail=f"Source profile '{name}' not found")
        return profile
    except UniqueViolationError:
        raise HTTPException(
            status_code=409,
            detail=f"Profile '{request.new_name}' already exists",
        )
