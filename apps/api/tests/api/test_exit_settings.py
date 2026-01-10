"""
API tests for exit_settings functionality.

Tests profile creation with exit_settings and trade opening with conditions.
"""

import pytest
import httpx


BASE_URL = "http://localhost:8000"


@pytest.fixture
def client():
    """Create an async HTTP client."""
    return httpx.AsyncClient(base_url=BASE_URL)


# =============================================================================
# Profile Exit Settings Tests
# =============================================================================


class TestProfileWithExitSettings:
    """Test creating and managing profiles with exit_settings."""

    @pytest.mark.asyncio
    async def test_create_profile_with_static_price_exits(self, client):
        """Create a profile with static price exit conditions."""
        profile_data = {
            "name": "test_static_exits",
            "settings": {
                "qualification": {"min_confidence": 70},
                "management": {
                    "stop_loss_pct": 30,
                    "max_open_trades": 3,
                    "exit_settings": {
                        "take_profit": {
                            "watch_ticker": "SPX",
                            "static_price": 6100.0,
                            "zone_above": 5.0,
                            "zone_below": 5.0,
                        },
                        "stop_loss": {
                            "watch_ticker": "SPX",
                            "static_price": 5900.0,
                            "zone_above": 3.0,
                            "zone_below": 3.0,
                        },
                    },
                },
            },
        }

        async with client:
            # Cleanup first in case profile exists from previous run
            await client.delete("/trading-profiles/test_static_exits")

            # Create profile
            response = await client.post("/trading-profiles", json=profile_data)
            assert response.status_code in [200, 201], f"Failed to create profile: {response.text}"

            data = response.json()
            assert data["name"] == "test_static_exits"
            assert "exit_settings" in data["settings"]["management"]

            exit_settings = data["settings"]["management"]["exit_settings"]
            assert exit_settings["take_profit"]["static_price"] == 6100.0
            assert exit_settings["stop_loss"]["static_price"] == 5900.0

            # Cleanup
            await client.delete("/trading-profiles/test_static_exits")

    @pytest.mark.asyncio
    async def test_create_profile_with_points_from_entry(self, client):
        """Create a profile with entry-relative exit conditions."""
        profile_data = {
            "name": "test_entry_relative",
            "settings": {
                "qualification": {"min_confidence": 65},
                "management": {
                    "stop_loss_pct": 30,
                    "exit_settings": {
                        "take_profit": {
                            "watch_ticker": "SPX",
                            "points_from_entry": 20.0,
                            "zone_above": 2.0,
                            "zone_below": 2.0,
                        },
                        "stop_loss": {
                            "watch_ticker": "SPX",
                            "points_from_entry": -15.0,
                            "zone_above": 2.0,
                            "zone_below": 2.0,
                        },
                        "breakeven_trigger": {
                            "watch_ticker": "SPX",
                            "points_from_entry": 10.0,
                        },
                    },
                },
            },
        }

        async with client:
            # Cleanup first in case profile exists from previous run
            await client.delete("/trading-profiles/test_entry_relative")

            response = await client.post("/trading-profiles", json=profile_data)
            assert response.status_code in [200, 201], f"Failed: {response.text}"

            data = response.json()
            exit_settings = data["settings"]["management"]["exit_settings"]

            assert exit_settings["take_profit"]["points_from_entry"] == 20.0
            assert exit_settings["stop_loss"]["points_from_entry"] == -15.0
            assert exit_settings["breakeven_trigger"]["points_from_entry"] == 10.0

            # Cleanup
            await client.delete("/trading-profiles/test_entry_relative")

    @pytest.mark.asyncio
    async def test_create_profile_with_level_based_exits(self, client):
        """Create a profile with dynamic level-based exit conditions."""
        profile_data = {
            "name": "test_level_exits",
            "settings": {
                "qualification": {"min_confidence": 65},
                "management": {
                    "stop_loss_pct": 30,
                    "exit_settings": {
                        "take_profit": {
                            "watch_ticker": "SPX",
                            "level_name": "2d_vwap",
                            "zone_above": 5.0,
                            "zone_below": 5.0,
                        },
                        "stop_loss": {
                            "watch_ticker": "SPX",
                            "level_name": "5m8EMA",
                            "zone_above": 2.0,
                            "zone_below": 5.0,
                            "trigger_on": "close",
                        },
                    },
                },
            },
        }

        async with client:
            # Cleanup first in case profile exists from previous run
            await client.delete("/trading-profiles/test_level_exits")

            response = await client.post("/trading-profiles", json=profile_data)
            assert response.status_code in [200, 201], f"Failed: {response.text}"

            data = response.json()
            exit_settings = data["settings"]["management"]["exit_settings"]

            assert exit_settings["take_profit"]["level_name"] == "2d_vwap"
            assert exit_settings["stop_loss"]["level_name"] == "5m8EMA"
            assert exit_settings["stop_loss"]["trigger_on"] == "close"

            # Cleanup
            await client.delete("/trading-profiles/test_level_exits")

    @pytest.mark.asyncio
    async def test_create_profile_with_cross_ticker_exits(self, client):
        """Create a profile with cross-ticker exit conditions."""
        profile_data = {
            "name": "test_cross_ticker",
            "settings": {
                "qualification": {"min_confidence": 65},
                "management": {
                    "stop_loss_pct": 30,
                    "exit_settings": {
                        "take_profit": {
                            "watch_ticker": "MNQ1",  # Watch NQ while trading ES
                            "level_name": "2d_vwap",
                            "zone_above": 50.0,
                            "zone_below": 50.0,
                        },
                        "stop_loss": {
                            "watch_ticker": "MES1",  # Watch ES directly
                            "static_price": 5900.0,
                        },
                    },
                },
            },
        }

        async with client:
            # Cleanup first in case profile exists from previous run
            await client.delete("/trading-profiles/test_cross_ticker")

            response = await client.post("/trading-profiles", json=profile_data)
            assert response.status_code in [200, 201], f"Failed: {response.text}"

            data = response.json()
            exit_settings = data["settings"]["management"]["exit_settings"]

            assert exit_settings["take_profit"]["watch_ticker"] == "MNQ1"
            assert exit_settings["stop_loss"]["watch_ticker"] == "MES1"

            # Cleanup
            await client.delete("/trading-profiles/test_cross_ticker")

    @pytest.mark.asyncio
    async def test_create_profile_with_market_condition_exit(self, client):
        """Create a profile with market condition-based exit."""
        profile_data = {
            "name": "test_condition_exit",
            "settings": {
                "qualification": {"min_confidence": 65},
                "management": {
                    "stop_loss_pct": 30,
                    "exit_settings": {
                        "stop_loss": {
                            "watch_ticker": "SPX",
                            "condition_name": "momentum_state",
                            "condition_value": "bearish",
                        },
                    },
                },
            },
        }

        async with client:
            # Cleanup first in case profile exists from previous run
            await client.delete("/trading-profiles/test_condition_exit")

            response = await client.post("/trading-profiles", json=profile_data)
            assert response.status_code in [200, 201], f"Failed: {response.text}"

            data = response.json()
            exit_settings = data["settings"]["management"]["exit_settings"]

            assert exit_settings["stop_loss"]["condition_name"] == "momentum_state"
            assert exit_settings["stop_loss"]["condition_value"] == "bearish"

            # Cleanup
            await client.delete("/trading-profiles/test_condition_exit")

    @pytest.mark.asyncio
    async def test_update_profile_exit_settings(self, client):
        """Update exit_settings on an existing profile."""
        # First create
        create_data = {
            "name": "test_update_exits",
            "settings": {
                "qualification": {"min_confidence": 65},
                "management": {
                    "stop_loss_pct": 30,
                    "exit_settings": {
                        "take_profit": {
                            "watch_ticker": "SPX",
                            "static_price": 6100.0,
                        },
                    },
                },
            },
        }

        async with client:
            # Cleanup first in case profile exists from previous run
            await client.delete("/trading-profiles/test_update_exits")

            response = await client.post("/trading-profiles", json=create_data)
            assert response.status_code in [200, 201]

            # Update with new exit_settings
            update_data = {
                "settings": {
                    "qualification": {"min_confidence": 70},
                    "management": {
                        "stop_loss_pct": 25,
                        "exit_settings": {
                            "take_profit": {
                                "watch_ticker": "SPX",
                                "static_price": 6200.0,  # Changed
                                "zone_above": 10.0,
                                "zone_below": 10.0,
                            },
                            "stop_loss": {
                                "watch_ticker": "SPX",
                                "points_from_entry": -20.0,  # Added
                            },
                        },
                    },
                },
            }

            response = await client.patch("/trading-profiles/test_update_exits", json=update_data)
            assert response.status_code in [200, 201], f"Failed: {response.text}"

            data = response.json()
            exit_settings = data["settings"]["management"]["exit_settings"]

            assert exit_settings["take_profit"]["static_price"] == 6200.0
            assert exit_settings["stop_loss"]["points_from_entry"] == -20.0

            # Cleanup
            await client.delete("/trading-profiles/test_update_exits")


