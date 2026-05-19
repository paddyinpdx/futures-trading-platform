"""
Unit tests for KeryxOrdersRepository — Phase 3 exit_reason column behavior.

Covers placement-time INSERT and modify-time UPDATE of the new
keryx_orders.exit_reason column added in migration 151. The column must
persist across the pending_modification clear-on-broker-ack cycle, which
is the entire reason it exists as a dedicated column instead of living
in the pending_modification JSONB blob.
"""

from uuid import uuid4

import pytest

from repositories.keryx_orders import KeryxOrderInput, KeryxOrdersRepository
from tests.unit.conftest import insert_open_trade_with_empty_bracket


class TestInsertLegExitReason:
    @pytest.mark.asyncio
    async def test_entry_leg_has_null_exit_reason(self, db):
        # Entries are not exits; exit_reason should default to NULL.
        repo = KeryxOrdersRepository(db)
        trade_id, bracket_id = await insert_open_trade_with_empty_bracket(db)

        leg_id = await repo.insert_leg(
            KeryxOrderInput(
                trade_id=trade_id,
                bracket_id=bracket_id,
                order_role="entry",
                order_type="LMT",
                intended_price=6000.0,
                intended_quantity=1,
                tif="GTC",
                ibkr_order_id=None,
            )
        )
        assert leg_id is not None
        row = await db.fetchrow("SELECT exit_reason FROM keryx_orders WHERE id = $1", leg_id)
        assert row["exit_reason"] is None

    @pytest.mark.asyncio
    async def test_stop_loss_leg_persists_exit_reason(self, db):
        repo = KeryxOrdersRepository(db)
        trade_id, bracket_id = await insert_open_trade_with_empty_bracket(db)

        leg_id = await repo.insert_leg(
            KeryxOrderInput(
                trade_id=trade_id,
                bracket_id=bracket_id,
                order_role="stop_loss",
                order_type="STP",
                intended_price=5980.0,
                intended_quantity=1,
                tif="GTC",
                ibkr_order_id=None,
                exit_reason="stop_loss",
            )
        )
        assert leg_id is not None
        row = await db.fetchrow("SELECT exit_reason FROM keryx_orders WHERE id = $1", leg_id)
        assert row["exit_reason"] == "stop_loss"

    @pytest.mark.asyncio
    async def test_take_profit_leg_persists_level_label(self, db):
        repo = KeryxOrdersRepository(db)
        trade_id, bracket_id = await insert_open_trade_with_empty_bracket(db)

        leg_id = await repo.insert_leg(
            KeryxOrderInput(
                trade_id=trade_id,
                bracket_id=bracket_id,
                order_role="take_profit",
                order_type="LMT",
                intended_price=6050.0,
                intended_quantity=1,
                tif="GTC",
                ibkr_order_id=None,
                exit_reason="tp:D8EMA",
            )
        )
        assert leg_id is not None
        row = await db.fetchrow("SELECT exit_reason FROM keryx_orders WHERE id = $1", leg_id)
        assert row["exit_reason"] == "tp:D8EMA"

    @pytest.mark.asyncio
    async def test_exit_leg_persists_path_3_reason(self, db):
        repo = KeryxOrdersRepository(db)
        trade_id, bracket_id = await insert_open_trade_with_empty_bracket(db)

        leg_id = await repo.insert_leg(
            KeryxOrderInput(
                trade_id=trade_id,
                bracket_id=bracket_id,
                order_role="exit",
                order_type="MKT",
                intended_price=None,
                intended_quantity=1,
                tif="GTC",
                ibkr_order_id=9999,
                exit_reason="eod_close",
            )
        )
        assert leg_id is not None
        row = await db.fetchrow("SELECT exit_reason FROM keryx_orders WHERE id = $1", leg_id)
        assert row["exit_reason"] == "eod_close"


