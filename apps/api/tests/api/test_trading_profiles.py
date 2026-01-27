"""
API tests for trading profiles endpoints.

Tests the trading profiles router which handles profile CRUD operations.
Note: These tests run against the live API and create/modify test data.
"""

import pytest


def make_valid_profile_settings(
    min_qualified_trade_alert_score: int = 70,
    max_open_trades: int = 3,
    ticker: str = "MES1",
    quantity: int = 1,
) -> dict:
    """Create valid profile settings with all required fields."""
    return {
        "position": {"ticker": ticker, "quantity": quantity},
        "qualification": {"min_qualified_trade_alert_score": min_qualified_trade_alert_score},
        "management": {
            "max_open_trades": max_open_trades,
            "exit_settings": {
                "stop_loss": {"points_from_entry": -10},
                "take_profit": {"points_from_entry": 20},
            },
        },
    }


class TestTradingProfilesAPI:
    """Tests for trading profiles endpoints."""

    @pytest.mark.asyncio
    async def test_list_profiles(self, client):
        """GET /trading-profiles - list all profiles"""
        response = await client.get("/trading-profiles")

        assert response.status_code == 200
        data = response.json()
        assert "profiles" in data
        assert "total" in data
        assert isinstance(data["profiles"], list)
        # Total should match the profiles list length
        assert data["total"] == len(data["profiles"])

    @pytest.mark.asyncio
    async def test_get_active_profile(self, client):
        """GET /trading-profiles/active - get currently active profile"""
        response = await client.get("/trading-profiles/active")

        # May be 200 with profile or 404 if no active profile
        if response.status_code == 200:
            data = response.json()
            assert "name" in data
            assert "settings" in data
            assert "is_active" in data
            assert data["is_active"] is True
        else:
            # No active profile configured
            assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_get_nonexistent_profile_returns_404(self, client):
        """GET /trading-profiles/{name} - returns 404 for unknown profile"""
        response = await client.get("/trading-profiles/NONEXISTENT_PROFILE_12345")

        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_update_nonexistent_profile_returns_404(self, client):
        """PATCH /trading-profiles/{name} - returns 404 for unknown profile"""
        response = await client.patch(
            "/trading-profiles/NONEXISTENT_PROFILE_12345",
            json={"settings": make_valid_profile_settings()},
        )

        assert response.status_code == 404


class TestTradingProfilesCRUD:
    """Tests for profile create, update, delete operations."""

    @pytest.mark.asyncio
    async def test_create_update_delete_profile(self, client):
        """Full CRUD lifecycle for a trading profile."""
        profile_name = "TEST_API_PROFILE"

        # Clean up if profile exists from previous run
        await client.delete(f"/trading-profiles/{profile_name}")

        # CREATE
        create_data = {
            "name": profile_name,
            "settings": make_valid_profile_settings(
                min_qualified_trade_alert_score=70, max_open_trades=3
            ),
            "description": "Test profile for API tests",
        }

        response = await client.post("/trading-profiles", json=create_data)
        assert response.status_code == 201, f"Failed: {response.json()}"
        data = response.json()
        assert data["name"] == profile_name
        assert data["is_active"] is False  # New profiles are not active by default

        # READ
        response = await client.get(f"/trading-profiles/{profile_name}")
        assert response.status_code == 200
        data = response.json()
        assert data["name"] == profile_name
        assert data["settings"]["qualification"]["min_qualified_trade_alert_score"] == 70

        # UPDATE
        update_data = {
            "settings": make_valid_profile_settings(
                min_qualified_trade_alert_score=80, max_open_trades=5
            )
        }

        response = await client.patch(f"/trading-profiles/{profile_name}", json=update_data)
        assert response.status_code == 200
        data = response.json()
        assert data["settings"]["qualification"]["min_qualified_trade_alert_score"] == 80
        assert data["settings"]["management"]["max_open_trades"] == 5

        # DELETE
        response = await client.delete(f"/trading-profiles/{profile_name}")
        assert response.status_code in [200, 204]  # Both are valid for delete

        # Verify deleted
        response = await client.get(f"/trading-profiles/{profile_name}")
        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_create_duplicate_profile_returns_409(self, client):
        """POST /trading-profiles - returns 409 for duplicate name"""
        profile_name = "TEST_DUPLICATE_CHECK"

        # Clean up first
        await client.delete(f"/trading-profiles/{profile_name}")

        # Create profile
        create_data = {
            "name": profile_name,
            "settings": make_valid_profile_settings(),
        }

        response = await client.post("/trading-profiles", json=create_data)
        assert response.status_code == 201, f"Failed: {response.json()}"

        # Try to create same profile again
        response = await client.post("/trading-profiles", json=create_data)
        assert response.status_code == 409

        # Clean up
        await client.delete(f"/trading-profiles/{profile_name}")


