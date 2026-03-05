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
                "scale_out_targets": [{"points": 50.0, "quantity": 1}],
            },
        )
        # Valid request passes validation (200), returns 400 if market closed,
        # or 503 if no price data available in test env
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
    async def test_scale_out_targets_accepted(self, client):
        """POST trades/manual - scale_out_targets passes validation"""
        response = await client.post(
            "trades/manual",
            json={
                "ticker": "MES",
                "direction": "long",
                "price": 6000.0,
                "scale_out_targets": [
                    {"points": 30.0, "quantity": 1},
                    {"points": 50.0, "quantity": 1},
                ],
            },
        )
        # Should pass validation
        assert response.status_code in [200, 400, 503]

    @pytest.mark.asyncio
    async def test_scale_out_targets_with_stop(self, client):
        """POST trades/manual - scale_out_targets + stop loss passes validation"""
        response = await client.post(
            "trades/manual",
            json={
                "ticker": "MES",
                "direction": "short",
                "price": 6000.0,
                "scale_out_targets": [{"points": 40.0, "quantity": 2}],
                "price_stop_loss": 6050.0,
            },
        )
        assert response.status_code in [200, 400, 503]

    @pytest.mark.asyncio
    async def test_valid_long_with_exit_settings(self, client):
        """POST trades/manual - valid long with scale-out targets and stop"""
        response = await client.post(
            "trades/manual",
            json={
                "ticker": "MES",
                "direction": "long",
                "price": 6000.0,
                "price_stop_loss": 5950.0,
                "scale_out_targets": [{"points": 50.0, "quantity": 1}],
            },
        )
        assert response.status_code in [200, 400, 503]

    @pytest.mark.asyncio
    async def test_valid_short_with_exit_settings(self, client):
        """POST trades/manual - valid short with scale-out targets and stop"""
        response = await client.post(
            "trades/manual",
            json={
                "ticker": "MES",
                "direction": "short",
                "price": 6000.0,
                "price_stop_loss": 6050.0,
                "scale_out_targets": [{"points": 50.0, "quantity": 1}],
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
        # Should pass validation (200), return 400 if market closed,
        # or 503 if no price data in test env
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
        # Should pass validation - futures supported
        # Returns 200 (success), 400 (market closed), or 503 (no price data)
        assert response.status_code in [200, 400, 503]

    @pytest.mark.asyncio
    async def test_mnq1_ticker(self, client):
        """POST trades/manual - MNQ futures ticker passes schema but not allowed in config"""
        response = await client.post(
            "trades/manual",
            json={"ticker": "MNQ", "direction": "short", "price": 20000.0},
        )
        # MNQ is a valid ticker per schema, but may not be in allowed_tickers config
        # Returns 200/400 if allowed, 422 if not in config
        assert response.status_code in [200, 400, 422]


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
