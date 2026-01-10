"""
Trading Profiles Router

Handles CRUD operations for trading profiles.
"""

from asyncpg.exceptions import UniqueViolationError
from fastapi import APIRouter, Depends, HTTPException, Request

from repositories import Repositories
from schemas.trading_profiles import (
    ActiveProfilesResponse,
    ProfileType,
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
    Get the currently active base trading profile.

    The active profile is used for live trading configuration.
    """
    profile = await repos.trading_profiles.get_active()
    if not profile:
        raise HTTPException(status_code=404, detail="No active profile found")
    return profile


@router.get("/active/all", response_model=ActiveProfilesResponse)
async def get_all_active_profiles(repos: Repositories = Depends(get_repositories)):
    """
    Get all active profiles (base, long, short).

    Returns the active profile for each type slot:
    - base: Used for qualification settings and general management
    - long: Exit settings for bullish trades
    - short: Exit settings for bearish trades
    """
    all_active = await repos.trading_profiles.get_all_active_profiles()
    return ActiveProfilesResponse(
        base=all_active.get("base"),
        long=all_active.get("long"),
        short=all_active.get("short"),
    )


@router.get("/by-type/{profile_type}", response_model=TradingProfileListResponse)
async def get_profiles_by_type(
    profile_type: ProfileType,
    repos: Repositories = Depends(get_repositories),
):
    """
    Get all profiles of a specific type.

    Args:
        profile_type: base, long, or short
    """
    profiles = await repos.trading_profiles.get_by_type(profile_type)
    return {"profiles": profiles, "total": len(profiles)}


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
    Profile type determines how the profile is used:
    - base: Qualification settings and general management
    - long: Exit settings for bullish trades
    - short: Exit settings for bearish trades
    """
    try:
        profile = await repos.trading_profiles.create(
            name=request.name,
            settings=request.settings.model_dump(),
            description=request.description,
            profile_type=request.profile_type,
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
    Set a base profile as active for live trading (legacy endpoint).

    Only one base profile can be active at a time.
    For multi-profile support, use POST /{name}/activate/{profile_type} instead.
    """
    profile = await repos.trading_profiles.activate(name)
    if not profile:
        raise HTTPException(status_code=404, detail=f"Profile '{name}' not found")

    # Reload config service to pick up new active profile
    await config_service.reload()
    log_info(f"Activated profile '{name}' and reloaded trading configuration")

    return profile


@router.post("/{name}/activate/{profile_type}", response_model=TradingProfileResponse)
async def activate_profile_for_type(
    name: str,
    profile_type: ProfileType,
    repos: Repositories = Depends(get_repositories),
    config_service: ProfileConfigService = Depends(get_profile_config_service),
):
    """
    Activate a profile for a specific type slot.

    The system maintains 3 active profiles simultaneously:
    - base: Used for qualification settings and general management
    - long: Exit settings for bullish trades
    - short: Exit settings for bearish trades

    The profile's type must match the requested type slot.
    """
    profile = await repos.trading_profiles.activate_for_type(name, profile_type)
    if not profile:
        # Check if profile exists
        existing = await repos.trading_profiles.get_by_name(name)
        if not existing:
            raise HTTPException(status_code=404, detail=f"Profile '{name}' not found")
        # Profile exists but type doesn't match
        raise HTTPException(
            status_code=400,
            detail=f"Profile '{name}' has type '{existing['profile_type']}', "
            f"cannot activate for type '{profile_type}'",
        )

    # Reload config service to pick up new active profiles
    await config_service.reload()
    log_info(f"Activated profile '{name}' for {profile_type} slot")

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
