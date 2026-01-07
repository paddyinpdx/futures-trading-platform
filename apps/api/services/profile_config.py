"""
Profile Configuration Service

Loads the active trading profile from the database and provides
configuration to TradeManager and related services.

This service bridges the gap between database-stored profiles and
the in-memory configuration used by the trading engine.
"""

from typing import Optional

import asyncpg

from repositories.trading_profiles import TradingProfileRepository
from utils.logger import log_info, log_warning


class ProfileConfigService:
    """
    Manages trading configuration from database profiles.

    Responsibilities:
    - Load active profile from database on startup
    - Provide merged config (system + profile) to trading components
    - Reload configuration when profile is activated
    - Convert profile settings to legacy config format for backward compatibility
    """

    def __init__(self, db_pool: asyncpg.Pool, system_config: dict):
        """
        Initialize with database pool and system configuration.

        Args:
            db_pool: asyncpg connection pool
            system_config: Base system configuration from trading.yml
                          (contains timezone, market hours, accounts, etc.)
        """
        self.db = db_pool
        self.system_config = system_config
        self._profile_repo = TradingProfileRepository(db_pool)
        self._active_profile: Optional[dict] = None
        self._merged_config: Optional[dict] = None

    async def load_active_profile(self) -> Optional[dict]:
        """
        Load the active profile from database.

        Returns:
            Active profile dict or None if no active profile
        """
        self._active_profile = await self._profile_repo.get_active()
        if self._active_profile:
            log_info(f"Loaded active profile: {self._active_profile['name']}")
            self._merged_config = self._merge_config()
        else:
            log_warning("No active profile found, using system defaults")
            self._merged_config = self._build_default_config()
        return self._active_profile

    def _merge_config(self) -> dict:
        """
        Merge system config with active profile settings.

        Returns:
            Merged configuration dict compatible with TradeManager
        """
        if not self._active_profile:
            return self._build_default_config()

        settings = self._active_profile["settings"]
        qualification = settings.get("qualification", {})
        management = settings.get("management", {})

        # Start with system config
        merged = dict(self.system_config)

        # Add trade_alert_qualification from profile
        merged["trade_alert_qualification"] = self._build_qualification_config(qualification)

        # Build management mode from profile settings
        # Create a single "profile" mode with the profile's management settings
        profile_mode = self._build_management_mode(management)
        merged["modes"] = {
            "profile": profile_mode,
            # Keep existing modes for backward compatibility during transition
            **self.system_config.get("modes", {}),
        }
        merged["default_mode"] = "profile"

        # Override max_open_trades from profile
        merged["max_open_trades"] = management.get("max_open_trades", 3)

        # Override EOD risk close from profile
        eod_config = management.get("eod_risk_close", {})
        merged["eod_risk_close"] = {
            "enabled": eod_config.get("enabled", True),
            "minutes_before_close": eod_config.get("minutes_before_close", 1),
            "min_itm_points": eod_config.get("min_itm_points", 5.0),
        }

        return merged

    def _build_qualification_config(self, qualification: dict) -> dict:
        """Convert profile qualification settings to trade_alert_qualification format."""
        return {
            "min_confidence": qualification.get("min_confidence", 65),
            "level_context": qualification.get("level_context", {}),
            "fvg": qualification.get("fvg", {}),
            "time_adjustments": qualification.get("time_adjustments", {}),
            "hard_rejections": qualification.get("hard_rejections", {}),
            "conditions": qualification.get("conditions", {}),
            # Note: alert_types is stored but not yet used by qualifier
            # Will be used when we add alert type filtering
        }

    def _build_management_mode(self, management: dict) -> dict:
        """Convert profile management settings to mode format."""
        return {
            "profit_target_pct": management.get("profit_target_pct"),
            "stop_loss_pct": management.get("stop_loss_pct", 30),
            "breakeven": management.get("breakeven", {"enabled": False}),
            "trailing": management.get("trailing", {"enabled": False}),
            "exit_on_loss_of_ema": management.get("exit_on_loss_of_ema", {}),
        }

    def _build_default_config(self) -> dict:
        """Build config using only system defaults (no profile)."""
        merged = dict(self.system_config)
        # Use system defaults - this maintains backward compatibility
        # when no profile is active
        return merged

    def get_config(self) -> dict:
        """
        Get the current merged configuration.

        Returns:
            Merged config dict for TradeManager initialization
        """
        if self._merged_config is None:
            return self._build_default_config()
        return self._merged_config

    def get_active_profile(self) -> Optional[dict]:
        """Get the currently loaded active profile."""
        return self._active_profile

    def get_active_profile_name(self) -> Optional[str]:
        """Get the name of the active profile."""
        return self._active_profile["name"] if self._active_profile else None

    async def reload(self) -> dict:
        """
        Reload configuration from database.

        Call this after activating a new profile to update in-memory config.

        Returns:
            New merged configuration
        """
        await self.load_active_profile()
        return self.get_config()

    def get_qualification_settings(self) -> dict:
        """Get just the qualification settings for the active profile."""
        if self._active_profile:
            return self._active_profile["settings"].get("qualification", {})
        return self.system_config.get("trade_alert_qualification", {})

    def get_management_settings(self) -> dict:
        """Get just the management settings for the active profile."""
        if self._active_profile:
            return self._active_profile["settings"].get("management", {})
        # Fall back to default mode settings
        default_mode = self.system_config.get("default_mode", "runner")
        modes = self.system_config.get("modes", {})
        return modes.get(default_mode, {})


# Global instance (set during startup)
_profile_config_service: Optional[ProfileConfigService] = None


def get_profile_config_service() -> Optional[ProfileConfigService]:
    """Get the global ProfileConfigService instance."""
    return _profile_config_service


def set_profile_config_service(service: ProfileConfigService):
    """Set the global ProfileConfigService instance."""
    global _profile_config_service
    _profile_config_service = service
