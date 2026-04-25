"""
API validation tests for parameter combinations.

Tests Pydantic validation rules including cross-field validation,
boundary values, and various parameter combinations.
"""

import pytest


class TestManualTradeValidation:
    """Tests for ManualTradeRequest validation."""

    @pytest.mark.asyncio
    async def test_minimal_valid_request(self, client):
        """POST trades/manual - minimal valid request passes validation"""
        response = await client.post(
            "trades/manual",
            json={"ticker": "MES", "direction": "long", "price": 6000.0},
        )
        # Valid request should pass validation (200), return 400 if market closed,
        # or 503 if no price data available in test env
        assert response.status_code in [200, 400, 503]

    @pytest.mark.asyncio
    async def test_full_valid_request(self, client):
        """POST trades/manual - all fields specified"""
        response = await client.post(
            "trades/manual",
            json={
                "ticker": "MES",
                "direction": "long",
                "price": 6000.0,
                "price_stop_loss": 5950.0,
                "targets": [{"points": 50.0, "quantity": 1}],
            },
        )
        assert response.status_code in [200, 400, 503]

    @pytest.mark.asyncio
    async def test_long_stop_loss_must_be_below_price(self, client):
        """POST trades/manual - long price_stop_loss must be below price"""
        response = await client.post(
            "trades/manual",
            json={
                "ticker": "MES",
                "direction": "long",
                "price": 6000.0,
                "price_stop_loss": 6050.0,  # Above price (invalid for long)
            },
        )
        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_short_stop_loss_must_be_above_price(self, client):
        """POST trades/manual - short price_stop_loss must be above price"""
        response = await client.post(
            "trades/manual",
            json={
                "ticker": "MES",
                "direction": "short",
                "price": 6000.0,
                "price_stop_loss": 5950.0,  # Below price (invalid for short)
            },
        )
        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_targets_without_stop_rejected(self, client):
        """POST trades/manual - targets without stop is 422 under bracket invariant.

        Every trade requires a stop loss. The schema rejects partial overrides
        (custom targets, no stop) because the profile stop would otherwise be
        silently dropped.
        """
        response = await client.post(
            "trades/manual",
            json={
                "ticker": "MES",
                "direction": "long",
                "price": 6000.0,
                "targets": [
                    {"points": 30.0, "quantity": 1},
                    {"points": 50.0, "quantity": 1},
                ],
            },
        )
        assert response.status_code == 422
        assert "price_stop_loss" in response.json()["detail"][0]["msg"].lower()

    @pytest.mark.asyncio
    async def test_targets_with_stop(self, client):
        """POST trades/manual - targets + stop loss passes validation"""
        response = await client.post(
            "trades/manual",
            json={
                "ticker": "MES",
                "direction": "short",
                "price": 6000.0,
                "targets": [{"points": 40.0, "quantity": 2}],
                "price_stop_loss": 6050.0,
            },
        )
        assert response.status_code in [200, 400, 503]

    @pytest.mark.asyncio
    async def test_valid_long_with_exit_settings(self, client):
        """POST trades/manual - valid long with targets and stop"""
        response = await client.post(
            "trades/manual",
            json={
                "ticker": "MES",
                "direction": "long",
                "price": 6000.0,
                "price_stop_loss": 5950.0,
                "targets": [{"points": 50.0, "quantity": 1}],
            },
        )
        assert response.status_code in [200, 400, 503]

    @pytest.mark.asyncio
    async def test_valid_short_with_exit_settings(self, client):
        """POST trades/manual - valid short with targets and stop"""
        response = await client.post(
            "trades/manual",
            json={
                "ticker": "MES",
                "direction": "short",
                "price": 6000.0,
                "price_stop_loss": 6050.0,
                "targets": [{"points": 50.0, "quantity": 1}],
            },
        )
        assert response.status_code in [200, 400, 503]

    @pytest.mark.asyncio
    async def test_spy_ticker(self, client):
        """POST trades/manual - SPY ticker is valid"""
        response = await client.post(
            "trades/manual",
            json={"ticker": "SPY", "direction": "long", "price": 600.0},
        )
        assert response.status_code in [200, 400, 503]

    @pytest.mark.asyncio
    async def test_invalid_ticker(self, client):
        """POST trades/manual - invalid ticker (not in supported list)"""
        response = await client.post(
            "trades/manual",
            json={"ticker": "AAPL", "direction": "long", "price": 180.0},
        )
        # AAPL is not a supported ticker (SPX, SPY, MES, MNQ, QQQ only)
        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_mes1_ticker(self, client):
        """POST trades/manual - MES futures ticker is valid"""
        response = await client.post(
            "trades/manual",
            json={"ticker": "MES", "direction": "long", "price": 6000.0},
        )
        assert response.status_code in [200, 400, 503]

    @pytest.mark.asyncio
    async def test_mnq1_ticker(self, client):
        """POST trades/manual - MNQ futures ticker is valid"""
        response = await client.post(
            "trades/manual",
            json={"ticker": "MNQ", "direction": "short", "price": 20000.0},
        )
        assert response.status_code in [200, 400, 503]


