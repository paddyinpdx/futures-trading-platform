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
    require_approval_always: bool = Field(
        default=False, description="Require manual approval for all trades"
    )
    mock_rth_start_time: str | None = Field(
        default=None, description="Override RTH start for testing"
    )

    # Night-time push downgrade: inside this PT window, priority-1 pushes are
    # sent as priority-0 so they respect Pushover's per-app Quiet Hours instead
    # of buzzing the operator's watch. Emergency (P2) pushes are never touched.
    push_quiet_downgrade_enabled: bool = Field(
        default=True, description="Downgrade P1 pushes to P0 inside the quiet window"
    )
    push_quiet_start: str = Field(default="22:00", description="Quiet window start (HH:MM PT)")
    push_quiet_end: str = Field(default="05:30", description="Quiet window end (HH:MM PT)")

    # Profit-milestone push notifications: the first time an open position's
    # unrealized profit crosses each points threshold, fire a P1 push that BYPASSES
    # the quiet-window downgrade above — so a deep overnight winner still buzzes the
    # watch while every other P1 stays suppressed.
    profit_milestone_enabled: bool = Field(
        default=True, description="Fire P1 pushes when an open trade crosses a profit milestone"
    )
    profit_milestone_thresholds: list[float] = Field(
        default=[100, 150, 200, 250, 300, 350, 400, 450],
        description="Unrealized-profit milestones in POINTS that each trigger a one-time P1 push",
    )
