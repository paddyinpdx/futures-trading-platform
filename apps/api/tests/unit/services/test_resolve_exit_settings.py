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
    # ExitSettings MODEL INPUT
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
        assert result["stop_loss"]["level"] == "Profile"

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
        assert result["stop_loss"]["level"] == "Profile"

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
    # RAW DICT INPUT (from config_snapshot JSONB)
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
        assert result["stop_loss"]["level"] == "Profile"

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

    def test_dict_with_null_price_resolves_correctly(self, resolver):
        """Test that model_dump()-style dict with price=None still resolves stop price.

        Regression test: .model_dump() includes all fields (including price: None).
        The old dict path checked 'price not in dict' which was True when the key
        existed with a None value, silently skipping stop loss resolution.
        """
        exit_settings = {
            "stop_loss": {
                "initial": 20.0,
                "price": None,
                "tighter": {"enabled": True, "trigger_points": 20.0, "stop_points": 5.0},
            },
        }

        result = resolver(exit_settings, entry_price=6805.75, direction="short")

        assert result is not None
        assert result["stop_loss"]["price"] == 6825.75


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
        # Bind the real sync resolver so the async method can delegate to it
        service._resolve_exit_settings_from_config = (
            TradeService._resolve_exit_settings_from_config.__get__(service)
        )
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


