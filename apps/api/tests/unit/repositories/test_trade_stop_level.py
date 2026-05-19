"""
Unit tests for stop level features on TradeRepository.

Tests:
- update_trade_stop_price() with stop_level parameter
- update_trade_stop_price() clears level when no stop_level provided
- activate_tighter_stop() sets level to "tighten_on_in_profit"
"""

import json
from uuid import UUID

import pytest

from repositories.trades import TradeRepository
from tests.unit.conftest import insert_test_trade


class TestUpdateTradeStopPriceWithLevel:
    """Tests for update_trade_stop_price() stop_level parameter."""

    @pytest.mark.asyncio
    async def test_sets_stop_level(self, db):
        """stop_level is stored in exit_settings.stop_loss.level."""
        repo = TradeRepository(db)
        trade_id_str = await insert_test_trade(
            db,
            exit_settings='{"stop_loss": {"price": 6000.0}}',
        )
        trade_id = UUID(trade_id_str)

        result = await repo.update_trade_stop_price(trade_id, 5990.0, "D21EMA")

        assert result is not None
        es = result["exit_settings"]
        if isinstance(es, str):
            es = json.loads(es)
        assert es["stop_loss"]["price"] == 5990.0
        assert es["stop_loss"]["level"] == "D21EMA"

    @pytest.mark.asyncio
    async def test_sets_fvg_zone_level(self, db):
        """FVG zone level names are stored correctly."""
        repo = TradeRepository(db)
        trade_id_str = await insert_test_trade(
            db,
            exit_settings='{"stop_loss": {"price": 6000.0}}',
        )
        trade_id = UUID(trade_id_str)

        result = await repo.update_trade_stop_price(trade_id, 5995.0, "fvg_supply_bottom")

        es = result["exit_settings"]
        if isinstance(es, str):
            es = json.loads(es)
        assert es["stop_loss"]["level"] == "fvg_supply_bottom"

    @pytest.mark.asyncio
    async def test_clears_level_when_no_stop_level(self, db):
        """When stop_level is None, existing level is removed."""
        repo = TradeRepository(db)
        trade_id_str = await insert_test_trade(
            db,
            exit_settings='{"stop_loss": {"price": 6000.0, "level": "D21EMA"}}',
        )
        trade_id = UUID(trade_id_str)

        result = await repo.update_trade_stop_price(trade_id, 5990.0)

        es = result["exit_settings"]
        if isinstance(es, str):
            es = json.loads(es)
        assert es["stop_loss"]["price"] == 5990.0
        assert "level" not in es["stop_loss"]

    @pytest.mark.asyncio
    async def test_replaces_existing_level(self, db):
        """Updating with a new level replaces the old one."""
        repo = TradeRepository(db)
        trade_id_str = await insert_test_trade(
            db,
            exit_settings='{"stop_loss": {"price": 6000.0, "level": "D21EMA"}}',
        )
        trade_id = UUID(trade_id_str)

        result = await repo.update_trade_stop_price(trade_id, 5950.0, "D50SMA")

        es = result["exit_settings"]
        if isinstance(es, str):
            es = json.loads(es)
        assert es["stop_loss"]["price"] == 5950.0
        assert es["stop_loss"]["level"] == "D50SMA"

    @pytest.mark.asyncio
    async def test_preserves_tighter_stop_config(self, db):
        """Updating stop price with level preserves tighter stop settings."""
        repo = TradeRepository(db)
        trade_id_str = await insert_test_trade(
            db,
            exit_settings=json.dumps(
                {
                    "stop_loss": {
                        "price": 6000.0,
                        "tighter": {"trigger_points": 10.0, "stop_points": 5.0},
                    }
                }
            ),
        )
        trade_id = UUID(trade_id_str)

        result = await repo.update_trade_stop_price(trade_id, 5990.0, "prior_rth_low")

        es = result["exit_settings"]
        if isinstance(es, str):
            es = json.loads(es)
        assert es["stop_loss"]["price"] == 5990.0
        assert es["stop_loss"]["level"] == "prior_rth_low"
        assert es["stop_loss"]["tighter"]["trigger_points"] == 10.0

    @pytest.mark.asyncio
    async def test_creates_stop_loss_from_empty_exit_settings(self, db):
        """Works when exit_settings has no stop_loss yet."""
        repo = TradeRepository(db)
        trade_id_str = await insert_test_trade(
            db,
            exit_settings="{}",
        )
        trade_id = UUID(trade_id_str)

        result = await repo.update_trade_stop_price(trade_id, 5990.0, "settlement")

        es = result["exit_settings"]
        if isinstance(es, str):
            es = json.loads(es)
        assert es["stop_loss"]["price"] == 5990.0
        assert es["stop_loss"]["level"] == "settlement"

    @pytest.mark.asyncio
    async def test_nonexistent_trade_returns_none(self, db):
        """Returns None for a trade that doesn't exist."""
        repo = TradeRepository(db)
        from uuid import uuid4

        result = await repo.update_trade_stop_price(uuid4(), 5990.0, "D21EMA")
        assert result is None


