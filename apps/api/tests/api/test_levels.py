"""
API tests for levels endpoints.

Tests the levels router which handles key levels queries
(static and dynamic price levels like PrevHigh, VWAP, etc).
"""

from datetime import date, timedelta

import pytest


class TestLevelsAPI:
    """Tests for levels endpoints."""

    @pytest.mark.asyncio
    async def test_get_current_levels_default_ticker(self, client):
        """GET levels/current - default ticker (SPX)"""
        response = await client.get("levels/current")

        assert response.status_code == 200
        data = response.json()

        # Should return wrapped response
        assert "items" in data
        assert "count" in data
        assert isinstance(data["items"], list)

        # If there are levels, check structure
        if len(data["items"]) > 0:
            level = data["items"][0]
            assert "name" in level
            assert "price" in level
            assert "source" in level
            assert "icons" in level

    @pytest.mark.asyncio
    async def test_get_current_levels_with_ticker(self, client):
        """GET levels/current?ticker=SPX"""
        response = await client.get("levels/current", params={"ticker": "SPX"})

        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        assert isinstance(data["items"], list)

    @pytest.mark.asyncio
    async def test_get_current_levels_ticker_with_bang(self, client):
        """GET levels/current?ticker=SPX! - should normalize ticker"""
        response = await client.get("levels/current", params={"ticker": "SPX!"})

        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        assert isinstance(data["items"], list)

    @pytest.mark.asyncio
    async def test_get_current_levels_unknown_ticker(self, client):
        """GET levels/current?ticker=UNKNOWN - should return empty list"""
        response = await client.get("levels/current", params={"ticker": "UNKNOWN"})

        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        assert isinstance(data["items"], list)
        # Unknown ticker should return empty or minimal data

    @pytest.mark.asyncio
    async def test_get_levels_with_date_parameter(self, client):
        """GET levels/current?date=YYYY-MM-DD - should filter by date"""
        # Use a known historical date that should have data in test DB
        test_date = "2025-01-09"
        response = await client.get("levels/current", params={"ticker": "SPX", "date": test_date})

        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        assert "count" in data
        assert isinstance(data["items"], list)

        # If levels exist for this date, verify structure
        if len(data["items"]) > 0:
            level = data["items"][0]
            assert "name" in level
            assert "price" in level
            assert "source" in level

    @pytest.mark.asyncio
    async def test_get_levels_with_future_date(self, client):
        """GET levels/current?date=future - should return empty list"""
        future_date = (date.today() + timedelta(days=30)).isoformat()
        response = await client.get("levels/current", params={"ticker": "SPX", "date": future_date})

        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        assert isinstance(data["items"], list)
        # Future date should have no levels
        assert len(data["items"]) == 0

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
        """GET levels/current?ticker=SPX&date=YYYY-MM-DD - both params work together"""
        test_date = date.today().isoformat()
        response = await client.get("levels/current", params={"ticker": "SPX", "date": test_date})

        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        assert isinstance(data["items"], list)
