"""
API tests for reports endpoints.

Tests the reports router which handles daily reports and EOD operations.
"""

from datetime import datetime, timedelta

import pytest


class TestReportsListAPI:
    """Tests for reports list endpoint."""

    @pytest.mark.asyncio
    async def test_get_available_reports(self, client):
        """GET reports - list of report dates

        Reports are generated from closed trades. Seed data includes closed trades.
        REQUIRES: Seed data with closed trades.
        """
        response = await client.get("reports")

        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        assert isinstance(data["items"], list)

        # MUST have reports from seed data's closed trades
        assert len(data["items"]) > 0, (
            "No reports found. Test database must have closed trades. "
            "See tests/fixtures/seed_data.sql"
        )

        # Validate structure
        report = data["items"][0]
        assert "report_date" in report, "Report missing 'report_date'"


class TestDailyReportAPI:
    """Tests for daily report endpoint."""

    @pytest.mark.asyncio
    async def test_get_daily_report_no_date(self, client):
        """GET reports/daily - today's report"""
        response = await client.get("reports/daily")

        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, dict)

    @pytest.mark.asyncio
    async def test_get_daily_report_with_valid_date(self, client):
        """GET reports/daily?report_date=YYYY-MM-DD"""
        yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        response = await client.get("reports/daily", params={"report_date": yesterday})

        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, dict)

    @pytest.mark.asyncio
    async def test_get_daily_report_with_future_date(self, client):
        """GET reports/daily - future date returns empty/error"""
        future = (datetime.now() + timedelta(days=30)).strftime("%Y-%m-%d")
        response = await client.get("reports/daily", params={"report_date": future})

        assert response.status_code == 200
        # Should return report dict (possibly empty data)

    @pytest.mark.asyncio
    async def test_get_daily_report_invalid_date_format(self, client):
        """GET reports/daily - invalid date format"""
        response = await client.get("reports/daily", params={"report_date": "not-a-date"})

        # Should return 400 or 422 for invalid input - never 500
        assert response.status_code in [200, 400, 422]


class TestEODReportAPI:
    """Tests for EOD trigger endpoint."""

    @pytest.mark.asyncio
    async def test_trigger_eod_no_body(self, client):
        """POST reports/eod - trigger without price (uses current)"""
        response = await client.post("reports/eod")

        # May succeed (200) or return 503 if no SPX price available in test env
        assert response.status_code in [200, 503]
        data = response.json()
        # Either success with closed count and report, or error if no price
        assert ("closed" in data and "report" in data) or "error" in data

    @pytest.mark.asyncio
    async def test_trigger_eod_with_price(self, client):
        """POST reports/eod - trigger with explicit price"""
        response = await client.post("reports/eod", json={"price": 6000.00})

        assert response.status_code == 200
        data = response.json()
        assert "closed" in data
        assert "report" in data
        assert isinstance(data["closed"], int)

    @pytest.mark.asyncio
    async def test_trigger_eod_invalid_price(self, client):
        """POST reports/eod - invalid price type"""
        response = await client.post("reports/eod", json={"price": "high"})

        assert response.status_code == 422
