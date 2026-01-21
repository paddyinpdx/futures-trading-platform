"""
API tests for system, status, and health endpoints.
"""

import pytest


class TestSystemAPI:
    """Tests for system status endpoints."""

    @pytest.mark.asyncio
    async def test_get_status(self, client):
        """GET /health - system status"""
        response = await client.get("/health")

        assert response.status_code == 200
        data = response.json()

        assert "status" in data
        assert data["status"] == "running"
        assert "tts_available" in data
        assert "database_connected" in data
        assert "trading_enabled" in data
        assert "connected_clients" in data


class TestAccountsAPI:
    """Tests for accounts endpoints."""

    @pytest.mark.asyncio
    async def test_get_accounts(self, client):
        """GET accounts - list trading accounts"""
        response = await client.get("accounts")

        assert response.status_code == 200
        data = response.json()

        assert "accounts" in data
        assert isinstance(data["accounts"], list)


class TestConditionsAPI:
    """Tests for conditions endpoints."""

    @pytest.mark.asyncio
    async def test_get_current_conditions(self, client):
        """GET conditions/current?ticker=SPX - market conditions"""
        response = await client.get("conditions/current", params={"ticker": "SPX"})

        assert response.status_code == 200
        response.json()
        # Returns conditions object or null


class TestBacktestAPI:
    """Tests for backtest endpoints."""

    @pytest.mark.asyncio
    async def test_backtest_requires_date(self, client):
        """POST backtest - empty params returns 422 (date required)"""
        response = await client.post("backtest", json={})

        # Returns 422 validation error
        assert response.status_code == 422
        data = response.json()
        assert "detail" in data
        # Should have error about missing date
        assert "errors" in data["detail"]

    @pytest.mark.asyncio
    async def test_backtest_available_dates(self, client):
        """GET backtest/available-dates - list dates with data"""
        response = await client.get("backtest/available-dates")

        assert response.status_code == 200
        data = response.json()
        assert "available_dates" in data
        assert isinstance(data["available_dates"], list)