class TestActivateTighterStopLevel:
    """Tests that activate_tighter_stop sets level to 'auto_tightened'."""

    @pytest.mark.asyncio
    async def test_sets_auto_tightened_level(self, db):
        """Tighter stop sets stop_loss.level to 'auto_tightened'."""
        repo = TradeRepository(db)
        trade_id_str = await insert_test_trade(
            db,
            exit_settings=json.dumps(
                {
                    "stop_loss": {
                        "price": 6000.0,
                        "initial": 50.0,
                        "level": "D21EMA",
                        "tighter": {"trigger_points": 10.0, "stop_points": 5.0},
                    }
                }
            ),
        )
        trade_id = UUID(trade_id_str)

        await repo.activate_tighter_stop(trade_id, 5995.0)

        row = await db.fetchrow(
            "SELECT exit_settings, tighter_stop_triggered FROM keryx_trades WHERE id = $1", trade_id
        )
        assert row["tighter_stop_triggered"] is True
        es = row["exit_settings"]
        if isinstance(es, str):
            es = json.loads(es)
        assert es["stop_loss"]["price"] == 5995.0
        assert es["stop_loss"]["level"] == "tighten_on_in_profit"

    @pytest.mark.asyncio
    async def test_overwrites_existing_level(self, db):
        """Tighter stop replaces any existing level with 'auto_tightened'."""
        repo = TradeRepository(db)
        trade_id_str = await insert_test_trade(
            db,
            exit_settings='{"stop_loss": {"price": 6000.0, "level": "prior_rth_low"}}',
        )
        trade_id = UUID(trade_id_str)

        await repo.activate_tighter_stop(trade_id, 5998.0)

        row = await db.fetchrow("SELECT exit_settings FROM keryx_trades WHERE id = $1", trade_id)
        es = row["exit_settings"]
        if isinstance(es, str):
            es = json.loads(es)
        assert es["stop_loss"]["level"] == "tighten_on_in_profit"

    @pytest.mark.asyncio
    async def test_creates_stop_loss_if_missing(self, db):
        """Tighter stop creates stop_loss dict if it doesn't exist."""
        repo = TradeRepository(db)
        trade_id_str = await insert_test_trade(
            db,
            exit_settings="{}",
        )
        trade_id = UUID(trade_id_str)

        await repo.activate_tighter_stop(trade_id, 5995.0)

        row = await db.fetchrow("SELECT exit_settings FROM keryx_trades WHERE id = $1", trade_id)
        es = row["exit_settings"]
        if isinstance(es, str):
            es = json.loads(es)
        assert es["stop_loss"]["price"] == 5995.0
        assert es["stop_loss"]["level"] == "tighten_on_in_profit"

    @pytest.mark.asyncio
    async def test_custom_level_stop_on_tp(self, db):
        """activate_tighter_stop with level='stop_on_tp' stores that level."""
        repo = TradeRepository(db)
        trade_id_str = await insert_test_trade(
            db,
            exit_settings=json.dumps({"stop_loss": {"price": 5940.0, "level": "Profile"}}),
        )
        trade_id = UUID(trade_id_str)

        await repo.activate_tighter_stop(trade_id, 6000.0, level="tighten_on_tp")

        row = await db.fetchrow(
            "SELECT exit_settings, tighter_stop_triggered FROM keryx_trades WHERE id = $1",
            trade_id,
        )
        assert row["tighter_stop_triggered"] is True
        es = row["exit_settings"]
        if isinstance(es, str):
            es = json.loads(es)
        assert es["stop_loss"]["price"] == 6000.0
        assert es["stop_loss"]["level"] == "tighten_on_tp"
