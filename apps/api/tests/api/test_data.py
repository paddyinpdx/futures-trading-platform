"""
API tests for backtest/check-missing-data endpoint.

Tests data quality checks for backtesting.
"""

import pytest


class TestCheckMissingDataAPI:
    """Tests for check-missing-data endpoint."""

    @pytest.mark.asyncio
    async def test_check_gaps_valid_params(self, client):
        """GET backtest/check-missing-data - valid date range"""
        response = await client.get(
            "backtest/check-missing-data",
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
        """GET backtest/check-missing-data - missing start_date returns 422"""
        response = await client.get(
            "backtest/check-missing-data", params={"end_date": "2025-01-02", "ticker": "SPX"}
        )

        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_check_gaps_missing_end_date(self, client):
        """GET backtest/check-missing-data - missing end_date returns 422"""
        response = await client.get(
            "backtest/check-missing-data", params={"start_date": "2025-01-01", "ticker": "SPX"}
        )

        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_check_gaps_missing_all_params(self, client):
        """GET backtest/check-missing-data - missing all required params returns 422"""
        response = await client.get("backtest/check-missing-data")

        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_check_gaps_invalid_date_format(self, client):
        """GET backtest/check-missing-data - invalid date format returns error"""
        response = await client.get(
            "backtest/check-missing-data",
            params={"start_date": "not-a-date", "end_date": "2025-01-02", "ticker": "SPX"},
        )

        # Invalid date format now raises ValidationError with 400 status
        assert response.status_code == 400
        data = response.json()
        assert data["error"] == "validation_error"

    @pytest.mark.asyncio
    async def test_check_gaps_end_before_start(self, client):
        """GET backtest/check-missing-data - end date before start date"""
        response = await client.get(
            "backtest/check-missing-data",
            params={"start_date": "2025-01-10", "end_date": "2025-01-01", "ticker": "SPX"},
        )

        # API accepts inverted date ranges (handles gracefully with empty results)
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_check_gaps_default_ticker(self, client):
        """GET backtest/check-missing-data - ticker defaults to SPX"""
        response = await client.get(
            "backtest/check-missing-data",
            params={"start_date": "2025-01-01", "end_date": "2025-01-02"},
        )

        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_check_gaps_different_ticker(self, client):
        """GET backtest/check-missing-data - with SPY ticker"""
        response = await client.get(
            "backtest/check-missing-data",
            params={"start_date": "2025-01-01", "end_date": "2025-01-02", "ticker": "SPY"},
        )

        assert response.status_code == 200
