"""
API tests for alerts endpoints.

Tests the alerts router which handles alert queries.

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


class TestAlertsHealthAPI:
    """Tests for alerts health endpoint."""

    @pytest.mark.asyncio
    async def test_get_alerts_health_returns_status(self, client):
        """GET /alerts/check-qual-data returns qualification data health status."""
        response = await client.get("alerts/check-qual-data")

        assert response.status_code == 200
        data = response.json()

        # Verify required fields
        assert "position_ticker" in data
        assert "profile" in data
        assert "overall_status" in data
        assert "levels" in data  # Dict of level sources
        assert "conditions" in data
        assert "zones" in data
        assert "warnings" in data

        # Verify overall status is valid
        assert data["overall_status"] in ["ok", "warning", "error"]

        # Verify levels dict has expected sources (KDL, MPL, MA)
        levels = data["levels"]
        assert isinstance(levels, dict)
        for source in ["KDL", "MPL", "MA"]:
            assert source in levels, f"Missing level source: {source}"
            assert levels[source]["status"] in ["ok", "warning", "error"]

        # Verify conditions and zones status
        assert data["conditions"]["status"] in ["ok", "warning", "error"]
        assert data["zones"]["status"] in ["ok", "warning", "error"]

    @pytest.mark.asyncio
    async def test_get_alerts_health_position_ticker_is_allowed(self, client):
        """GET /alerts/check-qual-data returns an allowed position ticker (MES1 or MNQ1)."""
        response = await client.get("alerts/check-qual-data")

        assert response.status_code == 200
        data = response.json()

        # Position ticker should be MES1 or MNQ1
        assert data["position_ticker"] in ["MES1", "MNQ1"], (
            f"Position ticker should be MES1 or MNQ1, got: {data['position_ticker']}"
        )

    @pytest.mark.asyncio
    async def test_get_alerts_health_warnings_is_list(self, client):
        """GET /alerts/check-qual-data returns warnings as a list."""
        response = await client.get("alerts/check-qual-data")

        assert response.status_code == 200
        data = response.json()

        assert isinstance(data["warnings"], list)

    @pytest.mark.asyncio
    async def test_get_alerts_health_levels_have_expected_structure(self, client):
        """GET /alerts/check-qual-data levels have count and expected fields."""
        response = await client.get("alerts/check-qual-data")

        assert response.status_code == 200
        data = response.json()

        # Each level source should have DataHealthCheck structure
        for _source, health in data["levels"].items():
            assert "status" in health
            # count and expected are optional but should be present for levels
            if health["status"] == "ok":
                assert "count" in health or health.get("reason") is not None
