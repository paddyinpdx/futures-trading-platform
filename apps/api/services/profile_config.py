"""
Profile Configuration Service

Loads the active trading profile from the database and provides
typed configuration to TradeManager and related services.

This service bridges the gap between database-stored profiles and
the in-memory configuration used by the trading engine.

CACHING: Settings are cached in memory after first DB load. The cache
is invalidated via invalidate_cache() when ProfileConfigChangedEvent
is published (on profile update or activation). This avoids a DB query
on every price tick while still reflecting changes promptly.

BACKTEST OVERRIDE: During backtests, set_backtest_override() injects
a frozen ProfileSettings snapshot. All get_*_settings() methods check
the override first — this avoids duplicating "if backtest, use cache;
else use profile service" branching in every subscriber/service.

Lookup order: _backtest_override → _cached_settings → DB query.

TYPE SAFETY: All methods return typed Pydantic models, not dicts.
Validation happens immediately on load - if required fields are missing,
a clear error is raised rather than using silent defaults.
"""

from typing import Optional

import asyncpg
from pydantic import ValidationError

from domain.types import JsonValue, SystemConfigDict, TradingProfileRow

from repositories.trading_profiles import TradingProfileRepository
from schemas.trading_profiles import (
    ExitSettings,
    ManagementSettings,
    PositionSettings,
    ProfileSettings,
    QualificationSettings,
    RestrictionCriterion,
)
from utils.logger import log_info, log_warning


class ProfileValidationError(Exception):
    """Raised when profile settings fail validation."""

    def __init__(self, message: str, errors: list[str] | None = None):
        super().__init__(message)
        self.errors = errors or []


