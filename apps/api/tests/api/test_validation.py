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
            json={"ticker": "MES1", "direction": "long", "price": 6000.0},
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
                "ticker": "MES1",
                "direction": "long",
                "price": 6000.0,
                "price_stop_loss": 5950.0,
                "price_profit_target": 6050.0,
                "breakeven_mode": "price_pct",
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
                "ticker": "MES1",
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
                "ticker": "MES1",
                "direction": "short",
                "price": 6000.0,
                "price_stop_loss": 5950.0,  # Below price (invalid for short)
            },
        )
        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_long_profit_target_must_be_above_price(self, client):
        """POST trades/manual - long price_profit_target must be above price"""
        response = await client.post(
            "trades/manual",
            json={
                "ticker": "MES1",
                "direction": "long",
                "price": 6000.0,
                "price_profit_target": 5980.0,  # Below price (invalid for long)
            },
        )
        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_short_profit_target_must_be_below_price(self, client):
        """POST trades/manual - short price_profit_target must be below price"""
        response = await client.post(
            "trades/manual",
            json={
                "ticker": "MES1",
                "direction": "short",
                "price": 6000.0,
                "price_profit_target": 6020.0,  # Above price (invalid for short)
            },
        )
        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_valid_long_with_price_targets(self, client):
        """POST trades/manual - valid long with price targets"""
        response = await client.post(
            "trades/manual",
            json={
                "ticker": "MES1",
                "direction": "long",
                "price": 6000.0,
                "price_stop_loss": 5950.0,  # Below price
                "price_profit_target": 6050.0,  # Above price
            },
        )
        # Should pass validation (200), return 400 if market closed,
        # or 503 if no price data in test env
        assert response.status_code in [200, 400, 503]

    @pytest.mark.asyncio
    async def test_valid_short_with_price_targets(self, client):
        """POST trades/manual - valid short with price targets"""
        response = await client.post(
            "trades/manual",
            json={
                "ticker": "MES1",
                "direction": "short",
                "price": 6000.0,
                "price_stop_loss": 6050.0,  # Above price
                "price_profit_target": 5950.0,  # Below price
            },
        )
        # Should pass validation (200), return 400 if market closed,
        # or 503 if no price data in test env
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
        # AAPL is not a supported ticker (SPX, SPY, MES1, MNQ1, QQQ only)
        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_mes1_ticker(self, client):
        """POST trades/manual - MES1 futures ticker is valid"""
        response = await client.post(
            "trades/manual",
            json={"ticker": "MES1", "direction": "long", "price": 6000.0},
        )
        # Should pass validation - futures supported
        # Returns 200 (success), 400 (market closed), or 503 (no price data)
        assert response.status_code in [200, 400, 503]

    @pytest.mark.asyncio
    async def test_mnq1_ticker(self, client):
        """POST trades/manual - MNQ1 futures ticker passes schema but not allowed in config"""
        response = await client.post(
            "trades/manual",
            json={"ticker": "MNQ1", "direction": "short", "price": 20000.0},
        )
        # MNQ1 is a valid ticker per schema, but may not be in allowed_tickers config
        # Returns 200/400 if allowed, 422 if not in config
        assert response.status_code in [200, 400, 422]


class TestStopLossValidation:
    """Tests for stop loss update validation."""

    @pytest.mark.asyncio
    async def test_stop_loss_minimum(self, client, test_trade):
        """PATCH trades/{id}/stop-loss - minimum value (5)"""
        response = await client.patch(f"trades/{test_trade}/stop-loss", json={"stop_loss_pct": 5.0})
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_stop_loss_maximum(self, client, test_trade):
        """PATCH trades/{id}/stop-loss - maximum value (100)"""
        response = await client.patch(
            f"trades/{test_trade}/stop-loss", json={"stop_loss_pct": 100.0}
        )
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_stop_loss_below_minimum(self, client, test_trade):
        """PATCH trades/{id}/stop-loss - below minimum (4.9) returns 422"""
        response = await client.patch(f"trades/{test_trade}/stop-loss", json={"stop_loss_pct": 4.9})
        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_stop_loss_above_maximum(self, client, test_trade):
        """PATCH trades/{id}/stop-loss - above maximum (101) returns 422"""
        response = await client.patch(
            f"trades/{test_trade}/stop-loss", json={"stop_loss_pct": 101.0}
        )
        assert response.status_code == 422


class TestProfitTargetValidation:
    """Tests for profit target update validation."""

    @pytest.mark.asyncio
    async def test_profit_target_minimum(self, client, test_trade):
        """PATCH trades/{id}/profit-target - minimum value (10)"""
        response = await client.patch(
            f"trades/{test_trade}/profit-target", json={"profit_target_pct": 10.0}
        )
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_profit_target_maximum(self, client, test_trade):
        """PATCH trades/{id}/profit-target - maximum value (500)"""
        response = await client.patch(
            f"trades/{test_trade}/profit-target", json={"profit_target_pct": 500.0}
        )
        assert response.status_code == 200

    @pytest.mark.asyncio
    async def test_profit_target_below_minimum(self, client, test_trade):
        """PATCH trades/{id}/profit-target - below minimum (9.9) returns 422"""
        response = await client.patch(
            f"trades/{test_trade}/profit-target", json={"profit_target_pct": 9.9}
        )
        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_profit_target_above_maximum(self, client, test_trade):
        """PATCH trades/{id}/profit-target - above maximum (501) returns 422"""
        response = await client.patch(
            f"trades/{test_trade}/profit-target", json={"profit_target_pct": 501.0}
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


class TestConfirmTradeValidation:
    """Tests for trade confirmation validation."""

    @pytest.mark.asyncio
    async def test_confirm_missing_alert_id(self, client):
        """POST trades/confirm - missing alert_id returns 422"""
        response = await client.post("trades/confirm", json={"action": "confirm"})
        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_confirm_missing_action(self, client):
        """POST trades/confirm - missing action returns 422"""
        response = await client.post("trades/confirm", json={"alert_id": "some-id"})
        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_confirm_invalid_action(self, client):
        """POST trades/confirm - invalid action value returns 422"""
        response = await client.post(
            "trades/confirm", json={"alert_id": "some-id", "action": "maybe"}
        )
        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_confirm_valid_actions(self, client):
        """POST trades/confirm - valid action values"""
        # Use a valid UUID format (even though alert doesn't exist)
        fake_uuid = "00000000-0000-0000-0000-000000000000"
        for action in ["confirm", "decline"]:
            response = await client.post(
                "trades/confirm", json={"alert_id": fake_uuid, "action": action}
            )
            # Should pass validation (404 for nonexistent alert, or 200 if found)
            assert response.status_code in [200, 404]
