"""
API tests for options endpoints.

Tests the options router which handles option quotes.
"""

import pytest


class TestOptionsQuotesAPI:
    """Tests for option quotes endpoint."""

    @pytest.mark.asyncio
    async def test_get_quotes_default(self, client):
        """GET options/quotes - default params (SPX, bullish)"""
        response = await client.get("options/quotes")

        # Returns 200 with quotes, or 503 if no cached quotes available
        assert response.status_code in [200, 503]
        data = response.json()

        if response.status_code == 200:
            assert "ticker" in data
            assert "direction" in data
            assert "contract_type" in data
        else:
            assert data["error"] == "quote_error"
            assert data["code"] == "QUOTE_NOT_AVAILABLE"

    @pytest.mark.asyncio
    async def test_get_quotes_bullish(self, client):
        """GET options/quotes?direction=bullish"""
        response = await client.get(
            "options/quotes", params={"ticker": "SPX", "direction": "bullish"}
        )

        assert response.status_code in [200, 503]
        if response.status_code == 200:
            data = response.json()
            assert data["direction"] == "bullish"
            assert data["contract_type"] == "CALL"

    @pytest.mark.asyncio
    async def test_get_quotes_bearish(self, client):
        """GET options/quotes?direction=bearish"""
        response = await client.get(
            "options/quotes", params={"ticker": "SPX", "direction": "bearish"}
        )

        assert response.status_code in [200, 503]
        if response.status_code == 200:
            data = response.json()
            assert data["direction"] == "bearish"
            assert data["contract_type"] == "PUT"

    @pytest.mark.asyncio
    async def test_get_quotes_spy_ticker(self, client):
        """GET options/quotes?ticker=SPY"""
        response = await client.get(
            "options/quotes", params={"ticker": "SPY", "direction": "bullish"}
        )

        assert response.status_code in [200, 503]
        if response.status_code == 200:
            data = response.json()
            assert data["ticker"] == "SPY"

    @pytest.mark.asyncio
    async def test_get_quotes_normalizes_ticker(self, client):
        """GET options/quotes - ticker with ! is normalized"""
        response = await client.get(
            "options/quotes", params={"ticker": "SPX!", "direction": "bullish"}
        )

        assert response.status_code in [200, 503]
        if response.status_code == 200:
            data = response.json()
            assert data["ticker"] == "SPX"  # ! should be stripped

    @pytest.mark.asyncio
    async def test_get_quotes_structure(self, client):
        """GET options/quotes - verify response structure"""
        response = await client.get(
            "options/quotes", params={"ticker": "SPX", "direction": "bullish"}
        )

        if response.status_code == 200:
            data = response.json()
            assert "ticker" in data
            assert "underlying_price" in data
            assert "direction" in data
            assert "contract_type" in data
            assert "atm_strike" in data
            assert "strikes" in data
            assert "last_update" in data
            assert isinstance(data["strikes"], list)

    @pytest.mark.asyncio
    async def test_get_quotes_with_price_param(self, client):
        """GET options/quotes?price=6000 - price parameter"""
        response = await client.get(
            "options/quotes",
            params={"ticker": "SPX", "direction": "bullish", "price": 6000.0},
        )

        # Price param is accepted but may not affect cached response
        assert response.status_code in [200, 503]
