"""
Profile Configuration Service

Loads the active trading profile from the database and provides
typed configuration to TradeManager and related services.

This service bridges the gap between database-stored profiles and
the in-memory configuration used by the trading engine.

DESIGN NOTE: No caching! All methods fetch fresh data from the database.
DB calls are cheap and caching creates stale data bugs (e.g., profile
quantity changes not being reflected in new trades).

TYPE SAFETY: All methods return typed Pydantic models, not dicts.
Validation happens immediately on load - if required fields are missing,
a clear error is raised rather than using silent defaults.
"""

from typing import Optional

import asyncpg
from pydantic import ValidationError

from repositories.trading_profiles import TradingProfileRepository
from schemas.trading_profiles import (
    ExitSettings,
    ManagementSettings,
    PositionSettings,
    ProfileSettings,
    QualificationSettings,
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
    - Qualification: When to enter (min_confidence, alert_types, etc.)
    - Management: Trade limits and exits (max_open_trades, exit_settings)

    Only one profile can be active at a time (is_active=true).

    IMPORTANT: All methods query fresh data from the database. No caching.
    All methods return typed Pydantic models, not dicts.
    """

    def __init__(self, db_pool: asyncpg.Pool, system_config: dict):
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

    def _validate_settings(self, settings: dict, context: str = "profile") -> ProfileSettings:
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

    async def load_active_profile(self) -> Optional[dict]:
        """
        Load the active profile from database (for startup logging only).

        Returns:
            Active profile dict or None if no active profile
        """
        profile = await self._profile_repo.get_active()

        if profile:
            log_info(f"Loaded active profile: {profile['name']}")
        else:
            log_warning("No active profile found")

        return profile

    async def _get_active_profile(self) -> Optional[dict]:
        """Fetch fresh active profile from database."""
        return await self._profile_repo.get_active()

    async def get_active_profile(self) -> Optional[dict]:
        """
        Get the active profile dict (raw, for callers needing name/settings).

        Returns:
            Profile dict with name, settings, is_active etc., or None
        """
        return await self._get_active_profile()

    async def get_profile_settings(self) -> ProfileSettings:
        """
        Get validated profile settings from active profile.

        Returns:
            Validated ProfileSettings model

        Raises:
            ProfileValidationError: If no active profile or validation fails
        """
        profile = await self._get_active_profile()
        if not profile:
            raise ProfileValidationError("No active trading profile found")

        return self._validate_settings(profile["settings"], f"profile '{profile['name']}'")

    def validate_snapshot(self, config_snapshot: dict) -> ProfileSettings:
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

    async def get_restrictions(self) -> list:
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

    # === Legacy methods for backward compatibility ===
    # TODO: Migrate callers to use typed methods above, then remove these

    def validate_and_transform_snapshot(self, config_snapshot: dict) -> dict:
        """
        DEPRECATED: Use validate_snapshot() instead.

        Validate config_snapshot and return legacy dict format.
        This exists for backward compatibility during migration.
        """
        # Validate using Pydantic
        settings = self.validate_snapshot(config_snapshot)

        # Return legacy dict format for callers not yet migrated
        return self._to_legacy_config(settings)

    async def get_config(self) -> dict:
        """
        DEPRECATED: Use get_profile_settings() instead.

        Get merged configuration in legacy dict format.
        This exists for backward compatibility during migration.
        """
        settings = await self.get_profile_settings()
        return self._to_legacy_config(settings)

    def _to_legacy_config(self, settings: ProfileSettings) -> dict:
        """Convert ProfileSettings to legacy config dict format."""
        merged = dict(self.system_config)

        # Qualification settings under "trade_alert_qualification" key
        merged["trade_alert_qualification"] = {
            "min_confidence": settings.qualification.min_confidence,
            "alert_types": settings.qualification.alert_types.model_dump(),
            "level_context": settings.qualification.level_context.model_dump(),
            "fvg": settings.qualification.fvg.model_dump(),
            "hard_rejections": settings.qualification.hard_rejections.model_dump(),
            "conditions": settings.qualification.conditions.model_dump(),
        }

        # Management settings at top level
        merged["max_open_trades"] = settings.management.max_open_trades
        merged["exit_settings"] = settings.management.exit_settings.model_dump()
        merged["eod_risk_close"] = settings.management.eod_risk_close.model_dump()

        return merged

    async def reload(self) -> dict:
        """
        DEPRECATED: Use get_profile_settings() instead.

        Reload configuration from database in legacy format.
        """
        return await self.get_config()


# Global instance (set during startup)
_profile_config_service: Optional[ProfileConfigService] = None


def get_profile_config_service() -> Optional[ProfileConfigService]:
    """Get the global ProfileConfigService instance."""
    return _profile_config_service


def set_profile_config_service(service: ProfileConfigService):
    """Set the global ProfileConfigService instance."""
    global _profile_config_service
    _profile_config_service = service
