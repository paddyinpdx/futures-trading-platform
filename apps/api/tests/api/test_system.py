"""
API tests for system, status, and health endpoints.
"""

import pytest


class TestSystemAPI:
    """Tests for system status endpoints."""

    @pytest.mark.asyncio
    async def test_get_status(self, client):
        """GET /status - system status"""
        response = await client.get("/status")

        assert response.status_code == 200
        data = response.json()

        assert "status" in data
        assert data["status"] == "running"
        assert "tts_available" in data
        assert "database_connected" in data
        assert "trading_enabled" in data
        assert "connected_clients" in data

    @pytest.mark.asyncio
    async def test_get_options_status(self, client):
        """GET /options/status - options trading status"""
        response = await client.get("/options/status")

        assert response.status_code == 200
        data = response.json()

        assert "client" in data
        assert "live_trading" in data
        assert "underlying_price" in data


class TestReportsAPI:
    """Tests for reports endpoints."""

    @pytest.mark.asyncio
    async def test_get_available_reports(self, client):
        """GET reports - list of report dates"""
        response = await client.get("reports")

        assert response.status_code == 200
        data = response.json()

        assert isinstance(data, list)

        # If there are reports, check structure
        if len(data) > 0:
            report = data[0]
            assert "report_date" in report
            assert "total_trades" in report
            assert "win_rate" in report
            assert "total_pnl_dollars" in report

    @pytest.mark.asyncio
    async def test_get_daily_report_no_date(self, client):
        """GET reports/daily - today's report"""
        response = await client.get("reports/daily")

        assert response.status_code == 200
        data = response.json()

        # Should return report data
        assert isinstance(data, dict)

    @pytest.mark.asyncio
    async def test_get_daily_report_with_date(self, client):
        """GET reports/daily?report_date=YYYY-MM-DD"""
        response = await client.get(
            "reports/daily",
            params={"report_date": "2025-01-02"}
        )

        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, dict)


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
        data = response.json()
        # Returns conditions object or null


class TestOptionsAPI:
    """Tests for options endpoints."""

    @pytest.mark.asyncio
    async def test_get_option_quotes(self, client):
        """GET options/quotes - get cached option quotes"""
        response = await client.get(
            "options/quotes",
            params={
                "ticker": "SPX",
                "direction": "bullish"
            }
        )

        # Returns 200 with quotes, or 503 if no cached quotes available
        assert response.status_code in [200, 503]
        data = response.json()
        if response.status_code == 200:
            assert "ticker" in data
        else:
            assert data["error"] == "quote_error"
            assert data["code"] == "QUOTE_NOT_AVAILABLE"


class TestSimulationAPI:
    """Tests for simulation endpoints."""

    @pytest.mark.asyncio
    async def test_get_simulation_status(self, client):
        """GET simulation/status - replay status"""
        response = await client.get("simulation/status")

        assert response.status_code == 200
        data = response.json()

        assert "active" in data
        assert "replay_mode" in data


class TestFlowchartsAPI:
    """Tests for flowcharts endpoints."""

    @pytest.mark.asyncio
    async def test_get_alert_flowchart_invalid_uuid(self, client):
        """GET alerts/{id}/flowchart - invalid UUID format"""
        response = await client.get("alerts/not-a-uuid/flowchart")

        assert response.status_code == 200  # Returns error in body
        data = response.json()
        assert "error" in data

    @pytest.mark.asyncio
    async def test_get_confidence_flowchart_nonexistent(self, client):
        """GET confidences/{id}/flowchart - nonexistent confidence"""
        from uuid import uuid4
        fake_id = str(uuid4())
        response = await client.get(f"confidences/{fake_id}/flowchart")

        assert response.status_code == 200  # Returns error in body
        data = response.json()
        assert "error" in data


class TestDataAPI:
    """Tests for data endpoints."""

    @pytest.mark.asyncio
    async def test_get_data_gaps(self, client):
        """GET data/gaps - data gaps detection"""
        response = await client.get(
            "data/gaps",
            params={
                "start_date": "2025-01-01",
                "end_date": "2025-01-02",
                "ticker": "SPX"
            }
        )

        assert response.status_code == 200
        data = response.json()
        # Returns gap report or error
        assert isinstance(data, dict)

    @pytest.mark.asyncio
    async def test_get_data_gaps_missing_params(self, client):
        """GET data/gaps - missing required params should return 422"""
        response = await client.get("data/gaps")

        # FastAPI returns 422 for missing required query params
        assert response.status_code == 422


class TestBacktestAPI:
    """Tests for backtest endpoints."""

    @pytest.mark.asyncio
    async def test_backtest_no_data(self, client):
        """POST backtest - no data for today (empty params defaults to today)"""
        response = await client.post("backtest", json={})

        # Returns 200 with result
        assert response.status_code == 200
        data = response.json()
        # Either error message (no data), message (no trades), or valid backtest result
        assert "error" in data or "message" in data or "summary" in data

    @pytest.mark.asyncio
    async def test_backtest_available_dates(self, client):
        """GET backtest/available-dates - list dates with data"""
        response = await client.get("backtest/available-dates")

        assert response.status_code == 200
        data = response.json()
        assert "available_dates" in data
        assert isinstance(data["available_dates"], list)
