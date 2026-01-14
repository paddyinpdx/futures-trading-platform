"""
API tests for alerts and signals endpoints.

Tests the alerts router which handles alert queries,
indicator versions, and skipped signals.

IMPORTANT: These tests require seed data in the test database.
See tests/fixtures/seed_data.sql for the test data.
"""

from datetime import datetime, timedelta

import pytest


class TestAlertsAPI:
    """Tests for alerts endpoints."""

    @pytest.mark.asyncio
    async def test_get_alerts_default(self, client):
        """GET alerts - default parameters (trade alerts)

        Validates structure against TradeAlertItem schema.
        REQUIRES: Seed data with trade alerts.
        """
        response = await client.get("alerts")

        assert response.status_code == 200
        data = response.json()

        # Should return wrapped response
        assert "items" in data
        assert "count" in data
        assert isinstance(data["items"], list)

        # MUST have alerts - if this fails, seed data is missing
        assert len(data["items"]) > 0, (
            "No alerts found. Test database must be seeded. "
            "Run: docker-compose -f docker-compose.test.yml down -v && "
            "docker-compose -f docker-compose.test.yml up -d"
        )

        # Validate structure
        alert = data["items"][0]
        assert "id" in alert, "Alert missing 'id'"
        assert "timestamp" in alert, "Alert missing 'timestamp'"
        assert "ticker" in alert, "Alert missing 'ticker'"
        assert "source" in alert, "Alert missing 'source'"
        assert "alert_type" in alert, "Alert missing 'alert_type'"

    @pytest.mark.asyncio
    async def test_get_alerts_trade_type(self, client):
        """GET alerts?alert_type=trade"""
        response = await client.get("alerts", params={"alert_type": "trade"})

        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        assert isinstance(data["items"], list)

        # All alerts should be trade type
        for alert in data["items"]:
            assert alert.get("alert_type") == "trade"

    @pytest.mark.asyncio
    async def test_get_alerts_level_type(self, client):
        """GET alerts?alert_type=level"""
        response = await client.get("alerts", params={"alert_type": "level"})

        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        assert isinstance(data["items"], list)

        # All alerts should be level type
        for alert in data["items"]:
            assert alert.get("alert_type") == "level"

    @pytest.mark.asyncio
    async def test_get_alerts_with_pagination(self, client):
        """GET alerts with limit and offset"""
        response = await client.get("alerts", params={"limit": 5, "offset": 0})

        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        assert isinstance(data["items"], list)
        assert len(data["items"]) <= 5

    @pytest.mark.asyncio
    async def test_get_alerts_with_date_range(self, client):
        """GET alerts with date filters"""
        today = datetime.now().strftime("%Y-%m-%d")
        week_ago = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d")

        response = await client.get(
            "alerts", params={"start_date": week_ago, "end_date": today, "limit": 10}
        )

        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        assert isinstance(data["items"], list)

    @pytest.mark.asyncio
    async def test_get_indicator_versions(self, client):
        """GET alerts/indicator-versions

        REQUIRES: Seed data with alerts from various indicator sources.
        """
        response = await client.get("alerts/indicator-versions")

        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        assert isinstance(data["items"], list)

        # MUST have indicator versions if we have alerts
        assert len(data["items"]) > 0, "No indicator versions found - seed data missing alerts"

        # Validate structure
        version = data["items"][0]
        assert "source" in version, "Version missing 'source'"
        assert "count" in version, "Version missing 'count'"

    @pytest.mark.asyncio
    async def test_get_indicator_versions_with_source(self, client):
        """GET alerts/indicator-versions?source=REV"""
        response = await client.get("alerts/indicator-versions", params={"source": "REV"})

        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        assert isinstance(data["items"], list)


class TestSkippedAlertsAPI:
    """Tests for skipped alerts endpoint."""

    @pytest.mark.asyncio
    async def test_get_skipped_alerts(self, client):
        """GET alerts/skipped - alerts that didn't qualify"""
        response = await client.get("alerts/skipped")

        assert response.status_code == 200
        data = response.json()

        # Should have skipped_alerts and count
        assert "skipped_alerts" in data
        assert "count" in data
        assert isinstance(data["skipped_alerts"], list)

    @pytest.mark.asyncio
    async def test_get_skipped_alerts_with_pagination(self, client):
        """GET alerts/skipped with limit and offset"""
        response = await client.get("alerts/skipped", params={"limit": 5, "offset": 0})

        assert response.status_code == 200
        data = response.json()
        assert "skipped_alerts" in data
        assert len(data["skipped_alerts"]) <= 5
