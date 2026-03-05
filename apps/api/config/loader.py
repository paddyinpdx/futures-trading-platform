"""
Configuration Loader

Loads SystemConfig from the database (system_settings table) + constants.
FOMC dates are hardcoded as constants.
"""

from datetime import date
from typing import Optional

import asyncpg

from constants import MARKET_CLOSE, MARKET_OPEN, TIMEZONE_PT
from domain.types import JsonValue
from schemas.system_config import SystemConfig
from utils.logger import log_debug, log_warning

# FOMC meeting dates (2 days per meeting, 8 meetings per year)
# Update annually. Used only for the is_fomc_day informational banner.
FOMC_DATES_2026: frozenset[date] = frozenset(
    {
        date(2026, 1, 27),
        date(2026, 1, 28),
        date(2026, 3, 17),
        date(2026, 3, 18),
        date(2026, 4, 28),
        date(2026, 4, 29),
        date(2026, 6, 16),
        date(2026, 6, 17),
        date(2026, 7, 28),
        date(2026, 7, 29),
        date(2026, 9, 15),
        date(2026, 9, 16),
        date(2026, 10, 27),
        date(2026, 10, 28),
        date(2026, 12, 8),
        date(2026, 12, 9),
    }
)


def load_fomc_dates() -> frozenset[date]:
    """Return FOMC meeting dates. Hardcoded constant, update annually."""
    return FOMC_DATES_2026


async def load_system_config(db_pool: Optional[asyncpg.Pool] = None) -> SystemConfig:
    """
    Load SystemConfig from database + constants.

    Priority:
    1. Database settings (runtime-configurable via system_settings table)
    2. Constants (market hours, timezone — never change)

    Args:
        db_pool: Optional database pool. If None, returns defaults only.
    """
    config: dict[str, JsonValue] = {
        "timezone": TIMEZONE_PT,
        "market_open": MARKET_OPEN,
        "market_close": MARKET_CLOSE,
    }

    if db_pool:
        try:
            from repositories.system_settings import SystemSettingsRepository

            settings_repo = SystemSettingsRepository(db_pool)
            db_settings = await settings_repo.get_all()

            # Map DB settings to SystemConfig fields
            for key in (
                "enabled",
                "live_trading",
                "announce_trades",
                "announce_report",
                "require_approval_always",
                "mock_rth_start_time",
            ):
                if key in db_settings:
                    config[key] = db_settings[key]

            log_debug(f"Loaded {len(db_settings)} settings from database")
        except asyncpg.PostgresError as e:
            log_warning(f"Could not load database settings: {e}")

    return SystemConfig.model_validate(config)


def load_system_config_sync() -> SystemConfig:
    """
    Synchronous version — returns defaults only (no DB access).

    Use at startup before database is available.
    """
    return SystemConfig(
        timezone=TIMEZONE_PT,
        market_open=MARKET_OPEN,
        market_close=MARKET_CLOSE,
    )
