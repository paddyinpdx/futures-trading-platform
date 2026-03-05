"""
System Configuration Schema

Pydantic model for system settings stored in the database (system_settings table).

Usage:
    from schemas.system_config import SystemConfig

    system_config = await load_system_config(db_pool)
    is_live = system_config.live_trading
"""

from pydantic import BaseModel, Field

from constants.market import TIMEZONE_PT


class SystemConfig(BaseModel):
    """
    System-wide configuration.

    Market timing fields are constants (never change for CME futures).
    Runtime fields come from the system_settings database table.
    """

    # Market timing constants (Pacific Time) — never change, included for convenience
    timezone: str = Field(default=TIMEZONE_PT, description="Timezone for market hours")
    market_open: str = Field(default="06:30", description="RTH open time (HH:MM)")
    market_close: str = Field(default="13:00", description="RTH close time (HH:MM)")

    # Runtime settings from system_settings DB table
    enabled: bool = Field(default=True, description="Whether the trading system is enabled")
    live_trading: bool = Field(default=False, description="True = Live, False = Paper")
    announce_trades: bool = Field(default=True, description="TTS announce trade events")
    announce_report: bool = Field(default=True, description="TTS announce daily reports")
    require_approval_always: bool = Field(
        default=False, description="Require manual approval for all trades"
    )
    mock_rth_start_time: str | None = Field(
        default=None, description="Override RTH start for testing"
    )
