"""
API tests for trades endpoints.

Tests the trading router which handles trade CRUD operations,
pending orders, and trade parameter updates.
"""

from uuid import uuid4

import pytest


class TestTradesAPI:
    """Tests for trades endpoints."""

    @pytest.mark.asyncio
    async def test_get_open_trades(self, client):
        """GET trades - get open trades"""
        response = await client.get("trades")

        assert response.status_code == 200
        data = response.json()

        assert "open_trades" in data
        assert "count" in data
        assert isinstance(data["open_trades"], list)
        assert data["count"] == len(data["open_trades"])

    @pytest.mark.asyncio
    async def test_get_pending_trades(self, client):
        """GET trades/pending - get pending limit orders"""
        response = await client.get("trades/pending")

        assert response.status_code == 200
        data = response.json()

        assert "pending_trades" in data
        assert "count" in data
        assert isinstance(data["pending_trades"], list)


class TestTradeOperationsAPI:
    """Tests for trade modification endpoints."""

    @pytest.mark.asyncio
    async def test_cancel_nonexistent_pending_trade(self, client):
        """POST trades/{id}/cancel - nonexistent trade"""
        fake_id = str(uuid4())
        response = await client.post(f"trades/{fake_id}/cancel")

        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_cancel_invalid_uuid(self, client):
        """POST trades/{id}/cancel - invalid UUID format"""
        response = await client.post("trades/not-a-uuid/cancel")

        assert response.status_code in (400, 422)

    @pytest.mark.asyncio
    async def test_update_stop_loss_nonexistent(self, client):
        """PATCH trades/{id}/stop-loss - nonexistent trade"""
        fake_id = str(uuid4())
        response = await client.patch(f"trades/{fake_id}/stop-loss", json={"stop_loss_pct": 35})

        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_update_stop_loss_invalid_value(self, client):
        """PATCH trades/{id}/stop-loss - value out of range"""
        fake_id = str(uuid4())
        response = await client.patch(
            f"trades/{fake_id}/stop-loss",
            json={"stop_loss_pct": 200},  # Max is 100
        )

        # Should fail validation or not find trade
        assert response.status_code in (400, 404, 422)

    @pytest.mark.asyncio
    async def test_update_profit_target_nonexistent(self, client):
        """PATCH trades/{id}/profit-target - nonexistent trade"""
        fake_id = str(uuid4())
        response = await client.patch(
            f"trades/{fake_id}/profit-target", json={"profit_target_pct": 150}
        )

        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_update_spx_profit_target_nonexistent(self, client):
        """PATCH trades/{id}/spx-profit-target - nonexistent trade"""
        fake_id = str(uuid4())
        response = await client.patch(
            f"trades/{fake_id}/spx-profit-target", json={"spx_profit_target": 6050.00}
        )

        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_update_spx_stop_loss_nonexistent(self, client):
        """PATCH trades/{id}/spx-stop-loss - nonexistent trade"""
        fake_id = str(uuid4())
        response = await client.patch(
            f"trades/{fake_id}/spx-stop-loss", json={"spx_stop_loss": 5950.00}
        )

        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_update_mode_nonexistent(self, client):
        """PATCH trades/{id}/mode - nonexistent trade"""
        fake_id = str(uuid4())
        response = await client.patch(f"trades/{fake_id}/mode", json={"mode": "runner"})

        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_close_trade_nonexistent(self, client):
        """POST trades/{id}/close - nonexistent trade"""
        fake_id = str(uuid4())
        response = await client.post(f"trades/{fake_id}/close")

        assert response.status_code == 404


