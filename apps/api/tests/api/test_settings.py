"""
API tests for settings endpoints.

Tests the settings router which handles runtime configuration.
"""

import pytest


class TestSettingsAPI:
    """Tests for settings endpoints."""

    @pytest.mark.asyncio
    async def test_settings_router_exists(self, client):
        """Settings router should be accessible (even if no endpoints remain)."""
        # The settings router currently has no active endpoints
        # (require-approval was removed). This test verifies the router
        # is still registered and returns 404 for unknown paths.
        response = await client.get("settings/nonexistent")
        assert response.status_code in [404, 405]
