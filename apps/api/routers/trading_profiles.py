"""
Trading Profiles Router

Handles CRUD operations for trading profiles.
"""

from typing import Literal, cast

from asyncpg.exceptions import UniqueViolationError
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import ValidationError

from datetime import datetime, timezone

import pytz

from domain.types import ZoneLikeDict
from events import ProfileConfigChangedEvent, get_event_bus
from repositories import Repositories
from schemas.responses import ProfileValidationResult, ResolvedTargetPreview, TPPreviewResponse
from schemas.trading_profiles import (
    ProfileSettings,
    TradingProfileCreate,
    TradingProfileDuplicate,
    TradingProfileListResponse,
    TradingProfileResponse,
    TradingProfileUpdate,
)
from services.trading._key_level_tp import (
    compute_remainder_points,
    distribute_contracts,
    resolve_key_level_targets,
)
from utils.dependencies import get_repositories
from utils.logger import log_debug, log_info


router = APIRouter(prefix="/trading-profiles", tags=["Trade Profiles"])


@router.get("", response_model=TradingProfileListResponse)
async def list_profiles(repos: Repositories = Depends(get_repositories)):
    """
    List all trading profiles.

    Returns profiles ordered with DEFAULT first, then alphabetically.
    """
    profiles = await repos.trading_profiles.get_all()
    return {"profiles": profiles, "total": len(profiles)}


@router.get("/active", response_model=TradingProfileResponse, summary="Active Profile")
async def get_active_profile(repos: Repositories = Depends(get_repositories)):
    """
    Currently active trading profile.

    Only one profile can be active at a time.
    The active profile contains position, entry, and exit settings.
    """
    profile = await repos.trading_profiles.get_active()
    if not profile:
        raise HTTPException(status_code=404, detail="No active profile found")
    return profile


@router.get("/{name}/tp-preview", response_model=TPPreviewResponse, summary="TP Preview")
async def preview_tp_targets(
    name: str,
    direction: Literal["long", "short"] = Query(..., description="Trade direction"),
    entry_price: float = Query(..., gt=0, description="Entry price"),
    repos: Repositories = Depends(get_repositories),
) -> TPPreviewResponse:
    """
    Preview resolved take profit targets for a profile.

    Runs the same key level TP resolution pipeline used during trade creation,
    returning the targets that would be auto-assigned to a new trade.
    """
    profile = await repos.trading_profiles.get_by_name(name)
    if not profile:
        raise HTTPException(status_code=404, detail=f"Profile '{name}' not found")

    settings = ProfileSettings.model_validate(profile["settings"])
    ticker = settings.position.ticker
    quantity = settings.position.quantity

    tp_settings = settings.management.exit_settings.take_profit
    kl = tp_settings.key_level if tp_settings else None

    if not tp_settings or not kl or not kl.enabled:
        return TPPreviewResponse(
            targets=[],
            entry_price=entry_price,
            direction=direction,
            ticker=ticker,
            distribution=kl.distribution if kl else [100],
            initial_quantity=quantity,
        )

    levels = await repos.levels.get_levels_as_dict(ticker)
    zones_raw = await repos.zones.get_current_zones(ticker)
    zones: list[ZoneLikeDict] = [cast(ZoneLikeDict, dict(z)) for z in zones_raw]

    trading_date = datetime.now(pytz.timezone("US/Eastern")).date()

    resolved = resolve_key_level_targets(
        levels=levels,
        entry_price=entry_price,
        direction=direction,
        min_profit_points=tp_settings.min_level_distance_points,
        current_date=trading_date,
        zones=zones,
        ticker=ticker,
        max_targets=kl.max_targets,
        min_target_spacing=kl.min_target_spacing,
    )

    quantities = (
        distribute_contracts(
            initial_qty=quantity,
            distribution=kl.distribution,
            num_found=len(resolved),
        )
        if resolved
        else []
    )

    targets = []
    for rt, qty in zip(resolved, quantities, strict=False):
        level_name = rt.get("level_name", "key_level")
        # Strip trailing price suffix: 'fvg_supply_bottom_6050.0' -> 'fvg_supply_bottom'
        if level_name.startswith("fvg_"):
            parts = level_name.rsplit("_", 1)
            if len(parts) == 2:
                try:
                    float(parts[1])
                    level_name = parts[0]
                except ValueError:
                    pass

        targets.append(
            ResolvedTargetPreview(
                level_name=level_name,
                level_price=float(rt.get("level_price", rt["target_price"])),
                target_price=float(rt["target_price"]),
                target_points=round(float(rt["target_points"]), 2),
                tier=rt.get("tier", 4),
                quantity=qty,
                zone_health=rt.get("zone_health"),
            )
        )

    remainder = None
    rem_settings = tp_settings.remainder
    if rem_settings and rem_settings.enabled:
        kl_distances = [t.target_points for t in targets]
        remainder = {
            "points": compute_remainder_points(rem_settings.points, kl_distances),
            "quantity": 0,
            "level": "remainder",
        }

    return TPPreviewResponse(
        targets=targets,
        remainder=remainder,
        entry_price=entry_price,
        direction=direction,
        ticker=ticker,
        distribution=kl.distribution,
        initial_quantity=quantity,
    )


