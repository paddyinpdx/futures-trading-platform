"""
API tests for backtest endpoints.

Tests the backtest router which handles backtesting operations.
"""

from datetime import datetime, timedelta

import pytest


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
        # Either error (no data), message (no trades), or valid result with alerts_found
        assert "error" in data or "message" in data or "alerts_found" in data

    @pytest.mark.asyncio
    async def test_backtest_with_date(self, client):
        """POST backtest - specific date"""
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        response = await client.post("backtest", json={"date": yesterday})

        # Should return 200 with result or error in body
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, dict)

    @pytest.mark.asyncio
    async def test_backtest_with_date_range(self, client):
        """POST backtest - date range"""
        end = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        start = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d")

        response = await client.post("backtest", json={"date_range": {"start": start, "end": end}})

        # Should return 200 with result or error in body
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_backtest_with_mode(self, client):
        """POST backtest - with trading mode"""
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        response = await client.post("backtest", json={"date": yesterday, "mode": "scalper"})

        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_backtest_with_persist_none(self, client):
        """POST backtest - persist=none (default)"""
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        response = await client.post("backtest", json={"date": yesterday, "persist": "none"})

        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_backtest_invalid_date_format(self, client):
        """POST backtest - invalid date format"""
        response = await client.post("backtest", json={"date": "not-a-date"})

        # Now returns 422 for Pydantic validation error
        assert response.status_code == 422
        data = response.json()
        assert "detail" in data

    @pytest.mark.asyncio
    async def test_backtest_future_date(self, client):
        """POST backtest - future date has no data"""
        future = (datetime.now() + timedelta(days=30)).strftime("%Y-%m-%d")
        response = await client.post("backtest", json={"date": future})

        assert response.status_code == 200
        # Response should parse as JSON (error or message about no data)
        assert response.json() is not None

    @pytest.mark.asyncio
    async def test_backtest_with_trade_alert_qualification_override(self, client):
        """POST backtest - with trade_alert_qualification config override"""
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        response = await client.post(
            "backtest",
            json={
                "date": yesterday,
                "trade_alert_qualification": {"min_confidence": 80},
            },
        )

        # Should return 200 with result or error in body
        assert response.status_code == 200


class TestBacktestPreflightAPI:
    """Tests for backtest preflight data check endpoint."""

    @pytest.mark.asyncio
    async def test_preflight_returns_structure(self, client):
        """GET backtest/preflight - returns expected structure"""
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        response = await client.get("backtest/preflight", params={"date": yesterday})

        assert response.status_code == 200
        data = response.json()

        # Check top-level structure
        assert data["date"] == yesterday
        assert "ticker" in data
        assert "trade_alerts" in data
        assert "market_conditions" in data
        assert "levels" in data
        assert "zones" in data

        # Check nested structure
        assert "total" in data["trade_alerts"]
        assert "by_type" in data["trade_alerts"]
        assert isinstance(data["trade_alerts"]["by_type"], dict)

    @pytest.mark.asyncio
    async def test_preflight_with_ticker_filter(self, client):
        """GET backtest/preflight - with ticker filter"""
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        response = await client.get(
            "backtest/preflight", params={"date": yesterday, "ticker": "SPX"}
        )

        assert response.status_code == 200
        data = response.json()
        assert data["ticker"] == "SPX"

    @pytest.mark.asyncio
    async def test_preflight_invalid_date(self, client):
        """GET backtest/preflight - invalid date format"""
        response = await client.get("backtest/preflight", params={"date": "bad-date"})

        assert response.status_code == 400
        data = response.json()
        assert "error" in data

    @pytest.mark.asyncio
    async def test_preflight_all_categories_have_by_type(self, client):
        """GET backtest/preflight - all categories have by_type breakdown"""
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        response = await client.get("backtest/preflight", params={"date": yesterday})

        assert response.status_code == 200
        data = response.json()

        # All categories should have total and by_type
        for category in ["trade_alerts", "market_conditions", "levels", "zones"]:
            assert "total" in data[category], f"{category} missing 'total'"
            assert "by_type" in data[category], f"{category} missing 'by_type'"
            assert isinstance(data[category]["by_type"], dict)

    @pytest.mark.asyncio
    async def test_preflight_with_end_date(self, client):
        """GET backtest/preflight - with end_date for range check"""
        end = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        start = (datetime.now() - timedelta(days=3)).strftime("%Y-%m-%d")

        response = await client.get("backtest/preflight", params={"date": start, "end_date": end})

        assert response.status_code == 200
        data = response.json()

        # Should have start date data
        assert data["date"] == start
        assert "trade_alerts" in data

        # Should have end_date and end_date_data
        assert data["end_date"] == end
        assert "end_date_data" in data

        # end_date_data should have same structure
        if data["end_date_data"]:
            for category in ["trade_alerts", "market_conditions", "levels", "zones"]:
                assert "total" in data["end_date_data"][category]
                assert "by_type" in data["end_date_data"][category]
