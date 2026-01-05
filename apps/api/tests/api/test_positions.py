"""
API tests for positions endpoints.

Tests the positions router which handles open, closed,
and historical trading positions.
"""

from datetime import datetime, timedelta

import pytest


class TestPositionsAPI:
    """Tests for positions endpoints."""

    @pytest.mark.asyncio
    async def test_get_open_positions(self, client):
        """GET positions/open - get open positions with P&L"""
        response = await client.get("positions/open")

        # May succeed (200) or return 503 if no SPX price available in test env
        assert response.status_code in [200, 503]
        data = response.json()

        # May return error if no price available
        if response.status_code == 200 and "error" not in data:
            assert "positions" in data
            assert "current_price" in data
            assert "open_positions" in data
            assert "total_pnl_pct" in data
            assert "total_pnl_dollars" in data
            assert isinstance(data["positions"], list)
        else:
            # Error response is still valid
            assert "error" in data
            assert isinstance(data["error"], str)

    @pytest.mark.asyncio
    async def test_get_closed_positions(self, client):
        """GET positions/closed - get today's closed positions"""
        response = await client.get("positions/closed")

        assert response.status_code == 200
        data = response.json()

        assert "positions" in data
        assert "count" in data
        assert isinstance(data["positions"], list)

        # If there are closed positions, check structure
        if len(data["positions"]) > 0:
            pos = data["positions"][0]
            assert "id" in pos
            assert "opened_at" in pos
            assert "closed_at" in pos
            assert "option_type" in pos
            assert "strike" in pos
            assert "pnl_pct" in pos
            assert "pnl_dollars" in pos
            assert "exit_reason" in pos

    @pytest.mark.asyncio
    async def test_get_position_history_no_date(self, client):
        """GET positions/history - last 30 days (no date param)"""
        response = await client.get("positions/history")

        assert response.status_code == 200
        data = response.json()

        assert "positions" in data
        assert "count" in data
        assert isinstance(data["positions"], list)

    @pytest.mark.asyncio
    async def test_get_position_history_with_date(self, client):
        """GET positions/history?date=YYYY-MM-DD"""
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")

        response = await client.get("positions/history", params={"date": yesterday})

        assert response.status_code == 200
        data = response.json()

        assert "positions" in data
        assert "count" in data
        assert isinstance(data["positions"], list)

    @pytest.mark.asyncio
    async def test_get_position_history_invalid_date(self, client):
        """GET positions/history?date=invalid - returns 400 with structured error"""
        response = await client.get("positions/history", params={"date": "not-a-date"})

        assert response.status_code == 400
        data = response.json()
        assert data["error"] == "validation_error"
        assert data["code"] == "INVALID_DATE_FORMAT"
        assert "date" in data["details"]["field"]

    @pytest.mark.asyncio
    async def test_get_positions_summary(self, client):
        """GET positions/summary - dashboard stats"""
        response = await client.get("positions/summary")

        # May succeed (200) or return 503 if no SPX price available in test env
        assert response.status_code in [200, 503]
        data = response.json()

        # May return error if no price available
        if response.status_code == 200 and "error" not in data:
            assert "open_count" in data
            assert "closed_count" in data
            assert "breakeven_count" in data
            assert "total_pnl_dollars" in data
