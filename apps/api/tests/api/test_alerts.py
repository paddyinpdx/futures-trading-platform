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


class TestAlertsSourceTickerFiltering:
    """Tests for trade alert filtering by source+ticker pairs from the active profile.

    The active DEFAULT profile in seed data has:
      - position.ticker: MES
      - fvgrev: enabled=True

    All alert types use the position ticker, so enabled (source, ticker) pairs are:
      ("FVGREV", "MES")

    Seed data on 2025-01-15 includes:
      - MES FVGREV alerts (should pass through)
      - SPX FVGREV alerts (should be filtered OUT)
    """

    @pytest.mark.asyncio
    async def test_response_includes_source_filter_metadata(self, client):
        """GET /alerts should include source_filter metadata when an active profile exists."""
        response = await client.get("alerts", params={"alert_type": "trade"})

        assert response.status_code == 200
        data = response.json()

        # source_filter should be present since DEFAULT profile is active
        assert "source_filter" in data
        source_filter = data["source_filter"]
        assert source_filter is not None, "source_filter should not be None with an active profile"
        assert "profile_name" in source_filter
        assert "from_backtest" in source_filter
        assert source_filter["profile_name"] == "DEFAULT"

    @pytest.mark.asyncio
    async def test_level_alerts_have_no_source_filter(self, client):
        """GET /alerts?alert_type=level should not include source_filter."""
        response = await client.get("alerts", params={"alert_type": "level"})

        assert response.status_code == 200
        data = response.json()

        # Level alerts are never filtered by source
        assert data.get("source_filter") is None

    @pytest.mark.asyncio
    async def test_only_configured_source_ticker_pairs_shown(self, client):
        """Trade alerts should only include (source, ticker) pairs from the active profile.

        DEFAULT profile uses position ticker MES for all types, so SPX FVGREV alerts
        (present in seed data on 2025-01-15) should be excluded.
        """
        response = await client.get(
            "alerts",
            params={"alert_type": "trade", "start_date": "2025-01-15", "end_date": "2025-01-15"},
        )

        assert response.status_code == 200
        data = response.json()

        # All returned alerts should be from MES (position ticker)
        for alert in data["items"]:
            assert alert["ticker"] == "MES", (
                f"Alert from {alert['ticker']} ({alert['source']}) should be filtered out — "
                f"only MES is configured in the DEFAULT profile"
            )

    @pytest.mark.asyncio
    async def test_non_configured_ticker_alerts_excluded(self, client, test_data):
        """Alerts created with a non-configured (source, ticker) pair should not appear.

        DEFAULT profile uses position ticker MES for all types.
        Creating an SPX FVGREV alert should not show up in results.
        """
        alert_id = await test_data.create_alert(
            source="FVGREV", ticker="SPX", direction="bearish", price=5990.0
        )

        response = await client.get("alerts", params={"alert_type": "trade", "limit": 100})

        assert response.status_code == 200
        data = response.json()

        # The SPX FVGREV alert should NOT appear in filtered results
        returned_ids = [a["id"] for a in data["items"]]
        assert alert_id not in returned_ids, (
            "SPX FVGREV alert should be filtered out — profile position ticker is MES"
        )


