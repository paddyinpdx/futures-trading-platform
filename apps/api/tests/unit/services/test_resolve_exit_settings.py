"""
Unit tests for _resolve_exit_settings and _resolve_exit_settings_from_config in TradeService.

These functions convert profile exit settings to resolved static prices:
- _resolve_exit_settings: Fetches profile by name and resolves exit conditions
- _resolve_exit_settings_from_config: Takes exit settings dict and resolves conditions

The stop_loss.initial (points) is resolved to stop_loss.price (absolute price) at resolution time:
- Long/bullish: price = entry_price - initial
- Short/bearish: price = entry_price + initial
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

# Import the actual service to test
pydantic = pytest.importorskip("pydantic", reason="pydantic required")

from schemas.trading_profiles import (
    EMAExitSettings,
    ExitSettings,
    KeyLevelSettings,
    RemainderSettings,
    StopLossSettings,
    TakeProfitSettings,
    TighterStopSettings,
)


class TestResolveExitSettingsFromConfig:
    """Test _resolve_exit_settings_from_config for all exit setting types."""

    @pytest.fixture
    def mock_trade_service(self):
        """Create a mock trade service."""
        from services.trading.trade_service import TradeService

        service = MagicMock(spec=TradeService)
        return service

    @pytest.fixture
    def resolver(self, mock_trade_service):
        """Create the _resolve_exit_settings_from_config function bound to mock service."""
        from services.trading.trade_service import TradeService

        # Get the real method and bind it to our mock
        real_method = TradeService._resolve_exit_settings_from_config
        return lambda exit_settings, entry_price, direction: real_method(
            mock_trade_service, exit_settings, entry_price, direction
        )

    # =========================================================================
    # TYPED ExitSettings MODEL TESTS
    # =========================================================================

    def test_typed_exit_settings_stop_loss_bullish(self, resolver):
        """Test typed ExitSettings with stop loss for bullish trade."""
        exit_settings = ExitSettings(
            stop_loss=StopLossSettings(initial=10.0),  # 10 points against the trade
        )

        result = resolver(exit_settings, entry_price=100.0, direction="bullish")

        assert result is not None
        assert "stop_loss" in result
        # bullish: price = entry_price - initial = 100.0 - 10.0 = 90.0
        assert result["stop_loss"]["price"] == 90.0

    def test_typed_exit_settings_stop_loss_bearish(self, resolver):
        """Test typed ExitSettings with stop loss for bearish trade."""
        exit_settings = ExitSettings(
            stop_loss=StopLossSettings(initial=10.0),  # 10 points against the trade
        )

        result = resolver(exit_settings, entry_price=100.0, direction="bearish")

        assert result is not None
        assert "stop_loss" in result
        # bearish: price = entry_price + initial = 100.0 + 10.0 = 110.0
        assert result["stop_loss"]["price"] == 110.0

    def test_typed_exit_settings_with_take_profit(self, resolver):
        """Test typed ExitSettings with take_profit settings (passed through)."""
        exit_settings = ExitSettings(
            stop_loss=StopLossSettings(
                initial=10.0,
                tighter=TighterStopSettings(enabled=True, trigger_points=15.0, stop_points=5.0),
            ),
            take_profit=TakeProfitSettings(
                min_level_distance_points=20.0,
                key_level=KeyLevelSettings(enabled=True, max_targets=3, distribution=[30, 60, 10]),
                remainder=RemainderSettings(enabled=True, points=40.0),
            ),
        )

        result = resolver(exit_settings, entry_price=100.0, direction="bullish")

        assert "take_profit" in result
        assert result["take_profit"]["min_level_distance_points"] == 20.0
        assert result["take_profit"]["key_level"]["enabled"] is True
        assert result["take_profit"]["key_level"]["max_targets"] == 3
        assert result["take_profit"]["key_level"]["distribution"] == [30, 60, 10]
        assert result["take_profit"]["remainder"]["enabled"] is True
        assert result["take_profit"]["remainder"]["points"] == 40.0
        assert result["stop_loss"]["tighter"]["enabled"] is True
        assert result["stop_loss"]["tighter"]["trigger_points"] == 15.0
        assert result["stop_loss"]["tighter"]["stop_points"] == 5.0

    def test_typed_exit_settings_with_ema_exit(self, resolver):
        """Test typed ExitSettings with EMA exit (passed through)."""
        exit_settings = ExitSettings(
            stop_loss=StopLossSettings(initial=10.0),
            ema_exit=EMAExitSettings(
                enabled=True,
                timeframe="5m",
                period=8,
                reclaim_minutes=10,
                loss_buffer_points=3.0,
            ),
        )

        result = resolver(exit_settings, entry_price=100.0, direction="bullish")

        assert "ema_exit" in result
        assert result["ema_exit"]["enabled"] is True
        assert result["ema_exit"]["timeframe"] == "5m"
        assert result["ema_exit"]["period"] == 8

    def test_typed_exit_settings_all_options(self, resolver):
        """Test typed ExitSettings with all options set."""
        exit_settings = ExitSettings(
            stop_loss=StopLossSettings(
                initial=10.0,
                tighter=TighterStopSettings(enabled=True, trigger_points=15.0, stop_points=5.0),
            ),
            take_profit=TakeProfitSettings(
                min_level_distance_points=20.0,
                key_level=KeyLevelSettings(enabled=True, max_targets=3, distribution=[30, 60, 10]),
                remainder=RemainderSettings(enabled=True, points=40.0),
            ),
            ema_exit=EMAExitSettings(
                enabled=True,
                timeframe="5m",
                period=8,
                reclaim_minutes=10,
                loss_buffer_points=3.0,
            ),
        )

        result = resolver(exit_settings, entry_price=100.0, direction="bullish")

        assert "stop_loss" in result
        assert "take_profit" in result
        assert "ema_exit" in result

    # =========================================================================
    # RAW DICT FORMAT TESTS (from config_snapshot JSONB)
    # =========================================================================

    def test_dict_stop_loss_float(self, resolver):
        """Test raw dict format with float stop loss."""
        exit_settings = {
            "stop_loss": {"initial": 10.0},
        }

        result = resolver(exit_settings, entry_price=100.0, direction="bullish")

        assert result is not None
        # bullish: price = 100.0 - 10.0 = 90.0
        assert result["stop_loss"]["price"] == 90.0

    def test_dict_with_take_profit(self, resolver):
        """Test raw dict with take_profit (passed through as-is)."""
        exit_settings = {
            "stop_loss": {
                "initial": 10.0,
                "tighter": {
                    "enabled": True,
                    "trigger_points": 15.0,
                    "stop_points": 5.0,
                },
            },
            "take_profit": {
                "min_level_distance_points": 20.0,
                "key_level": {"enabled": True, "max_targets": 3, "distribution": [30, 60, 10]},
                "remainder": {"enabled": True, "points": 40.0},
            },
        }

        result = resolver(exit_settings, entry_price=100.0, direction="bullish")

        assert result["take_profit"]["min_level_distance_points"] == 20.0
        assert result["take_profit"]["key_level"]["enabled"] is True
        assert result["stop_loss"]["tighter"]["trigger_points"] == 15.0

    def test_dict_with_ema_exit(self, resolver):
        """Test raw dict with EMA exit (passed through as-is)."""
        exit_settings = {
            "stop_loss": {"initial": 10.0},
            "ema_exit": {
                "enabled": True,
                "timeframe": "5m",
                "period": 8,
            },
        }

        result = resolver(exit_settings, entry_price=100.0, direction="bullish")

        assert result["ema_exit"]["enabled"] is True

    # =========================================================================
    # EDGE CASES
    # =========================================================================

    def test_none_exit_settings_returns_none(self, resolver):
        """Test that None exit_settings returns None."""
        result = resolver(None, entry_price=100.0, direction="bullish")
        assert result is None

    def test_empty_dict_returns_none(self, resolver):
        """Test that empty dict returns None."""
        result = resolver({}, entry_price=100.0, direction="bullish")
        assert result is None


class TestResolveExitSettings:
    """Test _resolve_exit_settings which fetches profile and resolves settings."""

    @pytest.fixture
    def mock_repos(self):
        """Create mock repositories."""
        repos = MagicMock()
        repos.trading_profiles = AsyncMock()
        return repos

    @pytest.fixture
    def mock_trade_service(self, mock_repos):
        """Create a mock trade service for profile-based resolution."""
        from services.trading.trade_service import TradeService

        service = MagicMock(spec=TradeService)
        service.repos = mock_repos
        return service

    @pytest.mark.asyncio
    async def test_resolve_from_named_profile(self, mock_trade_service, mock_repos):
        """Test resolving exit settings from a named profile."""
        from services.trading.trade_service import TradeService

        # Mock profile data with stop_loss.initial
        profile_data = {
            "name": "test-profile",
            "settings": {
                "position": {"ticker": "MES", "quantity": 1},
                "qualification": {},
                "management": {
                    "max_open_contracts_rth": 3,
                    "exit_settings": {
                        "stop_loss": {"initial": 10.0},
                    },
                },
            },
        }
        mock_repos.trading_profiles.get_by_name = AsyncMock(return_value=profile_data)

        # Get the real method
        real_method = TradeService._resolve_exit_settings

        result = await real_method(
            mock_trade_service,
            entry_price=100.0,
            direction="bullish",
            profile_name="test-profile",
        )

        assert result is not None
        # bullish: price = 100.0 - 10.0 = 90.0
        assert result["stop_loss"]["price"] == 90.0
        mock_repos.trading_profiles.get_by_name.assert_called_once_with("test-profile")

    @pytest.mark.asyncio
    async def test_resolve_from_system_default_profile(self, mock_trade_service, mock_repos):
        """Test resolving from system default when no profile name provided."""
        from services.trading.trade_service import TradeService

        profile_data = {
            "name": "default",
            "settings": {
                "position": {"ticker": "MES", "quantity": 1},
                "qualification": {},
                "management": {
                    "max_open_contracts_rth": 3,
                    "exit_settings": {
                        "stop_loss": {"initial": 15.0},
                    },
                },
            },
        }
        mock_repos.trading_profiles.get_system_default = AsyncMock(return_value=profile_data)

        real_method = TradeService._resolve_exit_settings

        result = await real_method(
            mock_trade_service,
            entry_price=100.0,
            direction="bullish",
            profile_name=None,
        )

        # bullish: price = 100.0 - 15.0 = 85.0
        assert result["stop_loss"]["price"] == 85.0
        mock_repos.trading_profiles.get_system_default.assert_called_once()

    @pytest.mark.asyncio
    async def test_profile_not_found_raises(self, mock_trade_service, mock_repos):
        """Test that missing profile raises ValueError."""
        from services.trading.trade_service import TradeService

        mock_repos.trading_profiles.get_by_name = AsyncMock(return_value=None)

        real_method = TradeService._resolve_exit_settings

        with pytest.raises(ValueError, match="Profile 'missing' not found"):
            await real_method(
                mock_trade_service,
                entry_price=100.0,
                direction="bullish",
                profile_name="missing",
            )

    @pytest.mark.asyncio
    async def test_no_system_default_raises(self, mock_trade_service, mock_repos):
        """Test that missing system default raises ValueError."""
        from services.trading.trade_service import TradeService

        mock_repos.trading_profiles.get_system_default = AsyncMock(return_value=None)

        real_method = TradeService._resolve_exit_settings

        with pytest.raises(ValueError, match="No system default profile configured"):
            await real_method(
                mock_trade_service,
                entry_price=100.0,
                direction="bullish",
                profile_name=None,
            )

    @pytest.mark.asyncio
    async def test_bearish_profile_resolution(self, mock_trade_service, mock_repos):
        """Test bearish direction resolution from profile."""
        from services.trading.trade_service import TradeService

        profile_data = {
            "name": "test-profile",
            "settings": {
                "position": {"ticker": "MES", "quantity": 1},
                "qualification": {},
                "management": {
                    "max_open_contracts_rth": 3,
                    "exit_settings": {
                        "stop_loss": {"initial": 10.0},
                    },
                },
            },
        }
        mock_repos.trading_profiles.get_by_name = AsyncMock(return_value=profile_data)

        real_method = TradeService._resolve_exit_settings

        result = await real_method(
            mock_trade_service,
            entry_price=100.0,
            direction="bearish",
            profile_name="test-profile",
        )

        # bearish: price = entry_price + initial = 100.0 + 10.0 = 110.0
        assert result["stop_loss"]["price"] == 110.0

    @pytest.mark.asyncio
    async def test_profile_with_all_exit_types(self, mock_trade_service, mock_repos):
        """Test profile with all exit types configured."""
        from services.trading.trade_service import TradeService

        profile_data = {
            "name": "full-profile",
            "settings": {
                "position": {"ticker": "MES", "quantity": 1},
                "qualification": {},
                "management": {
                    "max_open_contracts_rth": 3,
                    "exit_settings": {
                        "stop_loss": {
                            "initial": 10.0,
                            "tighter": {
                                "enabled": True,
                                "trigger_points": 15.0,
                                "stop_points": 5.0,
                            },
                        },
                        "take_profit": {
                            "min_level_distance_points": 20.0,
                            "key_level": {
                                "enabled": True,
                                "max_targets": 3,
                                "distribution": [30, 60, 10],
                            },
                            "remainder": {"enabled": True, "points": 40.0},
                        },
                        "ema_exit": {
                            "enabled": True,
                            "timeframe": "5m",
                            "period": 8,
                            "reclaim_minutes": 10,
                            "loss_buffer_points": 3.0,
                        },
                    },
                },
            },
        }
        mock_repos.trading_profiles.get_by_name = AsyncMock(return_value=profile_data)

        real_method = TradeService._resolve_exit_settings

        result = await real_method(
            mock_trade_service,
            entry_price=100.0,
            direction="bullish",
            profile_name="full-profile",
        )

        assert "stop_loss" in result
        assert "take_profit" in result
        assert "ema_exit" in result

        # Verify take_profit sub-settings are passed through
        assert result["take_profit"]["key_level"]["enabled"] is True
        assert result["take_profit"]["remainder"]["points"] == 40.0
        assert result["stop_loss"]["tighter"]["trigger_points"] == 15.0
        assert result["ema_exit"]["timeframe"] == "5m"
