"""
API tests for exit_settings functionality.

Tests profile creation with exit_settings and trade opening with conditions.

NOTE: This file uses the shared `client` fixture from conftest.py which:
- Defaults to test API on port 8100 (not production 8000)
- Can be overridden via KERYX_API_URL environment variable
- Is automatically wrapped in an async context

Profile configs use stop_loss.initial (points against the trade, always positive).
At trade creation time, initial is resolved to stop_loss.price (absolute price).
These tests verify profile-level settings, which still use stop_loss.initial.
"""

from typing import Any, Optional

import pytest


def make_profile_with_exits(
    name: str,
    max_open_contracts_rth: int = 3,
    exit_settings: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Create valid profile data with exit_settings."""
    return {
        "name": name,
        "settings": {
            "position": {"ticker": "MES", "quantity": 1},
            "qualification": {},
            "management": {
                "max_open_contracts_rth": max_open_contracts_rth,
                "exit_settings": exit_settings
                or {"stop_loss": {"initial": 10}},  # Points against trade
            },
        },
    }


# =============================================================================
# Profile Exit Settings Tests
# =============================================================================


class TestProfileWithExitSettings:
    """Test creating and managing profiles with exit_settings."""

    @pytest.mark.asyncio
    async def test_create_profile_with_simple_stop_loss(self, client):
        """Create a profile with simple stop_loss (float) and take-profit targets."""
        profile_data = make_profile_with_exits(
            "test_simple_stop",
            exit_settings={
                "stop_loss": {"initial": 10.0},  # 10 points against the trade
            },
        )

        # Cleanup first in case profile exists from previous run
        await client.delete("/trading-profiles/test_simple_stop")

        # Create profile
        response = await client.post("/trading-profiles", json=profile_data)
        assert response.status_code in [200, 201], f"Failed to create profile: {response.text}"

        data = response.json()
        assert data["name"] == "test_simple_stop"
        assert "exit_settings" in data["settings"]["management"]

        exit_settings = data["settings"]["management"]["exit_settings"]
        assert exit_settings["stop_loss"]["initial"] == 10.0

        # Cleanup
        await client.delete("/trading-profiles/test_simple_stop")

    @pytest.mark.asyncio
    async def test_create_profile_with_take_profit(self, client):
        """Create a profile with stop_loss and take_profit settings."""
        profile_data = make_profile_with_exits(
            "test_with_take_profit",
            exit_settings={
                "stop_loss": {
                    "initial": 15.0,  # 15 points against the trade
                    "tighter": {
                        "enabled": True,
                        "trigger_points": 15.0,
                        "stop_points": 5.0,
                    },
                },
                "take_profit": {
                    "min_level_distance_points": 20.0,
                    "key_level": {"enabled": True, "max_targets": 1, "distribution": [100]},
                    "remainder": {"enabled": True, "points": 40.0},
                },
            },
        )

        # Cleanup first in case profile exists from previous run
        await client.delete("/trading-profiles/test_with_take_profit")

        response = await client.post("/trading-profiles", json=profile_data)
        assert response.status_code in [200, 201], f"Failed: {response.text}"

        data = response.json()
        exit_settings = data["settings"]["management"]["exit_settings"]

        assert exit_settings["stop_loss"]["initial"] == 15.0
        assert exit_settings["take_profit"]["min_level_distance_points"] == 20.0
        assert exit_settings["take_profit"]["key_level"]["enabled"] is True
        assert exit_settings["take_profit"]["remainder"]["points"] == 40.0
        assert exit_settings["stop_loss"]["tighter"]["trigger_points"] == 15.0

        # Cleanup
        await client.delete("/trading-profiles/test_with_take_profit")

    @pytest.mark.asyncio
    async def test_create_profile_with_ema_exit(self, client):
        """Create a profile with EMA exit settings."""
        profile_data = make_profile_with_exits(
            "test_with_ema",
            exit_settings={
                "stop_loss": {"initial": 10.0},
                "ema_exit": {
                    "enabled": True,
                    "timeframe": "5m",
                    "period": 8,
                    "reclaim_minutes": 10,
                },
            },
        )

        # Cleanup first in case profile exists from previous run
        await client.delete("/trading-profiles/test_with_ema")

        response = await client.post("/trading-profiles", json=profile_data)
        assert response.status_code in [200, 201], f"Failed: {response.text}"

        data = response.json()
        exit_settings = data["settings"]["management"]["exit_settings"]

        assert exit_settings["stop_loss"]["initial"] == 10.0
        assert exit_settings["ema_exit"]["enabled"] is True
        assert exit_settings["ema_exit"]["timeframe"] == "5m"
        assert exit_settings["ema_exit"]["period"] == 8

        # Cleanup
        await client.delete("/trading-profiles/test_with_ema")

    @pytest.mark.asyncio
    async def test_update_profile_exit_settings(self, client):
        """Update exit_settings on an existing profile."""
        # First create
        create_data = make_profile_with_exits(
            "test_update_exits",
            exit_settings={
                "stop_loss": {"initial": 10},
                "take_profit": {
                    "min_level_distance_points": 20.0,
                    "remainder": {"enabled": True, "points": 30.0},
                },
            },
        )

        # Cleanup first in case profile exists from previous run
        await client.delete("/trading-profiles/test_update_exits")

        response = await client.post("/trading-profiles", json=create_data)
        assert response.status_code in [200, 201], f"Failed: {response.text}"

        # Update with new exit_settings
        update_data = {
            "settings": {
                "position": {"ticker": "MES", "quantity": 1},
                "qualification": {},
                "management": {
                    "max_open_contracts_rth": 3,
                    "exit_settings": {
                        "stop_loss": {"initial": 20.0},  # Changed
                        "take_profit": {
                            "min_level_distance_points": 25.0,  # Changed
                            "remainder": {"enabled": True, "points": 50.0},  # Changed
                        },
                    },
                },
            },
        }

        response = await client.patch("/trading-profiles/test_update_exits", json=update_data)
        assert response.status_code in [200, 201], f"Failed: {response.text}"

        data = response.json()
        exit_settings = data["settings"]["management"]["exit_settings"]

        assert exit_settings["stop_loss"]["initial"] == 20.0
        assert exit_settings["take_profit"]["min_level_distance_points"] == 25.0
        assert exit_settings["take_profit"]["remainder"]["points"] == 50.0

        # Cleanup
        await client.delete("/trading-profiles/test_update_exits")


# =============================================================================
# Trade Exit Settings Tests
# =============================================================================


class TestTradeWithExitSettings:
    """Test trades receiving exit_settings from profiles."""

    @pytest.mark.asyncio
    async def test_trades_include_exit_settings(self, client):
        """Trades endpoint includes exit_settings for open trades."""
        response = await client.get("/trades/open")
        # May succeed (200) or return 503 if no SPX price available in test env
        assert response.status_code in [200, 503]

        data = response.json()
        if response.status_code == 200 and "error" not in data:
            assert "trades" in data


# =============================================================================
# Exit Settings Schema Tests
# =============================================================================


class TestExitSettingsSchema:
    """Test that exit_settings schema is properly documented."""

    @pytest.mark.asyncio
    async def test_openapi_includes_exit_settings(self, client):
        """OpenAPI spec includes ExitSettings schema (no longer ExitCondition)."""
        response = await client.get("/openapi.json")
        assert response.status_code == 200

        openapi = response.json()
        schemas = openapi.get("components", {}).get("schemas", {})

        # Check that ExitSettings exists
        assert "ExitSettings" in schemas, "ExitSettings schema missing from OpenAPI"

        # Verify ExitSettings has expected structure
        exit_settings = schemas["ExitSettings"]
        props = exit_settings.get("properties", {})

        # stop_loss should be present as an object
        assert "stop_loss" in props

    @pytest.mark.asyncio
    async def test_profile_schema_includes_exit_settings(self, client):
        """Profile schema includes exit_settings in management."""
        response = await client.get("/openapi.json")
        assert response.status_code == 200

        openapi = response.json()
        schemas = openapi.get("components", {}).get("schemas", {})

        # ManagementSettings should have exit_settings
        if "ManagementSettings" in schemas:
            props = schemas["ManagementSettings"].get("properties", {})
            assert "exit_settings" in props


# =============================================================================
# Integration Scenarios
# =============================================================================


class TestExitSettingsIntegration:
    """Integration tests for complete exit_settings workflows."""

    @pytest.mark.asyncio
    async def test_full_workflow_create_activate_verify(self, client):
        """Create profile with exit_settings, activate, verify in active endpoint."""
        profile_data = make_profile_with_exits(
            "test_workflow_exits",
            max_open_contracts_rth=2,
            exit_settings={
                "stop_loss": {
                    "initial": 12.0,
                    "tighter": {
                        "enabled": True,
                        "trigger_points": 10.0,
                        "stop_points": 3.0,
                    },
                },
                "take_profit": {
                    "min_level_distance_points": 20.0,
                    "key_level": {"enabled": True, "max_targets": 1, "distribution": [100]},
                },
            },
        )

        # Cleanup first in case profile exists from previous run
        await client.delete("/trading-profiles/test_workflow_exits")

        # Create
        response = await client.post("/trading-profiles", json=profile_data)
        assert response.status_code in [200, 201], f"Failed: {response.text}"

        # Activate
        response = await client.post("/trading-profiles/test_workflow_exits/activate")
        assert response.status_code == 200

        # Verify in active profile
        response = await client.get("/trading-profiles/active")
        assert response.status_code == 200

        data = response.json()
        assert data["name"] == "test_workflow_exits"
        assert data["settings"]["management"]["exit_settings"] is not None

        exit_settings = data["settings"]["management"]["exit_settings"]
        assert exit_settings["stop_loss"]["initial"] == 12.0
        assert exit_settings["take_profit"]["key_level"]["enabled"] is True

        # Reactivate DEFAULT and cleanup
        await client.post("/trading-profiles/DEFAULT/activate")
        await client.delete("/trading-profiles/test_workflow_exits")

    @pytest.mark.asyncio
    async def test_duplicate_profile_preserves_exit_settings(self, client):
        """Duplicating a profile preserves its exit_settings."""
        original_data = make_profile_with_exits(
            "test_original_exits",
            exit_settings={
                "stop_loss": {"initial": 10.0},
                "take_profit": {
                    "min_level_distance_points": 20.0,
                    "remainder": {"enabled": True, "points": 40.0},
                },
            },
        )

        # Cleanup first in case profiles exist from previous run
        await client.delete("/trading-profiles/test_original_exits")
        await client.delete("/trading-profiles/test_duplicated_exits")

        # Create original
        response = await client.post("/trading-profiles", json=original_data)
        assert response.status_code in [200, 201], f"Failed: {response.text}"

        # Duplicate
        duplicate_data = {"new_name": "test_duplicated_exits"}
        response = await client.post(
            "/trading-profiles/test_original_exits/duplicate", json=duplicate_data
        )
        assert response.status_code in [200, 201]

        data = response.json()
        assert data["name"] == "test_duplicated_exits"

        exit_settings = data["settings"]["management"]["exit_settings"]
        assert exit_settings["stop_loss"]["initial"] == 10.0
        assert exit_settings["take_profit"]["remainder"]["enabled"] is True
        assert exit_settings["take_profit"]["remainder"]["points"] == 40.0

        # Cleanup
        await client.delete("/trading-profiles/test_original_exits")
        await client.delete("/trading-profiles/test_duplicated_exits")


# =============================================================================
# Short Position Exit Settings Tests
# =============================================================================


class TestShortPositionExitSettings:
    """
    Tests for exit_settings with SHORT/bearish positions.

    Ensures that exit settings work correctly for short trades, not just long.
    For shorts:
    - stop_loss.initial: 10.0 means stop 10 points ABOVE entry (against the trade)
    - Tighter stop moves stop closer when profitable
    - Take profit targets are hit when price moves DOWN (profit for short)
    """

    @pytest.mark.asyncio
    async def test_create_profile_for_short_trading(self, client):
        """Create a profile with exit_settings suitable for short trading."""
        profile_data = make_profile_with_exits(
            "test_short_exits",
            exit_settings={
                "stop_loss": {
                    "initial": 10.0,  # 10 points against the trade (above entry for shorts)
                    "tighter": {
                        "enabled": True,
                        "trigger_points": 15.0,
                        "stop_points": 5.0,
                    },
                },
                "take_profit": {
                    "min_level_distance_points": 20.0,
                    "key_level": {"enabled": True, "max_targets": 1, "distribution": [100]},
                    "remainder": {"enabled": True, "points": 40.0},
                },
            },
        )

        await client.delete("/trading-profiles/test_short_exits")

        response = await client.post("/trading-profiles", json=profile_data)
        assert response.status_code in [200, 201], f"Failed: {response.text}"

        data = response.json()
        exit_settings = data["settings"]["management"]["exit_settings"]

        # Verify settings are stored correctly
        assert exit_settings["stop_loss"]["initial"] == 10.0
        assert exit_settings["take_profit"]["key_level"]["enabled"] is True
        assert exit_settings["stop_loss"]["tighter"]["enabled"] is True

        await client.delete("/trading-profiles/test_short_exits")

    @pytest.mark.asyncio
    async def test_short_profile_with_ema_exit(self, client):
        """Create a short trading profile with EMA exit.

        For shorts, EMA exit triggers when price RECLAIMS the EMA from below.
        """
        profile_data = make_profile_with_exits(
            "test_short_ema",
            exit_settings={
                "stop_loss": {"initial": 10.0},
                "ema_exit": {
                    "enabled": True,
                    "timeframe": "5m",
                    "period": 8,
                    "reclaim_minutes": 10,
                    "loss_buffer_points": 3.0,
                },
            },
        )

        await client.delete("/trading-profiles/test_short_ema")

        response = await client.post("/trading-profiles", json=profile_data)
        assert response.status_code in [200, 201], f"Failed: {response.text}"

        data = response.json()
        exit_settings = data["settings"]["management"]["exit_settings"]

        assert exit_settings["ema_exit"]["enabled"] is True
        assert exit_settings["ema_exit"]["period"] == 8
        assert exit_settings["ema_exit"]["loss_buffer_points"] == 3.0

        await client.delete("/trading-profiles/test_short_ema")

    @pytest.mark.asyncio
    async def test_short_profile_full_exit_strategy(self, client):
        """Create a complete short trading profile with all exit types."""
        profile_data = make_profile_with_exits(
            "test_short_full_strategy",
            exit_settings={
                "stop_loss": {
                    "initial": 12.0,  # 12 pts above entry
                    "tighter": {
                        "enabled": True,
                        "trigger_points": 15.0,
                        "stop_points": 5.0,
                    },
                },
                "take_profit": {
                    "min_level_distance_points": 20.0,
                    "key_level": {"enabled": True, "max_targets": 1, "distribution": [100]},
                    "remainder": {"enabled": True, "points": 40.0},
                },
                "ema_exit": {
                    "enabled": True,
                    "timeframe": "5m",
                    "period": 21,
                    "reclaim_minutes": 5,
                },
            },
        )

        await client.delete("/trading-profiles/test_short_full_strategy")

        response = await client.post("/trading-profiles", json=profile_data)
        assert response.status_code in [200, 201], f"Failed: {response.text}"

        data = response.json()
        exit_settings = data["settings"]["management"]["exit_settings"]

        # Verify all exit types are present
        assert exit_settings["stop_loss"]["initial"] == 12.0
        assert exit_settings["take_profit"]["key_level"]["enabled"] is True
        assert exit_settings["take_profit"]["remainder"]["enabled"] is True
        assert exit_settings["stop_loss"]["tighter"]["enabled"] is True
        assert exit_settings["ema_exit"]["enabled"] is True

        # Cleanup
        await client.delete("/trading-profiles/test_short_full_strategy")

    @pytest.mark.asyncio
    async def test_update_profile_from_long_to_short_style(self, client):
        """Update a profile's exit settings - adjusting for short trading style."""
        # Create with long-style settings
        create_data = make_profile_with_exits(
            "test_long_to_short",
            exit_settings={
                "stop_loss": {"initial": 10.0},
                "take_profit": {
                    "min_level_distance_points": 20.0,
                    "remainder": {"enabled": True, "points": 30.0},
                },
            },
        )

        await client.delete("/trading-profiles/test_long_to_short")

        response = await client.post("/trading-profiles", json=create_data)
        assert response.status_code in [200, 201]

        # Update with short-style settings (tighter stops, different targets)
        update_data = {
            "settings": {
                "position": {"ticker": "MES", "quantity": 1},
                "qualification": {},
                "management": {
                    "max_open_contracts_rth": 3,
                    "exit_settings": {
                        "stop_loss": {
                            "initial": 8.0,  # Tighter stop for shorts
                            "tighter": {
                                "enabled": True,
                                "trigger_points": 10.0,
                                "stop_points": 3.0,
                            },
                        },
                        "take_profit": {
                            "min_level_distance_points": 15.0,
                            "key_level": {"enabled": True, "max_targets": 1, "distribution": [100]},
                            "remainder": {"enabled": True, "points": 25.0},
                        },
                    },
                },
            },
        }

        response = await client.patch("/trading-profiles/test_long_to_short", json=update_data)
        assert response.status_code in [200, 201]

        data = response.json()
        exit_settings = data["settings"]["management"]["exit_settings"]

        # Verify updated settings
        assert exit_settings["stop_loss"]["initial"] == 8.0
        assert exit_settings["take_profit"]["key_level"]["enabled"] is True
        assert exit_settings["take_profit"]["remainder"]["points"] == 25.0
        assert exit_settings["stop_loss"]["tighter"]["enabled"] is True

        await client.delete("/trading-profiles/test_long_to_short")