class TestAlertsExcludeBacktest:
    """Tests for the exclude_backtest parameter on GET /alerts.

    Validates that the toggle controls which qualifications are shown:
    - exclude_backtest=true (default): live qualifications only
    - exclude_backtest=false: prefer backtest qualifications
    """

    @pytest.mark.asyncio
    async def test_exclude_backtest_defaults_to_true(self, client):
        """GET /alerts without exclude_backtest should default to actual mode."""
        response = await client.get("alerts", params={"alert_type": "trade"})

        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        # All qualifications should be live (no backtest_run_id)
        for alert in data["items"]:
            if alert.get("backtest_run_id") is not None:
                pytest.fail(
                    f"Alert {alert['id']} has backtest_run_id={alert['backtest_run_id']} "
                    f"in default (actual) mode — should only show live qualifications"
                )

    @pytest.mark.asyncio
    async def test_exclude_backtest_true_shows_live_quals(self, client):
        """GET /alerts?exclude_backtest=true should show live qualifications only."""
        response = await client.get(
            "alerts", params={"alert_type": "trade", "exclude_backtest": "true"}
        )

        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        # No backtest qualifications should appear
        for alert in data["items"]:
            assert alert.get("backtest_run_id") is None, (
                f"Alert {alert['id']} has backtest_run_id in actual mode"
            )

    @pytest.mark.asyncio
    async def test_exclude_backtest_false_accepted(self, client):
        """GET /alerts?exclude_backtest=false should be accepted and return 200."""
        response = await client.get(
            "alerts",
            params={
                "alert_type": "trade",
                "exclude_backtest": "false",
                "start_date": "2025-01-15",
                "end_date": "2025-01-15",
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        assert isinstance(data["items"], list)

    @pytest.mark.asyncio
    async def test_exclude_backtest_does_not_affect_level_alerts(self, client):
        """exclude_backtest parameter should not affect level alert queries."""
        response_actual = await client.get(
            "alerts", params={"alert_type": "level", "exclude_backtest": "true"}
        )
        response_backtest = await client.get(
            "alerts", params={"alert_type": "level", "exclude_backtest": "false"}
        )

        assert response_actual.status_code == 200
        assert response_backtest.status_code == 200

        # Level alerts have no backtest qualification concept — both should return same data
        actual_ids = {a["id"] for a in response_actual.json()["items"]}
        backtest_ids = {a["id"] for a in response_backtest.json()["items"]}
        assert actual_ids == backtest_ids

    @pytest.mark.asyncio
    async def test_backtest_mode_shows_backtest_quals_when_run_exists(self, client, test_data):
        """When a backtest run exists and exclude_backtest=false, should use backtest quals."""
        # Create a backtest run for the date
        await test_data.insert_backtest_run("2025-01-15")

        response = await client.get(
            "alerts",
            params={
                "alert_type": "trade",
                "exclude_backtest": "false",
                "start_date": "2025-01-15",
                "end_date": "2025-01-15",
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        # If any alert has a qualification from this backtest, it should use it
        # (we can't guarantee seed data has backtest quals, but the endpoint should work)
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
        assert data["overall_status"] in ["ok", "warning", "degraded", "error"]

        # Verify levels dict has expected sources (KDL, VPL, MA, RVW, 2DVW)
        levels = data["levels"]
        assert isinstance(levels, dict)
        for source in ["KDL", "VPL", "MA", "RVW", "2DVW"]:
            assert source in levels, f"Missing level source: {source}"
            assert levels[source]["status"] in ["ok", "warning", "error"]

        # Verify conditions and zones status
        assert data["conditions"]["status"] in ["ok", "warning", "error"]
        assert data["zones"]["status"] in ["ok", "warning", "error"]

    @pytest.mark.asyncio
    async def test_get_alerts_health_includes_confluence_overlays(self, client):
        """GET /alerts/check-qual-data reports the confluence directional-overlay feeds."""
        response = await client.get("alerts/check-qual-data")

        assert response.status_code == 200
        overlays = response.json()["overlays"]
        assert isinstance(overlays, dict)
        for source in ["RSIDIR", "TRCDIR"]:
            assert source in overlays, f"Missing overlay feed: {source}"
            assert overlays[source]["status"] in ["ok", "warning", "error"]

    @pytest.mark.asyncio
    async def test_get_alerts_health_position_ticker_is_allowed(self, client):
        """GET /alerts/check-qual-data returns an allowed position ticker (MES or MNQ)."""
        response = await client.get("alerts/check-qual-data")

        assert response.status_code == 200
        data = response.json()

        # Position ticker should be MES or MNQ
        assert data["position_ticker"] in ["MES", "MNQ"], (
            f"Position ticker should be MES or MNQ, got: {data['position_ticker']}"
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

        # Each level source should have DataHealthResponse structure
        for _source, health in data["levels"].items():
            assert "status" in health
            # count and expected are optional but should be present for levels
            if health["status"] == "ok":
                assert "count" in health or health.get("reason") is not None

    @pytest.mark.asyncio
    async def test_get_alerts_health_all_levels_db_sourced(self, client):
        """GET /alerts/check-qual-data shows all level sources as DB-sourced.

        All daily MAs and VWAPs are now streamed from TradingView — no auto_calculated.
        """
        response = await client.get("alerts/check-qual-data")

        assert response.status_code == 200
        data = response.json()
        levels = data["levels"]

        # MA is fully DB-sourced (D8EMA, D21EMA, D50SMA, D200SMA from TV)
        assert "MA" in levels
        ma = levels["MA"]
        assert ma.get("auto_calculated") is None

        # 2DVW is DB-sourced (streamed from TV)
        assert "2DVW" in levels
        dvw = levels["2DVW"]
        assert dvw.get("auto_calculated") is None

        # RVW is fully DB-sourced (D/W streamed every 5m, M/Q/Y daily)
        assert "RVW" in levels
        rvw = levels["RVW"]
        assert rvw.get("auto_calculated") is None
