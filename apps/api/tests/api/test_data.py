"""
API tests for data endpoints.

Tests the data router which handles data quality and management operations.
"""

import time

import pytest


class TestDataGapsAPI:
    """Tests for data gaps endpoint."""

    @pytest.mark.asyncio
    async def test_check_gaps_valid_params(self, client):
        """GET data/gap-analysis - valid date range"""
        response = await client.get(
            "data/gap-analysis",
            params={"start_date": "2025-01-01", "end_date": "2025-01-02", "ticker": "SPX"},
        )

        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, dict)
        # Returns gap report or error
        if "error" not in data:
            assert "status" in data or "gaps" in data or "summary" in data

    @pytest.mark.asyncio
    async def test_check_gaps_missing_start_date(self, client):
        """GET data/gap-analysis - missing start_date returns 422"""
        response = await client.get(
            "data/gap-analysis", params={"end_date": "2025-01-02", "ticker": "SPX"}
        )

        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_check_gaps_missing_end_date(self, client):
        """GET data/gap-analysis - missing end_date returns 422"""
        response = await client.get(
            "data/gap-analysis", params={"start_date": "2025-01-01", "ticker": "SPX"}
        )

        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_check_gaps_missing_all_params(self, client):
        """GET data/gap-analysis - missing all required params returns 422"""
        response = await client.get("data/gap-analysis")

        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_check_gaps_invalid_date_format(self, client):
        """GET data/gap-analysis - invalid date format returns error"""
        response = await client.get(
            "data/gap-analysis",
            params={"start_date": "not-a-date", "end_date": "2025-01-02", "ticker": "SPX"},
        )

        # Invalid date format now raises ValidationError with 400 status
        assert response.status_code == 400
        data = response.json()
        assert data["error"] == "validation_error"

    @pytest.mark.asyncio
    async def test_check_gaps_end_before_start(self, client):
        """GET data/gap-analysis - end date before start date"""
        response = await client.get(
            "data/gap-analysis",
            params={"start_date": "2025-01-10", "end_date": "2025-01-01", "ticker": "SPX"},
        )

        # API accepts inverted date ranges (handles gracefully with empty results)
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_check_gaps_default_ticker(self, client):
        """GET data/gap-analysis - ticker defaults to SPX"""
        response = await client.get(
            "data/gap-analysis", params={"start_date": "2025-01-01", "end_date": "2025-01-02"}
        )

        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_check_gaps_different_ticker(self, client):
        """GET data/gap-analysis - with SPY ticker"""
        response = await client.get(
            "data/gap-analysis",
            params={"start_date": "2025-01-01", "end_date": "2025-01-02", "ticker": "SPY"},
        )

        assert response.status_code == 200


class TestDataResetAPI:
    """Tests for data reset endpoint.

    Note: We don't actually trigger resets in tests to avoid data loss.
    Instead we test validation and edge cases.
    """

    @pytest.mark.asyncio
    async def test_reset_missing_timestamp(self, client):
        """POST data/reset - missing timestamp returns 422"""
        response = await client.post("data/reset")

        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_reset_expired_timestamp(self, client):
        """POST data/reset - expired timestamp returns error"""
        # Use a timestamp from 10 seconds ago (beyond 5 second window)
        old_timestamp = int(time.time()) - 10
        response = await client.post("data/reset", params={"timestamp": old_timestamp})

        # Now returns 400 for invalid timestamps
        assert response.status_code == 400
        data = response.json()
        assert data["error"] == "validation_error"

    @pytest.mark.asyncio
    async def test_reset_future_timestamp(self, client):
        """POST data/reset - future timestamp returns error"""
        future_timestamp = int(time.time()) + 100
        response = await client.post("data/reset", params={"timestamp": future_timestamp})

        # Now returns 400 for invalid timestamps
        assert response.status_code == 400
        data = response.json()
        assert data["error"] == "validation_error"

    @pytest.mark.asyncio
    async def test_reset_invalid_timestamp_type(self, client):
        """POST data/reset - invalid timestamp type"""
        response = await client.post("data/reset", params={"timestamp": "now"})

        assert response.status_code == 422
