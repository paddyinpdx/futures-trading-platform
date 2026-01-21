"""
API tests for gaps endpoints.

Tests the gaps router which handles gap (Open and Gap) queries.
"""

from datetime import datetime, timedelta

import pytest


class TestGapsAPI:
    """Tests for gaps endpoints."""

    @pytest.mark.asyncio
    async def test_get_current_gap_with_required_ticker(self, client):
        """GET gaps/current?ticker=SPX - ticker is required"""
        response = await client.get("gaps/current", params={"ticker": "SPX"})

        assert response.status_code == 200
        data = response.json()

        # Should return either null or a gap object
        if data is not None:
            assert "id" in data
            assert "ticker" in data
            assert "distance" in data
            assert "direction" in data
            assert "fill_price" in data

    @pytest.mark.asyncio
    async def test_get_current_gap_with_ticker(self, client):
        """GET gaps/current?ticker=SPX"""
        response = await client.get("gaps/current", params={"ticker": "SPX"})

        assert response.status_code == 200
        # Returns null or gap object

    @pytest.mark.asyncio
    async def test_get_today_gap(self, client):
        """GET gaps/today?ticker=SPX - today's gap"""
        response = await client.get("gaps/today", params={"ticker": "SPX"})

        assert response.status_code == 200
        data = response.json()

        # Should return either null or a gap object
        if data is not None:
            assert "id" in data
            assert "ticker" in data
            assert "distance" in data
            assert "direction" in data

    @pytest.mark.asyncio
    async def test_get_today_gap_with_ticker(self, client):
        """GET gaps/today?ticker=SPX"""
        response = await client.get("gaps/today", params={"ticker": "SPX"})

        assert response.status_code == 200
        # Returns null or gap object

    @pytest.mark.asyncio
    async def test_get_gap_history_with_required_ticker(self, client):
        """GET gaps/history?ticker=SPX - ticker is required"""
        response = await client.get("gaps/history", params={"ticker": "SPX"})

        assert response.status_code == 200
        data = response.json()

        # Should return wrapped response
        assert "items" in data
        assert isinstance(data["items"], list)

    @pytest.mark.asyncio
    async def test_get_gap_history_with_limit(self, client):
        """GET gaps/history?ticker=SPX&limit=5"""
        response = await client.get("gaps/history", params={"ticker": "SPX", "limit": 5})

        assert response.status_code == 200
        data = response.json()

        assert "items" in data
        assert isinstance(data["items"], list)
        assert len(data["items"]) <= 5

    @pytest.mark.asyncio
    async def test_get_gap_history_with_date_range(self, client):
        """GET gaps/history with date filters"""
        today = datetime.now().strftime("%Y-%m-%d")
        month_ago = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d")

        response = await client.get(
            "gaps/history",
            params={"ticker": "SPX", "start_date": month_ago, "end_date": today, "limit": 10},
        )

        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        assert isinstance(data["items"], list)
