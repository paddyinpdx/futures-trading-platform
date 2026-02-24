"""
API tests for PATCH /trades/{trade_id}/exit-conditions endpoint.

Tests enabling/disabling exit conditions (ema_exit only)
on open trades, including validation and database state verification.
"""

import json
from uuid import uuid4

import pytest


def _parse_exit_settings(row: dict[str, object]) -> dict[str, object]:
    """Parse exit_settings from DB row (may be str or dict)."""
    es = row["exit_settings"]
    if isinstance(es, str):
        result: dict[str, object] = json.loads(es)
        return result
    if isinstance(es, dict):
        return es
    return {}


class TestExitConditionsValidation:
    """Tests for exit-conditions request validation."""

    @pytest.mark.asyncio
    async def test_nonexistent_trade_returns_404(self, client):
        """PATCH trades/{id}/exit-conditions - nonexistent trade."""
        fake_id = str(uuid4())
        response = await client.patch(
            f"trades/{fake_id}/exit-conditions", json={"conditions": ["ema_exit"]}
        )
        assert response.status_code == 404

    @pytest.mark.asyncio
    async def test_invalid_uuid_returns_400(self, client):
        """PATCH trades/{id}/exit-conditions - invalid UUID format."""
        response = await client.patch(
            "trades/not-a-uuid/exit-conditions", json={"conditions": ["ema_exit"]}
        )
        assert response.status_code in (400, 422)

    @pytest.mark.asyncio
    async def test_invalid_condition_identifier(self, client, test_trade):
        """PATCH trades/{id}/exit-conditions - invalid condition name returns 400."""
        response = await client.patch(
            f"trades/{test_trade}/exit-conditions",
            json={"conditions": ["nonexistent_condition"]},
        )
        assert response.status_code == 400
        data = response.json()
        assert "nonexistent_condition" in data.get("message", data.get("detail", ""))

    @pytest.mark.asyncio
    async def test_trailing_is_invalid_condition(self, client, test_trade):
        """PATCH trades/{id}/exit-conditions - trailing is no longer a valid condition."""
        response = await client.patch(
            f"trades/{test_trade}/exit-conditions",
            json={"conditions": ["trailing"]},
        )
        assert response.status_code == 400

    @pytest.mark.asyncio
    async def test_breakeven_is_invalid_condition(self, client, test_trade):
        """PATCH trades/{id}/exit-conditions - breakeven is no longer a valid condition."""
        response = await client.patch(
            f"trades/{test_trade}/exit-conditions",
            json={"conditions": ["breakeven"]},
        )
        assert response.status_code == 400

    @pytest.mark.asyncio
    async def test_missing_conditions_field(self, client, test_trade):
        """PATCH trades/{id}/exit-conditions - missing body returns 422."""
        response = await client.patch(f"trades/{test_trade}/exit-conditions", json={})
        assert response.status_code == 422

    @pytest.mark.asyncio
    async def test_empty_conditions_accepted(self, client, test_trade):
        """PATCH trades/{id}/exit-conditions - empty array disables all."""
        response = await client.patch(
            f"trades/{test_trade}/exit-conditions", json={"conditions": []}
        )
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "ok"
        assert data["trade_id"] == test_trade


