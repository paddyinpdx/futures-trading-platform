"""Unit tests for TradeOrderIbkrRepository.

Tests use a real PostgreSQL database via testcontainers, with each test
isolated via transaction rollback (db fixture).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest

from repositories.trade_orders_ibkr import TradeOrderIbkrInput, TradeOrderIbkrRepository


def _input(
    *,
    ibkr_perm_id: int,
    order_id: int,
    status: str = "Submitted",
    submitted_at: datetime | None = None,
    trade_id=None,
    quantity: float = 1.0,
    limit_price: float | None = 6000.0,
    filled_qty: float = 0.0,
    remaining_qty: float = 1.0,
    avg_fill_price: float | None = None,
) -> TradeOrderIbkrInput:
    """Build a minimal TradeOrderIbkrInput for tests.

    Post-migration 145: the input shape uses the new prefixed names
    (`ibkr_order_id` / `keryx_trade_id` / `ibkr_parent_order_id`). The
    OCA columns were dropped — native brackets handle the no-naked
    invariant via the IBKR primitive, not via OCA groups.
    """
    when = submitted_at or datetime.now(timezone.utc)
    return {
        "ibkr_perm_id": ibkr_perm_id,
        "ibkr_order_id": order_id,
        "keryx_trade_id": trade_id,
        "ticker": "MNQ",
        "contract_ticker": "MNQM6",
        "action": "BUY",
        "order_type": "LMT",
        "quantity": quantity,
        "limit_price": limit_price,
        "aux_price": None,
        "tif": "GTC",
        "ibkr_parent_order_id": None,
        "transmit": True,
        "outside_rth": False,
        "status": status,
        "filled_qty": filled_qty,
        "remaining_qty": remaining_qty,
        "avg_fill_price": avg_fill_price,
        "submitted_at": when,
        "last_status_at": when,
    }


@pytest.mark.asyncio
async def test_upsert_inserts_new_row(db):
    repo = TradeOrderIbkrRepository(db)

    row_id = await repo.upsert(_input(ibkr_perm_id=1001, order_id=42))

    assert row_id is not None
    fetched = await db.fetchrow(
        "SELECT ibkr_perm_id, ibkr_order_id, status FROM trade_orders_ibkr WHERE id = $1",
        row_id,
    )
    assert fetched["ibkr_perm_id"] == 1001
    assert fetched["ibkr_order_id"] == 42
    assert fetched["status"] == "Submitted"


@pytest.mark.asyncio
async def test_upsert_idempotent_on_ibkr_perm_id(db):
    """Second upsert with same ibkr_perm_id rolls forward into the same row, doesn't duplicate."""
    repo = TradeOrderIbkrRepository(db)

    first_id = await repo.upsert(_input(ibkr_perm_id=2001, order_id=100, status="Submitted"))
    second_id = await repo.upsert(
        _input(
            ibkr_perm_id=2001,
            order_id=100,
            status="Filled",
            filled_qty=1.0,
            remaining_qty=0.0,
            avg_fill_price=6005.0,
        )
    )

    assert first_id == second_id
    count = await db.fetchval(
        "SELECT COUNT(*) FROM trade_orders_ibkr WHERE ibkr_perm_id = $1", 2001
    )
    assert count == 1
    row = await db.fetchrow(
        "SELECT status, filled_qty, avg_fill_price FROM trade_orders_ibkr WHERE ibkr_perm_id = $1",
        2001,
    )
    assert row["status"] == "Filled"
    assert float(row["filled_qty"]) == 1.0
    assert float(row["avg_fill_price"]) == 6005.0


@pytest.mark.asyncio
async def test_upsert_preserves_trade_id_when_subsequent_event_lacks_it(db):
    """If a later event upserts with trade_id=None (e.g., status change before
    backfill), the previously-linked trade_id must NOT be wiped out."""
    repo = TradeOrderIbkrRepository(db)
    trade_id = await _insert_trade(db)

    await repo.upsert(_input(ibkr_perm_id=3001, order_id=200, trade_id=trade_id))
    await repo.upsert(_input(ibkr_perm_id=3001, order_id=200, status="Filled", trade_id=None))

    fetched = await db.fetchrow(
        "SELECT keryx_trade_id FROM trade_orders_ibkr WHERE ibkr_perm_id = $1", 3001
    )
    assert fetched["keryx_trade_id"] == trade_id


@pytest.mark.asyncio
async def test_get_by_trade_id_returns_in_submitted_order(db):
    repo = TradeOrderIbkrRepository(db)
    trade_id = await _insert_trade(db)

    base = datetime.now(timezone.utc)
    await repo.upsert(
        _input(
            ibkr_perm_id=6001,
            order_id=500,
            trade_id=trade_id,
            submitted_at=base + timedelta(seconds=2),
        )
    )
    await repo.upsert(_input(ibkr_perm_id=6002, order_id=501, trade_id=trade_id, submitted_at=base))

    rows = await repo.get_by_trade_id(trade_id)

    assert [r["ibkr_perm_id"] for r in rows] == [6002, 6001]


@pytest.mark.asyncio
async def test_get_by_date_filters_to_trading_session_in_pt(db):
    repo = TradeOrderIbkrRepository(db)

    # Two orders on the target PT date, one on a different PT date.
    target_pt = datetime(2026, 5, 5, 9, 30, tzinfo=timezone.utc)  # 2:30 AM PT (still 5/4 PT)
    later_pt = datetime(2026, 5, 5, 16, 30, tzinfo=timezone.utc)  # 9:30 AM PT (5/5 PT)
    other_pt = datetime(2026, 5, 7, 16, 30, tzinfo=timezone.utc)

    await repo.upsert(_input(ibkr_perm_id=7001, order_id=600, submitted_at=later_pt))
    await repo.upsert(_input(ibkr_perm_id=7002, order_id=601, submitted_at=other_pt))
    await repo.upsert(_input(ibkr_perm_id=7003, order_id=602, submitted_at=target_pt))

    rows = await repo.get_by_date(later_pt.astimezone().date())

    ibkr_perm_ids = {r["ibkr_perm_id"] for r in rows}
    assert 7001 in ibkr_perm_ids
    assert 7002 not in ibkr_perm_ids


async def _insert_trade(db):
    """Insert a minimal trade row so keryx_trade_id FK is satisfiable."""
    trade_id = uuid4()
    await db.execute(
        """
        INSERT INTO trades (
            id, ticker, direction, entry_price, trading_account, status,
            remaining_quantity, initial_quantity, opened_at
        )
        VALUES ($1, 'MNQ', 'long', $2, 'TwsTest', 'open', 1, 1, NOW())
        """,
        trade_id,
        Decimal("6000.00"),
    )
    return trade_id
