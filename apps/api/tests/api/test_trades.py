"""
API tests for trades endpoints.

Tests the trading router which handles trade CRUD operations,
pending orders, and trade parameter updates.
"""

import pytest
from uuid import uuid4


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
        response = await client.patch(
            f"trades/{fake_id}/stop-loss",
            json={"stop_loss_pct": 35}
        )

        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_update_stop_loss_invalid_value(self, client):
        """PATCH trades/{id}/stop-loss - value out of range"""
        fake_id = str(uuid4())
        response = await client.patch(
            f"trades/{fake_id}/stop-loss",
            json={"stop_loss_pct": 200}  # Max is 100
        )

        # Should fail validation or not find trade
        assert response.status_code in (400, 404, 422)

    @pytest.mark.asyncio
    async def test_update_profit_target_nonexistent(self, client):
        """PATCH trades/{id}/profit-target - nonexistent trade"""
        fake_id = str(uuid4())
        response = await client.patch(
            f"trades/{fake_id}/profit-target",
            json={"profit_target_pct": 150}
        )

        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_update_spx_profit_target_nonexistent(self, client):
        """PATCH trades/{id}/spx-profit-target - nonexistent trade"""
        fake_id = str(uuid4())
        response = await client.patch(
            f"trades/{fake_id}/spx-profit-target",
            json={"spx_profit_target": 6050.00}
        )

        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_update_spx_stop_loss_nonexistent(self, client):
        """PATCH trades/{id}/spx-stop-loss - nonexistent trade"""
        fake_id = str(uuid4())
        response = await client.patch(
            f"trades/{fake_id}/spx-stop-loss",
            json={"spx_stop_loss": 5950.00}
        )

        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_update_mode_nonexistent(self, client):
        """PATCH trades/{id}/mode - nonexistent trade"""
        fake_id = str(uuid4())
        response = await client.patch(
            f"trades/{fake_id}/mode",
            json={"mode": "runner"}
        )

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
        """POST trades/manual - missing required direction"""
        response = await client.post(
            "trades/manual",
            json={"ticker": "SPX", "price": 6000}
        )

        assert response.status_code == 200  # Returns error in body
        data = response.json()
        assert "error" in data

    @pytest.mark.asyncio
    async def test_open_manual_trade_invalid_direction(self, client):
        """POST trades/manual - invalid direction value"""
        response = await client.post(
            "trades/manual",
            json={"ticker": "SPX", "direction": "sideways", "price": 6000}
        )

        assert response.status_code == 200  # Returns error in body
        data = response.json()
        assert "error" in data

    @pytest.mark.asyncio
    async def test_open_manual_trade_missing_price(self, client):
        """POST trades/manual - missing required price"""
        response = await client.post(
            "trades/manual",
            json={"ticker": "SPX", "direction": "bullish"}
        )

        assert response.status_code == 200  # Returns error in body
        data = response.json()
        assert "error" in data

    @pytest.mark.asyncio
    async def test_open_trade_from_alert_nonexistent(self, client):
        """POST trades/from-alert/{id} - nonexistent alert"""
        fake_id = str(uuid4())
        response = await client.post(f"trades/from-alert/{fake_id}")

        assert response.status_code == 200  # Returns error in body
        data = response.json()
        assert "error" in data

    @pytest.mark.asyncio
    async def test_confirm_trade_missing_params(self, client):
        """POST trades/confirm - missing required params"""
        response = await client.post(
            "trades/confirm",
            json={}
        )

        assert response.status_code == 200  # Returns error in body
        data = response.json()
        assert "error" in data

    @pytest.mark.asyncio
    async def test_close_all_trades(self, client):
        """POST trades/close-all - close all open trades"""
        response = await client.post("trades/close-all")

        # May succeed or return error if no SPX price available
        assert response.status_code == 200
        data = response.json()
        # Either success or error in body
        assert "status" in data or "error" in data
