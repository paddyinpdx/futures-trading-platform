"""
Configuration loader for multi-account trading.

Parses system.yml and provides helpers for account management.
"""

from __future__ import annotations

import os
import re
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Union, cast

import yaml  # type: ignore[import-untyped]

from utils.logger import log_info, log_warning

if TYPE_CHECKING:
    from schemas.system_config import SystemConfig


def load_config() -> dict[str, Any]:
    """Load system configuration from YAML file."""
    config_paths = [
        "/config/system.yml",
        "./config/system.yml",
    ]
    for path in config_paths:
        if os.path.exists(path):
            with open(path) as f:
                config = yaml.safe_load(f)
                log_info(f"Loaded config from {path}")
                return cast(dict[str, Any], config or {})
    log_warning("No config file found, using defaults")
    return {"trading": {}}


class AccountConfig:
    """Configuration for a single trading account."""

    def __init__(
        self,
        name: str,
        account_type: str,
        account_hash: Optional[str],
        default_ticker: str,
        enabled: bool = True,
    ):
        self.name = name
        self.type = account_type  # demo, brokerage, rothira
        self.account_hash = account_hash
        self.default_ticker = default_ticker
        self.enabled = enabled

    def is_demo(self) -> bool:
        """Check if this is a demo account (no real orders)."""
        return self.type == "demo"

    def can_place_orders(self) -> bool:
        """
        Check if this account can place real Schwab orders.

        Requires: not demo, enabled, AND account_hash set.
        """
        return not self.is_demo() and self.enabled and self.account_hash is not None

    def __repr__(self) -> str:
        return f"<AccountConfig name={self.name} type={self.type} demo={self.is_demo()}>"


