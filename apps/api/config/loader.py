"""
Configuration Loader

Loads SystemConfig from multiple sources:
1. Constants (market hours, timezone)
2. Database (runtime settings like live_trading, announce_trades)
3. Environment variables (KERYX_LIVE_TRADING, KERYX_ACTIVE_ACCOUNT)
4. YAML file (accounts, ticker_config - complex structures)

This eliminates the need to restart the API to change runtime settings.
"""

import os
from typing import Optional, cast

import asyncpg
import yaml  # type: ignore[import-untyped]

from constants import MARKET_CLOSE, MARKET_OPEN, TIMEZONE
from domain.types import JsonValue
from schemas.system_config import SystemConfig
from utils.logger import log_debug, log_info, log_warning


def _load_yaml_config() -> dict[str, JsonValue]:
    """Load YAML config file (accounts and ticker_config only)."""
    config_paths = [
        "/config/system.yml",
        "./config/system.yml",
    ]
    for path in config_paths:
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
    3. YAML file (for accounts, ticker_config)
    4. Constants (for market hours)

    Args:
        db_pool: Optional database pool. If None, database settings are skipped.

    Returns:
        Fully populated SystemConfig instance
    """
    # Start with constants (market properties that never change)
    config: dict[str, JsonValue] = {
        "timezone": TIMEZONE,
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
            if "enabled" in db_settings:
                config["enabled"] = db_settings["enabled"]
            if "live_trading" in db_settings:
                config["live_trading"] = db_settings["live_trading"]
            if "announce_trades" in db_settings:
                config["announce_trades"] = db_settings["announce_trades"]
            if "announce_report" in db_settings:
                config["announce_report"] = db_settings["announce_report"]
            if "mock_rth_start_time" in db_settings:
                config["mock_rth_start_time"] = db_settings["mock_rth_start_time"]

            log_debug(f"Loaded {len(db_settings)} settings from database")
        except asyncpg.PostgresError as e:
            log_warning(f"Could not load database settings: {e}")

    # Load YAML for accounts, ticker_config, and user preferences
    yaml_config = _load_yaml_config()
    if yaml_config.get("accounts"):
        config["accounts"] = yaml_config["accounts"]
    if yaml_config.get("ticker_config"):
        config["ticker_config"] = yaml_config["ticker_config"]
    if yaml_config.get("allowed_tickers"):
        config["allowed_tickers"] = yaml_config["allowed_tickers"]
    if yaml_config.get("active_account"):
        config["active_account"] = yaml_config["active_account"]
    if yaml_config.get("trades_require_approval"):
        config["trades_require_approval"] = yaml_config["trades_require_approval"]
    if yaml_config.get("last_entry_time"):
        config["last_entry_time"] = yaml_config["last_entry_time"]

    # Environment variable overrides (highest priority)
    env_live_trading = _get_env_bool("KERYX_LIVE_TRADING")
    if env_live_trading is not None:
        config["live_trading"] = env_live_trading
        log_info(f"KERYX_LIVE_TRADING override: {env_live_trading}")

    env_enabled = _get_env_bool("KERYX_ENABLED")
    if env_enabled is not None:
        config["enabled"] = env_enabled
        log_info(f"KERYX_ENABLED override: {env_enabled}")

    env_active_account = os.getenv("KERYX_ACTIVE_ACCOUNT")
    if env_active_account:
        config["active_account"] = env_active_account
        log_info(f"KERYX_ACTIVE_ACCOUNT override: {env_active_account}")

    env_mock_time = os.getenv("KERYX_MOCK_RTH_START_TIME")
    if env_mock_time:
        try:
            config["mock_rth_start_time"] = int(env_mock_time)
            log_info(f"KERYX_MOCK_RTH_START_TIME override: {env_mock_time}")
        except ValueError:
            log_warning(f"Invalid KERYX_MOCK_RTH_START_TIME: {env_mock_time}")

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
        "timezone": TIMEZONE,
        "market_open": MARKET_OPEN,
        "market_close": MARKET_CLOSE,
    }

    # Load YAML for accounts, ticker_config, and user preferences
    yaml_config = _load_yaml_config()
    if yaml_config.get("accounts"):
        config["accounts"] = yaml_config["accounts"]
    if yaml_config.get("ticker_config"):
        config["ticker_config"] = yaml_config["ticker_config"]
    if yaml_config.get("allowed_tickers"):
        config["allowed_tickers"] = yaml_config["allowed_tickers"]
    if yaml_config.get("active_account"):
        config["active_account"] = yaml_config["active_account"]
    if yaml_config.get("trades_require_approval"):
        config["trades_require_approval"] = yaml_config["trades_require_approval"]
    if yaml_config.get("last_entry_time"):
        config["last_entry_time"] = yaml_config["last_entry_time"]

    # Legacy YAML fields (for backward compatibility during migration)
    if yaml_config.get("enabled") is not None:
        config["enabled"] = yaml_config["enabled"]
    if yaml_config.get("live_trading") is not None:
        config["live_trading"] = yaml_config["live_trading"]
    if yaml_config.get("announce_trades") is not None:
        config["announce_trades"] = yaml_config["announce_trades"]
    if yaml_config.get("mock_rth_start_time") is not None:
        config["mock_rth_start_time"] = yaml_config["mock_rth_start_time"]

    # Environment variable overrides
    env_live_trading = _get_env_bool("KERYX_LIVE_TRADING")
    if env_live_trading is not None:
        config["live_trading"] = env_live_trading

    env_enabled = _get_env_bool("KERYX_ENABLED")
    if env_enabled is not None:
        config["enabled"] = env_enabled

    env_active_account = os.getenv("KERYX_ACTIVE_ACCOUNT")
    if env_active_account:
        config["active_account"] = env_active_account

    env_mock_time = os.getenv("KERYX_MOCK_RTH_START_TIME")
    if env_mock_time:
        try:
            config["mock_rth_start_time"] = int(env_mock_time)
        except ValueError:
            pass

    return SystemConfig.model_validate(config)
