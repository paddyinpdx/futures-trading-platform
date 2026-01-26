"""
API tests for conditions endpoints.

Tests the conditions router which handles market conditions queries.
"""

import pytest


class TestConditionsCurrentAPI:
    """Tests for current conditions endpoint."""

    @pytest.mark.asyncio
    async def test_get_current_conditions_with_required_ticker(self, client):
        """GET conditions/current?ticker=SPX - ticker is required"""
        response = await client.get("conditions/current", params={"ticker": "SPX"})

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
        """GET conditions/current?ticker=SPX&limit=10"""
        response = await client.get("conditions/current", params={"ticker": "SPX", "limit": 10})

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
        """GET conditions/current - verify response structure

        REQUIRES: Seed data with market conditions for MES1.
        Note: Conditions come from futures (MES1), not SPX directly.
        """
        # Use MES1 - conditions are reported from futures charts
        response = await client.get("conditions/current", params={"ticker": "MES1", "limit": 1})

        assert response.status_code == 200
        data = response.json()
        assert "items" in data

        # MUST have conditions from seed data
        assert len(data["items"]) > 0, (
            "No market conditions found for MES1. Seed data must include conditions. "
            "See tests/fixtures/seed_data.sql"
        )

        # Validate structure
        condition = data["items"][0]
        assert isinstance(condition, dict)
        assert "ticker" in condition, "Condition missing 'ticker'"
        assert condition["ticker"] == "MES1"


class TestConditionsCriteriaAPI:
    """Tests for conditions criteria endpoint."""

    @pytest.mark.asyncio
    async def test_get_criteria(self, client):
        """GET conditions/thresholds - get qualification criteria"""
        response = await client.get("conditions/thresholds")

        assert response.status_code == 200
        data = response.json()

        # Verify structure
        assert "volatility" in data
        assert "overextension" in data
        assert "opinion_score" in data
        assert "price_deviation" in data

    @pytest.mark.asyncio
    async def test_get_criteria_volatility_structure(self, client):
        """GET conditions/thresholds - volatility criteria structure"""
        response = await client.get("conditions/thresholds")
        data = response.json()

        volatility = data["volatility"]
        assert "min_percentile" in volatility
        assert "excellent_threshold" in volatility
        assert isinstance(volatility["min_percentile"], (int, float))

    @pytest.mark.asyncio
    async def test_get_criteria_overextension_structure(self, client):
        """GET conditions/thresholds - overextension criteria structure"""
        response = await client.get("conditions/thresholds")
        data = response.json()

        overextension = data["overextension"]
        assert "high_threshold" in overextension
        assert "extreme_threshold" in overextension

    @pytest.mark.asyncio
    async def test_get_criteria_opinion_score_structure(self, client):
        """GET conditions/thresholds - opinion score criteria structure"""
        response = await client.get("conditions/thresholds")
        data = response.json()

        opinion = data["opinion_score"]
        assert "prime_threshold" in opinion
        assert "developing_threshold" in opinion
        assert "weak_threshold" in opinion
