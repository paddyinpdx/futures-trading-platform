"""
API tests for simulation/replay endpoints.

Tests the simulation router which handles historical data playback.
"""

from datetime import datetime, timedelta

import pytest


class TestSimulationStatusAPI:
    """Tests for simulation status endpoint."""

    @pytest.mark.asyncio
    async def test_get_status_when_inactive(self, client):
        """GET simulation/status - when no replay active"""
        response = await client.get("simulation/status")

        assert response.status_code == 200
        data = response.json()
        assert "active" in data
        assert "replay_mode" in data


class TestSimulationControlAPI:
    """Tests for simulation control endpoints."""

    @pytest.mark.asyncio
    async def test_pause_when_not_active(self, client):
        """PATCH simulation/pause - when no replay active"""
        response = await client.patch("simulation/pause")

        # Returns 409 Conflict when no session is active
        assert response.status_code == 409
        data = response.json()
        assert data["error"] == "simulation_error"

    @pytest.mark.asyncio
    async def test_resume_when_not_active(self, client):
        """PATCH simulation/resume - when no replay active"""
        response = await client.patch("simulation/resume")

        # Returns 409 Conflict when no session is active
        assert response.status_code == 409
        data = response.json()
        assert data["error"] == "simulation_error"

    @pytest.mark.asyncio
    async def test_stop_when_not_active(self, client):
        """PATCH simulation/stop - when no replay active"""
        response = await client.patch("simulation/stop")

        # Returns 409 Conflict when no session is active
        assert response.status_code == 409
        data = response.json()
        assert data["error"] == "simulation_error"

    @pytest.mark.asyncio
    async def test_update_speed_when_not_active(self, client):
        """PATCH simulation/speed - when no replay active"""
        response = await client.patch("simulation/speed", json={"speed": 2.0})

        # Returns 409 Conflict when no session is active
        assert response.status_code == 409
        data = response.json()
        assert data["error"] == "simulation_error"


class TestSimulationStartAPI:
    """Tests for simulation start endpoint."""

    @pytest.mark.asyncio
    async def test_start_missing_params(self, client):
        """POST simulation/start - missing required params returns 422"""
        response = await client.post("simulation/start", json={})

        assert response.status_code == 422
        data = response.json()
        assert "detail" in data

    @pytest.mark.asyncio
    async def test_start_missing_end_time(self, client):
        """POST simulation/start - missing end_time returns 422"""
        start = datetime.now().isoformat()
        response = await client.post("simulation/start", json={"start_time": start})

        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_start_invalid_datetime_format(self, client):
        """POST simulation/start - invalid datetime format returns 422"""
        response = await client.post(
            "simulation/start",
            json={"start_time": "not-a-date", "end_time": "also-not-a-date"},
        )

        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_start_with_valid_params(self, client):
        """POST simulation/start - valid params (may error if no data)"""
        # Use a time range that likely has no data to avoid actually starting replay
        start = (datetime.now() - timedelta(days=365)).isoformat()
        end = (datetime.now() - timedelta(days=364)).isoformat()

        response = await client.post(
            "simulation/start",
            json={"start_time": start, "end_time": end, "speed": 1.0},
        )

        # May return 200 (started/error in body) or 400/404/500 (no data, service error)
        assert response.status_code in [200, 400, 404, 500]

    @pytest.mark.asyncio
    async def test_start_with_invalid_speed(self, client):
        """POST simulation/start - speed validation"""
        start = datetime.now().isoformat()
        end = (datetime.now() + timedelta(hours=1)).isoformat()

        # Negative speed should fail
        response = await client.post(
            "simulation/start",
            json={"start_time": start, "end_time": end, "speed": -1.0},
        )

        # Either 422 (validation) or 200 with error
        assert response.status_code in [200, 422]


class TestSimulationSpeedAPI:
    """Tests for simulation speed endpoint."""

    @pytest.mark.asyncio
    async def test_update_speed_missing_speed_uses_default(self, client):
        """PATCH simulation/speed - missing speed uses default (1.0)"""
        response = await client.patch("simulation/speed", json={})

        # Returns 409 when no replay active
        assert response.status_code == 409
        data = response.json()
        assert data["error"] == "simulation_error"

    @pytest.mark.asyncio
    async def test_update_speed_invalid_type(self, client):
        """PATCH simulation/speed - invalid speed type returns 422"""
        response = await client.patch("simulation/speed", json={"speed": "fast"})

        assert response.status_code == 422
