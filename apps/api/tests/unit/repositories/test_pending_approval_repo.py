"""Repo tests for the pending_approval state-transition primitives.

Covers:
  - create_pending_trade(status="pending_approval") writes status correctly
  - activate_pending_approval_to_pending CAS happy path + miss
  - revert_pending_to_pending_approval CAS happy path + miss
  - update_pending_approval_entry_price CAS happy path + miss

Uses the real testcontainer DB via the `db` fixture — no mocks. Each test
creates its own trade row so order independence holds.
"""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from repositories.trades import TradeRepository


async def _insert_pending_approval_via_repo(
    db,
    *,
    ticker: str = "MNQ",
    direction: str = "long",
    entry_price: float = 21450.00,
    quantity: int = 2,
) -> UUID:
    repo = TradeRepository(db)
    trade = await repo.create_pending_trade(
        {
            "ticker": ticker,
            "direction": direction,
            "entry_price": Decimal(str(entry_price)),
            "trading_account": "Test",
            "quantity": quantity,
            "exit_settings": '{"stop_loss": {"price": 21400.00}}',
        },
        status="pending_approval",
    )
    return trade["id"]


class TestCreatePendingTradeStatus:
    @pytest.mark.asyncio
    async def test_default_status_is_pending(self, db):
        repo = TradeRepository(db)
        trade = await repo.create_pending_trade(
            {
                "ticker": "MNQ",
                "direction": "long",
                "entry_price": Decimal("21450.00"),
                "trading_account": "Test",
                "quantity": 1,
            }
        )
        assert trade["status"] == "pending"

    @pytest.mark.asyncio
    async def test_pending_approval_status_is_persisted(self, db):
        trade_id = await _insert_pending_approval_via_repo(db)
        row = await db.fetchrow("SELECT status FROM keryx_trades WHERE id = $1", trade_id)
        assert row is not None, "Trade row not found in DB"
        assert row["status"] == "pending_approval"

    @pytest.mark.asyncio
    async def test_invalid_status_rejected(self, db):
        repo = TradeRepository(db)
        with pytest.raises(ValueError, match="invalid status"):
            await repo.create_pending_trade(
                {
                    "ticker": "MNQ",
                    "direction": "long",
                    "entry_price": Decimal("21450.00"),
                    "trading_account": "Test",
                    "quantity": 1,
                },
                status="open",  # invalid value — repo raises ValueError at runtime
            )


class TestActivatePendingApprovalToPending:
    @pytest.mark.asyncio
    async def test_cas_pending_approval_to_pending_succeeds(self, db):
        trade_id = await _insert_pending_approval_via_repo(db)
        repo = TradeRepository(db)

        row = await repo.activate_pending_approval_to_pending(trade_id)

        assert row is not None
        assert row["status"] == "pending"
        # Verify in DB
        post = await db.fetchrow("SELECT status FROM keryx_trades WHERE id = $1", trade_id)
        assert post["status"] == "pending"

    @pytest.mark.asyncio
    async def test_cas_miss_when_already_pending_returns_none(self, db):
        trade_id = await _insert_pending_approval_via_repo(db)
        repo = TradeRepository(db)
        # First call promotes successfully.
        first = await repo.activate_pending_approval_to_pending(trade_id)
        assert first is not None and first["status"] == "pending"

        # Second call must no-op (CAS miss — status no longer pending_approval).
        second = await repo.activate_pending_approval_to_pending(trade_id)
        assert second is None

    @pytest.mark.asyncio
    async def test_cas_miss_when_trade_does_not_exist(self, db):
        repo = TradeRepository(db)
        result = await repo.activate_pending_approval_to_pending(uuid4())
        assert result is None


class TestRevertPendingToPendingApproval:
    @pytest.mark.asyncio
    async def test_cas_pending_to_pending_approval_succeeds(self, db):
        trade_id = await _insert_pending_approval_via_repo(db)
        repo = TradeRepository(db)
        await repo.activate_pending_approval_to_pending(trade_id)

        reverted = await repo.revert_pending_to_pending_approval(trade_id)

        assert reverted is not None
        assert reverted["status"] == "pending_approval"
        post = await db.fetchrow("SELECT status FROM keryx_trades WHERE id = $1", trade_id)
        assert post["status"] == "pending_approval"

    @pytest.mark.asyncio
    async def test_cas_miss_when_already_cancelled_returns_none(self, db):
        trade_id = await _insert_pending_approval_via_repo(db)
        repo = TradeRepository(db)
        # Cancel directly (simulates a concurrent cancel).
        await db.execute(
            "UPDATE keryx_trades SET status='cancelled', closed_at=NOW() WHERE id=$1",
            trade_id,
        )

        result = await repo.revert_pending_to_pending_approval(trade_id)
        assert result is None


class TestUpdatePendingApprovalEntryPrice:
    @pytest.mark.asyncio
    async def test_updates_entry_price_on_pending_approval(self, db):
        trade_id = await _insert_pending_approval_via_repo(db, entry_price=21450.00)
        repo = TradeRepository(db)

        new_price = Decimal("21425.50")
        updated = await repo.update_pending_approval_entry_price(trade_id, new_price)

        assert updated is not None
        assert updated["entry_price"] == new_price
        post = await db.fetchrow("SELECT entry_price FROM keryx_trades WHERE id = $1", trade_id)
        assert post["entry_price"] == new_price

    @pytest.mark.asyncio
    async def test_cas_miss_when_status_not_pending_approval(self, db):
        trade_id = await _insert_pending_approval_via_repo(db)
        repo = TradeRepository(db)
        # Promote out of pending_approval first.
        await repo.activate_pending_approval_to_pending(trade_id)

        result = await repo.update_pending_approval_entry_price(trade_id, Decimal("99999.99"))
        assert result is None
        # entry_price must be unchanged.
        post = await db.fetchrow("SELECT entry_price FROM keryx_trades WHERE id = $1", trade_id)
        assert post["entry_price"] == Decimal("21450.00")
