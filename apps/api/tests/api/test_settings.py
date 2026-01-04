"""
API tests for settings endpoints.

Tests the settings router which handles runtime configuration.
"""

import pytest


class TestSettingsAPI:
    """Tests for settings endpoints."""

    @pytest.mark.asyncio
    async def test_get_require_approval(self, client):
        """GET settings/require-approval - get current state"""
        response = await client.get("settings/require-approval")

        assert response.status_code == 200
        data = response.json()
        assert "require_approval" in data
        assert isinstance(data["require_approval"], bool)

    @pytest.mark.asyncio
    async def test_set_require_approval_true(self, client):
        """PATCH settings/require-approval - enable approval"""
        response = await client.patch("settings/require-approval", json={"enabled": True})

        assert response.status_code == 200
        data = response.json()
        assert data["require_approval"] is True

    @pytest.mark.asyncio
    async def test_set_require_approval_false(self, client):
        """PATCH settings/require-approval - disable approval"""
        response = await client.patch("settings/require-approval", json={"enabled": False})

        assert response.status_code == 200
        data = response.json()
        assert data["require_approval"] is False

    @pytest.mark.asyncio
    async def test_set_require_approval_missing_field_uses_default(self, client):
        """PATCH settings/require-approval - missing enabled uses default (False)"""
        response = await client.patch("settings/require-approval", json={})

        assert response.status_code == 200
        data = response.json()
        # Default is False
        assert data["require_approval"] is False

    @pytest.mark.asyncio
    async def test_set_require_approval_invalid_type(self, client):
        """PATCH settings/require-approval - invalid type coerced or rejected"""
        response = await client.patch("settings/require-approval", json={"enabled": "yes"})

        # Pydantic may coerce "yes" to True or reject it
        assert response.status_code in [200, 422]

    @pytest.mark.asyncio
    async def test_toggle_require_approval(self, client):
        """PATCH settings/require-approval - toggle and verify state persists"""
        # Get initial state
        response = await client.get("settings/require-approval")
        initial_state = response.json()["require_approval"]

        # Toggle to opposite
        new_state = not initial_state
        response = await client.patch("settings/require-approval", json={"enabled": new_state})
        assert response.status_code == 200
        assert response.json()["require_approval"] == new_state

        # Verify state persists on GET
        response = await client.get("settings/require-approval")
        assert response.json()["require_approval"] == new_state

        # Restore original state
        await client.patch("settings/require-approval", json={"enabled": initial_state})