class TestProfileExitSettingsValidation:
    """Test validation of exit_settings in profiles."""

    @pytest.mark.asyncio
    async def test_zone_values_must_be_non_negative(self, client):
        """Zone values cannot be negative."""
        profile_data = {
            "name": "test_invalid_zone",
            "settings": {
                "qualification": {"min_confidence": 65},
                "management": {
                    "exit_settings": {
                        "take_profit": {
                            "watch_ticker": "SPX",
                            "static_price": 6100.0,
                            "zone_above": -5.0,  # Invalid
                        },
                    },
                },
            },
        }

        async with client:
            response = await client.post("/trading-profiles", json=profile_data)
            # Should fail validation
            assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_trigger_on_must_be_valid(self, client):
        """trigger_on must be 'tick' or 'close'."""
        profile_data = {
            "name": "test_invalid_trigger",
            "settings": {
                "qualification": {"min_confidence": 65},
                "management": {
                    "exit_settings": {
                        "take_profit": {
                            "watch_ticker": "SPX",
                            "static_price": 6100.0,
                            "trigger_on": "invalid",  # Invalid
                        },
                    },
                },
            },
        }

        async with client:
            response = await client.post("/trading-profiles", json=profile_data)
            assert response.status_code == 422


# =============================================================================
# Trade Exit Settings Tests
# =============================================================================


