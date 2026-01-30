"""
Unit tests for _resolve_ticker in TradeService.

This function resolves which ticker to use for a trade with 5 priority levels:
1. Explicit ticker (passed directly)
2. Profile position setting (position_config.ticker)
3. Account default ticker
4. Alert ticker (signal source)
5. Fallback to SPX
"""

from dataclasses import dataclass
from typing import Optional
from unittest.mock import MagicMock

import pytest


@dataclass
class MockPositionSettings:
    """Mock PositionSettings for testing."""

    ticker: Optional[str] = None
    quantity: int = 1


@dataclass
class MockAccount:
    """Mock Account for testing."""

    default_ticker: Optional[str] = None
    name: str = "test"


class TestResolveTicker:
    """Test _resolve_ticker priority resolution."""

    @pytest.fixture
    def resolver(self):
        """Create the _resolve_ticker function."""
        from services.trading.trade_service import TradeService

        # Get the real method
        real_method = TradeService._resolve_ticker

        # Create a minimal mock service (method doesn't use self)
        mock_service = MagicMock()

        return lambda explicit_ticker, position_config, account, alert: real_method(
            mock_service, explicit_ticker, position_config, account, alert
        )

    # =========================================================================
    # PRIORITY 1: Explicit ticker takes precedence
    # =========================================================================

    def test_explicit_ticker_takes_priority_over_all(self, resolver):
        """Explicit ticker should override profile, account, and alert."""
        position_config = MockPositionSettings(ticker="MES1")
        account = MockAccount(default_ticker="MNQ1")
        alert = {"ticker": "ES1"}

        result = resolver(
            explicit_ticker="SPY",
            position_config=position_config,
            account=account,
            alert=alert,
        )

        assert result == "SPY"

    def test_explicit_ticker_with_no_other_sources(self, resolver):
        """Explicit ticker works when other sources are empty/None."""
        position_config = MockPositionSettings(ticker=None)

        result = resolver(
            explicit_ticker="QQQ",
            position_config=position_config,
            account=None,
            alert={},
        )

        assert result == "QQQ"

    # =========================================================================
    # PRIORITY 2: Profile position config ticker
    # =========================================================================

    def test_profile_ticker_used_when_no_explicit(self, resolver):
        """Profile ticker is used when no explicit ticker provided."""
        position_config = MockPositionSettings(ticker="MES1")
        account = MockAccount(default_ticker="MNQ1")
        alert = {"ticker": "ES1"}

        result = resolver(
            explicit_ticker=None,
            position_config=position_config,
            account=account,
            alert=alert,
        )

        assert result == "MES1"

    def test_profile_ticker_empty_string_skipped(self, resolver):
        """Empty string profile ticker is treated as falsy, falls through."""
        position_config = MockPositionSettings(ticker="")
        account = MockAccount(default_ticker="MNQ1")
        alert = {"ticker": "ES1"}

        result = resolver(
            explicit_ticker=None,
            position_config=position_config,
            account=account,
            alert=alert,
        )

        # Empty string is falsy, so falls through to account default
        assert result == "MNQ1"

    # =========================================================================
    # PRIORITY 3: Account default ticker
    # =========================================================================

    def test_account_default_used_when_no_profile(self, resolver):
        """Account default is used when profile ticker is not set."""
        position_config = MockPositionSettings(ticker=None)
        account = MockAccount(default_ticker="MNQ1")
        alert = {"ticker": "ES1"}

        result = resolver(
            explicit_ticker=None,
            position_config=position_config,
            account=account,
            alert=alert,
        )

        assert result == "MNQ1"

    def test_account_none_falls_through(self, resolver):
        """When account is None, falls through to alert ticker."""
        position_config = MockPositionSettings(ticker=None)
        alert = {"ticker": "ES1"}

        result = resolver(
            explicit_ticker=None,
            position_config=position_config,
            account=None,
            alert=alert,
        )

        assert result == "ES1"

    def test_account_no_default_ticker_falls_through(self, resolver):
        """When account has no default_ticker, falls through to alert."""
        position_config = MockPositionSettings(ticker=None)
        account = MockAccount(default_ticker=None)
        alert = {"ticker": "NQ1"}

        result = resolver(
            explicit_ticker=None,
            position_config=position_config,
            account=account,
            alert=alert,
        )

        assert result == "NQ1"

    # =========================================================================
    # PRIORITY 4: Alert ticker (signal source)
    # =========================================================================

    def test_alert_ticker_used_as_fallback(self, resolver):
        """Alert ticker is used when profile and account don't have tickers."""
        position_config = MockPositionSettings(ticker=None)
        alert = {"ticker": "SPX"}

        result = resolver(
            explicit_ticker=None,
            position_config=position_config,
            account=None,
            alert=alert,
        )

        assert result == "SPX"

    def test_alert_missing_ticker_key(self, resolver):
        """Alert without ticker key falls through to SPX fallback."""
        position_config = MockPositionSettings(ticker=None)
        alert = {"direction": "bullish", "price": 6950.0}

        result = resolver(
            explicit_ticker=None,
            position_config=position_config,
            account=None,
            alert=alert,
        )

        assert result == "SPX"

    def test_alert_ticker_none_value(self, resolver):
        """Alert with ticker=None falls through to SPX fallback."""
        position_config = MockPositionSettings(ticker=None)
        alert = {"ticker": None}

        result = resolver(
            explicit_ticker=None,
            position_config=position_config,
            account=None,
            alert=alert,
        )

        assert result == "SPX"

    # =========================================================================
    # PRIORITY 5: SPX fallback
    # =========================================================================

    def test_spx_fallback_when_nothing_else(self, resolver):
        """SPX is the final fallback when all other sources are empty."""
        position_config = MockPositionSettings(ticker=None)
        alert = {}

        result = resolver(
            explicit_ticker=None,
            position_config=position_config,
            account=None,
            alert=alert,
        )

        assert result == "SPX"

    def test_spx_fallback_all_empty_strings(self, resolver):
        """SPX fallback when all sources are empty strings."""
        position_config = MockPositionSettings(ticker="")
        account = MockAccount(default_ticker="")
        alert = {"ticker": ""}

        result = resolver(
            explicit_ticker="",
            position_config=position_config,
            account=account,
            alert=alert,
        )

        # All empty strings are falsy, so falls through to SPX
        assert result == "SPX"

    # =========================================================================
    # REAL-WORLD SCENARIOS
    # =========================================================================

    def test_alert_from_spx_trade_on_mes1(self, resolver):
        """
        Common scenario: Alert from SPX indicator, but profile says trade MES1.

        This is the typical cross-ticker setup where TradingView sends SPX alerts
        but we execute on MES1 futures.
        """
        position_config = MockPositionSettings(ticker="MES1")
        account = None
        alert = {"ticker": "SPX", "direction": "bullish", "price": 6950.0}

        result = resolver(
            explicit_ticker=None,
            position_config=position_config,
            account=account,
            alert=alert,
        )

        assert result == "MES1"  # Profile ticker takes precedence

    def test_backtest_with_explicit_ticker_override(self, resolver):
        """
        Backtest scenario where we override all settings with explicit ticker.

        Useful when running backtests on different instruments.
        """
        position_config = MockPositionSettings(ticker="MES1")
        account = MockAccount(default_ticker="MNQ1")
        alert = {"ticker": "SPX"}

        result = resolver(
            explicit_ticker="ES1",  # Backtest wants to test ES1
            position_config=position_config,
            account=account,
            alert=alert,
        )

        assert result == "ES1"

    def test_live_trading_with_account_default(self, resolver):
        """
        Live trading scenario where account default overrides alert ticker.

        Simulates a setup where the account is configured for a specific instrument.
        """
        position_config = MockPositionSettings(ticker=None)  # Not set in profile
        account = MockAccount(default_ticker="MNQ1", name="Schwab-Futures")
        alert = {"ticker": "SPX"}

        result = resolver(
            explicit_ticker=None,
            position_config=position_config,
            account=account,
            alert=alert,
        )

        assert result == "MNQ1"

    def test_minimal_setup_just_alert(self, resolver):
        """
        Minimal setup: no profile ticker, no account, just alert.

        This happens when testing with minimal configuration.
        """
        position_config = MockPositionSettings(ticker=None)
        alert = {"ticker": "SPX", "direction": "bullish"}

        result = resolver(
            explicit_ticker=None,
            position_config=position_config,
            account=None,
            alert=alert,
        )

        assert result == "SPX"

    def test_complete_fallback_empty_alert(self, resolver):
        """
        Edge case: Everything is missing, including alert ticker.

        Falls back to SPX as the ultimate default.
        """
        position_config = MockPositionSettings(ticker=None)
        alert = {"direction": "bullish", "price": 100.0}  # No ticker key

        result = resolver(
            explicit_ticker=None,
            position_config=position_config,
            account=None,
            alert=alert,
        )

        assert result == "SPX"