@router.get("/{name}", response_model=TradingProfileResponse, summary="Profile")
async def get_profile(name: str, repos: Repositories = Depends(get_repositories)):
    """
    Trading profile by name.

    Profile names are case-insensitive.
    """
    profile = await repos.trading_profiles.get_by_name(name)
    if not profile:
        raise HTTPException(status_code=404, detail=f"Profile '{name}' not found")
    return profile


@router.post("/validate", response_model=ProfileValidationResult)
async def validate_profile_settings(settings: dict[str, object]):
    """
    Validate profile settings without saving.

    Use this before creating/updating a profile or running a backtest
    to check if the settings are valid.

    Returns 200 with valid=true if settings are valid.
    Returns 200 with valid=false and error details if invalid.
    """
    try:
        ProfileSettings.model_validate(settings)
        return ProfileValidationResult(valid=True, errors=[])
    except ValidationError as e:
        errors = []
        for err in e.errors():
            field = ".".join(str(x) for x in err["loc"])
            msg = err["msg"]
            errors.append(f"{field}: {msg}")
        return ProfileValidationResult(valid=False, errors=errors)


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
    Changes take effect immediately (no caching).
    """
    # Check if profile exists
    existing = await repos.trading_profiles.get_by_name(name)
    if not existing:
        raise HTTPException(status_code=404, detail=f"Profile '{name}' not found")

    settings_dict = request.settings.model_dump()
    log_debug(f"Updating profile '{name}' with settings keys: {list(settings_dict.keys())}")

    profile = await repos.trading_profiles.update(
        name=name,
        settings=settings_dict,
        description=request.description,
    )

    if profile:
        log_info(f"Profile '{name}' updated successfully")
        if existing["is_active"]:
            event_bus = get_event_bus()
            await event_bus.publish(
                "ProfileConfigChangedEvent",
                ProfileConfigChangedEvent(
                    profile_name=name,
                    reason="settings_updated",
                    timestamp=datetime.now(timezone.utc),
                ),
            )
    else:
        log_debug(f"Profile '{name}' update returned None")

    return profile


@router.delete("/{name}", status_code=204, summary="Profile")
async def delete_profile(name: str, repos: Repositories = Depends(get_repositories)):
    """
    Remove a trading profile.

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
):
    """
    Set a profile as active for live trading.

    Only one profile can be active at a time. Activating a profile
    deactivates any previously active profile.
    Changes take effect immediately (no caching).
    """
    profile = await repos.trading_profiles.activate(name)
    if not profile:
        raise HTTPException(status_code=404, detail=f"Profile '{name}' not found")

    log_info(f"Activated profile '{name}'")

    event_bus = get_event_bus()
    await event_bus.publish(
        "ProfileConfigChangedEvent",
        ProfileConfigChangedEvent(
            profile_name=name,
            reason="activated",
            timestamp=datetime.now(timezone.utc),
        ),
    )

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