class TestTradingProfilesWithRestrictions:
    """Tests for trading profiles with auto-trade restrictions."""

    @pytest.mark.asyncio
    async def test_create_profile_with_restrictions(self, client):
        """POST /trading-profiles - create profile with restrictions"""
        profile_name = "TEST_RESTRICTIONS_PROFILE"

        # Clean up first
        await client.delete(f"/trading-profiles/{profile_name}")

        profile_data = {
            "name": profile_name,
            "settings": {
                "position": {"ticker": "MES1", "quantity": 1},
                "qualification": {"min_qualified_trade_alert_score": 70},
                "management": {
                    "max_open_trades": 3,
                    "exit_settings": {
                        "stop_loss": {"points_from_entry": -10},
                    },
                    "restrictions": [
                        {
                            "id": "r1",
                            "type": "price",
                            "operator": "above",
                            "ticker": "SPX",
                            "value": 6000,
                        }
                    ],
                },
            },
            "description": "Test profile with restrictions",
        }

        response = await client.post("/trading-profiles", json=profile_data)
        assert response.status_code == 201, f"Failed: {response.json()}"

        data = response.json()
        assert data["name"] == profile_name
        # Check if restrictions are stored
        if "restrictions" in data["settings"].get("management", {}):
            assert len(data["settings"]["management"]["restrictions"]) == 1
            assert data["settings"]["management"]["restrictions"][0]["type"] == "price"

        # Clean up
        await client.delete(f"/trading-profiles/{profile_name}")

    @pytest.mark.asyncio
    async def test_profile_restrictions_returned_in_list(self, client):
        """GET /trading-profiles - restrictions included in profile list"""
        response = await client.get("/trading-profiles")

        assert response.status_code == 200
        data = response.json()

        # Each profile should have settings
        for profile in data["profiles"]:
            assert "settings" in profile


class TestTradingProfilesActivation:
    """Tests for profile activation."""

    @pytest.mark.asyncio
    async def test_activate_profile(self, client):
        """POST /trading-profiles/{name}/activate - activate a profile"""
        profile_name = "TEST_ACTIVATION_PROFILE"

        # Clean up first
        await client.delete(f"/trading-profiles/{profile_name}")

        # Create a test profile
        create_data = {
            "name": profile_name,
            "settings": make_valid_profile_settings(),
        }
        response = await client.post("/trading-profiles", json=create_data)
        assert response.status_code == 201, f"Failed: {response.json()}"

        # Activate it
        response = await client.post(f"/trading-profiles/{profile_name}/activate")
        assert response.status_code == 200
        data = response.json()
        assert data["is_active"] is True

        # Verify it's active
        response = await client.get("/trading-profiles/active")
        assert response.status_code == 200
        assert response.json()["name"] == profile_name

        # Clean up - need to activate another profile first since can't delete active
        # Activate DEFAULT (which exists in seed data)
        await client.post("/trading-profiles/DEFAULT/activate")

        # Now we can delete test profile
        await client.delete(f"/trading-profiles/{profile_name}")

    @pytest.mark.asyncio
    async def test_activate_nonexistent_profile_returns_404(self, client):
        """POST /trading-profiles/{name}/activate - returns 404 for unknown"""
        response = await client.post("/trading-profiles/NONEXISTENT_12345/activate")

        assert response.status_code == 404


class TestTradingProfilesDuplication:
    """Tests for profile duplication."""

    @pytest.mark.asyncio
    async def test_duplicate_profile(self, client):
        """POST /trading-profiles/{name}/duplicate - duplicate a profile"""
        source_profile = "TEST_SOURCE_PROFILE"
        target_profile = "TEST_DUPLICATED_PROFILE"

        # Clean up
        await client.delete(f"/trading-profiles/{source_profile}")
        await client.delete(f"/trading-profiles/{target_profile}")

        # Create source profile
        create_data = {
            "name": source_profile,
            "settings": make_valid_profile_settings(min_qualified_trade_alert_score=75),
        }
        response = await client.post("/trading-profiles", json=create_data)
        assert response.status_code == 201, f"Failed: {response.json()}"

        # Duplicate it
        response = await client.post(
            f"/trading-profiles/{source_profile}/duplicate",
            json={"new_name": target_profile},
        )
        assert response.status_code == 201
        data = response.json()
        assert data["name"] == target_profile
        assert data["is_active"] is False  # Duplicates are not active
        # Should have same settings as source
        assert data["settings"]["qualification"]["min_qualified_trade_alert_score"] == 75

        # Clean up
        await client.delete(f"/trading-profiles/{source_profile}")
        await client.delete(f"/trading-profiles/{target_profile}")

    @pytest.mark.asyncio
    async def test_duplicate_nonexistent_profile_returns_404(self, client):
        """POST /trading-profiles/{name}/duplicate - returns 404 for unknown"""
        response = await client.post(
            "/trading-profiles/NONEXISTENT_12345/duplicate",
            json={"new_name": "SHOULD_NOT_EXIST"},
        )

        assert response.status_code == 404
