"""
API tests for zones endpoints.

Tests the zones router which handles FVG (Fair Value Gap) zones queries.
"""

from datetime import datetime, timedelta

import pytest


class TestZonesAPI:
    """Tests for zones endpoints."""

    @pytest.mark.asyncio
    async def test_get_current_zones_default(self, client):
        """GET zones/current - default parameters"""
        response = await client.get("zones/current")

        assert response.status_code == 200
        data = response.json()

        # Should return wrapped response
        assert "items" in data
        assert "count" in data
        assert isinstance(data["items"], list)

        # If there are zones, check structure
        if len(data["items"]) > 0:
            zone = data["items"][0]
            assert "zone_type" in zone
            assert "top" in zone
            assert "bottom" in zone
            assert "created_at" in zone

    @pytest.mark.asyncio
    async def test_get_current_zones_with_ticker(self, client):
        """GET zones/current?ticker=SPX"""
        response = await client.get("zones/current", params={"ticker": "SPX"})

        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        assert isinstance(data["items"], list)

    @pytest.mark.asyncio
    async def test_get_current_zones_with_date_range(self, client):
        """GET zones/current with date filters"""
        today = datetime.now().strftime("%Y-%m-%d")
        week_ago = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d")

        response = await client.get(
            "zones/current", params={"start_date": week_ago, "end_date": today}
        )

        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        assert isinstance(data["items"], list)

    @pytest.mark.asyncio
    async def test_get_current_zones_invalid_date(self, client):
        """GET zones/current with invalid date format"""
        response = await client.get("zones/current", params={"start_date": "invalid-date"})

        # Returns 400 with structured validation error
        assert response.status_code == 400
        data = response.json()
        assert data["error"] == "validation_error"
        assert data["code"] == "INVALID_DATE_FORMAT"
        assert data["details"]["field"] == "start_date"
