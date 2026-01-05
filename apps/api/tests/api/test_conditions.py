"""
API tests for conditions endpoints.

Tests the conditions router which handles market conditions queries.
"""

import pytest


class TestConditionsCurrentAPI:
    """Tests for current conditions endpoint."""

    @pytest.mark.asyncio
    async def test_get_current_conditions_default(self, client):
        """GET conditions/current - default ticker (SPX)"""
        response = await client.get("conditions/current")

        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        assert isinstance(data["items"], list)

    @pytest.mark.asyncio
    async def test_get_current_conditions_spx(self, client):
        """GET conditions/current?ticker=SPX"""
        response = await client.get("conditions/current", params={"ticker": "SPX"})

        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        assert isinstance(data["items"], list)

    @pytest.mark.asyncio
    async def test_get_current_conditions_spy(self, client):
        """GET conditions/current?ticker=SPY"""
        response = await client.get("conditions/current", params={"ticker": "SPY"})

        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        assert isinstance(data["items"], list)

    @pytest.mark.asyncio
    async def test_get_current_conditions_with_limit(self, client):
        """GET conditions/current?limit=10"""
        response = await client.get("conditions/current", params={"limit": 10})

        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        assert isinstance(data["items"], list)
        assert len(data["items"]) <= 10

    @pytest.mark.asyncio
    async def test_get_current_conditions_normalizes_ticker(self, client):
        """GET conditions/current - ticker with ! is normalized"""
        response = await client.get("conditions/current", params={"ticker": "MES1!"})

        assert response.status_code == 200
        data = response.json()
        assert "items" in data
        assert isinstance(data["items"], list)

    @pytest.mark.asyncio
    async def test_get_current_conditions_structure(self, client):
        """GET conditions/current - verify response structure if data exists"""
        response = await client.get("conditions/current", params={"limit": 1})

        assert response.status_code == 200
        data = response.json()
        assert "items" in data

        if len(data["items"]) > 0:
            condition = data["items"][0]
            # Check for expected fields based on schema
            assert isinstance(condition, dict)


class TestConditionsCriteriaAPI:
    """Tests for conditions criteria endpoint."""

    @pytest.mark.asyncio
    async def test_get_criteria(self, client):
        """GET conditions/criteria - get qualification criteria"""
        response = await client.get("conditions/criteria")

        assert response.status_code == 200
        data = response.json()

        # Verify structure
        assert "volatility" in data
        assert "overextension" in data
        assert "opinion_score" in data
        assert "price_deviation" in data

    @pytest.mark.asyncio
    async def test_get_criteria_volatility_structure(self, client):
        """GET conditions/criteria - volatility criteria structure"""
        response = await client.get("conditions/criteria")
        data = response.json()

        volatility = data["volatility"]
        assert "min_percentile" in volatility
        assert "excellent_threshold" in volatility
        assert isinstance(volatility["min_percentile"], (int, float))

    @pytest.mark.asyncio
    async def test_get_criteria_overextension_structure(self, client):
        """GET conditions/criteria - overextension criteria structure"""
        response = await client.get("conditions/criteria")
        data = response.json()

        overextension = data["overextension"]
        assert "high_threshold" in overextension
        assert "extreme_threshold" in overextension

    @pytest.mark.asyncio
    async def test_get_criteria_opinion_score_structure(self, client):
        """GET conditions/criteria - opinion score criteria structure"""
        response = await client.get("conditions/criteria")
        data = response.json()

        opinion = data["opinion_score"]
        assert "prime_threshold" in opinion
        assert "developing_threshold" in opinion
        assert "weak_threshold" in opinion