class TradingConfig:
    """Multi-account trading configuration parser."""

    def __init__(self, config: Union["SystemConfig", dict[str, Any]]):
        """
        Initialize trading configuration.

        Args:
            config: SystemConfig model or legacy dict from system.yml
        """
        self.accounts: Dict[str, AccountConfig] = {}
        self.ticker_config: dict[str, Any] = {}
        self.allowed_tickers: List[str] = []
        self.active_account_name: str = ""

        # Support both typed SystemConfig and legacy dict
        if hasattr(config, "ticker_config"):
            # SystemConfig - use typed attribute access
            from schemas.system_config import SystemConfig

            self._init_from_system_config(cast(SystemConfig, config))
        else:
            # Legacy dict - use .get() access
            assert isinstance(config, dict)
            self._init_from_dict(config)

    def _init_from_system_config(self, config: "SystemConfig") -> None:
        """Initialize from typed SystemConfig model."""
        # Convert ticker_config dict of TickerConfig models to plain dict
        self.ticker_config = {
            ticker: tc.model_dump() for ticker, tc in config.ticker_config.items()
        }
        self.allowed_tickers = list(config.allowed_tickers)
        self.active_account_name = config.active_account

        # Parse accounts from typed AccountConfig models
        if not config.accounts:
            raise ValueError(
                "No accounts configured in system.yml. "
                "Add an 'accounts' section with at least one account."
            )

        for acc in config.accounts:
            account = AccountConfig(
                name=acc.name,
                account_type=acc.type,
                account_hash=self._resolve_env(acc.account_hash),
                default_ticker=acc.default_ticker,
                enabled=acc.enabled,
            )
            self.accounts[account.name] = account
            log_info(f"Loaded account: {account}")

        # Validate active account exists
        if self.active_account_name not in self.accounts:
            log_warning(
                f"Active account '{self.active_account_name}' not found in accounts list. "
                f"Using first available account."
            )
            self.active_account_name = list(self.accounts.keys())[0]

    def _init_from_dict(self, config_dict: dict[str, Any]) -> None:
        """Initialize from legacy dict (backward compatibility)."""
        self.ticker_config = config_dict.get("ticker_config", {})
        self.allowed_tickers = config_dict.get("allowed_tickers", ["SPX"])

        # Parse accounts section - accounts MUST be explicitly configured
        accounts_list = config_dict.get("accounts", [])
        if not accounts_list:
            raise ValueError(
                "No accounts configured in system.yml. "
                "Add an 'accounts' section with at least one account."
            )

        # active_account MUST be explicitly configured
        if "active_account" not in config_dict:
            raise ValueError(
                "No active_account configured in system.yml. "
                "Set 'active_account' to one of your configured account names."
            )
        self.active_account_name = str(config_dict["active_account"])

        for acc in accounts_list:
            account = AccountConfig(
                name=acc["name"],
                account_type=acc.get("type", "demo"),
                account_hash=self._resolve_env(acc.get("account_hash")),
                default_ticker=acc.get("default_ticker", "SPX"),
                enabled=acc.get("enabled", True),
            )
            self.accounts[account.name] = account
            log_info(f"Loaded account: {account}")

        # Validate active account exists
        if self.active_account_name not in self.accounts:
            log_warning(
                f"Active account '{self.active_account_name}' not found in accounts list. "
                f"Using first available account."
            )
            self.active_account_name = list(self.accounts.keys())[0]

    def get_account(self, name: str) -> Optional[AccountConfig]:
        """Get account configuration by name."""
        return self.accounts.get(name)

    def get_active_account(self) -> AccountConfig:
        """Get the currently active account (for auto-trading)."""
        return self.accounts[self.active_account_name]

    def get_ticker_symbol(self, ticker: str) -> str:
        """
        Map ticker to Schwab API symbol.

        Args:
            ticker: Ticker name (SPX, SPY, ES1!, etc.)

        Returns:
            Schwab API symbol ($SPX, SPY, etc.)
        """
        ticker_cfg = self.ticker_config.get(ticker, {})
        return str(ticker_cfg.get("symbol", ticker)) if isinstance(ticker_cfg, dict) else ticker

    def get_ticker_strike_width(self, ticker: str) -> int:
        """
        Get strike interval/width for ticker.

        Args:
            ticker: Ticker name (SPX, SPY, etc.)

        Returns:
            Strike width in points (5 for SPX, 1 for SPY)
        """
        ticker_cfg = self.ticker_config.get(ticker, {})
        return int(ticker_cfg.get("strike_width", 5)) if isinstance(ticker_cfg, dict) else 5

    def get_ticker_option_prefix(self, ticker: str) -> str:
        """
        Get option symbol prefix for ticker.

        Args:
            ticker: Ticker name (SPX, SPY, etc.)

        Returns:
            Option prefix (SPXW, SPY, etc.)
        """
        ticker_cfg = self.ticker_config.get(ticker, {})
        return (
            str(ticker_cfg.get("option_prefix", ticker)) if isinstance(ticker_cfg, dict) else ticker
        )

    @staticmethod
    def _resolve_env(value: Optional[str]) -> Optional[str]:
        """
        Resolve ${VAR} to environment variable value.

        Args:
            value: String that may contain ${ENV_VAR} placeholder

        Returns:
            Resolved value or None
        """
        if not value:
            return None

        # Match ${VARIABLE_NAME} pattern
        match = re.match(r"\$\{(\w+)\}", value)
        if match:
            env_var = match.group(1)
            result = os.getenv(env_var)
            if result is None:
                log_warning(
                    f"⚠️ Environment variable '{env_var}' not set for account hash! "
                    f"This account will not be able to place orders."
                )
            return result

        # Return value as-is if not a placeholder
        return value

    def list_accounts(self) -> List[dict[str, Any]]:
        """
        Get list of all accounts for API responses.

        Returns:
            List of account dictionaries with name, type, enabled, etc.
        """
        return [
            {
                "name": account.name,
                "type": account.type,
                "default_ticker": account.default_ticker,
                "enabled": account.enabled,
                "is_demo": account.is_demo(),
                "can_place_orders": account.can_place_orders(),
            }
            for account in self.accounts.values()
        ]
