"""
API tests for zones endpoints.

Tests the zones router which handles FVG (Fair Value Gap) zones queries.

IMPORTANT: These tests require seed data in the test database.
The seed data includes synthetic SPX zones since production only has MES1 zones.
See tests/fixtures/seed_data.sql for the test data.
"""

from datetime import datetime, timedelta

import pytest


class TestZonesAPI:
    """Tests for zones endpoints."""

    @pytest.mark.asyncio
    async def test_get_current_zones_with_required_ticker(self, client):
        """GET zones/current?ticker=SPX - ticker is required

        Validates structure against ZoneItem schema.
        REQUIRES: Seed data with SPX zones.
        """
        response = await client.get("zones/current", params={"ticker": "SPX"})

        assert response.status_code == 200
        data = response.json()

        # Should return wrapped response
        assert "items" in data
        assert "count" in data
        assert isinstance(data["items"], list)

        # MUST have zones - if this fails, seed data is missing
        assert len(data["items"]) > 0, (
            "No zones found for SPX. Test database must be seeded with zones. "
            "Run: docker-compose -f docker-compose.test.yml down -v && "
            "docker-compose -f docker-compose.test.yml up -d"
        )

        # Validate structure against ZoneItem schema
        zone = data["items"][0]
        assert "zone_type" in zone, "ZoneItem missing 'zone_type'"
        assert "direction" in zone, "ZoneItem missing 'direction'"
        assert "top" in zone, "ZoneItem missing 'top'"
        assert "bottom" in zone, "ZoneItem missing 'bottom'"
        assert "timestamp" in zone, "ZoneItem missing 'timestamp'"
        assert "source" in zone, "ZoneItem missing 'source'"

    @pytest.mark.asyncio
    async def test_get_current_zones_with_ticker(self, client):
        """GET zones/current?ticker=SPX - explicit ticker parameter

        REQUIRES: Seed data with SPX zones.
        """
        response = await client.get("zones/current", params={"ticker": "SPX"})

        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        assert isinstance(data["items"], list)
        assert len(data["items"]) > 0, "No SPX zones in test database"

    @pytest.mark.asyncio
    async def test_get_current_zones_with_date_range(self, client):
        """GET zones/current with date filters

        REQUIRES: Seed data with zones within the date range.
        """
        today = datetime.now().strftime("%Y-%m-%d")
        week_ago = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d")

        response = await client.get(
            "zones/current", params={"ticker": "SPX", "start_date": week_ago, "end_date": today}
        )

        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        assert isinstance(data["items"], list)
        # Date range filter may legitimately return empty if zones are older
        # so we don't require data here

    @pytest.mark.asyncio
    async def test_get_current_zones_invalid_date(self, client):
        """GET zones/current with invalid date format - should return 400"""
        response = await client.get(
            "zones/current", params={"ticker": "SPX", "start_date": "invalid-date"}
        )

        assert response.status_code == 400
        data = response.json()
        assert data["error"] == "validation_error"
        assert data["code"] == "INVALID_DATE_FORMAT"
        assert data["details"]["field"] == "start_date"