class TestUpdateIntentExitReason:
    @pytest.mark.asyncio
    async def test_update_intent_retags_exit_reason(self, db):
        # Tighter-stop modify: SL leg's exit_reason flips from 'stop_loss'
        # to 'tighter_stop' atomically with the price change.
        repo = KeryxOrdersRepository(db)
        trade_id, bracket_id = await insert_open_trade_with_empty_bracket(db)
        leg_id = await repo.insert_leg(
            KeryxOrderInput(
                trade_id=trade_id,
                bracket_id=bracket_id,
                order_role="stop_loss",
                order_type="STP",
                intended_price=5980.0,
                intended_quantity=1,
                tif="GTC",
                ibkr_order_id=None,
                exit_reason="stop_loss",
            )
        )
        assert leg_id is not None

        await repo.update_intent(leg_id, intended_price=5995.0, exit_reason="tighten_on_in_profit")

        row = await db.fetchrow(
            "SELECT intended_price, exit_reason FROM keryx_orders WHERE id = $1", leg_id
        )
        assert float(row["intended_price"]) == 5995.0
        assert row["exit_reason"] == "tighten_on_in_profit"

    @pytest.mark.asyncio
    async def test_update_intent_leaves_exit_reason_when_none(self, db):
        # Router "move stop to X" is a price-only edit. exit_reason should
        # NOT change just because the price did.
        repo = KeryxOrdersRepository(db)
        trade_id, bracket_id = await insert_open_trade_with_empty_bracket(db)
        leg_id = await repo.insert_leg(
            KeryxOrderInput(
                trade_id=trade_id,
                bracket_id=bracket_id,
                order_role="stop_loss",
                order_type="STP",
                intended_price=5980.0,
                intended_quantity=1,
                tif="GTC",
                ibkr_order_id=None,
                exit_reason="stop_loss",
            )
        )
        assert leg_id is not None

        await repo.update_intent(leg_id, intended_price=5990.0)

        row = await db.fetchrow(
            "SELECT intended_price, exit_reason FROM keryx_orders WHERE id = $1", leg_id
        )
        assert float(row["intended_price"]) == 5990.0
        assert row["exit_reason"] == "stop_loss"

    @pytest.mark.asyncio
    async def test_update_intent_exit_reason_only(self, db):
        # An exit_reason-only update is allowed (no price or quantity change).
        repo = KeryxOrdersRepository(db)
        trade_id, bracket_id = await insert_open_trade_with_empty_bracket(db)
        leg_id = await repo.insert_leg(
            KeryxOrderInput(
                trade_id=trade_id,
                bracket_id=bracket_id,
                order_role="stop_loss",
                order_type="STP",
                intended_price=5980.0,
                intended_quantity=1,
                tif="GTC",
                ibkr_order_id=None,
                exit_reason="stop_loss",
            )
        )
        assert leg_id is not None

        await repo.update_intent(leg_id, exit_reason="tighten_on_tp")

        row = await db.fetchrow("SELECT exit_reason FROM keryx_orders WHERE id = $1", leg_id)
        assert row["exit_reason"] == "tighten_on_tp"

    @pytest.mark.asyncio
    async def test_update_intent_rejects_all_none(self, db):
        repo = KeryxOrdersRepository(db)
        with pytest.raises(ValueError, match="must provide"):
            await repo.update_intent(uuid4())

    @pytest.mark.asyncio
    async def test_exit_reason_survives_pending_modification_clear(self, db):
        # The CRITICAL invariant: exit_reason must outlive pending_modification.
        # The fill arrives AFTER broker-ack of the modify (which clears
        # pending_modification.reason). The fill handler reads exit_reason
        # from the column, not the JSONB blob.
        repo = KeryxOrdersRepository(db)
        trade_id, bracket_id = await insert_open_trade_with_empty_bracket(db)
        leg_id = await repo.insert_leg(
            KeryxOrderInput(
                trade_id=trade_id,
                bracket_id=bracket_id,
                order_role="stop_loss",
                order_type="STP",
                intended_price=5980.0,
                intended_quantity=1,
                tif="GTC",
                ibkr_order_id=12345,
                exit_reason="stop_loss",
            )
        )
        assert leg_id is not None

        await repo.update_intent(leg_id, intended_price=5995.0, exit_reason="tighten_on_in_profit")
        await repo.mark_pending(
            leg_id,
            pending_modification={"submitted_price": 5995.0, "reason": "tighten_on_in_profit"},
        )

        await repo.clear_pending(leg_id)

        row = await db.fetchrow(
            "SELECT exit_reason, pending_modification FROM keryx_orders WHERE id = $1", leg_id
        )
        assert row["exit_reason"] == "tighten_on_in_profit"
        assert row["pending_modification"] is None
