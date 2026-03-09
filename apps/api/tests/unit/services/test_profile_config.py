"""
Unit tests for ProfileConfigService.

Tests the profile configuration service including:
- Loading active profile from database
- In-memory caching (cache hit, invalidation, override precedence)
- Merging system config with profile settings
- Retrieving restrictions from active profile

Tests mock _get_active_profile() to simulate DB responses.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest

# Skip if pydantic not installed (required by services via schemas)
pydantic = pytest.importorskip("pydantic", reason="pydantic required for profile_config tests")

from services.profile_config import ProfileConfigService


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
def mock_db_pool():
    """Mock database pool."""
    return MagicMock()


@pytest.fixture
def system_config():
    """Base system configuration."""
    return {
        "timezone": "America/Los_Angeles",
        "market_open": "06:30",
        "market_close": "13:00",
        "accounts": [{"name": "Test", "type": "demo"}],
    }


@pytest.fixture
def base_exit_settings():
    """Base exit settings with required stop_loss.initial (always positive)."""
    return {
        "stop_loss": {"initial": 10.0},  # 10 points against the trade
    }


@pytest.fixture
def profile_with_restrictions(base_exit_settings):
    """Profile with auto-trade restrictions."""
    return {
        "name": "TEST_PROFILE",
        "is_active": True,
        "is_system": False,
        "settings": {
            "position": {"ticker": "MES", "quantity": 1},
            "qualification": {},
            "management": {
                "exit_settings": base_exit_settings,
                "max_open_contracts_rth": 3,
                "restrictions": [
                    {
                        "id": "r1",
                        "type": "price",
                        "operator": "above",
                        "ticker": "SPX",
                        "value": 6000,
                    },
                    {
                        "id": "r2",
                        "type": "time",
                        "operator": "after",
                        "value": "09:00",
                    },
                ],
            },
        },
    }


@pytest.fixture
def profile_without_restrictions(base_exit_settings):
    """Profile without any restrictions."""
    return {
        "name": "DEFAULT",
        "is_active": True,
        "is_system": True,
        "settings": {
            "position": {"ticker": "MES", "quantity": 1},
            "qualification": {},
            "management": {
                "exit_settings": base_exit_settings,
                "max_open_contracts_rth": 3,
            },
        },
    }


# =============================================================================
# get_restrictions() Tests
# =============================================================================


class TestGetRestrictions:
    """Tests for ProfileConfigService.get_restrictions()."""

    @pytest.mark.asyncio
    async def test_returns_restrictions_when_profile_has_them(
        self, mock_db_pool, system_config, profile_with_restrictions
    ):
        """Should return list of RestrictionCriterion from active profile."""
        service = ProfileConfigService(mock_db_pool, system_config)
        service._get_active_profile = AsyncMock(return_value=profile_with_restrictions)

        restrictions = await service.get_restrictions()

        assert len(restrictions) == 2
        # RestrictionCriterion is a Pydantic model, use attribute access
        assert restrictions[0].type == "price"
        assert restrictions[0].operator == "above"
        assert restrictions[0].ticker == "SPX"
        assert restrictions[0].value == 6000
        assert restrictions[1].type == "time"
        assert restrictions[1].operator == "after"
        assert restrictions[1].value == "09:00"

    @pytest.mark.asyncio
    async def test_returns_empty_list_when_no_restrictions(
        self, mock_db_pool, system_config, profile_without_restrictions
    ):
        """Should return empty list when profile has no restrictions."""
        service = ProfileConfigService(mock_db_pool, system_config)
        service._get_active_profile = AsyncMock(return_value=profile_without_restrictions)

        restrictions = await service.get_restrictions()

        assert restrictions == []

    @pytest.mark.asyncio
    async def test_raises_error_when_no_active_profile(self, mock_db_pool, system_config):
        """Should raise ProfileValidationError when no active profile is loaded."""
        from services.profile_config import ProfileValidationError

        service = ProfileConfigService(mock_db_pool, system_config)
        service._get_active_profile = AsyncMock(return_value=None)

        with pytest.raises(ProfileValidationError):
            await service.get_restrictions()


# =============================================================================
# has_restrictions() Tests
# =============================================================================


class TestHasRestrictions:
    """Tests for ProfileConfigService.has_restrictions()."""

    @pytest.mark.asyncio
    async def test_returns_true_when_restrictions_exist(
        self, mock_db_pool, system_config, profile_with_restrictions
    ):
        """Should return True when profile has restrictions."""
        service = ProfileConfigService(mock_db_pool, system_config)
        service._get_active_profile = AsyncMock(return_value=profile_with_restrictions)

        assert await service.has_restrictions() is True

    @pytest.mark.asyncio
    async def test_returns_false_when_no_restrictions(
        self, mock_db_pool, system_config, profile_without_restrictions
    ):
        """Should return False when profile has no restrictions."""
        service = ProfileConfigService(mock_db_pool, system_config)
        service._get_active_profile = AsyncMock(return_value=profile_without_restrictions)

        assert await service.has_restrictions() is False

    @pytest.mark.asyncio
    async def test_raises_error_when_no_active_profile(self, mock_db_pool, system_config):
        """Should raise ProfileValidationError when no active profile is loaded."""
        from services.profile_config import ProfileValidationError

        service = ProfileConfigService(mock_db_pool, system_config)
        service._get_active_profile = AsyncMock(return_value=None)

        with pytest.raises(ProfileValidationError):
            await service.has_restrictions()

    @pytest.mark.asyncio
    async def test_returns_false_when_restrictions_list_is_empty(
        self, mock_db_pool, system_config, base_exit_settings
    ):
        """Should return False when restrictions list is explicitly empty."""
        service = ProfileConfigService(mock_db_pool, system_config)
        service._get_active_profile = AsyncMock(
            return_value={
                "name": "EMPTY_RESTRICTIONS",
                "settings": {
                    "position": {"ticker": "MES", "quantity": 1},
                    "qualification": {},
                    "management": {
                        "exit_settings": base_exit_settings,
                        "max_open_contracts_rth": 3,
                        "restrictions": [],
                    },
                },
            }
        )

        assert await service.has_restrictions() is False


# =============================================================================
# load_active_profile() Tests
# =============================================================================


class TestLoadActiveProfile:
    """Tests for ProfileConfigService.load_active_profile()."""

    @pytest.mark.asyncio
    async def test_loads_active_profile_from_database(
        self, mock_db_pool, system_config, profile_with_restrictions
    ):
        """Should load active profile from database."""
        service = ProfileConfigService(mock_db_pool, system_config)

        # Mock the repository
        mock_repo = AsyncMock()
        mock_repo.get_active.return_value = profile_with_restrictions
        service._profile_repo = mock_repo

        result = await service.load_active_profile()

        assert result == profile_with_restrictions
        mock_repo.get_active.assert_called_once()

    @pytest.mark.asyncio
    async def test_returns_none_when_no_active_profile(self, mock_db_pool, system_config):
        """Should return None when no active profile exists."""
        service = ProfileConfigService(mock_db_pool, system_config)

        mock_repo = AsyncMock()
        mock_repo.get_active.return_value = None
        service._profile_repo = mock_repo

        result = await service.load_active_profile()

        assert result is None


# =============================================================================
# get_position_settings() Tests
# =============================================================================


class TestGetPositionSettings:
    """Tests for ProfileConfigService.get_position_settings()."""

    @pytest.mark.asyncio
    async def test_returns_position_from_profile(
        self, mock_db_pool, system_config, base_exit_settings
    ):
        """Should return position settings from active profile."""
        service = ProfileConfigService(mock_db_pool, system_config)
        service._get_active_profile = AsyncMock(
            return_value={
                "name": "FUTURES_PROFILE",
                "settings": {
                    "position": {
                        "ticker": "MES",
                        "quantity": 10,
                    },
                    "qualification": {},
                    "management": {
                        "exit_settings": base_exit_settings,
                        "max_open_contracts_rth": 3,
                    },
                },
            }
        )

        settings = await service.get_position_settings()

        # get_position_settings returns PositionSettings which has ticker and quantity
        assert settings.ticker == "MES"
        assert settings.quantity == 10

    @pytest.mark.asyncio
    async def test_raises_error_when_no_active_profile(self, mock_db_pool, system_config):
        """Should raise ProfileValidationError when no active profile."""
        from services.profile_config import ProfileValidationError

        service = ProfileConfigService(mock_db_pool, system_config)
        service._get_active_profile = AsyncMock(return_value=None)

        with pytest.raises(ProfileValidationError):
            await service.get_position_settings()


# =============================================================================
# In-Memory Caching Tests
# =============================================================================


class TestProfileSettingsCache:
    """Tests for the in-memory cache in get_profile_settings().

    Verifies: cache hit avoids DB query, invalidate_cache() forces re-fetch,
    backtest override takes precedence over cache.
    """

    @pytest.mark.asyncio
    async def test_second_call_uses_cache(
        self, mock_db_pool, system_config, profile_without_restrictions
    ):
        """Second call to get_profile_settings() should not hit the DB."""
        service = ProfileConfigService(mock_db_pool, system_config)
        service._get_active_profile = AsyncMock(return_value=profile_without_restrictions)

        first = await service.get_profile_settings()
        second = await service.get_profile_settings()

        # Same object returned from cache
        assert first is second
        # DB was only queried once
        service._get_active_profile.assert_called_once()

    @pytest.mark.asyncio
    async def test_invalidate_cache_forces_db_lookup(
        self, mock_db_pool, system_config, profile_without_restrictions
    ):
        """After invalidate_cache(), next call must re-query the DB."""
        service = ProfileConfigService(mock_db_pool, system_config)
        service._get_active_profile = AsyncMock(return_value=profile_without_restrictions)

        await service.get_profile_settings()
        assert service._get_active_profile.call_count == 1

        service.invalidate_cache()
        await service.get_profile_settings()
        assert service._get_active_profile.call_count == 2

    @pytest.mark.asyncio
    async def test_invalidate_cache_picks_up_new_settings(
        self, mock_db_pool, system_config, base_exit_settings
    ):
        """After invalidation, fresh settings from DB are returned."""
        profile_v1 = {
            "name": "V1",
            "settings": {
                "position": {"ticker": "MES", "quantity": 1},
                "qualification": {},
                "management": {
                    "exit_settings": base_exit_settings,
                    "max_open_contracts_rth": 3,
                },
            },
        }
        profile_v2 = {
            "name": "V2",
            "settings": {
                "position": {"ticker": "MES", "quantity": 5},
                "qualification": {},
                "management": {
                    "exit_settings": base_exit_settings,
                    "max_open_contracts_rth": 3,
                },
            },
        }

        service = ProfileConfigService(mock_db_pool, system_config)
        service._get_active_profile = AsyncMock(side_effect=[profile_v1, profile_v2])

        first = await service.get_profile_settings()
        assert first.position.quantity == 1

        service.invalidate_cache()
        second = await service.get_profile_settings()
        assert second.position.quantity == 5

    @pytest.mark.asyncio
    async def test_backtest_override_takes_precedence_over_cache(
        self, mock_db_pool, system_config, profile_without_restrictions
    ):
        """Backtest override should be returned even when cache is populated."""
        from schemas.trading_profiles import (
            ExitSettings,
            ManagementSettings,
            PositionSettings,
            ProfileSettings,
            QualificationSettings,
            StopLossSettings,
        )

        service = ProfileConfigService(mock_db_pool, system_config)
        service._get_active_profile = AsyncMock(return_value=profile_without_restrictions)

        # Populate cache
        cached = await service.get_profile_settings()
        assert cached.position.ticker == "MES"

        # Set backtest override with different ticker
        override = ProfileSettings(
            position=PositionSettings(ticker="MNQ", quantity=2),
            qualification=QualificationSettings(),
            management=ManagementSettings(
                exit_settings=ExitSettings(stop_loss=StopLossSettings(initial=10.0)),
                max_open_contracts_rth=3,
            ),
        )
        service.set_backtest_override(override)

        result = await service.get_profile_settings()
        assert result.position.ticker == "MNQ"
        # DB should not have been called again
        service._get_active_profile.assert_called_once()

    @pytest.mark.asyncio
    async def test_cache_restored_after_backtest_override_cleared(
        self, mock_db_pool, system_config, profile_without_restrictions
    ):
        """After clearing backtest override, cache is still valid."""
        from schemas.trading_profiles import (
            ExitSettings,
            ManagementSettings,
            PositionSettings,
            ProfileSettings,
            QualificationSettings,
            StopLossSettings,
        )

        service = ProfileConfigService(mock_db_pool, system_config)
        service._get_active_profile = AsyncMock(return_value=profile_without_restrictions)

        # Populate cache
        await service.get_profile_settings()

        # Set and clear override
        override = ProfileSettings(
            position=PositionSettings(ticker="MNQ", quantity=2),
            qualification=QualificationSettings(),
            management=ManagementSettings(
                exit_settings=ExitSettings(stop_loss=StopLossSettings(initial=10.0)),
                max_open_contracts_rth=3,
            ),
        )
        service.set_backtest_override(override)
        service.clear_backtest_override()

        # Should return cached settings without new DB call
        result = await service.get_profile_settings()
        assert result.position.ticker == "MES"
        service._get_active_profile.assert_called_once()

    @pytest.mark.asyncio
    async def test_downstream_methods_use_cache(
        self, mock_db_pool, system_config, profile_without_restrictions
    ):
        """get_management_settings() and other methods benefit from the cache."""
        service = ProfileConfigService(mock_db_pool, system_config)
        service._get_active_profile = AsyncMock(return_value=profile_without_restrictions)

        await service.get_management_settings()
        await service.get_position_settings()
        await service.get_exit_settings()
        await service.get_qualification_settings()

        # All four calls should result in only one DB lookup
        service._get_active_profile.assert_called_once()
