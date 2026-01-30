"""
Unit tests for _resolve_exit_settings and _resolve_exit_settings_from_config in TradeService.

These functions convert profile exit settings to resolved static prices:
- _resolve_exit_settings: Fetches profile by name and resolves exit conditions
- _resolve_exit_settings_from_config: Takes exit settings dict and resolves conditions

Both rely on _resolve_exit_condition for the actual price calculations.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

# Import the actual service to test
pydantic = pytest.importorskip("pydantic", reason="pydantic required")

from schemas.trading_profiles import (
    BreakevenSettings,
    EMAExitSettings,
    ExitCondition,
    ExitSettings,
    ScaleOutSettings,
    ScaleOutTarget,
    TrailingSettings,
)


class TestResolveExitSettingsFromConfig:
    """Test _resolve_exit_settings_from_config for all exit setting types."""

    @pytest.fixture
    def mock_trade_service(self):
        """Create a mock trade service with _resolve_exit_condition method."""
        from services.trading.trade_service import TradeService

        service = MagicMock(spec=TradeService)

        # Use the real _resolve_exit_condition method
        def real_resolve(condition, entry_price, direction, is_stop):
            resolved = dict(condition)

            if condition.get("static_price") is not None:
                return resolved
            if condition.get("level_name") is not None:
                return resolved

            if condition.get("points_from_entry") is not None:
                points = condition["points_from_entry"]
                is_bullish = direction in ("bullish", "long")
                if is_stop:
                    resolved["static_price"] = (
                        entry_price - points if is_bullish else entry_price + points
                    )
                else:
                    resolved["static_price"] = (
                        entry_price + points if is_bullish else entry_price - points
                    )
                resolved.pop("points_from_entry", None)
                return resolved

            if condition.get("pct_from_entry") is not None:
                pct = condition["pct_from_entry"]
                is_bullish = direction in ("bullish", "long")
                if is_stop:
                    resolved["static_price"] = (
                        entry_price * (1 - pct / 100)
                        if is_bullish
                        else entry_price * (1 + pct / 100)
                    )
                else:
                    resolved["static_price"] = (
                        entry_price * (1 + pct / 100)
                        if is_bullish
                        else entry_price * (1 - pct / 100)
                    )
                resolved.pop("pct_from_entry", None)
                return resolved

            return resolved

        service._resolve_exit_condition = real_resolve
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
            stop_loss=ExitCondition(points_from_entry=10.0),
        )

        result = resolver(exit_settings, entry_price=100.0, direction="bullish")

        assert result is not None
        assert "stop_loss" in result
        assert result["stop_loss"]["static_price"] == 90.0  # Below entry for bullish

    def test_typed_exit_settings_stop_loss_bearish(self, resolver):
        """Test typed ExitSettings with stop loss for bearish trade."""
        exit_settings = ExitSettings(
            stop_loss=ExitCondition(points_from_entry=10.0),
        )

        result = resolver(exit_settings, entry_price=100.0, direction="bearish")

        assert result is not None
        assert "stop_loss" in result
        assert result["stop_loss"]["static_price"] == 110.0  # Above entry for bearish

    def test_typed_exit_settings_with_breakeven(self, resolver):
        """Test typed ExitSettings with breakeven settings (passed through)."""
        exit_settings = ExitSettings(
            stop_loss=ExitCondition(points_from_entry=10.0),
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
            stop_loss=ExitCondition(points_from_entry=10.0),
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
            stop_loss=ExitCondition(points_from_entry=10.0),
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
            stop_loss=ExitCondition(points_from_entry=10.0),
            scale_out=ScaleOutSettings(
                enabled=True,
                targets=[
                    ScaleOutTarget(points=5.0, quantity=5),
                    ScaleOutTarget(points=20.0, quantity=5),
                ],
                runner_breakeven_trigger=20.0,
                stop_loss_points=10.0,
            ),
        )

        result = resolver(exit_settings, entry_price=100.0, direction="bullish")

        assert "scale_out" in result
        assert result["scale_out"]["enabled"] is True
        assert len(result["scale_out"]["targets"]) == 2
        assert result["scale_out"]["targets"][0]["points"] == 5.0
        assert result["scale_out"]["targets"][0]["quantity"] == 5
        assert result["scale_out"]["targets"][1]["points"] == 20.0
        assert result["scale_out"]["runner_breakeven_trigger"] == 20.0
        assert result["scale_out"]["stop_loss_points"] == 10.0

    def test_typed_exit_settings_all_options(self, resolver):
        """Test typed ExitSettings with all options set."""
        exit_settings = ExitSettings(
            stop_loss=ExitCondition(points_from_entry=10.0),
            breakeven=BreakevenSettings(
                enabled=True,
                trigger_type="points",
                trigger_value=15.0,
            ),
            trailing=TrailingSettings(
                enabled=True,
                activation_points=10.0,
                trail_points=5.0,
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
                stop_loss_points=10.0,
            ),
        )

        result = resolver(exit_settings, entry_price=100.0, direction="bullish")

        assert "stop_loss" in result
        assert "breakeven" in result
        assert "trailing" in result
        assert "ema_exit" in result
        assert "scale_out" in result

    # =========================================================================
    # LEGACY DICT FORMAT TESTS
    # =========================================================================

    def test_legacy_dict_stop_loss_bullish(self, resolver):
        """Test legacy dict format with stop loss for bullish trade."""
        exit_settings = {
            "stop_loss": {"points_from_entry": 10.0},
        }

        result = resolver(exit_settings, entry_price=100.0, direction="bullish")

        assert result is not None
        assert result["stop_loss"]["static_price"] == 90.0

    def test_legacy_dict_stop_loss_bearish(self, resolver):
        """Test legacy dict format with stop loss for bearish trade."""
        exit_settings = {
            "stop_loss": {"points_from_entry": 10.0},
        }

        result = resolver(exit_settings, entry_price=100.0, direction="bearish")

        assert result["stop_loss"]["static_price"] == 110.0

    def test_legacy_dict_with_breakeven(self, resolver):
        """Test legacy dict with breakeven (passed through as-is)."""
        exit_settings = {
            "stop_loss": {"points_from_entry": 10.0},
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
            "stop_loss": {"points_from_entry": 10.0},
            "trailing": {
                "enabled": True,
                "activation_points": 10.0,
                "trail_points": 5.0,
            },
        }

        result = resolver(exit_settings, entry_price=100.0, direction="bullish")

        assert result["trailing"]["enabled"] is True

    def test_legacy_dict_with_ema_exit(self, resolver):
        """Test legacy dict with EMA exit (passed through as-is)."""
        exit_settings = {
            "stop_loss": {"points_from_entry": 10.0},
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
            "stop_loss": {"points_from_entry": 10.0},
            "scale_out": {
                "enabled": True,
                "targets": [
                    {"points": 5.0, "quantity": 5},
                    {"points": 20.0, "quantity": 5},
                ],
                "runner_breakeven_trigger": 20.0,
                "stop_loss_points": 10.0,
            },
        }

        result = resolver(exit_settings, entry_price=100.0, direction="bullish")

        assert "scale_out" in result
        assert result["scale_out"]["enabled"] is True
        assert len(result["scale_out"]["targets"]) == 2
        assert result["scale_out"]["targets"][0]["points"] == 5.0

    def test_legacy_dict_with_breakeven_trigger(self, resolver):
        """Test legacy dict with old-style breakeven_trigger (resolved like a target)."""
        exit_settings = {
            "stop_loss": {"points_from_entry": 10.0},
            "breakeven_trigger": {"points_from_entry": 15.0},
        }

        result = resolver(exit_settings, entry_price=100.0, direction="bullish")

        assert "breakeven_trigger" in result
        # breakeven_trigger is resolved like a target (above entry for bullish)
        assert result["breakeven_trigger"]["static_price"] == 115.0

    def test_legacy_dict_breakeven_trigger_bearish(self, resolver):
        """Test legacy breakeven_trigger for bearish trade."""
        exit_settings = {
            "stop_loss": {"points_from_entry": 10.0},
            "breakeven_trigger": {"points_from_entry": 15.0},
        }

        result = resolver(exit_settings, entry_price=100.0, direction="bearish")

        # For bearish, target is below entry
        assert result["breakeven_trigger"]["static_price"] == 85.0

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

    def test_static_price_passthrough(self, resolver):
        """Test that static_price is passed through unchanged."""
        exit_settings = {
            "stop_loss": {"static_price": 95.0},
        }

        result = resolver(exit_settings, entry_price=100.0, direction="bullish")

        assert result["stop_loss"]["static_price"] == 95.0

    def test_level_name_passthrough(self, resolver):
        """Test that level_name conditions are passed through."""
        exit_settings = {
            "stop_loss": {"level_name": "vwap", "level_offset": -2.0},
        }

        result = resolver(exit_settings, entry_price=100.0, direction="bullish")

        assert result["stop_loss"]["level_name"] == "vwap"
        assert result["stop_loss"]["level_offset"] == -2.0
        assert "static_price" not in result["stop_loss"]

    def test_percent_based_stop_loss(self, resolver):
        """Test percentage-based stop loss resolution."""
        exit_settings = {
            "stop_loss": {"pct_from_entry": 1.0},  # 1% stop
        }

        result = resolver(exit_settings, entry_price=100.0, direction="bullish")

        assert result["stop_loss"]["static_price"] == 99.0  # 1% below

    def test_percent_based_bearish(self, resolver):
        """Test percentage-based bearish stop loss."""
        exit_settings = {
            "stop_loss": {"pct_from_entry": 1.0},
        }

        result = resolver(exit_settings, entry_price=100.0, direction="bearish")

        assert result["stop_loss"]["static_price"] == 101.0  # 1% above for bearish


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

        # Use real _resolve_exit_condition
        def real_resolve(condition, entry_price, direction, is_stop):
            resolved = dict(condition)
            if condition.get("static_price") is not None:
                return resolved
            if condition.get("level_name") is not None:
                return resolved
            if condition.get("points_from_entry") is not None:
                points = condition["points_from_entry"]
                is_bullish = direction in ("bullish", "long")
                if is_stop:
                    resolved["static_price"] = (
                        entry_price - points if is_bullish else entry_price + points
                    )
                else:
                    resolved["static_price"] = (
                        entry_price + points if is_bullish else entry_price - points
                    )
                resolved.pop("points_from_entry", None)
            return resolved

        service._resolve_exit_condition = real_resolve
        return service

    @pytest.mark.asyncio
    async def test_resolve_from_named_profile(self, mock_trade_service, mock_repos):
        """Test resolving exit settings from a named profile."""
        from services.trading.trade_service import TradeService

        # Mock profile data with all required fields
        profile_data = {
            "name": "test-profile",
            "settings": {
                "position": {"ticker": "MES1", "quantity": 1},
                "qualification": {"min_qualified_trade_alert_score": 70},
                "management": {
                    "max_open_trades": 3,
                    "exit_settings": {
                        "stop_loss": {"points_from_entry": 10.0},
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
        assert result["stop_loss"]["static_price"] == 90.0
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
                        "stop_loss": {"points_from_entry": 15.0},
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

        assert result["stop_loss"]["static_price"] == 85.0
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
                        "stop_loss": {"points_from_entry": 10.0},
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

        # Bearish: stop above entry
        assert result["stop_loss"]["static_price"] == 110.0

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
                        "stop_loss": {"points_from_entry": 10.0},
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
                            "stop_loss_points": 10.0,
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
