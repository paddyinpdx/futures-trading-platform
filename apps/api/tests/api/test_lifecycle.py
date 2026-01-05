"""
Trade lifecycle integration tests.

Tests complete workflows from trade creation through closing,
using real database fixtures for reliable test data.
"""

import pytest


class TestTradeLifecycle:
    """Tests for complete trade lifecycle workflows."""

    @pytest.mark.asyncio
    async def test_trade_appears_in_open_trades(self, client, test_trade):
        """Verify a created trade appears in GET /trades."""
        response = await client.get("trades")

        assert response.status_code == 200
        data = response.json()
        trade_ids = [t["id"] for t in data["open_trades"]]
        assert test_trade in trade_ids

    @pytest.mark.asyncio
    async def test_update_stop_loss_on_real_trade(self, client, test_trade):
        """PATCH trades/{id}/stop-loss on a real trade."""
        response = await client.patch(
            f"trades/{test_trade}/stop-loss", json={"stop_loss_pct": 35.0}
        )

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "ok"
        assert data["trade_id"] == test_trade
        assert data["new_value"] == 35.0

    @pytest.mark.asyncio
    async def test_update_profit_target_on_real_trade(self, client, test_trade):
        """PATCH trades/{id}/profit-target on a real trade."""
        response = await client.patch(
            f"trades/{test_trade}/profit-target", json={"profit_target_pct": 150.0}
        )

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "ok"
        assert data["trade_id"] == test_trade
        assert data["new_value"] == 150.0

    @pytest.mark.asyncio
    async def test_update_mode_on_real_trade(self, client, test_trade):
        """PATCH trades/{id}/mode on a real trade."""
        response = await client.patch(f"trades/{test_trade}/mode", json={"mode": "runner"})

        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "ok"
        assert data["new_mode"] == "runner"

    @pytest.mark.asyncio
    async def test_close_real_trade(self, client, test_trade):
        """POST trades/{id}/close on a real trade."""
        response = await client.post(f"trades/{test_trade}/close")

        # May succeed (200), or fail (503) if price/options provider unavailable
        assert response.status_code in [200, 503]
        data = response.json()
        # Either success or error
        assert "status" in data or "error" in data

    @pytest.mark.asyncio
    async def test_trade_appears_in_positions(self, client, test_trade):
        """Verify trade appears in GET /positions/open."""
        response = await client.get("positions/open")

        # May succeed (200) or return 503 if no SPX price available in test env
        assert response.status_code in [200, 503]
        data = response.json()

        if response.status_code == 200 and "error" not in data:
            # Trade should be in positions
            position_ids = [p["id"] for p in data.get("positions", [])]
            assert test_trade in position_ids


class TestTradeModificationSequence:
    """Tests for sequential trade modifications."""

    @pytest.mark.asyncio
    async def test_multiple_stop_loss_updates(self, client, test_trade):
        """Update stop loss multiple times."""
        for pct in [30.0, 40.0, 25.0]:
            response = await client.patch(
                f"trades/{test_trade}/stop-loss", json={"stop_loss_pct": pct}
            )
            assert response.status_code == 200
            assert response.json()["new_value"] == pct

    @pytest.mark.asyncio
    async def test_mode_transitions(self, client, test_trade):
        """Transition through different modes."""
        modes = ["scalper", "runner", "trailing", "aggressive"]
        for mode in modes:
            response = await client.patch(f"trades/{test_trade}/mode", json={"mode": mode})
            assert response.status_code == 200
            assert response.json()["new_mode"] == mode


class TestAlertToTradeFlow:
    """Tests for alert creation and trading flow."""

    @pytest.mark.asyncio
    async def test_alert_appears_in_alerts(self, client, test_alert):
        """Verify created alert appears in GET /alerts."""
        response = await client.get("alerts", params={"limit": 100})

        assert response.status_code == 200
        data = response.json()
        # Response is now wrapped with items/count
        alert_ids = [a["id"] for a in data["items"]]
        assert test_alert in alert_ids

    @pytest.mark.asyncio
    async def test_trade_from_alert(self, client, test_alert):
        """POST trades/from-alert/{id} with a real alert."""
        response = await client.post(f"trades/from-alert/{test_alert}")

        # May succeed (200), or fail (503) if price/options provider unavailable
        assert response.status_code in [200, 503]
        data = response.json()
        # May succeed or return error (depends on market hours, price, etc.)
        assert isinstance(data, dict)


class TestMultipleTradesLifecycle:
    """Tests for managing multiple trades."""

    @pytest.mark.asyncio
    async def test_create_multiple_trades(self, client, test_data):
        """Create and verify multiple trades."""
        trade_ids = []
        for direction in ["bullish", "bearish", "bullish"]:
            trade_id = await test_data.create_trade(direction=direction)
            trade_ids.append(trade_id)

        # Verify all trades appear
        response = await client.get("trades")
        assert response.status_code == 200
        data = response.json()
        open_trade_ids = [t["id"] for t in data["open_trades"]]

        for trade_id in trade_ids:
            assert trade_id in open_trade_ids

    @pytest.mark.asyncio
    async def test_close_all_trades(self, client, test_data):
        """Create trades and close all."""
        # Create some trades
        for _ in range(2):
            await test_data.create_trade()

        # Close all - may succeed (200) or fail (503) if no price available
        response = await client.post("trades/close-all")
        assert response.status_code in [200, 503]

        data = response.json()
        # Either closed or error if no price
        assert "status" in data or "error" in data