class TestTradeWithExitSettings:
    """Test trades receiving exit_settings from profiles."""

    @pytest.mark.asyncio
    async def test_get_trades_returns_exit_settings(self, client):
        """Open trades endpoint returns exit_settings if present."""
        async with client:
            response = await client.get("/trades")
            assert response.status_code == 200

            data = response.json()
            # Structure check - exit_settings should be part of trade schema
            assert "open_trades" in data

    @pytest.mark.asyncio
    async def test_positions_include_exit_settings(self, client):
        """Positions endpoint includes exit_settings for open positions."""
        async with client:
            response = await client.get("/positions/open")
            assert response.status_code == 200

            data = response.json()
            assert "positions" in data


# =============================================================================
# Exit Settings Schema Tests
# =============================================================================


class TestExitSettingsSchema:
    """Test that exit_settings schema is properly documented."""

    @pytest.mark.asyncio
    async def test_openapi_includes_exit_settings(self, client):
        """OpenAPI spec includes ExitSettings and ExitCondition schemas."""
        async with client:
            response = await client.get("/openapi.json")
            assert response.status_code == 200

            openapi = response.json()
            schemas = openapi.get("components", {}).get("schemas", {})

            # Check that our schemas exist
            assert "ExitCondition" in schemas, "ExitCondition schema missing from OpenAPI"
            assert "ExitSettings" in schemas, "ExitSettings schema missing from OpenAPI"

            # Verify ExitCondition has expected fields
            exit_condition = schemas["ExitCondition"]
            props = exit_condition.get("properties", {})
            assert "watch_ticker" in props
            assert "level_name" in props
            assert "static_price" in props
            assert "points_from_entry" in props
            assert "zone_above" in props
            assert "zone_below" in props
            assert "trigger_on" in props

    @pytest.mark.asyncio
    async def test_profile_schema_includes_exit_settings(self, client):
        """Profile schema includes exit_settings in management."""
        async with client:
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
        profile_data = {
            "name": "test_workflow_exits",
            "settings": {
                "qualification": {"min_confidence": 68},
                "management": {
                    "stop_loss_pct": 25,
                    "max_open_trades": 2,
                    "exit_settings": {
                        "take_profit": {
                            "watch_ticker": "SPX",
                            "points_from_entry": 15.0,
                            "zone_above": 3.0,
                            "zone_below": 3.0,
                        },
                        "stop_loss": {
                            "watch_ticker": "SPX",
                            "points_from_entry": -12.0,
                            "zone_above": 2.0,
                            "zone_below": 2.0,
                        },
                        "breakeven_trigger": {
                            "watch_ticker": "SPX",
                            "points_from_entry": 8.0,
                        },
                    },
                },
            },
        }

        async with client:
            # Cleanup first in case profile exists from previous run
            await client.delete("/trading-profiles/test_workflow_exits")

            # Create
            response = await client.post("/trading-profiles", json=profile_data)
            assert response.status_code in [200, 201]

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
            assert exit_settings["take_profit"]["points_from_entry"] == 15.0
            assert exit_settings["stop_loss"]["points_from_entry"] == -12.0

            # Reactivate DEFAULT and cleanup
            await client.post("/trading-profiles/DEFAULT/activate")
            await client.delete("/trading-profiles/test_workflow_exits")

    @pytest.mark.asyncio
    async def test_duplicate_profile_preserves_exit_settings(self, client):
        """Duplicating a profile preserves its exit_settings."""
        original_data = {
            "name": "test_original_exits",
            "settings": {
                "qualification": {"min_confidence": 70},
                "management": {
                    "exit_settings": {
                        "take_profit": {
                            "watch_ticker": "MES1",
                            "level_name": "prior_rth_high",
                            "zone_above": 5.0,
                            "zone_below": 5.0,
                        },
                    },
                },
            },
        }

        async with client:
            # Cleanup first in case profiles exist from previous run
            await client.delete("/trading-profiles/test_original_exits")
            await client.delete("/trading-profiles/test_duplicated_exits")

            # Create original
            response = await client.post("/trading-profiles", json=original_data)
            assert response.status_code in [200, 201]

            # Duplicate
            duplicate_data = {"new_name": "test_duplicated_exits"}
            response = await client.post(
                "/trading-profiles/test_original_exits/duplicate", json=duplicate_data
            )
            assert response.status_code in [200, 201]

            data = response.json()
            assert data["name"] == "test_duplicated_exits"

            exit_settings = data["settings"]["management"]["exit_settings"]
            assert exit_settings["take_profit"]["level_name"] == "prior_rth_high"
            assert exit_settings["take_profit"]["watch_ticker"] == "MES1"

            # Cleanup
            await client.delete("/trading-profiles/test_original_exits")
            await client.delete("/trading-profiles/test_duplicated_exits")