class TestProfileNameRequired:
    """Test that profile_name is required when exit_settings_config is not provided."""

    @pytest.fixture
    def mock_repos(self):
        """Create mock repositories."""
        repos = MagicMock()
        repos.trading_profiles = AsyncMock()
        repos.trades = AsyncMock()
        return repos

    @pytest.fixture
    def mock_trade_service(self, mock_repos):
        """Create a mock trade service."""
        from services.trading.trade_service import TradeService

        service = MagicMock(spec=TradeService)
        service.repos = mock_repos
        return service

    @pytest.mark.asyncio
    async def test_create_trade_rejects_none_profile_and_none_config(self, mock_trade_service):
        """_create_trade raises ValueError when both exit_settings_config and profile_name are None."""
        from services.trading.trade_service import TradeService

        # Set up enough mocks to reach the exit_settings resolution branch
        mock_trade_service.system_config = MagicMock()
        mock_trade_service.system_config.live_trading = False
        mock_trade_service.price_provider = MagicMock()
        mock_trade_service.price_provider.get_price = AsyncMock(return_value=6000.0)

        # Mock position config service
        from unittest.mock import patch

        from schemas.trading_profiles import PositionSettings

        mock_config_svc = MagicMock()
        mock_config_svc.get_position_settings = AsyncMock(
            return_value=PositionSettings(ticker="MES", quantity=1)
        )

        real_method = TradeService._create_trade

        with (
            patch(
                "services.trading.trade_service.get_profile_config_service",
                return_value=mock_config_svc,
            ),
            patch("services.trading.trade_service.get_trading_account_label", return_value="Paper"),
            pytest.raises(ValueError, match="profile_name is required"),
        ):
            await real_method(
                mock_trade_service,
                alert_id=None,
                alert={"ticker": "MES", "direction": "long", "price": 6000.0},
                exit_settings_config=None,
                profile_name=None,
            )

    @pytest.mark.asyncio
    async def test_resolve_exit_settings_requires_profile_name(self, mock_trade_service):
        """_resolve_exit_settings no longer accepts None for profile_name."""
        from services.trading.trade_service import TradeService

        real_method = TradeService._resolve_exit_settings

        # Calling with a missing/empty profile_name should fail at the type level
        # or when get_by_name returns None
        mock_trade_service.repos.trading_profiles.get_by_name = AsyncMock(return_value=None)

        with pytest.raises(ValueError, match="not found"):
            await real_method(
                mock_trade_service,
                entry_price=6000.0,
                direction="bullish",
                profile_name="nonexistent",
            )

    @pytest.mark.asyncio
    async def test_open_manual_trade_uses_active_profile(self, mock_trade_service, mock_repos):
        """open_manual_trade looks up the active profile when no explicit exit settings given."""
        from uuid import uuid4

        from services.trading.trade_service import TradeService

        # Mock the active profile lookup
        active_profile = {"name": "MY-PROFILE", "settings": {}}
        mock_repos.trading_profiles.get_active = AsyncMock(return_value=active_profile)

        # Mock _create_trade to capture the profile_name it receives
        mock_create = AsyncMock(return_value={"id": str(uuid4())})
        mock_trade_service._create_trade = mock_create

        real_method = TradeService.open_manual_trade
        await real_method(
            mock_trade_service,
            ticker="MES",
            direction="long",
            price=6000.0,
            # No targets, no price_stop_loss → should resolve from active profile
        )

        mock_create.assert_called_once()
        call_kwargs = mock_create.call_args.kwargs
        assert call_kwargs.get("profile_name") == "MY-PROFILE"

    @pytest.mark.asyncio
    async def test_open_manual_trade_no_active_profile_raises(self, mock_trade_service, mock_repos):
        """open_manual_trade raises ValueError when no active profile exists."""
        from services.trading.trade_service import TradeService

        mock_repos.trading_profiles.get_active = AsyncMock(return_value=None)

        real_method = TradeService.open_manual_trade

        with pytest.raises(ValueError, match="No active trading profile configured"):
            await real_method(
                mock_trade_service,
                ticker="MES",
                direction="long",
                price=6000.0,
            )

    @pytest.mark.asyncio
    async def test_open_manual_trade_with_explicit_stop_skips_profile(
        self, mock_trade_service, mock_repos
    ):
        """open_manual_trade with explicit stop_loss does not look up the active profile."""
        from uuid import uuid4

        from services.trading.trade_service import TradeService

        mock_create = AsyncMock(return_value={"id": str(uuid4())})
        mock_trade_service._create_trade = mock_create

        await TradeService.open_manual_trade(
            mock_trade_service,
            ticker="MES",
            direction="long",
            price=6000.0,
            price_stop_loss=5950.0,  # Explicit → no profile lookup needed
        )

        # profile_name should be None since exit_settings_config was provided
        call_kwargs = mock_create.call_args.kwargs
        assert call_kwargs.get("profile_name") is None
        # get_active should NOT have been called
        mock_repos.trading_profiles.get_active.assert_not_called()

    @pytest.mark.asyncio
    async def test_create_pending_trade_uses_active_profile(self, mock_trade_service, mock_repos):
        """create_pending_trade looks up active profile when no explicit exit settings given."""
        from uuid import uuid4

        from services.trading.trade_service import TradeService

        active_profile = {
            "name": "MY-PROFILE",
            "settings": {
                "position": {"ticker": "MES", "quantity": 1},
                "qualification": {},
                "management": {
                    "max_open_contracts_rth": 3,
                    "exit_settings": {"stop_loss": {"initial": 20.0}},
                },
            },
        }
        mock_repos.trading_profiles.get_active = AsyncMock(return_value=active_profile)
        mock_repos.trading_profiles.get_by_name = AsyncMock(return_value=active_profile)

        # Mock system_config and internal attributes
        mock_trade_service.system_config = MagicMock()
        mock_trade_service.system_config.live_trading = False
        mock_trade_service.db = MagicMock()
        mock_trade_service._ibkr_mode = False

        # Mock _resolve_exit_settings to capture profile_name
        captured_profile_name = {}

        async def tracking_resolve(entry_price, direction, profile_name):
            captured_profile_name["value"] = profile_name
            return {"stop_loss": {"price": 5980.0, "initial": 20.0}}

        mock_trade_service._resolve_exit_settings = tracking_resolve

        # Mock trade_repo for the insert
        trade_id = uuid4()
        mock_trade_service.trade_repo = AsyncMock()
        mock_trade_service.trade_repo.create_pending_trade = AsyncMock(
            return_value={"id": trade_id, "ticker": "MES", "direction": "long"}
        )

        from unittest.mock import patch

        from schemas.trading_profiles import PositionSettings

        mock_config_svc = MagicMock()
        mock_config_svc.get_position_settings = AsyncMock(
            return_value=PositionSettings(ticker="MES", quantity=1)
        )

        mock_trade_service._trade_logger = AsyncMock()
        real_method = TradeService.create_pending_trade

        with (
            patch(
                "services.trading.trade_service.get_profile_config_service",
                return_value=mock_config_svc,
            ),
            patch("services.trading.trade_service.get_trading_account_label", return_value="Paper"),
        ):
            await real_method(
                mock_trade_service,
                alert_id=uuid4(),
                alert={"ticker": "MES", "direction": "long", "price": 6000.0},
                limit_price=6000.0,
                # No targets, no price_stop_loss → should resolve from active profile
            )

        # Verify get_active was called (active profile lookup happened)
        mock_repos.trading_profiles.get_active.assert_called_once()
        # Verify _resolve_exit_settings received the active profile name
        assert captured_profile_name.get("value") == "MY-PROFILE"
