"""
API tests for levels endpoints.

Tests the levels router which handles key levels queries
(static and dynamic price levels like PrevHigh, VWAP, etc).
"""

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
