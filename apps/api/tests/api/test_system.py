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
        """GET conditions/current - market conditions"""
        response = await client.get("conditions/current")

        assert response.status_code == 200
        response.json()
        # Returns conditions object or null


class TestOptionsAPI:
    """Tests for options endpoints."""

    @pytest.mark.asyncio
    async def test_get_option_quotes(self, client):
        """GET options/quotes - get cached option quotes"""
        response = await client.get(
            "options/quotes", params={"ticker": "SPX", "direction": "bullish"}
        )

        # Returns 200 with quotes, or 503 if no cached quotes available
        assert response.status_code in [200, 503]
        data = response.json()
        if response.status_code == 200:
            assert "ticker" in data
        else:
            assert data["error"] == "quote_error"
            assert data["code"] == "QUOTE_NOT_AVAILABLE"


class TestBacktestAPI:
    """Tests for backtest endpoints."""

    @pytest.mark.asyncio
    async def test_backtest_no_data(self, client):
        """POST backtest - no data for today (empty params defaults to today)"""
        response = await client.post("backtest", json={})

        # Returns 200 with result
        assert response.status_code == 200
        data = response.json()
        # Either error message (no data), message (no trades), or valid backtest result with alerts_found
        assert "error" in data or "message" in data or "alerts_found" in data

    @pytest.mark.asyncio
    async def test_backtest_available_dates(self, client):
        """GET backtest/available-dates - list dates with data"""
        response = await client.get("backtest/available-dates")

        assert response.status_code == 200
        data = response.json()
        assert "available_dates" in data
        assert isinstance(data["available_dates"], list)
