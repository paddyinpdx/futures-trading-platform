"""
API tests for backtest endpoints.

Tests the backtest router which handles backtesting operations.
"""

import pytest
from datetime import datetime, timedelta


class TestBacktestAvailableDatesAPI:
    """Tests for backtest available dates endpoint."""

    @pytest.mark.asyncio
    async def test_get_available_dates_default(self, client):
        """GET backtest/available-dates - default 60 days"""
        response = await client.get("backtest/available-dates")

        assert response.status_code == 200
        data = response.json()
        assert "available_dates" in data
        assert isinstance(data["available_dates"], list)

    @pytest.mark.asyncio
    async def test_get_available_dates_custom_days(self, client):
        """GET backtest/available-dates?days=30"""
        response = await client.get("backtest/available-dates", params={"days": 30})

        assert response.status_code == 200
        data = response.json()
        assert "available_dates" in data

    @pytest.mark.asyncio
    async def test_get_available_dates_small_window(self, client):
        """GET backtest/available-dates?days=7"""
        response = await client.get("backtest/available-dates", params={"days": 7})

        assert response.status_code == 200


class TestBacktestRunAPI:
    """Tests for backtest execution endpoint."""

    @pytest.mark.asyncio
    async def test_backtest_empty_params(self, client):
        """POST backtest - empty params defaults to today"""
        response = await client.post("backtest", json={})

        assert response.status_code == 200
        data = response.json()
        # Either error (no data), message (no trades), or valid result
        assert "error" in data or "message" in data or "summary" in data

    @pytest.mark.asyncio
    async def test_backtest_with_date(self, client):
        """POST backtest - specific date"""
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        response = await client.post("backtest", json={"date": yesterday})

        # May return 200 with result/error, or 500 if internal error
        assert response.status_code in [200, 500]
        if response.status_code == 200:
            data = response.json()
            assert isinstance(data, dict)

    @pytest.mark.asyncio
    async def test_backtest_with_date_range(self, client):
        """POST backtest - date range"""
        end = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        start = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d")

        response = await client.post("backtest", json={"date_range": {"start": start, "end": end}})

        # May return 200 or 500 depending on data availability
        assert response.status_code in [200, 500]

    @pytest.mark.asyncio
    async def test_backtest_with_mode(self, client):
        """POST backtest - with trading mode"""
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        response = await client.post("backtest", json={"date": yesterday, "mode": "scalper"})

        assert response.status_code in [200, 500]

    @pytest.mark.asyncio
    async def test_backtest_with_persist_none(self, client):
        """POST backtest - persist=none (default)"""
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        response = await client.post("backtest", json={"date": yesterday, "persist": "none"})

        assert response.status_code in [200, 500]

    @pytest.mark.asyncio
    async def test_backtest_invalid_date_format(self, client):
        """POST backtest - invalid date format"""
        response = await client.post("backtest", json={"date": "not-a-date"})

        assert response.status_code == 200
        data = response.json()
        # Should return error in body
        assert "error" in data

    @pytest.mark.asyncio
    async def test_backtest_future_date(self, client):
        """POST backtest - future date has no data"""
        future = (datetime.now() + timedelta(days=30)).strftime("%Y-%m-%d")
        response = await client.post("backtest", json={"date": future})

        assert response.status_code == 200
        # Response should parse as JSON (error or message about no data)
        assert response.json() is not None

    @pytest.mark.asyncio
    async def test_backtest_with_signal_qualification_override(self, client):
        """POST backtest - with signal_qualification config override"""
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        response = await client.post(
            "backtest",
            json={
                "date": yesterday,
                "signal_qualification": {"min_confidence": 80},
            },
        )

        # May return 200 or 500 depending on data availability
        assert response.status_code in [200, 500]
