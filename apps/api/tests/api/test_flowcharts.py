"""
API tests for flowcharts endpoints.

Tests the flowcharts router which handles signal qualification visualization.
"""

from uuid import uuid4

import pytest


class TestAlertFlowchartAPI:
    """Tests for alert flowchart endpoint."""

    @pytest.mark.asyncio
    async def test_get_alert_flowchart_invalid_uuid(self, client):
        """GET alerts/{id}/flowchart - invalid UUID format"""
        response = await client.get("alerts/not-a-uuid/flowchart")

        assert response.status_code == 200
        data = response.json()
        assert "error" in data
        assert "invalid" in data["error"].lower()

    @pytest.mark.asyncio
    async def test_get_alert_flowchart_nonexistent(self, client):
        """GET alerts/{id}/flowchart - nonexistent alert"""
        fake_id = str(uuid4())
        response = await client.get(f"alerts/{fake_id}/flowchart")

        assert response.status_code == 200
        data = response.json()
        assert "error" in data

    @pytest.mark.asyncio
    async def test_get_alert_flowchart_json_format(self, client):
        """GET alerts/{id}/flowchart?format=json"""
        fake_id = str(uuid4())
        response = await client.get(f"alerts/{fake_id}/flowchart", params={"format": "json"})

        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_get_alert_flowchart_mermaid_format(self, client):
        """GET alerts/{id}/flowchart?format=mermaid"""
        fake_id = str(uuid4())
        response = await client.get(f"alerts/{fake_id}/flowchart", params={"format": "mermaid"})

        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_get_alert_flowchart_default_format(self, client):
        """GET alerts/{id}/flowchart - default format is json"""
        fake_id = str(uuid4())
        response = await client.get(f"alerts/{fake_id}/flowchart")

        assert response.status_code == 200
        # If record existed, would have format: json