class TestManualTradeOrderType:
    """Tests for order_type field on manual trades."""

    @pytest.mark.asyncio
    async def test_order_type_defaults_to_limit(self, client):
        """POST trades/manual - omitting order_type defaults to limit (pending trade)"""
        response = await client.post(
            "trades/manual",
            json={"ticker": "MES", "direction": "long", "price": 6000.0},
        )
        assert response.status_code in [200, 400, 503]
        if response.status_code == 200:
            data = response.json()
            assert data["status"] == "pending", (
                "Default order_type=limit should create pending trade"
            )
            assert "limit_price" in data

    @pytest.mark.asyncio
    async def test_order_type_market_accepted(self, client):
        """POST trades/manual - order_type 'market' opens trade immediately"""
        response = await client.post(
            "trades/manual",
            json={"ticker": "MES", "direction": "long", "price": 6000.0, "order_type": "market"},
        )
        assert response.status_code in [200, 400, 503]
        if response.status_code == 200:
            data = response.json()
            assert data["status"] == "opened", "order_type=market should open trade immediately"
            assert "entry_price" in data

    @pytest.mark.asyncio
    async def test_order_type_limit_accepted(self, client):
        """POST trades/manual - order_type 'limit' creates pending trade"""
        response = await client.post(
            "trades/manual",
            json={"ticker": "MES", "direction": "short", "price": 6000.0, "order_type": "limit"},
        )
        assert response.status_code in [200, 400, 503]
        if response.status_code == 200:
            data = response.json()
            assert data["status"] == "pending", "order_type=limit should create pending trade"
            assert "limit_price" in data

    @pytest.mark.asyncio
    async def test_order_type_invalid_rejected(self, client):
        """POST trades/manual - invalid order_type returns 422"""
        response = await client.post(
            "trades/manual",
            json={"ticker": "MES", "direction": "long", "price": 6000.0, "order_type": "stop"},
        )
        assert response.status_code == 422


class TestPriceTargetValidation:
    """Tests for price level validation."""

    @pytest.mark.asyncio
    async def test_price_stop_minimum(self, client, test_trade):
        """PATCH trades/{id}/price-stop-loss - minimum value (0.01)"""
        response = await client.patch(
            f"trades/{test_trade}/price-stop-loss", json={"price_stop_loss": 0.01}
        )
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_price_stop_zero_is_valid(self, client, test_trade):
        """PATCH trades/{id}/price-stop-loss - zero is accepted (no min validation)"""
        response = await client.patch(
            f"trades/{test_trade}/price-stop-loss", json={"price_stop_loss": 0.00}
        )
        # 0.00 is technically valid (schema doesn't enforce minimum)
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_price_profit_target_minimum(self, client, test_trade):
        """PATCH trades/{id}/price-profit-target - minimum value (0.01)"""
        response = await client.patch(
            f"trades/{test_trade}/price-profit-target",
            json={"price_profit_target": 0.01},
        )
        assert response.status_code == 200
