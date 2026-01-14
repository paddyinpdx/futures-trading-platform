"""
API tests for levels endpoints.

Tests the levels router which handles key levels queries
(static and dynamic price levels like PrevHigh, VWAP, etc).

IMPORTANT: These tests require seed data in the test database.
See tests/fixtures/seed_data.sql for the test data.
"""

from datetime import date, timedelta

import pytest


class TestLevelsAPI:
    """Tests for levels endpoints."""

    @pytest.mark.asyncio
    async def test_get_current_levels_default_ticker(self, client):
        """GET levels/current - default ticker (SPX)

        Validates structure against LevelItem schema.
        REQUIRES: Seed data with SPX levels.
        """
        response = await client.get("levels/current")

        assert response.status_code == 200
        data = response.json()

        # Should return wrapped response
        assert "items" in data
        assert "count" in data
        assert isinstance(data["items"], list)

        # MUST have levels - if this fails, seed data is missing
        assert len(data["items"]) > 0, (
            "No levels found for SPX. Test database must be seeded. "
            "Run: docker-compose -f docker-compose.test.yml down -v && "
            "docker-compose -f docker-compose.test.yml up -d"
        )

        # Validate structure against LevelItem schema
        level = data["items"][0]
        assert "name" in level, "LevelItem missing 'name'"
        assert "price" in level, "LevelItem missing 'price'"
        assert "source" in level, "LevelItem missing 'source'"
        assert "icons" in level, "LevelItem missing 'icons'"

    @pytest.mark.asyncio
    async def test_get_current_levels_with_ticker(self, client):
        """GET levels/current?ticker=SPX - explicit ticker parameter

        REQUIRES: Seed data with SPX levels.
        """
        response = await client.get("levels/current", params={"ticker": "SPX"})

        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        assert isinstance(data["items"], list)
        assert len(data["items"]) > 0, "No SPX levels in test database"

    @pytest.mark.asyncio
    async def test_get_current_levels_ticker_with_bang(self, client):
        """GET levels/current?ticker=SPX! - should normalize ticker

        REQUIRES: Seed data with SPX levels.
        """
        response = await client.get("levels/current", params={"ticker": "SPX!"})

        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        assert isinstance(data["items"], list)
        # SPX! normalizes to SPX, so should have same data
        assert len(data["items"]) > 0, "No SPX levels after ticker normalization"

    @pytest.mark.asyncio
    async def test_get_current_levels_unknown_ticker(self, client):
        """GET levels/current?ticker=UNKNOWN - should return empty list"""
        response = await client.get("levels/current", params={"ticker": "UNKNOWN"})

        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        assert isinstance(data["items"], list)
        # Unknown ticker SHOULD return empty - this is expected behavior
        assert len(data["items"]) == 0, "Unknown ticker should return empty list"

    @pytest.mark.asyncio
    async def test_get_levels_with_date_parameter(self, client):
        """GET levels/current?date=YYYY-MM-DD - should filter by date

        Uses a known date from seed data (2026-01-12).
        REQUIRES: Seed data with SPX levels for this date.
        """
        test_date = "2026-01-12"  # Known date in seed_data.sql
        response = await client.get("levels/current", params={"ticker": "SPX", "date": test_date})

        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        assert "count" in data
        assert isinstance(data["items"], list)

        # Levels should exist for this seeded date
        assert len(data["items"]) > 0, f"No SPX levels for {test_date} in test database"

        # Validate structure
        level = data["items"][0]
        assert "name" in level, "LevelItem missing 'name'"
        assert "price" in level, "LevelItem missing 'price'"
        assert "source" in level, "LevelItem missing 'source'"

    @pytest.mark.asyncio
    async def test_get_levels_with_future_date(self, client):
        """GET levels/current?date=future - should return empty list"""
        future_date = (date.today() + timedelta(days=30)).isoformat()
        response = await client.get("levels/current", params={"ticker": "SPX", "date": future_date})

        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        assert isinstance(data["items"], list)
        # Future date SHOULD have no levels - this is expected behavior
        assert len(data["items"]) == 0, "Future date should have no levels"

    @pytest.mark.asyncio
    async def test_get_levels_with_invalid_date_format(self, client):
        """GET levels/current?date=invalid - should return 422 validation error"""
        response = await client.get(
            "levels/current", params={"ticker": "SPX", "date": "not-a-date"}
        )

        # FastAPI should reject invalid date format
        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_get_levels_date_and_ticker_combined(self, client):
        """GET levels/current?ticker=SPX&date=YYYY-MM-DD - both params work together

        Uses a known date from seed data (2026-01-12).
        REQUIRES: Seed data with SPX levels for this date.
        """
        test_date = "2026-01-12"  # Known date in seed_data.sql
        response = await client.get("levels/current", params={"ticker": "SPX", "date": test_date})

        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        assert isinstance(data["items"], list)
        assert len(data["items"]) > 0, f"No SPX levels for {test_date}"
