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

# FOMC decision dates (day 2 of each 2-day meeting — the day the rate decision
# and press conference happen). Day 1 is unremarkable. Update annually.
# Used only for the is_fomc_day informational banner.
FOMC_DATES_2026: frozenset[date] = frozenset(
    {
        date(2026, 1, 28),
        date(2026, 3, 18),
        date(2026, 5, 6),
        date(2026, 6, 17),
        date(2026, 7, 29),
        date(2026, 9, 16),
        date(2026, 11, 4),
        date(2026, 12, 16),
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

            for key in (
                "enabled",
                "live_trading",
                "require_approval_always",
                "mock_rth_start_time",
                "push_quiet_downgrade_enabled",
                "push_quiet_start",
                "push_quiet_end",
                "profit_milestone_enabled",
                "profit_milestone_thresholds",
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