class ProfileConfigService:
    """
    Manages trading configuration from database profiles.

    A profile contains:
    - Position: What to trade (ticker, quantity)
    - Qualification: When to enter (alert_types, gates, etc.)
    - Management: Trade limits and exits (max_open_contracts_rth, exit_settings)

    Only one profile can be active at a time (is_active=true).

    Settings are cached in memory after first DB load and invalidated
    via invalidate_cache() on profile changes. All methods return typed
    Pydantic models, not dicts.
    """

    def __init__(self, db_pool: asyncpg.Pool, system_config: SystemConfigDict):
        """
        Initialize with database pool and system configuration.

        Args:
            db_pool: asyncpg connection pool
            system_config: Base system configuration from system.yml
                          (contains timezone, market hours, accounts, etc.)
        """
        self.db = db_pool
        self.system_config = system_config
        self._profile_repo = TradingProfileRepository(db_pool)
        self._backtest_override: Optional[ProfileSettings] = None
        self._cached_settings: Optional[ProfileSettings] = None

    def set_backtest_override(self, settings: ProfileSettings) -> None:
        """Set a frozen config snapshot to use during a backtest run.

        While set, all get_*_settings() methods return from this snapshot
        instead of querying the database.
        """
        self._backtest_override = settings

    def clear_backtest_override(self) -> None:
        """Remove the backtest override, restoring normal DB lookups."""
        self._backtest_override = None

    def invalidate_cache(self) -> None:
        """Clear the cached settings, forcing a fresh DB lookup on next access."""
        self._cached_settings = None

    def _validate_settings(
        self, settings: dict[str, JsonValue], context: str = "profile"
    ) -> ProfileSettings:
        """
        Validate settings dict and return typed ProfileSettings.

        Args:
            settings: Raw settings dict from database
            context: Description for error messages (e.g., "profile", "config_snapshot")

        Returns:
            Validated ProfileSettings model

        Raises:
            ProfileValidationError: If validation fails with details
        """
        try:
            return ProfileSettings.model_validate(settings)
        except ValidationError as e:
            errors = []
            for err in e.errors():
                field = ".".join(str(x) for x in err["loc"])
                msg = err["msg"]
                errors.append(f"{field}: {msg}")
            raise ProfileValidationError(
                f"Invalid {context} settings: {', '.join(errors)}", errors=errors
            ) from e

    async def load_active_profile(self) -> Optional[TradingProfileRow]:
        """
        Load the active profile from database (for startup logging only).

        Returns:
            Active profile or None if no active profile
        """
        profile = await self._profile_repo.get_active()

        if profile:
            log_info(f"Loaded active profile: {profile['name']}")
        else:
            log_warning("No active profile found")

        return profile

    async def _get_active_profile(self) -> Optional[TradingProfileRow]:
        """Fetch fresh active profile from database."""
        return await self._profile_repo.get_active()

    async def get_active_profile(self) -> Optional[TradingProfileRow]:
        """
        Get the active profile (raw, for callers needing name/settings).

        Returns:
            Profile with name, settings, is_active etc., or None
        """
        return await self._get_active_profile()

    async def get_profile_settings(self) -> ProfileSettings:
        """
        Get validated profile settings from active profile.

        Lookup order: backtest override → in-memory cache → DB query.

        Returns:
            Validated ProfileSettings model

        Raises:
            ProfileValidationError: If no active profile or validation fails
        """
        if self._backtest_override is not None:
            return self._backtest_override

        if self._cached_settings is not None:
            return self._cached_settings

        profile = await self._get_active_profile()
        if not profile:
            raise ProfileValidationError("No active trading profile found")

        settings = profile["settings"]
        if not isinstance(settings, dict):
            raise ProfileValidationError(f"Profile '{profile['name']}' has invalid settings type")

        validated = self._validate_settings(settings, f"profile '{profile['name']}'")
        self._cached_settings = validated
        return validated

    def validate_snapshot(self, config_snapshot: dict[str, JsonValue]) -> ProfileSettings:
        """
        Validate a frozen config_snapshot from backtest_runs.

        Used by backtest to validate the stored profile settings (frozen at
        backtest creation time).

        Args:
            config_snapshot: Profile settings frozen in backtest_runs.config_snapshot

        Returns:
            Validated ProfileSettings model

        Raises:
            ProfileValidationError: If validation fails
        """
        return self._validate_settings(config_snapshot, "config_snapshot")

    async def get_qualification_settings(self) -> QualificationSettings:
        """
        Get qualification settings from active profile.

        Returns:
            Validated QualificationSettings model

        Raises:
            ProfileValidationError: If no active profile or validation fails
        """
        settings = await self.get_profile_settings()
        return settings.qualification

    async def get_management_settings(self) -> ManagementSettings:
        """
        Get management settings from active profile.

        Returns:
            Validated ManagementSettings model

        Raises:
            ProfileValidationError: If no active profile or validation fails
        """
        settings = await self.get_profile_settings()
        return settings.management

    async def get_position_settings(self) -> PositionSettings:
        """
        Get position settings from active profile.

        Returns:
            Validated PositionSettings model

        Raises:
            ProfileValidationError: If no active profile or validation fails
        """
        settings = await self.get_profile_settings()
        return settings.position

    async def get_exit_settings(self) -> ExitSettings:
        """
        Get exit settings from active profile.

        Returns:
            Validated ExitSettings model

        Raises:
            ProfileValidationError: If no active profile or validation fails
        """
        settings = await self.get_profile_settings()
        return settings.management.exit_settings

    async def get_restrictions(self) -> list[RestrictionCriterion]:
        """
        Get the auto-trade restrictions from active profile.

        Returns:
            List of RestrictionCriterion, or empty list if none
        """
        settings = await self.get_profile_settings()
        return settings.management.restrictions

    async def has_restrictions(self) -> bool:
        """Check if the active profile has any auto-trade restrictions."""
        restrictions = await self.get_restrictions()
        return len(restrictions) > 0

    async def get_active_profile_name(self) -> Optional[str]:
        """Get the name of the active profile."""
        profile = await self._get_active_profile()
        return profile["name"] if profile else None


# Global instance (set during startup)
_profile_config_service: Optional[ProfileConfigService] = None


def get_profile_config_service() -> Optional[ProfileConfigService]:
    """Get the global ProfileConfigService instance."""
    return _profile_config_service


def set_profile_config_service(service: ProfileConfigService) -> None:
    """Set the global ProfileConfigService instance."""
    global _profile_config_service
    _profile_config_service = service
