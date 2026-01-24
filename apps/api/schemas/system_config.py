"""
System Configuration Schema

Pydantic models for system.yml configuration.
This is the SINGLE SOURCE OF TRUTH for all system settings.

All defaults are defined here - no more scattered .get() defaults throughout the codebase.

Usage:
    from schemas.system_config import SystemConfig

    raw_config = yaml.safe_load(open("config/system.yml"))
    system_config = SystemConfig.model_validate(raw_config.get("trading", {}))

    # Typed access - IDE autocomplete works
    tz = system_config.timezone  # "America/Los_Angeles"
    live = system_config.live_trading  # False
"""

from typing import Literal

from pydantic import BaseModel, Field


class AccountConfig(BaseModel):
    """Configuration for a trading account."""

    name: str = Field(description="Display name for the account")
    type: Literal["brokerage", "rothira", "demo"] = Field(
        default="demo", description="Account type"
    )
    account_hash: str | None = Field(
        default=None,
        description="Schwab account hash (from env var). None means demo mode.",
    )
    default_ticker: str = Field(default="SPX", description="Default ticker for this account")
    enabled: bool = Field(default=True, description="Whether account is active")

    def is_demo(self) -> bool:
        """Check if this is a demo account (no real orders)."""
        return self.type == "demo" or self.account_hash is None

    def can_place_orders(self) -> bool:
        """Check if this account can place real Schwab orders."""
        return not self.is_demo() and self.enabled


class TickerConfig(BaseModel):
    """Configuration for a specific ticker's Schwab integration."""

    symbol: str = Field(description="Schwab API symbol (e.g., $SPX for SPX)")
    strike_width: int = Field(default=5, description="Strike interval in points")
    option_prefix: str = Field(description="Option symbol prefix (e.g., SPXW)")


class TradesRequireApprovalConfig(BaseModel):
    """Configuration for when trades require manual approval."""

    always: bool = Field(default=False, description="If true, all trades require approval")
    small_gaps_not_filled_by_initial_balance_period: bool = Field(
        default=True, description="Require approval for unfilled small gaps"
    )
    large_gaps_not_filled_by_initial_balance_period: bool = Field(
        default=True, description="Require approval for unfilled large gaps"
    )
    minutes_before_market_close: int = Field(
        default=45, description="Require approval within N minutes of close"
    )


class SystemConfig(BaseModel):
    """
    System-wide configuration from system.yml trading section.

    This is the SINGLE SOURCE OF TRUTH for all system settings.
    No more scattered .get() defaults throughout the codebase.

    All fields have sensible defaults, so a minimal config works:
        SystemConfig()  # Uses all defaults
        SystemConfig(live_trading=True)  # Override specific field
    """

    # Core settings
    enabled: bool = Field(default=True, description="Whether trading is enabled")
    live_trading: bool = Field(
        default=False, description="If true, place real orders via Schwab API"
    )

    # Market timing (all in Pacific Time)
    timezone: str = Field(default="America/Los_Angeles", description="Timezone for market hours")
    market_open: str = Field(default="06:30", description="RTH open time (HH:MM)")
    market_close: str = Field(default="13:00", description="SPX 0DTE expiry time (HH:MM)")
    last_entry_time: str = Field(
        default="12:30", description="Require confirmation for trades after this time"
    )

    # Accounts
    accounts: list[AccountConfig] = Field(
        default_factory=list, description="Trading accounts configuration"
    )
    active_account: str = Field(default="Demo", description="Active account name for auto-trading")

    # Ticker configuration (maps ticker -> Schwab config)
    ticker_config: dict[str, TickerConfig] = Field(
        default_factory=dict, description="Per-ticker Schwab API configuration"
    )
    allowed_tickers: list[str] = Field(
        default_factory=lambda: ["SPX", "MES1"], description="Tickers allowed for trading"
    )

    # Trade approval rules
    trades_require_approval: TradesRequireApprovalConfig = Field(
        default_factory=TradesRequireApprovalConfig,
        description="Conditions requiring manual trade approval",
    )

    # TTS announcements
    announce_trades: bool = Field(default=True, description="Announce trades via TTS")
    announce_report: bool = Field(default=True, description="Announce daily report via TTS")

    # Testing/development
    mock_rth_start_time: int | None = Field(
        default=None,
        description="If set, treat current time as if RTH started at this time (for testing)",
    )

    def get_account(self, name: str) -> AccountConfig | None:
        """Get account by name."""
        for account in self.accounts:
            if account.name == name:
                return account
        return None

    def get_active_account(self) -> AccountConfig | None:
        """Get the currently active account."""
        return self.get_account(self.active_account)

    def get_ticker_symbol(self, ticker: str) -> str:
        """Get Schwab API symbol for ticker."""
        config = self.ticker_config.get(ticker)
        return config.symbol if config else ticker

    def get_ticker_strike_width(self, ticker: str) -> int:
        """Get strike width for ticker."""
        config = self.ticker_config.get(ticker)
        return config.strike_width if config else 5

    def get_ticker_option_prefix(self, ticker: str) -> str:
        """Get option prefix for ticker."""
        config = self.ticker_config.get(ticker)
        return config.option_prefix if config else ticker
