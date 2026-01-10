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
    - Load active profiles (base, long, short) from database on startup
    - Provide merged config (system + profile) to trading components
    - Provide direction-aware exit settings (long for bullish, short for bearish)
    - Reload configuration when profiles are activated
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
        # Legacy single active profile (base profile)
        self._active_profile: Optional[dict] = None
        self._merged_config: Optional[dict] = None
        # Multi-profile support: track all 3 active profiles
        self._active_base: Optional[dict] = None
        self._active_long: Optional[dict] = None
        self._active_short: Optional[dict] = None

    async def load_active_profile(self) -> Optional[dict]:
        """
        Load the active profile from database.

        Returns:
            Active profile dict or None if no active profile
        """
        # Load base profile (legacy is_active column)
        self._active_profile = await self._profile_repo.get_active()
        if self._active_profile:
            log_info(f"Loaded active profile: {self._active_profile['name']}")
            self._merged_config = self._merge_config()
        else:
            log_warning("No active profile found, using hardcoded defaults")
            self._merged_config = self._build_default_config()

        # Load all active profiles from active_profiles table
        await self._load_all_active_profiles()

        return self._active_profile

    async def _load_all_active_profiles(self):
        """Load all active profiles (base, long, short) from active_profiles table."""
        all_active = await self._profile_repo.get_all_active_profiles() or {}
        self._active_base = all_active.get("base")
        self._active_long = all_active.get("long")
        self._active_short = all_active.get("short")

        # Log what's loaded
        if self._active_base:
            log_info(f"Active base profile: {self._active_base['name']}")
        if self._active_long:
            log_info(f"Active long profile: {self._active_long['name']}")
        if self._active_short:
            log_info(f"Active short profile: {self._active_short['name']}")

    def _merge_config(self) -> dict:
        """
        Merge system config with active profile settings.

        Returns:
            Merged configuration dict for trading components
        """
        if not self._active_profile:
            return self._build_default_config()

        settings = self._active_profile["settings"]
        qualification = settings.get("qualification", {})
        management = settings.get("management", {})

        # Start with system config (timezone, accounts, etc.)
        merged = dict(self.system_config)

        # Add qualification settings from profile
        merged["trade_alert_qualification"] = self._build_qualification_config(qualification)

        # Add management settings directly (no modes abstraction)
        merged["profit_target_pct"] = management.get("profit_target_pct")
        merged["stop_loss_pct"] = management.get("stop_loss_pct", 30)
        merged["max_open_trades"] = management.get("max_open_trades", 3)
        merged["breakeven"] = management.get("breakeven", {"enabled": False})
        merged["trailing"] = management.get("trailing", {"enabled": False})
        merged["exit_on_loss_of_ema"] = management.get("exit_on_loss_of_ema", {})

        # EOD risk close settings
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
        }

    def _build_default_config(self) -> dict:
        """Build config with hardcoded defaults when no profile is active."""
        merged = dict(self.system_config)

        # Hardcoded defaults (should rarely be used - always have a profile active)
        merged["trade_alert_qualification"] = {"min_confidence": 65}
        merged["profit_target_pct"] = None
        merged["stop_loss_pct"] = 30
        merged["max_open_trades"] = 3
        merged["breakeven"] = {"enabled": True, "trigger_pct": 35, "lock_pct": 5}
        merged["trailing"] = {"enabled": False}
        merged["exit_on_loss_of_ema"] = {"ema": 8, "reclaim_minutes": 10}
        merged["eod_risk_close"] = {
            "enabled": True,
            "minutes_before_close": 1,
            "min_itm_points": 5.0,
        }

        return merged

    def get_config(self) -> dict:
        """
        Get the current merged configuration.

        Returns:
            Merged config dict for trading components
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
        """Get the qualification settings from active profile."""
        if self._active_profile:
            return self._build_qualification_config(
                self._active_profile["settings"].get("qualification", {})
            )
        return {"min_confidence": 65}

    def get_management_settings(self) -> dict:
        """Get the management settings from active profile."""
        if self._active_profile:
            return self._active_profile["settings"].get("management", {})
        # Hardcoded defaults
        return {
            "profit_target_pct": None,
            "stop_loss_pct": 30,
            "max_open_trades": 3,
            "breakeven": {"enabled": True, "trigger_pct": 35, "lock_pct": 5},
            "trailing": {"enabled": False},
            "exit_on_loss_of_ema": {"ema": 8, "reclaim_minutes": 10},
            "eod_risk_close": {
                "enabled": True,
                "minutes_before_close": 1,
                "min_itm_points": 5.0,
            },
        }

    def get_restrictions(self) -> list:
        """
        Get the auto-trade restrictions from active profile.

        Returns:
            List of restriction criterion dicts, or empty list if none
        """
        if self._active_profile:
            management = self._active_profile["settings"].get("management", {})
            return management.get("restrictions", [])
        return []

    def has_restrictions(self) -> bool:
        """Check if the active profile has any auto-trade restrictions."""
        return len(self.get_restrictions()) > 0

    def get_exit_settings(self) -> dict | None:
        """
        Get the exit_settings from active base profile.

        Returns:
            ExitSettings dict or None if not configured
        """
        # Use _active_base for consistency with multi-profile system
        if self._active_base:
            management = self._active_base.get("settings", {}).get("management", {})
            return management.get("exit_settings")
        return None

    def get_exit_settings_for_direction(self, direction: str) -> dict | None:
        """
        Get exit_settings from the direction-specific profile.

        Args:
            direction: Trade direction ("bullish" or "bearish")

        Returns:
            ExitSettings dict from long profile (bullish) or short profile (bearish),
            or None if not configured
        """
        profile = self._active_long if direction == "bullish" else self._active_short
        if profile:
            management = profile.get("settings", {}).get("management", {})
            exit_settings = management.get("exit_settings")
            if exit_settings:
                return exit_settings

        # Fall back to base profile if direction profile has no exit_settings
        return self.get_exit_settings()

    def get_active_profiles(self) -> dict[str, Optional[dict]]:
        """
        Get all active profiles.

        Returns:
            Dict with keys 'base', 'long', 'short' and profile dicts or None
        """
        return {
            "base": self._active_base,
            "long": self._active_long,
            "short": self._active_short,
        }


# Global instance (set during startup)
_profile_config_service: Optional[ProfileConfigService] = None


def get_profile_config_service() -> Optional[ProfileConfigService]:
    """Get the global ProfileConfigService instance."""
    return _profile_config_service


def set_profile_config_service(service: ProfileConfigService):
    """Set the global ProfileConfigService instance."""
    global _profile_config_service
    _profile_config_service = service
