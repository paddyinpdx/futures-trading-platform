"""
Unit tests for ProfileConfigService.

Tests the profile configuration service including:
- Loading active profile from database
- Merging system config with profile settings
- Retrieving restrictions from active profile

DESIGN NOTE: ProfileConfigService has no caching - all methods fetch fresh data
from the database. Tests mock _get_active_profile() to simulate DB responses.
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
    """Base exit settings with required stop_loss."""
    return {
        "stop_loss": {
            "watch_ticker": "MES1",
            "points_from_entry": -10,
            "zone_above": 2.0,
            "zone_below": 2.0,
        },
    }


@pytest.fixture
def profile_with_restrictions(base_exit_settings):
    """Profile with auto-trade restrictions."""
    return {
        "name": "TEST_PROFILE",
        "is_active": True,
        "is_system": False,
        "settings": {
            "position": {"ticker": "MES1", "quantity": 1},
            "qualification": {"min_qualified_trade_alert_score": 70},
            "management": {
                "exit_settings": base_exit_settings,
                "max_open_trades": 3,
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
            "position": {"ticker": "MES1", "quantity": 1},
            "qualification": {"min_qualified_trade_alert_score": 65},
            "management": {
                "exit_settings": base_exit_settings,
                "max_open_trades": 3,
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
                    "position": {"ticker": "MES1", "quantity": 1},
                    "qualification": {"min_qualified_trade_alert_score": 65},
                    "management": {
                        "exit_settings": base_exit_settings,
                        "max_open_trades": 3,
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
                        "ticker": "MES1",
                        "quantity": 10,
                    },
                    "qualification": {"min_qualified_trade_alert_score": 65},
                    "management": {
                        "exit_settings": base_exit_settings,
                        "max_open_trades": 3,
                    },
                },
            }
        )

        settings = await service.get_position_settings()

        # get_position_settings returns PositionSettings which has ticker and quantity
        assert settings.ticker == "MES1"
        assert settings.quantity == 10

    @pytest.mark.asyncio
    async def test_raises_error_when_no_active_profile(self, mock_db_pool, system_config):
        """Should raise ProfileValidationError when no active profile."""
        from services.profile_config import ProfileValidationError

        service = ProfileConfigService(mock_db_pool, system_config)
        service._get_active_profile = AsyncMock(return_value=None)

        with pytest.raises(ProfileValidationError):
            await service.get_position_settings()