class TestManualTradeAPI:
    """Tests for manual trade operations."""

    @pytest.mark.asyncio
    async def test_open_manual_trade_missing_direction(self, client):
        """POST trades/manual - missing required direction returns 422"""
        response = await client.post("trades/manual", json={"ticker": "SPX", "price": 6000})

        assert response.status_code == 422  # Pydantic validation error
        data = response.json()
        assert "detail" in data

    @pytest.mark.asyncio
    async def test_open_manual_trade_invalid_direction(self, client):
        """POST trades/manual - invalid direction value returns 422"""
        response = await client.post(
            "trades/manual", json={"ticker": "SPX", "direction": "sideways", "price": 6000}
        )

        assert response.status_code == 422  # Pydantic validation error
        data = response.json()
        assert "detail" in data

    @pytest.mark.asyncio
    async def test_open_manual_trade_missing_price(self, client):
        """POST trades/manual - missing required price returns 422"""
        response = await client.post(
            "trades/manual", json={"ticker": "SPX", "direction": "bullish"}
        )

        assert response.status_code == 422  # Pydantic validation error
        data = response.json()
        assert "detail" in data

    @pytest.mark.asyncio
    async def test_open_trade_from_alert_nonexistent(self, client):
        """POST trades/from-alert/{id} - nonexistent alert"""
        fake_id = str(uuid4())
        response = await client.post(f"trades/from-alert/{fake_id}")

        # Returns 404 for nonexistent alert
        assert response.status_code == 404
        data = response.json()
        assert data["error"] == "alert_error"

    @pytest.mark.asyncio
    async def test_confirm_trade_missing_params(self, client):
        """POST trades/confirm - missing required params returns 422"""
        response = await client.post("trades/confirm", json={})

        assert response.status_code == 422  # Pydantic validation error
        data = response.json()
        assert "detail" in data

    @pytest.mark.asyncio
    async def test_close_all_trades(self, client):
        """POST trades/close-all - close all open trades"""
        response = await client.post("trades/close-all")

        # May succeed (200) or return 503 if no SPX price available in test env
        assert response.status_code in [200, 503]
        data = response.json()
        # Either success or error in body
        assert "status" in data or "error" in data


class TestPendingTradesDataTypes:
    """Tests for pending trades data type serialization."""

    @pytest.mark.asyncio
    async def test_get_pending_trades_returns_float_limit_price(self, client):
        """GET trades/pending - limit_price should be float, not string.

        This tests the fix for the Decimal serialization bug where
        limit_price was returned as "6940.00" (string) instead of 6940.0 (float).
        """
        response = await client.get("trades/pending")

        assert response.status_code == 200
        data = response.json()

        # If there are pending trades, verify limit_price is a number
        for trade in data.get("pending_trades", []):
            if trade.get("limit_price") is not None:
                assert isinstance(
                    trade["limit_price"], (int, float)
                ), f"limit_price should be numeric, got {type(trade['limit_price'])}"
            if trade.get("entry_price") is not None:
                assert isinstance(
                    trade["entry_price"], (int, float)
                ), f"entry_price should be numeric, got {type(trade['entry_price'])}"
            if trade.get("spx_profit_target") is not None:
                assert isinstance(
                    trade["spx_profit_target"], (int, float)
                ), f"spx_profit_target should be numeric, got {type(trade['spx_profit_target'])}"
            if trade.get("spx_stop_loss") is not None:
                assert isinstance(
                    trade["spx_stop_loss"], (int, float)
                ), f"spx_stop_loss should be numeric, got {type(trade['spx_stop_loss'])}"

    @pytest.mark.asyncio
    async def test_get_pending_trades_response_structure(self, client):
        """GET trades/pending - verify response structure matches transformer output."""
        response = await client.get("trades/pending")

        assert response.status_code == 200
        data = response.json()

        expected_fields = [
            "id",
            "opened_at",
            "ticker",
            "direction",
            "option_type",
            "trading_account",
            "status",
            "limit_price",
            "entry_price",
            "entry_price_mode",
            "target_mode",
            "spx_profit_target",
            "spx_stop_loss",
            "breakeven_mode",
            "spx_breakeven_price",
        ]

        for trade in data.get("pending_trades", []):
            for field in expected_fields:
                assert field in trade, f"Missing field '{field}' in pending trade response"


class TestManualTradeLimitOrders:
    """Tests for manual trade limit order behavior."""

    @pytest.mark.asyncio
    async def test_manual_trade_with_spx_mode_validation(self, client):
        """POST trades/manual - SPX entry mode with valid params is accepted.

        This test verifies that valid SPX entry mode params pass validation.
        The actual trade creation may fail due to missing dependencies (Schwab,
        trading engine, etc.) in test environment - that's expected.
        """
        response = await client.post(
            "trades/manual",
            json={
                "ticker": "SPX",
                "direction": "bearish",
                "price": 6950.0,
                "entry_price_mode": "spx",
                "target_mode": "spx_price",
                "spx_profit_target": 6920.0,
                "spx_stop_loss": 6970.0,
            },
        )

        # 200 = success, 503 = service unavailable (no price/quotes)
        # 500 = internal error (missing dependencies in test env)
        # The key is it doesn't return 422 (validation error) for valid params
        assert response.status_code != 422, "Valid params should not fail validation"

    @pytest.mark.asyncio
    async def test_manual_trade_invalid_ticker_rejected(self, client):
        """POST trades/manual - invalid ticker returns validation error."""
        response = await client.post(
            "trades/manual",
            json={
                "ticker": "INVALID",
                "direction": "bullish",
                "price": 100.0,
            },
        )

        assert response.status_code == 422  # Validation error
