"""
API tests for trading profiles endpoints.

Tests the trading profiles router which handles profile CRUD operations.
Note: These tests run against the live API and create/modify test data.
"""

import pytest


def make_valid_profile_settings(
    max_open_contracts_rth: int = 3,
    ticker: str = "MES",
    quantity: int = 1,
) -> dict:
    """Create valid profile settings with all required fields."""
    return {
        "position": {"ticker": ticker, "quantity": quantity},
        "qualification": {},
        "management": {
            "max_open_contracts_rth": max_open_contracts_rth,
            "exit_settings": {
                "stop_loss": {"initial": 10.0},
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
            "settings": make_valid_profile_settings(max_open_contracts_rth=3),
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
        # UPDATE
        update_data = {"settings": make_valid_profile_settings(max_open_contracts_rth=5)}

        response = await client.patch(f"/trading-profiles/{profile_name}", json=update_data)
        assert response.status_code == 200
        data = response.json()
        assert data["settings"]["management"]["max_open_contracts_rth"] == 5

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

    @pytest.mark.asyncio
    async def test_trend_filter_gate_round_trips(self, client):
        """gates.trend_filter survives create → read → patch → read intact.

        The HTF trend filter gate is read by the qualifier + alert subscriber,
        so its config must serialize/deserialize through the profile API cleanly
        (not silently dropped by TradeGatesSettings extra=ignore).
        """
        profile_name = "TEST_TREND_FILTER"
        await client.delete(f"/trading-profiles/{profile_name}")

        settings = make_valid_profile_settings()
        settings["qualification"]["gates"] = {
            "trend_filter": {
                "enabled": True,
                "timeframe": "1h",
                "ma_period": 250,
                "ma_type": "ema",
                "chop_band": 0.0,
            }
        }
        create_data = {"name": profile_name, "settings": settings}

        response = await client.post("/trading-profiles", json=create_data)
        assert response.status_code == 201, f"Failed: {response.json()}"

        # READ back — gate persisted with the exact values
        response = await client.get(f"/trading-profiles/{profile_name}")
        assert response.status_code == 200
        gate = response.json()["settings"]["qualification"]["gates"]["trend_filter"]
        assert gate == {
            "enabled": True,
            "timeframe": "1h",
            "ma_period": 250,
            "ma_type": "ema",
            "chop_band": 0.0,
            "signal": "price",
            "slope_lookback": 1,
        }

        # PATCH — flip params and confirm the new values round-trip
        settings["qualification"]["gates"]["trend_filter"].update(
            {"ma_period": 100, "ma_type": "sma", "chop_band": 15.0}
        )
        response = await client.patch(
            f"/trading-profiles/{profile_name}", json={"settings": settings}
        )
        assert response.status_code == 200

        response = await client.get(f"/trading-profiles/{profile_name}")
        gate = response.json()["settings"]["qualification"]["gates"]["trend_filter"]
        assert gate["ma_period"] == 100
        assert gate["ma_type"] == "sma"
        assert gate["chop_band"] == 15.0
        assert gate["enabled"] is True

        await client.delete(f"/trading-profiles/{profile_name}")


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


class TestTPPreview:
    """Tests for the TP preview endpoint."""

    @pytest.fixture
    def tp_profile_name(self):
        return "TEST_TP_PREVIEW"

    def _make_tp_profile_settings(self, kl_enabled: bool = True) -> dict:
        """Profile settings with KL TP configured on FVGREV's per-source exits.

        The tp-preview endpoint reflects FVGREV's exits, which live under
        qualification.alert_types.fvgrev.exit_settings now.
        """
        return {
            "position": {"ticker": "MES", "quantity": 10},
            "qualification": {
                "alert_types": {
                    "fvgrev": {
                        "enabled": True,
                        "exit_settings": {
                            "stop_loss": {"initial": 10.0},
                            "take_profit": {
                                "min_level_distance_points": 5.0,
                                "key_level": {
                                    "enabled": kl_enabled,
                                    "max_targets": 3,
                                    "distribution": [30, 60, 10],
                                    "min_target_spacing": 15.0,
                                },
                                "remainder": {
                                    "enabled": True,
                                    "points": 40.0,
                                },
                            },
                        },
                    }
                }
            },
            "management": {"max_open_contracts_rth": 3},
        }

    @pytest.mark.asyncio
    async def test_preview_nonexistent_profile_returns_404(self, client):
        """GET /trading-profiles/{name}/tp-preview - returns 404 for unknown profile"""
        response = await client.get(
            "/trading-profiles/NONEXISTENT_12345/tp-preview",  # pragma: allowlist secret
            params={"direction": "long", "entry_price": 6000.0},
        )
        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_preview_missing_params_returns_422(self, client, tp_profile_name):
        """GET /trading-profiles/{name}/tp-preview - requires direction and entry_price"""
        # Create profile first
        await client.delete(f"/trading-profiles/{tp_profile_name}")
        await client.post(
            "/trading-profiles",
            json={
                "name": tp_profile_name,
                "settings": self._make_tp_profile_settings(),
            },
        )

        # Missing direction
        response = await client.get(
            f"/trading-profiles/{tp_profile_name}/tp-preview",
            params={"entry_price": 6000.0},
        )
        assert response.status_code == 422

        # Missing entry_price
        response = await client.get(
            f"/trading-profiles/{tp_profile_name}/tp-preview",
            params={"direction": "long"},
        )
        assert response.status_code == 422

        # Invalid direction
        response = await client.get(
            f"/trading-profiles/{tp_profile_name}/tp-preview",
            params={"direction": "sideways", "entry_price": 6000.0},
        )
        assert response.status_code == 422

        await client.delete(f"/trading-profiles/{tp_profile_name}")

    @pytest.mark.asyncio
    async def test_preview_kl_disabled_returns_empty(self, client, tp_profile_name):
        """Preview returns empty targets when KL TP is disabled."""
        await client.delete(f"/trading-profiles/{tp_profile_name}")
        await client.post(
            "/trading-profiles",
            json={
                "name": tp_profile_name,
                "settings": self._make_tp_profile_settings(kl_enabled=False),
            },
        )

        response = await client.get(
            f"/trading-profiles/{tp_profile_name}/tp-preview",
            params={"direction": "long", "entry_price": 6000.0},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["targets"] == []
        assert data["ticker"] == "MES"
        assert data["direction"] == "long"
        assert data["entry_price"] == 6000.0
        assert data["initial_quantity"] == 10

        await client.delete(f"/trading-profiles/{tp_profile_name}")

    @pytest.mark.asyncio
    async def test_preview_returns_response_shape(self, client, tp_profile_name):
        """Preview returns correct response structure with all fields."""
        await client.delete(f"/trading-profiles/{tp_profile_name}")
        await client.post(
            "/trading-profiles",
            json={
                "name": tp_profile_name,
                "settings": self._make_tp_profile_settings(),
            },
        )

        # Seed data has MES rvw_d at 7015.06 — entry below it makes it a long target
        response = await client.get(
            f"/trading-profiles/{tp_profile_name}/tp-preview",
            params={"direction": "long", "entry_price": 6990.0},
        )
        assert response.status_code == 200
        data = response.json()

        # Verify response shape
        assert "targets" in data
        assert "remainder" in data
        assert "entry_price" in data
        assert "direction" in data
        assert "ticker" in data
        assert "distribution" in data
        assert "initial_quantity" in data

        assert data["entry_price"] == 6990.0
        assert data["direction"] == "long"
        assert data["ticker"] == "MES"
        assert data["distribution"] == [30, 60, 10]
        assert data["initial_quantity"] == 10

        # If targets were resolved, verify each target's structure
        for target in data["targets"]:
            assert "level_name" in target
            assert "level_price" in target
            assert "target_price" in target
            assert "target_points" in target
            assert "tier" in target
            assert "quantity" in target
            assert target["target_points"] > 0
            assert target["quantity"] > 0

        await client.delete(f"/trading-profiles/{tp_profile_name}")

    @pytest.mark.asyncio
    async def test_preview_remainder_included(self, client, tp_profile_name):
        """Preview includes remainder when enabled in profile."""
        await client.delete(f"/trading-profiles/{tp_profile_name}")
        await client.post(
            "/trading-profiles",
            json={
                "name": tp_profile_name,
                "settings": self._make_tp_profile_settings(),
            },
        )

        response = await client.get(
            f"/trading-profiles/{tp_profile_name}/tp-preview",
            params={"direction": "long", "entry_price": 6990.0},
        )
        assert response.status_code == 200
        data = response.json()

        # Remainder should be present since it's enabled in the profile
        assert data["remainder"] is not None
        assert data["remainder"]["level"] == "remainder"
        assert data["remainder"]["quantity"] == 0
        assert data["remainder"]["points"] > 0

        await client.delete(f"/trading-profiles/{tp_profile_name}")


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
            "settings": make_valid_profile_settings(),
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
        # Should have same settings as source (Pydantic fills defaults)
        assert "qualification" in data["settings"]
        assert "alert_types" in data["settings"]["qualification"]
        # Gates should have default structure (all disabled)
        gates = data["settings"]["qualification"].get("gates", {})
        assert gates, "Duplicated profile should include default gate settings"
        assert "bb_pctb_trend" in gates
        assert gates["bb_pctb_trend"]["enabled"] is False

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
