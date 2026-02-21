"""
Configuration Loader

Loads SystemConfig from multiple sources:
1. Constants (market hours, timezone)
2. Database (runtime settings like live_trading)
3. Environment variables (KERYX_LIVE_TRADING, KERYX_ACTIVE_ACCOUNT)
4. YAML file (accounts, allowed_tickers)

This eliminates the need to restart the API to change runtime settings.
"""

import os
from datetime import date
from typing import Optional, cast

import asyncpg
import yaml

from constants import MARKET_CLOSE, MARKET_OPEN, TIMEZONE_PT
from domain.types import JsonValue
from schemas.system_config import SystemConfig
from utils.logger import log_debug, log_info, log_warning

# Module-level cache for FOMC dates (loaded once)
_fomc_dates: set[date] | None = None

# Config file search paths: Docker mount, relative CWD, file-relative (for tests)
_CONFIG_PATHS = [
    "/config/system.yml",
    "./config/system.yml",
    os.path.join(os.path.dirname(__file__), "../../../config/system.yml"),
]


def _load_yaml_config() -> dict[str, JsonValue]:
    """Load YAML config file (accounts, allowed_tickers, etc.)."""
    for path in _CONFIG_PATHS:
        if os.path.exists(path):
            with open(path) as f:
                config: dict[str, JsonValue] = yaml.safe_load(f)
                log_debug(f"Loaded YAML config from {path}")
                return cast(dict[str, JsonValue], config.get("trading", {}))
    return {}


def _get_env_bool(key: str, default: bool = False) -> Optional[bool]:
    """Get boolean from environment variable (returns None if not set)."""
    value = os.getenv(key)
    if value is None:
        return None
    return value.lower() in ("true", "1", "yes")


async def load_system_config(db_pool: Optional[asyncpg.Pool] = None) -> SystemConfig:
    """
    Load SystemConfig from env vars + database + constants + YAML.

    Priority (highest to lowest):
    1. Environment variables (for deployment overrides)
    2. Database settings (for runtime changes)
    3. YAML file (for accounts, allowed_tickers)
    4. Constants (for market hours)

    Args:
        db_pool: Optional database pool. If None, database settings are skipped.

    Returns:
        Fully populated SystemConfig instance
    """
    # Start with constants (market properties that never change)
    config: dict[str, JsonValue] = {
        "timezone": TIMEZONE_PT,
        "market_open": MARKET_OPEN,
        "market_close": MARKET_CLOSE,
    }

    # Load database settings if available
    if db_pool:
        try:
            from repositories.system_settings import SystemSettingsRepository

            settings_repo = SystemSettingsRepository(db_pool)
            db_settings = await settings_repo.get_all()

            # Map database keys to SystemConfig fields
            if "live_trading" in db_settings:
                config["live_trading"] = db_settings["live_trading"]

            log_debug(f"Loaded {len(db_settings)} settings from database")
        except asyncpg.PostgresError as e:
            log_warning(f"Could not load database settings: {e}")

    # Load YAML for accounts and user preferences
    yaml_config = _load_yaml_config()
    if yaml_config.get("accounts"):
        config["accounts"] = yaml_config["accounts"]
    if yaml_config.get("allowed_tickers"):
        config["allowed_tickers"] = yaml_config["allowed_tickers"]
    if yaml_config.get("active_account"):
        config["active_account"] = yaml_config["active_account"]

    # Environment variable overrides (highest priority)
    env_live_trading = _get_env_bool("KERYX_LIVE_TRADING")
    if env_live_trading is not None:
        config["live_trading"] = env_live_trading
        log_info(f"KERYX_LIVE_TRADING override: {env_live_trading}")

    env_active_account = os.getenv("KERYX_ACTIVE_ACCOUNT")
    if env_active_account:
        config["active_account"] = env_active_account
        log_info(f"KERYX_ACTIVE_ACCOUNT override: {env_active_account}")

    # Validate and return
    return SystemConfig.model_validate(config)


def load_system_config_sync() -> SystemConfig:
    """
    Synchronous version of load_system_config (for startup before DB is ready).

    Only loads from env vars, constants, and YAML. Database settings are NOT loaded.
    Use load_system_config() after database is available for full config.

    Returns:
        SystemConfig with constants, YAML, and env overrides (no database settings)
    """
    # Start with constants
    config: dict[str, JsonValue] = {
        "timezone": TIMEZONE_PT,
        "market_open": MARKET_OPEN,
        "market_close": MARKET_CLOSE,
    }

    # Load YAML for accounts and user preferences
    yaml_config = _load_yaml_config()
    if yaml_config.get("accounts"):
        config["accounts"] = yaml_config["accounts"]
    if yaml_config.get("allowed_tickers"):
        config["allowed_tickers"] = yaml_config["allowed_tickers"]
    if yaml_config.get("active_account"):
        config["active_account"] = yaml_config["active_account"]
    if yaml_config.get("live_trading") is not None:
        config["live_trading"] = yaml_config["live_trading"]

    # Environment variable overrides
    env_live_trading = _get_env_bool("KERYX_LIVE_TRADING")
    if env_live_trading is not None:
        config["live_trading"] = env_live_trading

    env_active_account = os.getenv("KERYX_ACTIVE_ACCOUNT")
    if env_active_account:
        config["active_account"] = env_active_account

    return SystemConfig.model_validate(config)


def load_fomc_dates() -> set[date]:
    """Load FOMC meeting dates from system.yml.

    Reads market_calendar.fomc_2026 from the YAML config.
    Cached at module level (loaded once per process).

    Returns:
        Set of FOMC meeting dates.
    """
    global _fomc_dates  # noqa: PLW0603
    if _fomc_dates is not None:
        return _fomc_dates

    fomc_dates: set[date] = set()

    for path in _CONFIG_PATHS:
        if os.path.exists(path):
            with open(path) as f:
                config = yaml.safe_load(f)
            mc = config.get("market_calendar", {})
            for d_str in mc.get("fomc_2026", []):
                fomc_dates.add(date.fromisoformat(str(d_str)))
            log_debug(f"Loaded {len(fomc_dates)} FOMC dates from {path}")
            break

    _fomc_dates = fomc_dates
    return _fomc_dates
