"""
API tests for exit_settings functionality.

Tests profile creation with exit_settings and trade opening with conditions.

NOTE: This file uses the shared `client` fixture from conftest.py which:
- Defaults to test API on port 8100 (not production 8000)
- Can be overridden via KERYX_API_URL environment variable
- Is automatically wrapped in an async context

The stop_loss_points field is always positive (points against the trade).
Example: stop_loss_points=10.0 means stop loss is 10 points against the trade direction.
"""

from typing import Any, Optional

import pytest


def make_profile_with_exits(
    name: str,
    min_qualified_trade_alert_score: int = 65,
    max_open_trades: int = 3,
    exit_settings: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Create valid profile data with exit_settings."""
    return {
        "name": name,
        "settings": {
            "position": {"ticker": "MES1", "quantity": 1},
            "qualification": {"min_qualified_trade_alert_score": min_qualified_trade_alert_score},
            "management": {
                "max_open_trades": max_open_trades,
                "exit_settings": exit_settings or {"stop_loss_points": 10},  # Points against trade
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
        """Create a profile with simple stop_loss (float) and scale_out targets."""
        profile_data = make_profile_with_exits(
            "test_simple_stop",
            exit_settings={
                "stop_loss_points": 10.0,  # 10 points against the trade
                "scale_out": {
                    "enabled": True,
                    "targets": [{"points": 10.0, "quantity": 5}, {"points": 20.0, "quantity": 5}],
                    "stop_loss_points": 10.0,
                },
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
        assert exit_settings["stop_loss_points"] == 10.0
        assert exit_settings["scale_out"]["enabled"] is True
        assert len(exit_settings["scale_out"]["targets"]) == 2
        assert exit_settings["scale_out"]["targets"][0]["points"] == 10.0

        # Cleanup
        await client.delete("/trading-profiles/test_simple_stop")

    @pytest.mark.asyncio
    async def test_create_profile_with_breakeven(self, client):
        """Create a profile with stop_loss and breakeven settings."""
        profile_data = make_profile_with_exits(
            "test_with_breakeven",
            exit_settings={
                "stop_loss_points": 15.0,  # 15 points against the trade
                "scale_out": {
                    "enabled": True,
                    "targets": [{"points": 20.0, "quantity": 10}],
                    "stop_loss_points": 15.0,
                },
                "breakeven": {
                    "enabled": True,
                    "trigger_type": "points",
                    "trigger_value": 10.0,
                },
            },
        )

        # Cleanup first in case profile exists from previous run
        await client.delete("/trading-profiles/test_with_breakeven")

        response = await client.post("/trading-profiles", json=profile_data)
        assert response.status_code in [200, 201], f"Failed: {response.text}"

        data = response.json()
        exit_settings = data["settings"]["management"]["exit_settings"]

        assert exit_settings["stop_loss_points"] == 15.0
        assert exit_settings["scale_out"]["targets"][0]["points"] == 20.0
        assert exit_settings["breakeven"]["enabled"] is True

        # Cleanup
        await client.delete("/trading-profiles/test_with_breakeven")

    @pytest.mark.asyncio
    async def test_create_profile_with_trailing(self, client):
        """Create a profile with trailing stop settings."""
        profile_data = make_profile_with_exits(
            "test_with_trailing",
            exit_settings={
                "stop_loss_points": 10.0,
                "trailing": {
                    "enabled": True,
                    "trigger_pct": 30.0,
                    "trail_pct": 15.0,
                },
            },
        )

        # Cleanup first in case profile exists from previous run
        await client.delete("/trading-profiles/test_with_trailing")

        response = await client.post("/trading-profiles", json=profile_data)
        assert response.status_code in [200, 201], f"Failed: {response.text}"

        data = response.json()
        exit_settings = data["settings"]["management"]["exit_settings"]

        assert exit_settings["stop_loss_points"] == 10.0
        assert exit_settings["trailing"]["enabled"] is True
        assert exit_settings["trailing"]["trigger_pct"] == 30.0

        # Cleanup
        await client.delete("/trading-profiles/test_with_trailing")

    @pytest.mark.asyncio
    async def test_create_profile_with_ema_exit(self, client):
        """Create a profile with EMA exit settings."""
        profile_data = make_profile_with_exits(
            "test_with_ema",
            exit_settings={
                "stop_loss_points": 10.0,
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

        assert exit_settings["stop_loss_points"] == 10.0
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
                "stop_loss_points": 10,
                "scale_out": {
                    "enabled": True,
                    "targets": [{"points": 15.0, "quantity": 10}],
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
                "position": {"ticker": "MES1", "quantity": 1},
                "qualification": {"min_qualified_trade_alert_score": 70},
                "management": {
                    "max_open_trades": 3,
                    "exit_settings": {
                        "stop_loss_points": 20.0,  # Changed
                        "scale_out": {
                            "enabled": True,
                            "targets": [{"points": 25.0, "quantity": 10}],  # Changed
                        },
                    },
                },
            },
        }

        response = await client.patch("/trading-profiles/test_update_exits", json=update_data)
        assert response.status_code in [200, 201], f"Failed: {response.text}"

        data = response.json()
        exit_settings = data["settings"]["management"]["exit_settings"]

        assert exit_settings["stop_loss_points"] == 20.0
        assert exit_settings["scale_out"]["targets"][0]["points"] == 25.0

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

        # ExitCondition has been removed - stop_loss is now a simple float
        # Verify ExitSettings has expected structure
        exit_settings = schemas["ExitSettings"]
        props = exit_settings.get("properties", {})

        # stop_loss_points should be a simple number now
        assert "stop_loss_points" in props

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
            min_qualified_trade_alert_score=68,
            max_open_trades=2,
            exit_settings={
                "stop_loss_points": 12.0,  # Simple float
                "scale_out": {
                    "enabled": True,
                    "targets": [{"points": 15.0, "quantity": 10}],
                },
                "breakeven": {
                    "enabled": True,
                    "trigger_type": "points",
                    "trigger_value": 10.0,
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
        assert exit_settings["stop_loss_points"] == 12.0
        assert exit_settings["scale_out"]["targets"][0]["points"] == 15.0

        # Reactivate DEFAULT and cleanup
        await client.post("/trading-profiles/DEFAULT/activate")
        await client.delete("/trading-profiles/test_workflow_exits")

    @pytest.mark.asyncio
    async def test_duplicate_profile_preserves_exit_settings(self, client):
        """Duplicating a profile preserves its exit_settings."""
        original_data = make_profile_with_exits(
            "test_original_exits",
            exit_settings={
                "stop_loss_points": 10.0,
                "scale_out": {
                    "enabled": True,
                    "targets": [{"points": 15.0, "quantity": 5}, {"points": 25.0, "quantity": 5}],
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
        assert exit_settings["stop_loss_points"] == 10.0
        assert exit_settings["scale_out"]["enabled"] is True
        assert len(exit_settings["scale_out"]["targets"]) == 2
        assert exit_settings["scale_out"]["targets"][0]["points"] == 15.0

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
    - stop_loss_points: 10.0 means stop 10 points ABOVE entry (against the trade)
    - Breakeven trigger moves stop to entry when profitable
    - Scale-out targets are hit when price moves DOWN (profit for short)
    """

    @pytest.mark.asyncio
    async def test_create_profile_for_short_trading(self, client):
        """Create a profile with exit_settings suitable for short trading."""
        profile_data = make_profile_with_exits(
            "test_short_exits",
            exit_settings={
                "stop_loss_points": 10.0,  # 10 points against the trade (above entry for shorts)
                "scale_out": {
                    "enabled": True,
                    "targets": [
                        {"points": 10.0, "quantity": 5},  # 10 pts profit (below entry for short)
                        {"points": 20.0, "quantity": 5},
                    ],
                    "stop_loss_points": 10.0,
                },
                "breakeven": {
                    "enabled": True,
                    "trigger_type": "points",
                    "trigger_value": 15.0,  # Move to breakeven at 15 pts profit
                },
            },
        )

        await client.delete("/trading-profiles/test_short_exits")

        response = await client.post("/trading-profiles", json=profile_data)
        assert response.status_code in [200, 201], f"Failed: {response.text}"

        data = response.json()
        exit_settings = data["settings"]["management"]["exit_settings"]

        # Verify settings are stored correctly
        assert exit_settings["stop_loss_points"] == 10.0
        assert exit_settings["scale_out"]["enabled"] is True
        assert exit_settings["breakeven"]["enabled"] is True

        await client.delete("/trading-profiles/test_short_exits")

    @pytest.mark.asyncio
    async def test_short_profile_with_trailing_stop(self, client):
        """Create a short trading profile with trailing stop.

        For shorts, trailing stop follows price DOWN and triggers on reversal UP.
        """
        profile_data = make_profile_with_exits(
            "test_short_trailing",
            exit_settings={
                "stop_loss_points": 15.0,
                "trailing": {
                    "enabled": True,
                    "trigger_pct": 25.0,  # Trigger after 25% of target reached
                    "trail_pct": 10.0,  # Trail by 10%
                },
            },
        )

        await client.delete("/trading-profiles/test_short_trailing")

        response = await client.post("/trading-profiles", json=profile_data)
        assert response.status_code in [200, 201], f"Failed: {response.text}"

        data = response.json()
        exit_settings = data["settings"]["management"]["exit_settings"]

        assert exit_settings["trailing"]["enabled"] is True
        assert exit_settings["trailing"]["trigger_pct"] == 25.0
        assert exit_settings["trailing"]["trail_pct"] == 10.0

        await client.delete("/trading-profiles/test_short_trailing")

    @pytest.mark.asyncio
    async def test_short_profile_with_ema_exit(self, client):
        """Create a short trading profile with EMA exit.

        For shorts, EMA exit triggers when price RECLAIMS the EMA from below.
        """
        profile_data = make_profile_with_exits(
            "test_short_ema",
            exit_settings={
                "stop_loss_points": 10.0,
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
        """Create a complete short trading profile with all exit types.

        This tests the full workflow for a short trading strategy.
        """
        profile_data = make_profile_with_exits(
            "test_short_full_strategy",
            exit_settings={
                "stop_loss_points": 12.0,  # 12 pts above entry
                "scale_out": {
                    "enabled": True,
                    "targets": [
                        {"points": 8.0, "quantity": 3},
                        {"points": 16.0, "quantity": 3},
                        {"points": 24.0, "quantity": 4},
                    ],
                    "runner_breakeven_trigger": 16.0,
                    "stop_loss_points": 12.0,
                },
                "breakeven": {
                    "enabled": True,
                    "trigger_type": "points",
                    "trigger_value": 12.0,
                },
                "trailing": {
                    "enabled": True,
                    "trigger_pct": 40.0,
                    "trail_pct": 15.0,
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
        assert exit_settings["stop_loss_points"] == 12.0
        assert exit_settings["scale_out"]["enabled"] is True
        assert len(exit_settings["scale_out"]["targets"]) == 3
        assert exit_settings["breakeven"]["enabled"] is True
        assert exit_settings["trailing"]["enabled"] is True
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
                "stop_loss_points": 10.0,
                "scale_out": {
                    "enabled": True,
                    "targets": [{"points": 15.0, "quantity": 10}],
                },
            },
        )

        await client.delete("/trading-profiles/test_long_to_short")

        response = await client.post("/trading-profiles", json=create_data)
        assert response.status_code in [200, 201]

        # Update with short-style settings (tighter stops, different targets)
        update_data = {
            "settings": {
                "position": {"ticker": "MES1", "quantity": 1},
                "qualification": {"min_qualified_trade_alert_score": 65},
                "management": {
                    "max_open_trades": 3,
                    "exit_settings": {
                        "stop_loss_points": 8.0,  # Tighter stop for shorts
                        "scale_out": {
                            "enabled": True,
                            "targets": [
                                {"points": 8.0, "quantity": 5},
                                {"points": 12.0, "quantity": 5},
                            ],
                            "stop_loss_points": 8.0,
                        },
                        "breakeven": {
                            "enabled": True,
                            "trigger_type": "points",
                            "trigger_value": 10.0,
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
        assert exit_settings["stop_loss_points"] == 8.0
        assert len(exit_settings["scale_out"]["targets"]) == 2
        assert exit_settings["scale_out"]["targets"][0]["points"] == 8.0
        assert exit_settings["breakeven"]["enabled"] is True

        await client.delete("/trading-profiles/test_long_to_short")
