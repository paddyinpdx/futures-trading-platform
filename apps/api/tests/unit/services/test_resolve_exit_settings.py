"""
Unit tests for _resolve_exit_settings and _resolve_exit_settings_from_config in TradeService.

These functions convert profile exit settings to resolved static prices:
- _resolve_exit_settings: Fetches profile by name and resolves exit conditions
- _resolve_exit_settings_from_config: Takes exit settings dict and resolves conditions

The stop_loss_points field is always positive (points against the trade).
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

# Import the actual service to test
pydantic = pytest.importorskip("pydantic", reason="pydantic required")

from schemas.trading_profiles import (
    BreakevenSettings,
    EMAExitSettings,
    ExitSettings,
    ScaleOutSettings,
    ScaleOutTarget,
    TrailingSettings,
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
            stop_loss_points=10.0,  # 10 points against the trade
        )

        result = resolver(exit_settings, entry_price=100.0, direction="bullish")

        assert result is not None
        assert "stop_loss_points" in result
        # stop_loss_points is always positive (points against trade)
        assert result["stop_loss_points"] == 10.0

    def test_typed_exit_settings_stop_loss_bearish(self, resolver):
        """Test typed ExitSettings with stop loss for bearish trade."""
        exit_settings = ExitSettings(
            stop_loss_points=10.0,  # 10 points against the trade
        )

        result = resolver(exit_settings, entry_price=100.0, direction="bearish")

        assert result is not None
        assert "stop_loss_points" in result
        # stop_loss_points is passed through as-is, direction handling is in check_stop_loss()
        assert result["stop_loss_points"] == 10.0

    def test_typed_exit_settings_with_breakeven(self, resolver):
        """Test typed ExitSettings with breakeven settings (passed through)."""
        exit_settings = ExitSettings(
            stop_loss_points=10.0,
            breakeven=BreakevenSettings(
                enabled=True,
                trigger_type="points",
                trigger_value=15.0,
            ),
        )

        result = resolver(exit_settings, entry_price=100.0, direction="bullish")

        assert "breakeven" in result
        assert result["breakeven"]["enabled"] is True
        assert result["breakeven"]["trigger_type"] == "points"
        assert result["breakeven"]["trigger_value"] == 15.0

    def test_typed_exit_settings_with_trailing(self, resolver):
        """Test typed ExitSettings with trailing stop (passed through)."""
        exit_settings = ExitSettings(
            stop_loss_points=10.0,
            trailing=TrailingSettings(
                enabled=True,
                trigger_pct=30.0,
                trail_pct=15.0,
            ),
        )

        result = resolver(exit_settings, entry_price=100.0, direction="bullish")

        assert "trailing" in result
        assert result["trailing"]["enabled"] is True
        assert result["trailing"]["trigger_pct"] == 30.0
        assert result["trailing"]["trail_pct"] == 15.0

    def test_typed_exit_settings_with_ema_exit(self, resolver):
        """Test typed ExitSettings with EMA exit (passed through)."""
        exit_settings = ExitSettings(
            stop_loss_points=10.0,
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

    def test_typed_exit_settings_with_scale_out(self, resolver):
        """Test typed ExitSettings with scale_out (passed through, no resolution needed)."""
        exit_settings = ExitSettings(
            stop_loss_points=10.0,
            scale_out=ScaleOutSettings(
                enabled=True,
                targets=[
                    ScaleOutTarget(points=5.0, quantity=5),
                    ScaleOutTarget(points=20.0, quantity=5),
                ],
                runner_breakeven_trigger=20.0,
            ),
        )

        result = resolver(exit_settings, entry_price=100.0, direction="bullish")

        assert "stop_loss_points" in result
        assert result["stop_loss_points"] == 10.0
        assert "scale_out" in result
        assert result["scale_out"]["enabled"] is True
        assert len(result["scale_out"]["targets"]) == 2
        assert result["scale_out"]["targets"][0]["points"] == 5.0
        assert result["scale_out"]["targets"][0]["quantity"] == 5
        assert result["scale_out"]["targets"][1]["points"] == 20.0
        assert result["scale_out"]["runner_breakeven_trigger"] == 20.0

    def test_typed_exit_settings_all_options(self, resolver):
        """Test typed ExitSettings with all options set."""
        exit_settings = ExitSettings(
            stop_loss_points=10.0,
            breakeven=BreakevenSettings(
                enabled=True,
                trigger_type="points",
                trigger_value=15.0,
            ),
            trailing=TrailingSettings(
                enabled=True,
                trigger_pct=30.0,
                trail_pct=5.0,
            ),
            ema_exit=EMAExitSettings(
                enabled=True,
                timeframe="5m",
                period=8,
                reclaim_minutes=10,
                loss_buffer_points=3.0,
            ),
            scale_out=ScaleOutSettings(
                enabled=True,
                targets=[
                    ScaleOutTarget(points=5.0, quantity=5),
                    ScaleOutTarget(points=20.0, quantity=5),
                ],
            ),
        )

        result = resolver(exit_settings, entry_price=100.0, direction="bullish")

        assert "stop_loss_points" in result
        assert "breakeven" in result
        assert "trailing" in result
        assert "ema_exit" in result
        assert "scale_out" in result

    # =========================================================================
    # LEGACY DICT FORMAT TESTS
    # =========================================================================

    def test_legacy_dict_stop_loss_float(self, resolver):
        """Test legacy dict format with float stop loss (new field name)."""
        exit_settings = {
            "stop_loss_points": 10.0,
        }

        result = resolver(exit_settings, entry_price=100.0, direction="bullish")

        assert result is not None
        assert result["stop_loss_points"] == 10.0

    def test_legacy_dict_stop_loss_object_with_points_from_entry(self, resolver):
        """Test legacy dict format with old ExitCondition-style object (backward compat)."""
        exit_settings = {
            "stop_loss": {"points_from_entry": -10.0},
        }

        result = resolver(exit_settings, entry_price=100.0, direction="bullish")

        # Should extract points_from_entry value and convert to positive
        assert result is not None
        assert result["stop_loss_points"] == 10.0  # Converted to positive

    def test_legacy_dict_with_breakeven(self, resolver):
        """Test legacy dict with breakeven (passed through as-is)."""
        exit_settings = {
            "stop_loss_points": 10.0,
            "breakeven": {
                "enabled": True,
                "trigger_type": "points",
                "trigger_value": 15.0,
            },
        }

        result = resolver(exit_settings, entry_price=100.0, direction="bullish")

        assert result["breakeven"]["enabled"] is True
        assert result["breakeven"]["trigger_value"] == 15.0

    def test_legacy_dict_with_trailing(self, resolver):
        """Test legacy dict with trailing stop (passed through as-is)."""
        exit_settings = {
            "stop_loss_points": 10.0,
            "trailing": {
                "enabled": True,
                "trigger_pct": 30.0,
                "trail_pct": 5.0,
            },
        }

        result = resolver(exit_settings, entry_price=100.0, direction="bullish")

        assert result["trailing"]["enabled"] is True

    def test_legacy_dict_with_ema_exit(self, resolver):
        """Test legacy dict with EMA exit (passed through as-is)."""
        exit_settings = {
            "stop_loss_points": 10.0,
            "ema_exit": {
                "enabled": True,
                "timeframe": "5m",
                "period": 8,
            },
        }

        result = resolver(exit_settings, entry_price=100.0, direction="bullish")

        assert result["ema_exit"]["enabled"] is True

    def test_legacy_dict_with_scale_out(self, resolver):
        """Test legacy dict with scale_out (passed through as-is)."""
        exit_settings = {
            "stop_loss_points": 10.0,
            "scale_out": {
                "enabled": True,
                "targets": [
                    {"points": 5.0, "quantity": 5},
                    {"points": 20.0, "quantity": 5},
                ],
                "runner_breakeven_trigger": 20.0,
            },
        }

        result = resolver(exit_settings, entry_price=100.0, direction="bullish")

        assert "stop_loss_points" in result
        assert result["stop_loss_points"] == 10.0
        assert "scale_out" in result
        assert result["scale_out"]["enabled"] is True
        assert len(result["scale_out"]["targets"]) == 2
        assert result["scale_out"]["targets"][0]["points"] == 5.0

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

        # Mock profile data with stop_loss_points
        profile_data = {
            "name": "test-profile",
            "settings": {
                "position": {"ticker": "MES1", "quantity": 1},
                "qualification": {"min_qualified_trade_alert_score": 70},
                "management": {
                    "max_open_trades": 3,
                    "exit_settings": {
                        "stop_loss_points": 10.0,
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
        assert result["stop_loss_points"] == 10.0
        mock_repos.trading_profiles.get_by_name.assert_called_once_with("test-profile")

    @pytest.mark.asyncio
    async def test_resolve_from_system_default_profile(self, mock_trade_service, mock_repos):
        """Test resolving from system default when no profile name provided."""
        from services.trading.trade_service import TradeService

        profile_data = {
            "name": "default",
            "settings": {
                "position": {"ticker": "MES1", "quantity": 1},
                "qualification": {"min_qualified_trade_alert_score": 70},
                "management": {
                    "max_open_trades": 3,
                    "exit_settings": {
                        "stop_loss_points": 15.0,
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

        assert result["stop_loss_points"] == 15.0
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
                "position": {"ticker": "MES1", "quantity": 1},
                "qualification": {"min_qualified_trade_alert_score": 70},
                "management": {
                    "max_open_trades": 3,
                    "exit_settings": {
                        "stop_loss_points": 10.0,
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

        # stop_loss_points is passed through; direction handling is in check_stop_loss()
        assert result["stop_loss_points"] == 10.0

    @pytest.mark.asyncio
    async def test_profile_with_all_exit_types(self, mock_trade_service, mock_repos):
        """Test profile with all exit types configured."""
        from services.trading.trade_service import TradeService

        profile_data = {
            "name": "full-profile",
            "settings": {
                "position": {"ticker": "MES1", "quantity": 1},
                "qualification": {"min_qualified_trade_alert_score": 70},
                "management": {
                    "max_open_trades": 3,
                    "exit_settings": {
                        "stop_loss_points": 10.0,
                        "breakeven": {
                            "enabled": True,
                            "trigger_type": "points",
                            "trigger_value": 15.0,
                        },
                        "trailing": {
                            "enabled": True,
                            "trigger_pct": 30.0,
                            "trail_pct": 15.0,
                        },
                        "ema_exit": {
                            "enabled": True,
                            "timeframe": "5m",
                            "period": 8,
                            "reclaim_minutes": 10,
                            "loss_buffer_points": 3.0,
                        },
                        "scale_out": {
                            "enabled": True,
                            "targets": [
                                {"points": 5.0, "quantity": 5},
                                {"points": 20.0, "quantity": 5},
                            ],
                            "runner_breakeven_trigger": 20.0,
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

        assert "stop_loss_points" in result
        assert "breakeven" in result
        assert "trailing" in result
        assert "ema_exit" in result
        assert "scale_out" in result

        # Verify non-price settings are passed through
        assert result["breakeven"]["enabled"] is True
        assert result["trailing"]["trigger_pct"] == 30.0
        assert result["ema_exit"]["timeframe"] == "5m"
        assert result["scale_out"]["enabled"] is True
        assert len(result["scale_out"]["targets"]) == 2
