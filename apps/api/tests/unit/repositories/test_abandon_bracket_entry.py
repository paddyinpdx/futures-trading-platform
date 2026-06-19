"""Unit tests for ``TradeRepository.abandon_bracket_entry``.

The primitive behind the partial bracket-entry rejection fix
(plans/partial-bracket-entry-rejection.md, incident a2ecf700). It must drop a
dead bracket's quantity from its trade EXACTLY once, gated on the per-bracket
``entry_abandoned_at`` CAS, so the racing rejection event and first-fill-wins
cancel can never double-decrement.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from repositories.trades import TradeRepository


async def _seed_trade_with_brackets(db, *, status: str = "pending", n: int = 2):
    """A trade of N 1-lot brackets (initial_quantity = remaining = N)."""
    trade_id = uuid4()
    await db.execute(
        """
        INSERT INTO keryx_trades (
            id, ticker, direction, entry_price, trading_account,
            status, opened_at, exit_settings, remaining_quantity, initial_quantity
        ) VALUES ($1, 'MNQ', 'long', 6000.00, 'Test', $2, NOW(),
                  '{"stop_loss": {"price": 5990.00}}'::jsonb, $3, $3)
        """,
        trade_id,
        status,
        n,
    )
    bracket_ids = []
    for i in range(n):
        row = await db.fetchrow(
            "INSERT INTO keryx_brackets (trade_id, tp_rank, quantity) "
            "VALUES ($1, $2, 1) RETURNING id",
            trade_id,
            i + 1,
        )
        bracket_ids.append(row["id"])
    return trade_id, bracket_ids


async def _qty(db, trade_id):
    row = await db.fetchrow(
        "SELECT initial_quantity, remaining_quantity FROM keryx_trades WHERE id = $1",
        trade_id,
    )
    return int(row["initial_quantity"]), int(row["remaining_quantity"])


class TestAbandonBracketEntry:
    @pytest.mark.asyncio
    async def test_winning_call_decrements_and_marks(self, db):
        repo = TradeRepository(db)
        trade_id, brackets = await _seed_trade_with_brackets(db)

        new_initial = await repo.abandon_bracket_entry(trade_id, brackets[0])

        assert new_initial == 1
        assert await _qty(db, trade_id) == (1, 1)
        marker = await db.fetchval(
            "SELECT entry_abandoned_at FROM keryx_brackets WHERE id = $1", brackets[0]
        )
        assert marker is not None

    @pytest.mark.asyncio
    async def test_second_call_is_noop(self, db):
        repo = TradeRepository(db)
        trade_id, brackets = await _seed_trade_with_brackets(db)

        first = await repo.abandon_bracket_entry(trade_id, brackets[0])
        second = await repo.abandon_bracket_entry(trade_id, brackets[0])

        assert first == 1
        assert second is None
        assert await _qty(db, trade_id) == (1, 1)

    @pytest.mark.asyncio
    async def test_abandoning_all_brackets_reaches_zero(self, db):
        repo = TradeRepository(db)
        trade_id, brackets = await _seed_trade_with_brackets(db)

        await repo.abandon_bracket_entry(trade_id, brackets[0])
        last = await repo.abandon_bracket_entry(trade_id, brackets[1])

        assert last == 0
        assert await _qty(db, trade_id) == (0, 0)

    @pytest.mark.asyncio
    async def test_non_resizeable_status_does_not_decrement(self, db):
        repo = TradeRepository(db)
        trade_id, brackets = await _seed_trade_with_brackets(db, status="closed")

        result = await repo.abandon_bracket_entry(trade_id, brackets[0])

        assert result is None
        assert await _qty(db, trade_id) == (2, 2)
