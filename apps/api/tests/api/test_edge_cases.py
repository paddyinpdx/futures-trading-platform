"""
Edge case tests for API endpoints.

Tests boundary conditions, error handling, and unusual scenarios.
"""

from uuid import uuid4

import pytest


class TestUUIDHandling:
    """Tests for UUID validation across endpoints."""

    @pytest.mark.asyncio
    async def test_invalid_uuid_format_trades(self, client):
        """Various endpoints with invalid UUID format"""
        invalid_uuids = [
            "not-a-uuid",
            "12345",
            "xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx",
            "",
            "null",
        ]

        for invalid_id in invalid_uuids:
            response = await client.get(f"trades/{invalid_id}")
            # Should return 400, 404, or 422 for invalid format
            # May also return 307 (redirect) for empty string
            assert response.status_code in [307, 400, 404, 422]

    @pytest.mark.asyncio
    async def test_empty_uuid(self, client):
        """Empty UUID in path"""
        # This may hit a different route entirely
        response = await client.post("trades//close")
        assert response.status_code in [404, 405, 422]


class TestPaginationEdgeCases:
    """Tests for pagination boundary conditions."""

    @pytest.mark.asyncio
    async def test_zero_limit(self, client):
        """GET alerts with limit=0 - now returns validation error"""
        response = await client.get("alerts", params={"limit": 0})
        # limit must be >= 1
        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_negative_limit(self, client):
        """GET alerts with negative limit"""
        response = await client.get("alerts", params={"limit": -1})
        # Should return error or treat as 0 - never 500
        assert response.status_code in [200, 400, 422]

    @pytest.mark.asyncio
    async def test_very_large_limit(self, client):
        """GET alerts with very large limit - now returns validation error"""
        response = await client.get("alerts", params={"limit": 1000000})
        # limit must be <= 1000
        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_negative_offset(self, client):
        """GET alerts with negative offset"""
        response = await client.get("alerts", params={"offset": -1})
        # Should return error or ignore negative - never 500
        assert response.status_code in [200, 400, 422]

    @pytest.mark.asyncio
    async def test_offset_larger_than_total(self, client):
        """GET alerts with offset larger than total count"""
        response = await client.get("alerts", params={"offset": 999999})
        assert response.status_code == 200
        data = response.json()
        # Should return empty items list (wrapped response)
        assert data["items"] == []


class TestDateEdgeCases:
    """Tests for date parameter handling."""

    @pytest.mark.asyncio
    async def test_future_date_positions(self, client):
        """GET positions/closed with future date"""
        response = await client.get("positions/closed", params={"date": "2030-01-01"})
        assert response.status_code == 200
        data = response.json()
        assert data["count"] == 0

    @pytest.mark.asyncio
    async def test_very_old_date(self, client):
        """GET positions/closed with very old date"""
        response = await client.get("positions/closed", params={"date": "1990-01-01"})
        assert response.status_code == 200
        data = response.json()
        assert data["count"] == 0

    @pytest.mark.asyncio
    async def test_invalid_date_formats(self, client):
        """Various invalid date formats"""
        invalid_dates = [
            "2025/01/01",  # Wrong separator
            "01-01-2025",  # Wrong order
            "2025-13-01",  # Invalid month
            "2025-01-32",  # Invalid day
            "today",
            "yesterday",
        ]

        for date in invalid_dates:
            response = await client.get("positions/closed", params={"date": date})
            # Should return error for invalid format - never 500
            assert response.status_code in [400, 422]


class TestDecimalPrecision:
    """Tests for decimal/float precision handling."""

    @pytest.mark.asyncio
    async def test_many_decimal_places(self, client):
        """POST trades/manual with many decimal places"""
        response = await client.post(
            "trades/manual",
            json={
                "ticker": "MES1",
                "direction": "long",
                "price": 6000.123456789,
            },
        )
        # 200 = success, 400 = market closed, 503 = no price data
        assert response.status_code in [200, 400, 503]

    @pytest.mark.asyncio
    async def test_scientific_notation(self, client):
        """POST trades/manual with scientific notation"""
        response = await client.post(
            "trades/manual",
            json={
                "ticker": "MES1",
                "direction": "long",
                "price": 6e3,  # 6000
            },
        )
        # 200 = success, 400 = market closed, 503 = no price data
        assert response.status_code in [200, 400, 503]


class TestConcurrentRequests:
    """Tests for handling concurrent requests."""

    @pytest.mark.asyncio
    async def test_rapid_status_requests(self, client):
        """Multiple rapid GET /health requests"""
        import asyncio

        async def get_health():
            return await client.get("/health")

        # Send 10 concurrent requests
        tasks = [get_health() for _ in range(10)]
        responses = await asyncio.gather(*tasks)

        # All should succeed
        for response in responses:
            assert response.status_code == 200


class TestEmptyStateHandling:
    """Tests for API behavior when data is empty."""

    @pytest.mark.asyncio
    async def test_no_open_trades(self, client):
        """GET positions/open when no trades exist"""
        response = await client.get("positions/open")
        assert response.status_code == 200
        data = response.json()
        assert "positions" in data
        assert isinstance(data["positions"], list)

    @pytest.mark.asyncio
    async def test_no_pending_trades(self, client):
        """GET trades/pending when no pending trades"""
        response = await client.get("trades/pending")
        assert response.status_code == 200
        data = response.json()
        assert "pending_trades" in data

    @pytest.mark.asyncio
    async def test_no_levels(self, client):
        """GET levels/current when no levels exist for ticker"""
        response = await client.get("levels/current", params={"ticker": "UNKNOWN"})
        assert response.status_code == 200
        data = response.json()
        # Response is now wrapped with items/count
        assert "items" in data
        assert data["items"] == []


class TestSpecialCharactersInParams:
    """Tests for special characters in query parameters."""

    @pytest.mark.asyncio
    async def test_ticker_with_special_chars(self, client):
        """GET levels/current with special ticker formats"""
        tickers = ["MES1!", "ES1!", "SPX$", "SPX.X"]
        for ticker in tickers:
            response = await client.get("levels/current", params={"ticker": ticker})
            assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_url_encoded_params(self, client):
        """GET with URL encoded parameters"""
        response = await client.get(
            "levels/current",
            params={"ticker": "MES1%21"},  # MES1!
        )
        assert response.status_code == 200


class TestErrorResponseStructure:
    """Tests that error responses have consistent structure."""

    @pytest.mark.asyncio
    async def test_validation_error_structure(self, client):
        """Pydantic validation errors have detail field"""
        response = await client.post("trades/manual", json={"direction": "invalid", "price": 6000})
        assert response.status_code == 422
        data = response.json()
        assert "detail" in data
        assert isinstance(data["detail"], list)

    @pytest.mark.asyncio
    async def test_not_found_error_structure(self, client):
        """404 errors have consistent structure"""
        fake_id = str(uuid4())
        response = await client.get(f"trades/{fake_id}")
        assert response.status_code == 404