class TestEnableEmaExit:
    """Tests for enabling/disabling ema_exit condition."""

    @pytest.mark.asyncio
    async def test_enable_ema_exit(self, client, test_trade, db_pool):
        """Enable ema_exit and verify exit_settings JSONB is updated."""
        response = await client.patch(
            f"trades/{test_trade}/exit-conditions",
            json={"conditions": ["ema_exit"]},
        )
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "ok"
        assert data["trade_id"] == test_trade

        # Verify database state
        row = await db_pool.fetchrow(
            "SELECT exit_settings, ema_at_open FROM trades WHERE id = $1::uuid",
            test_trade,
        )
        assert row is not None
        exit_settings = _parse_exit_settings(row)
        assert exit_settings["ema_exit"]["enabled"] is True
        assert exit_settings["ema_exit"]["timeframe"] == "5m"
        assert exit_settings["ema_exit"]["period"] == 8
        assert exit_settings["ema_exit"]["reclaim_minutes"] == 10
        assert exit_settings["ema_exit"]["loss_buffer_points"] == 3.0

    @pytest.mark.asyncio
    async def test_disable_ema_exit(self, client, test_trade, db_pool):
        """Enable then disable ema_exit, verify enabled becomes false."""
        # Enable first
        await client.patch(
            f"trades/{test_trade}/exit-conditions",
            json={"conditions": ["ema_exit"]},
        )

        # Now disable by sending empty conditions
        response = await client.patch(
            f"trades/{test_trade}/exit-conditions",
            json={"conditions": []},
        )
        assert response.status_code == 200

        # Verify database state - ema_exit should now be disabled
        row = await db_pool.fetchrow(
            "SELECT exit_settings FROM trades WHERE id = $1::uuid",
            test_trade,
        )
        assert row is not None
        exit_settings = _parse_exit_settings(row)
        assert exit_settings["ema_exit"]["enabled"] is False

    @pytest.mark.asyncio
    async def test_enable_ema_preserves_existing_stop_loss(self, client, test_trade, db_pool):
        """Enabling ema_exit should not clobber existing stop_loss settings."""
        # Verify trade has existing exit_settings with stop_loss
        row_before = await db_pool.fetchrow(
            "SELECT exit_settings FROM trades WHERE id = $1::uuid",
            test_trade,
        )
        assert row_before is not None
        es_before = _parse_exit_settings(row_before)
        assert "stop_loss_points" in es_before

        # Enable ema_exit
        response = await client.patch(
            f"trades/{test_trade}/exit-conditions",
            json={"conditions": ["ema_exit"]},
        )
        assert response.status_code == 200

        # Verify stop_loss_points is still there
        row_after = await db_pool.fetchrow(
            "SELECT exit_settings FROM trades WHERE id = $1::uuid",
            test_trade,
        )
        assert row_after is not None
        exit_settings = _parse_exit_settings(row_after)
        assert "stop_loss_points" in exit_settings
        assert "ema_exit" in exit_settings
        assert exit_settings["ema_exit"]["enabled"] is True


class TestExitConditionsOnClosedTrade:
    """Tests for exit-conditions on non-open trades."""

    @pytest.mark.asyncio
    async def test_closed_trade_returns_error(self, client, test_data, db_pool):
        """Cannot update exit conditions on a closed trade."""
        trade_id = await test_data.create_trade(status="open")

        # Close it directly in DB
        await db_pool.execute(
            "UPDATE trades SET status = 'closed' WHERE id = $1::uuid",
            trade_id,
        )

        response = await client.patch(
            f"trades/{trade_id}/exit-conditions",
            json={"conditions": ["ema_exit"]},
        )
        # Should fail because trade is not open
        assert response.status_code in (400, 409)


class TestOpenTradesEmaFields:
    """Tests that /trades/open includes EMA exit info."""

    @pytest.mark.asyncio
    async def test_open_trades_include_ema_fields(self, client, test_trade):
        """GET /trades/open should include ema_level and ema_exit_enabled."""
        response = await client.get("trades/open")
        assert response.status_code == 200
        data = response.json()

        # Find our test trade
        trade = next((t for t in data["trades"] if t["id"] == test_trade), None)
        assert trade is not None, f"Test trade {test_trade} not found in open trades"

        # ema_exit_enabled should be present (default false since no ema_exit in settings)
        assert "ema_exit_enabled" in trade
        assert trade["ema_exit_enabled"] is False

        # ema_level may be null if no 5m8EMA level exists for the ticker
        assert "ema_level" in trade

    @pytest.mark.asyncio
    async def test_ema_exit_enabled_reflects_settings(self, client, test_trade, db_pool):
        """After enabling ema_exit, /trades/open should show ema_exit_enabled=true."""
        # Enable ema_exit
        response = await client.patch(
            f"trades/{test_trade}/exit-conditions",
            json={"conditions": ["ema_exit"]},
        )
        assert response.status_code == 200

        # Fetch open trades
        response = await client.get("trades/open")
        assert response.status_code == 200
        data = response.json()

        trade = next((t for t in data["trades"] if t["id"] == test_trade), None)
        assert trade is not None
        assert trade["ema_exit_enabled"] is True
