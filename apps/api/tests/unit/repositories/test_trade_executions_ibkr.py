"""
Unit tests for IbkrExecutionsRepository.

Tests upsert, update_commission, get_by_trade_id, get_by_date,
get_open_position_fills, and related TradeRepository methods
using testcontainers with auto-rollback transactions.
"""

from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from domain.types import IbkrExecutionInput
from repositories.ibkr_executions import IbkrExecutionsRepository
from repositories.trades import TradeRepository

from tests.unit.conftest import insert_test_trade


def _make_execution_data(
    *,
    keryx_trade_id=None,
    ibkr_exec_id=None,
    ibkr_order_id=100,
    ibkr_perm_id=200,
    acct_number="DU12345",
    ticker="MES",
    side="BUY",
    quantity=1.0,
    price=6000.0,
    avg_price=6000.0,
    cum_qty=1.0,
    exchange="CME",
    order_ref=None,
    commission=None,
    commission_currency=None,
    realized_pnl=None,
    executed_at=None,
) -> IbkrExecutionInput:
    """Build an execution data dict with sensible defaults."""
    return {
        "keryx_trade_id": keryx_trade_id,
        "ibkr_exec_id": ibkr_exec_id or f"exec-{uuid4().hex[:8]}",
        "ibkr_order_id": ibkr_order_id,
        "ibkr_perm_id": ibkr_perm_id,
        "acct_number": acct_number,
        "ticker": ticker,
        "side": side,
        "quantity": quantity,
        "price": price,
        "avg_price": avg_price,
        "cum_qty": cum_qty,
        "exchange": exchange,
        "order_ref": order_ref,
        "commission": commission,
        "commission_currency": commission_currency,
        "realized_pnl": realized_pnl,
        "executed_at": executed_at or datetime(2026, 2, 10, 15, 30, 0, tzinfo=timezone.utc),
    }


class TestUpsert:
    """Tests for upsert() — insert and ON CONFLICT behavior."""

    @pytest.mark.asyncio
    async def test_insert_new_execution(self, db):
        """Inserting a new execution returns the row ID and stores all fields."""
        repo = IbkrExecutionsRepository(db)
        data = _make_execution_data(
            ibkr_exec_id="exec-new-001",
            ibkr_order_id=101,
            side="BUY",
            quantity=2.0,
            price=6050.25,
            avg_price=6050.25,
            exchange="GLOBEX",
        )

        row_id = await repo.upsert(data)
        assert row_id is not None

        # Verify stored data
        row = await db.fetchrow(
            "SELECT * FROM ibkr_executions WHERE ibkr_exec_id = $1",
            "exec-new-001",
        )
        assert row is not None
        assert row["ibkr_order_id"] == 101
        assert row["side"] == "BUY"
        assert row["quantity"] == Decimal("2.00")
        assert row["price"] == Decimal("6050.2500")
        assert row["exchange"] == "GLOBEX"
        assert row["keryx_trade_id"] is None  # No trade linked
        assert row["commission"] is None  # Not yet received

    @pytest.mark.asyncio
    async def test_insert_with_trade_id(self, db):
        """Execution linked to a Keryx trade stores the FK correctly."""
        repo = IbkrExecutionsRepository(db)
        trade_id_str = await insert_test_trade(db, ibkr_entry_order_id=101)
        trade_uuid = (
            await db.fetchrow("SELECT id FROM keryx_trades WHERE id = $1::uuid", trade_id_str)
        )["id"]

        data = _make_execution_data(keryx_trade_id=trade_uuid, ibkr_order_id=101)
        row_id = await repo.upsert(data)
        assert row_id is not None

        row = await db.fetchrow("SELECT keryx_trade_id FROM ibkr_executions WHERE id = $1", row_id)
        assert row["keryx_trade_id"] == trade_uuid

    @pytest.mark.asyncio
    async def test_upsert_updates_commission_on_conflict(self, db):
        """Re-upserting same ibkr_exec_id updates commission fields (ON CONFLICT)."""
        repo = IbkrExecutionsRepository(db)
        ibkr_exec_id = "exec-conflict-001"

        # First insert — no commission
        data = _make_execution_data(ibkr_exec_id=ibkr_exec_id)
        await repo.upsert(data)

        row = await db.fetchrow(
            "SELECT commission, realized_pnl FROM ibkr_executions WHERE ibkr_exec_id = $1",
            ibkr_exec_id,
        )
        assert row["commission"] is None
        assert row["realized_pnl"] is None

        # Second upsert — with commission
        data2 = _make_execution_data(
            ibkr_exec_id=ibkr_exec_id,
            commission=2.50,
            commission_currency="USD",
            realized_pnl=125.00,
        )
        await repo.upsert(data2)

        row = await db.fetchrow(
            "SELECT commission, commission_currency, realized_pnl FROM ibkr_executions WHERE ibkr_exec_id = $1",
            ibkr_exec_id,
        )
        assert row["commission"] == Decimal("2.5000")
        assert row["commission_currency"] == "USD"
        assert row["realized_pnl"] == Decimal("125.0000")

    @pytest.mark.asyncio
    async def test_upsert_does_not_overwrite_commission_with_null(self, db):
        """COALESCE logic: re-upserting with NULL commission keeps existing value."""
        repo = IbkrExecutionsRepository(db)
        ibkr_exec_id = "exec-coalesce-001"

        # Insert with commission
        data = _make_execution_data(
            ibkr_exec_id=ibkr_exec_id,
            commission=3.25,
            commission_currency="USD",
            realized_pnl=50.0,
        )
        await repo.upsert(data)

        # Re-upsert without commission (simulates execution details arriving again)
        data2 = _make_execution_data(ibkr_exec_id=ibkr_exec_id)
        await repo.upsert(data2)

        row = await db.fetchrow(
            "SELECT commission, commission_currency, realized_pnl FROM ibkr_executions WHERE ibkr_exec_id = $1",
            ibkr_exec_id,
        )
        assert row["commission"] == Decimal("3.2500"), (
            "Commission should not be overwritten with NULL"
        )
        assert row["commission_currency"] == "USD"
        assert row["realized_pnl"] == Decimal("50.0000")

    @pytest.mark.asyncio
    async def test_upsert_updates_trade_id_on_conflict(self, db):
        """Re-upserting with a trade_id links an orphan execution to a trade."""
        repo = IbkrExecutionsRepository(db)
        ibkr_exec_id = "exec-orphan-link-001"

        # Insert as orphan (no trade_id)
        data = _make_execution_data(ibkr_exec_id=ibkr_exec_id, keryx_trade_id=None)
        await repo.upsert(data)

        row = await db.fetchrow(
            "SELECT keryx_trade_id FROM ibkr_executions WHERE ibkr_exec_id = $1", ibkr_exec_id
        )
        assert row["keryx_trade_id"] is None

        # Re-upsert with trade_id
        trade_id_str = await insert_test_trade(db)
        trade_uuid = (
            await db.fetchrow("SELECT id FROM keryx_trades WHERE id = $1::uuid", trade_id_str)
        )["id"]

        data2 = _make_execution_data(ibkr_exec_id=ibkr_exec_id, keryx_trade_id=trade_uuid)
        await repo.upsert(data2)

        row = await db.fetchrow(
            "SELECT keryx_trade_id FROM ibkr_executions WHERE ibkr_exec_id = $1", ibkr_exec_id
        )
        assert row["keryx_trade_id"] == trade_uuid

    @pytest.mark.asyncio
    async def test_ibkr_exec_id_uniqueness(self, db):
        """Two inserts with different ibkr_exec_ids create separate rows."""
        repo = IbkrExecutionsRepository(db)
        await repo.upsert(_make_execution_data(ibkr_exec_id="exec-a"))
        await repo.upsert(_make_execution_data(ibkr_exec_id="exec-b"))

        count = await db.fetchval(
            "SELECT COUNT(*) FROM ibkr_executions WHERE ibkr_exec_id IN ($1, $2)",
            "exec-a",
            "exec-b",
        )
        assert count == 2


class TestUpdateCommission:
    """Tests for update_commission() — async commission report updates."""

    @pytest.mark.asyncio
    async def test_updates_existing_execution(self, db):
        """update_commission sets commission, currency, and realized_pnl."""
        repo = IbkrExecutionsRepository(db)
        ibkr_exec_id = "exec-comm-001"
        await repo.upsert(_make_execution_data(ibkr_exec_id=ibkr_exec_id))

        updated = await repo.update_commission(
            ibkr_exec_id=ibkr_exec_id,
            commission=1.85,
            commission_currency="USD",
            realized_pnl=-25.50,
        )
        assert updated is True

        row = await db.fetchrow(
            "SELECT commission, commission_currency, realized_pnl FROM ibkr_executions WHERE ibkr_exec_id = $1",
            ibkr_exec_id,
        )
        assert row["commission"] == Decimal("1.8500")
        assert row["commission_currency"] == "USD"
        assert row["realized_pnl"] == Decimal("-25.5000")

    @pytest.mark.asyncio
    async def test_returns_false_for_nonexistent(self, db):
        """update_commission returns False when ibkr_exec_id doesn't exist."""
        repo = IbkrExecutionsRepository(db)
        updated = await repo.update_commission(
            ibkr_exec_id="nonexistent-exec",
            commission=1.0,
            commission_currency="USD",
            realized_pnl=None,
        )
        assert updated is False

    @pytest.mark.asyncio
    async def test_updates_with_null_realized_pnl(self, db):
        """update_commission handles NULL realized_pnl (e.g. for entry fills)."""
        repo = IbkrExecutionsRepository(db)
        ibkr_exec_id = "exec-comm-null-pnl"
        await repo.upsert(_make_execution_data(ibkr_exec_id=ibkr_exec_id))

        updated = await repo.update_commission(
            ibkr_exec_id=ibkr_exec_id,
            commission=2.00,
            commission_currency="USD",
            realized_pnl=None,
        )
        assert updated is True

        row = await db.fetchrow(
            "SELECT commission, realized_pnl FROM ibkr_executions WHERE ibkr_exec_id = $1",
            ibkr_exec_id,
        )
        assert row["commission"] == Decimal("2.0000")
        assert row["realized_pnl"] is None


class TestGetByTradeId:
    """Tests for get_by_trade_id() — per-trade fill lookup."""

    @pytest.mark.asyncio
    async def test_returns_executions_for_trade(self, db):
        """get_by_trade_id returns all fills linked to a trade, ordered by executed_at."""
        repo = IbkrExecutionsRepository(db)
        trade_id_str = await insert_test_trade(db)
        trade_uuid = (
            await db.fetchrow("SELECT id FROM keryx_trades WHERE id = $1::uuid", trade_id_str)
        )["id"]

        # Insert two fills at different times
        await repo.upsert(
            _make_execution_data(
                keryx_trade_id=trade_uuid,
                ibkr_exec_id="fill-trade-1",
                side="BUY",
                price=6000.0,
                executed_at=datetime(2026, 2, 10, 15, 30, 0, tzinfo=timezone.utc),
            )
        )
        await repo.upsert(
            _make_execution_data(
                keryx_trade_id=trade_uuid,
                ibkr_exec_id="fill-trade-2",
                side="SELL",
                price=6010.0,
                executed_at=datetime(2026, 2, 10, 16, 0, 0, tzinfo=timezone.utc),
            )
        )

        results = await repo.get_by_trade_id(trade_uuid)
        assert len(results) == 2
        assert results[0]["ibkr_exec_id"] == "fill-trade-1"
        assert results[1]["ibkr_exec_id"] == "fill-trade-2"
        assert results[0]["side"] == "BUY"
        assert results[1]["side"] == "SELL"
        assert results[0]["price"] == Decimal("6000.0000")
        assert results[1]["price"] == Decimal("6010.0000")

    @pytest.mark.asyncio
    async def test_returns_empty_for_trade_with_no_fills(self, db):
        """get_by_trade_id returns empty list when no fills exist for trade."""
        repo = IbkrExecutionsRepository(db)
        trade_id_str = await insert_test_trade(db)
        trade_uuid = (
            await db.fetchrow("SELECT id FROM keryx_trades WHERE id = $1::uuid", trade_id_str)
        )["id"]

        results = await repo.get_by_trade_id(trade_uuid)
        assert results == []

    @pytest.mark.asyncio
    async def test_does_not_return_other_trades_fills(self, db):
        """get_by_trade_id only returns fills for the requested trade."""
        repo = IbkrExecutionsRepository(db)
        trade_a = await insert_test_trade(db)
        trade_b = await insert_test_trade(db)
        uuid_a = (await db.fetchrow("SELECT id FROM keryx_trades WHERE id = $1::uuid", trade_a))[
            "id"
        ]
        uuid_b = (await db.fetchrow("SELECT id FROM keryx_trades WHERE id = $1::uuid", trade_b))[
            "id"
        ]

        await repo.upsert(_make_execution_data(keryx_trade_id=uuid_a, ibkr_exec_id="fill-a"))
        await repo.upsert(_make_execution_data(keryx_trade_id=uuid_b, ibkr_exec_id="fill-b"))

        results = await repo.get_by_trade_id(uuid_a)
        assert len(results) == 1
        assert results[0]["ibkr_exec_id"] == "fill-a"


class TestGetByDate:
    """Tests for get_by_date() — day-level fill query."""

    @pytest.mark.asyncio
    async def test_returns_fills_for_date(self, db):
        """get_by_date returns fills matching the target date and ticker."""
        repo = IbkrExecutionsRepository(db)

        # Insert fill on 2026-02-10 (UTC 15:30 = PT 07:30)
        await repo.upsert(
            _make_execution_data(
                ibkr_exec_id="date-fill-1",
                ticker="MES",
                executed_at=datetime(2026, 2, 10, 15, 30, 0, tzinfo=timezone.utc),
            )
        )
        # Insert fill on different date
        await repo.upsert(
            _make_execution_data(
                ibkr_exec_id="date-fill-other",
                ticker="MES",
                executed_at=datetime(2026, 2, 11, 15, 30, 0, tzinfo=timezone.utc),
            )
        )

        results = await repo.get_by_date(date(2026, 2, 10))
        assert len(results) == 1
        assert results[0]["ibkr_exec_id"] == "date-fill-1"

    @pytest.mark.asyncio
    async def test_returns_all_tickers(self, db):
        """get_by_date returns fills for all tickers on the date."""
        repo = IbkrExecutionsRepository(db)
        ts = datetime(2026, 2, 10, 15, 30, 0, tzinfo=timezone.utc)

        await repo.upsert(
            _make_execution_data(ibkr_exec_id="ticker-mes", ticker="MES", executed_at=ts)
        )
        await repo.upsert(
            _make_execution_data(ibkr_exec_id="ticker-mnq", ticker="MNQ", executed_at=ts)
        )

        results = await repo.get_by_date(date(2026, 2, 10))
        assert len(results) == 2
        tickers = {r["ticker"] for r in results}
        assert tickers == {"MES", "MNQ"}

    @pytest.mark.asyncio
    async def test_returns_empty_for_date_with_no_fills(self, db):
        """get_by_date returns empty list when no fills exist for the date."""
        repo = IbkrExecutionsRepository(db)
        results = await repo.get_by_date(date(2099, 1, 1))
        assert results == []

    @pytest.mark.asyncio
    async def test_ordered_by_executed_at(self, db):
        """get_by_date returns fills ordered by execution time ascending."""
        repo = IbkrExecutionsRepository(db)

        await repo.upsert(
            _make_execution_data(
                ibkr_exec_id="order-2",
                executed_at=datetime(2026, 2, 10, 17, 0, 0, tzinfo=timezone.utc),
            )
        )
        await repo.upsert(
            _make_execution_data(
                ibkr_exec_id="order-1",
                executed_at=datetime(2026, 2, 10, 15, 0, 0, tzinfo=timezone.utc),
            )
        )

        results = await repo.get_by_date(date(2026, 2, 10))
        assert len(results) == 2
        assert results[0]["ibkr_exec_id"] == "order-1"
        assert results[1]["ibkr_exec_id"] == "order-2"


class TestGetDailyPnl:
    """Tests for get_daily_pnl() — aggregated daily P&L and unlinked fill count."""

    @pytest.mark.asyncio
    async def test_returns_zeros_for_date_with_no_fills(self, db):
        """Date with no fills returns zero P&L and zero unlinked count."""
        repo = IbkrExecutionsRepository(db)
        result = await repo.get_daily_pnl(date(2099, 1, 1))

        assert result.realized_pnl == 0.0
        assert result.commission == 0.0
        assert result.net_pnl == 0.0
        assert result.points == 0.0
        assert result.unlinked_fill_count == 0

    @pytest.mark.asyncio
    async def test_sums_realized_pnl_and_commission(self, db):
        """Multiple fills on same date: P&L and commission are summed correctly."""
        repo = IbkrExecutionsRepository(db)
        ts = datetime(2026, 2, 10, 15, 30, 0, tzinfo=timezone.utc)

        await repo.upsert(
            _make_execution_data(
                ibkr_exec_id="pnl-fill-1",
                realized_pnl=100.0,
                commission=2.50,
                commission_currency="USD",
                executed_at=ts,
            )
        )
        await repo.upsert(
            _make_execution_data(
                ibkr_exec_id="pnl-fill-2",
                realized_pnl=50.0,
                commission=2.50,
                commission_currency="USD",
                executed_at=datetime(2026, 2, 10, 16, 0, 0, tzinfo=timezone.utc),
            )
        )

        result = await repo.get_daily_pnl(date(2026, 2, 10))
        assert result.realized_pnl == 150.0
        assert result.commission == 5.0
        assert result.net_pnl == 145.0

    @pytest.mark.asyncio
    async def test_net_pnl_is_realized_minus_commission(self, db):
        """net_pnl = realized_pnl - commission."""
        repo = IbkrExecutionsRepository(db)
        await repo.upsert(
            _make_execution_data(
                ibkr_exec_id="net-calc",
                realized_pnl=200.0,
                commission=8.25,
                commission_currency="USD",
                executed_at=datetime(2026, 2, 10, 15, 30, 0, tzinfo=timezone.utc),
            )
        )

        result = await repo.get_daily_pnl(date(2026, 2, 10))
        assert result.net_pnl == pytest.approx(191.75)

    @pytest.mark.asyncio
    async def test_aggregates_all_tickers(self, db):
        """Fills from all tickers are included in the P&L."""
        repo = IbkrExecutionsRepository(db)
        ts = datetime(2026, 2, 10, 15, 30, 0, tzinfo=timezone.utc)

        await repo.upsert(
            _make_execution_data(
                ibkr_exec_id="pnl-mes",
                ticker="MES",
                realized_pnl=100.0,
                commission=2.0,
                commission_currency="USD",
                executed_at=ts,
            )
        )
        await repo.upsert(
            _make_execution_data(
                ibkr_exec_id="pnl-mnq",
                ticker="MNQ",
                realized_pnl=500.0,
                commission=3.0,
                commission_currency="USD",
                executed_at=ts,
            )
        )

        result = await repo.get_daily_pnl(date(2026, 2, 10))
        assert result.realized_pnl == 600.0
        assert result.commission == 5.0
        assert result.net_pnl == 595.0

    @pytest.mark.asyncio
    async def test_filters_by_date(self, db):
        """Only fills on the target date (in PT) are included."""
        repo = IbkrExecutionsRepository(db)

        await repo.upsert(
            _make_execution_data(
                ibkr_exec_id="pnl-day-10",
                realized_pnl=100.0,
                commission=2.0,
                commission_currency="USD",
                executed_at=datetime(2026, 2, 10, 15, 30, 0, tzinfo=timezone.utc),
            )
        )
        await repo.upsert(
            _make_execution_data(
                ibkr_exec_id="pnl-day-11",
                realized_pnl=999.0,
                commission=9.0,
                commission_currency="USD",
                executed_at=datetime(2026, 2, 11, 15, 30, 0, tzinfo=timezone.utc),
            )
        )

        result = await repo.get_daily_pnl(date(2026, 2, 10))
        assert result.realized_pnl == 100.0

    @pytest.mark.asyncio
    async def test_unlinked_fill_count_all_unlinked(self, db):
        """Fills with trade_id IS NULL are counted as unlinked."""
        repo = IbkrExecutionsRepository(db)
        ts = datetime(2026, 2, 10, 15, 30, 0, tzinfo=timezone.utc)

        # Two orphan fills (no trade_id)
        await repo.upsert(
            _make_execution_data(ibkr_exec_id="orphan-1", keryx_trade_id=None, executed_at=ts)
        )
        await repo.upsert(
            _make_execution_data(
                ibkr_exec_id="orphan-2",
                keryx_trade_id=None,
                executed_at=datetime(2026, 2, 10, 16, 0, 0, tzinfo=timezone.utc),
            )
        )

        result = await repo.get_daily_pnl(date(2026, 2, 10))
        assert result.unlinked_fill_count == 2

    @pytest.mark.asyncio
    async def test_unlinked_fill_count_mixed(self, db):
        """Mix of linked and unlinked fills: only unlinked are counted."""
        repo = IbkrExecutionsRepository(db)
        ts = datetime(2026, 2, 10, 15, 30, 0, tzinfo=timezone.utc)

        # Create a trade to link to
        trade_id_str = await insert_test_trade(db)
        trade_uuid = (
            await db.fetchrow("SELECT id FROM keryx_trades WHERE id = $1::uuid", trade_id_str)
        )["id"]

        # Linked fill
        await repo.upsert(
            _make_execution_data(
                ibkr_exec_id="linked-fill",
                keryx_trade_id=trade_uuid,
                executed_at=ts,
            )
        )
        # Unlinked fill
        await repo.upsert(
            _make_execution_data(
                ibkr_exec_id="unlinked-fill",
                keryx_trade_id=None,
                executed_at=datetime(2026, 2, 10, 16, 0, 0, tzinfo=timezone.utc),
            )
        )

        result = await repo.get_daily_pnl(date(2026, 2, 10))
        assert result.unlinked_fill_count == 1

    @pytest.mark.asyncio
    async def test_unlinked_fill_count_all_linked(self, db):
        """All fills linked to trades: unlinked count is zero."""
        repo = IbkrExecutionsRepository(db)
        trade_id_str = await insert_test_trade(db)
        trade_uuid = (
            await db.fetchrow("SELECT id FROM keryx_trades WHERE id = $1::uuid", trade_id_str)
        )["id"]

        await repo.upsert(
            _make_execution_data(
                ibkr_exec_id="all-linked",
                keryx_trade_id=trade_uuid,
                executed_at=datetime(2026, 2, 10, 15, 30, 0, tzinfo=timezone.utc),
            )
        )

        result = await repo.get_daily_pnl(date(2026, 2, 10))
        assert result.unlinked_fill_count == 0

    @pytest.mark.asyncio
    async def test_unlinked_count_includes_all_tickers(self, db):
        """Unlinked fill count includes all tickers."""
        repo = IbkrExecutionsRepository(db)
        ts = datetime(2026, 2, 10, 15, 30, 0, tzinfo=timezone.utc)

        await repo.upsert(
            _make_execution_data(
                ibkr_exec_id="orphan-mes", ticker="MES", keryx_trade_id=None, executed_at=ts
            )
        )
        await repo.upsert(
            _make_execution_data(
                ibkr_exec_id="orphan-mnq", ticker="MNQ", keryx_trade_id=None, executed_at=ts
            )
        )

        result = await repo.get_daily_pnl(date(2026, 2, 10))
        assert result.unlinked_fill_count == 2

    @pytest.mark.asyncio
    async def test_handles_negative_pnl(self, db):
        """Losing day: negative realized_pnl is summed correctly."""
        repo = IbkrExecutionsRepository(db)
        ts = datetime(2026, 2, 10, 15, 30, 0, tzinfo=timezone.utc)

        await repo.upsert(
            _make_execution_data(
                ibkr_exec_id="loss-fill-1",
                realized_pnl=-200.0,
                commission=5.0,
                commission_currency="USD",
                executed_at=ts,
            )
        )
        await repo.upsert(
            _make_execution_data(
                ibkr_exec_id="loss-fill-2",
                realized_pnl=50.0,
                commission=5.0,
                commission_currency="USD",
                executed_at=datetime(2026, 2, 10, 16, 0, 0, tzinfo=timezone.utc),
            )
        )

        result = await repo.get_daily_pnl(date(2026, 2, 10))
        assert result.realized_pnl == -150.0
        assert result.commission == 10.0
        assert result.net_pnl == -160.0

    @pytest.mark.asyncio
    async def test_null_pnl_and_commission_treated_as_zero(self, db):
        """Fills with NULL realized_pnl and NULL commission → treated as 0 by COALESCE."""
        repo = IbkrExecutionsRepository(db)
        await repo.upsert(
            _make_execution_data(
                ibkr_exec_id="null-fields",
                realized_pnl=None,
                commission=None,
                executed_at=datetime(2026, 2, 10, 15, 30, 0, tzinfo=timezone.utc),
            )
        )

        result = await repo.get_daily_pnl(date(2026, 2, 10))
        assert result.realized_pnl == 0.0
        assert result.commission == 0.0
        assert result.net_pnl == 0.0


class TestFindByOrderId:
    """Tests for TradeRepository.find_by_order_id()."""

    @pytest.mark.asyncio
    async def test_finds_trade_by_ibkr_entry_order_id(self, db):
        """find_by_order_id matches on ibkr_entry_order_id."""
        trade_id_str = await insert_test_trade(db, ibkr_entry_order_id=12345)
        repo = TradeRepository(db)

        trade = await repo.find_by_order_id(12345)
        assert trade is not None
        assert str(trade["id"]) == trade_id_str

    @pytest.mark.asyncio
    async def test_finds_trade_by_ibkr_stop_order_id(self, db):
        """find_by_order_id matches on ibkr_stop_order_id."""
        trade_id_str = await insert_test_trade(db, ibkr_stop_order_id=67890)
        repo = TradeRepository(db)

        trade = await repo.find_by_order_id(67890)
        assert trade is not None
        assert str(trade["id"]) == trade_id_str

    @pytest.mark.asyncio
    async def test_returns_none_for_unknown_order_id(self, db):
        """find_by_order_id returns None when no trade has this order_id."""
        repo = TradeRepository(db)
        trade = await repo.find_by_order_id(99999)
        assert trade is None

    @pytest.mark.asyncio
    async def test_finds_trade_by_exit_order_id(self, db):
        """find_by_order_id matches trades via keryx_orders exit legs.

        Post-migration 145: Keryx-issued exit orders live on
        keryx_orders with order_role='exit' (replaces the dropped
        trades.exit_order_ids[] array).
        """
        trade_id_str = await insert_test_trade(db, ibkr_entry_order_id=10000)
        repo = TradeRepository(db)
        trade_uuid = UUID(trade_id_str)

        # Insert an exit-leg intent row.
        bracket = await db.fetchrow(
            "SELECT id FROM keryx_brackets WHERE trade_id = $1 LIMIT 1", trade_uuid
        )
        await db.execute(
            """
            INSERT INTO keryx_orders (
                trade_id, bracket_id, order_role, order_type,
                intended_quantity, tif, ibkr_order_id
            ) VALUES ($1, $2, 'exit', 'MKT', 1, 'GTC', 77777)
            """,
            trade_uuid,
            bracket["id"],
        )

        trade = await repo.find_by_order_id(77777)
        assert trade is not None
        assert str(trade["id"]) == trade_id_str

    @pytest.mark.asyncio
    async def test_finds_trade_with_multiple_exit_order_ids(self, db):
        """find_by_order_id matches any exit-leg intent row across brackets.

        Multi-bracket trades carry one exit-leg row per bracket (UNIQUE on
        (bracket_id, order_role) enforces one exit per bracket); both must
        resolve to the same trade.
        """
        trade_id_str = await insert_test_trade(db, ibkr_entry_order_id=10001)
        repo = TradeRepository(db)
        trade_uuid = UUID(trade_id_str)

        # Add a second bracket so we can attach two exit-leg rows.
        await db.execute(
            """
            INSERT INTO keryx_brackets (trade_id, tp_rank, quantity)
            VALUES ($1, 2, 1)
            """,
            trade_uuid,
        )
        brackets = await db.fetch(
            "SELECT id FROM keryx_brackets WHERE trade_id = $1 ORDER BY tp_rank",
            trade_uuid,
        )
        for b, oid in zip(brackets, (111, 222), strict=True):
            await db.execute(
                """
                INSERT INTO keryx_orders (
                    trade_id, bracket_id, order_role, order_type,
                    intended_quantity, tif, ibkr_order_id
                ) VALUES ($1, $2, 'exit', 'MKT', 1, 'GTC', $3)
                """,
                trade_uuid,
                b["id"],
                oid,
            )

        trade1 = await repo.find_by_order_id(111)
        assert trade1 is not None
        assert str(trade1["id"]) == trade_id_str

        trade2 = await repo.find_by_order_id(222)
        assert trade2 is not None
        assert str(trade2["id"]) == trade_id_str

    @pytest.mark.asyncio
    async def test_matches_closed_trade(self, db):
        """find_by_order_id matches closed trades (for late fill reconciliation)."""
        trade_id_str = await insert_test_trade(db, ibkr_entry_order_id=55555, status="closed")
        repo = TradeRepository(db)

        trade = await repo.find_by_order_id(55555)
        assert trade is not None
        assert str(trade["id"]) == trade_id_str

    @pytest.mark.asyncio
    async def test_matches_cancelled_trade_via_exit_order_id(self, db):
        """Cancelled trades retain orderId attribution.

        Post-migration 145: the exit-leg intent row on keryx_orders
        outlives the trade's status transition to 'cancelled', so a late
        market-exit fill still resolves to the right trade.
        """
        trade_id_str = await insert_test_trade(db, status="cancelled", ibkr_entry_order_id=99001)
        repo = TradeRepository(db)
        trade_uuid = UUID(trade_id_str)
        bracket = await db.fetchrow(
            "SELECT id FROM keryx_brackets WHERE trade_id = $1 LIMIT 1", trade_uuid
        )
        await db.execute(
            """
            INSERT INTO keryx_orders (
                trade_id, bracket_id, order_role, order_type,
                intended_quantity, tif, ibkr_order_id
            ) VALUES ($1, $2, 'exit', 'MKT', 1, 'GTC', 15)
            """,
            trade_uuid,
            bracket["id"],
        )

        trade = await repo.find_by_order_id(15)
        assert trade is not None
        assert str(trade["id"]) == trade_id_str
        assert trade["status"] == "cancelled"

    @pytest.mark.asyncio
    async def test_prefers_open_trade_over_closed(self, db):
        """When both open and closed trades share an order ID, prefers the open one."""
        await insert_test_trade(db, ibkr_entry_order_id=66666, status="closed")
        open_id = await insert_test_trade(db, ibkr_entry_order_id=66666, status="open")
        repo = TradeRepository(db)

        trade = await repo.find_by_order_id(66666)
        assert trade is not None
        assert str(trade["id"]) == open_id

    @pytest.mark.asyncio
    async def test_prefers_newer_trade_when_orderid_collides_across_sessions(self, db):
        """TWS restarts its orderId counter daily; a fill for a fresh orderId must
        not be attributed to an old trade that happened to hold the same orderId.
        Older trade is closed; newer trade is also closed (mimicking a late fill
        arriving after the new trade already closed via its stop)."""
        old_opened = datetime(2026, 3, 26, 14, 41, tzinfo=timezone.utc)
        new_opened = datetime(2026, 4, 24, 4, 7, tzinfo=timezone.utc)
        await insert_test_trade(db, ibkr_entry_order_id=36, status="closed", opened_at=old_opened)
        new_id = await insert_test_trade(
            db, ibkr_entry_order_id=36, status="closed", opened_at=new_opened
        )
        repo = TradeRepository(db)

        trade = await repo.find_by_order_id(36)
        assert trade is not None
        assert str(trade["id"]) == new_id

    @pytest.mark.asyncio
    async def test_newer_trade_wins_even_when_older_is_open(self, db):
        """Recency beats status preference — an old still-open trade that shares
        an orderId with a just-created trade (same session, edge case) should
        still defer to the newer trade. Protects against the common case of
        orderId collision across daily TWS restarts where the stale trade
        might still be marked 'open' due to unrelated bugs."""
        old_opened = datetime(2026, 3, 26, 14, 41, tzinfo=timezone.utc)
        new_opened = datetime(2026, 4, 24, 4, 7, tzinfo=timezone.utc)
        await insert_test_trade(db, ibkr_entry_order_id=27, status="open", opened_at=old_opened)
        new_id = await insert_test_trade(
            db, ibkr_entry_order_id=27, status="closed", opened_at=new_opened
        )
        repo = TradeRepository(db)

        trade = await repo.find_by_order_id(27)
        assert trade is not None
        assert str(trade["id"]) == new_id


class TestFindBracketByOrderId:
    """Tests for TradeRepository.find_bracket_by_order_id().

    The 2026-05-08 incident on trade aac28ad7 confirmed that without
    ORDER BY, a fresh fill on a TWS-recycled orderId could match a
    stale bracket from a prior trade — `on_entry_fill` then refused to
    promote bracket_state because the stale match's trade_id disagreed
    with the resolved trade.
    """

    @pytest.mark.asyncio
    async def test_finds_bracket_by_ibkr_entry_order_id(self, db):
        trade_id_str = await insert_test_trade(db, ibkr_entry_order_id=12345)
        repo = TradeRepository(db)

        bracket = await repo.find_bracket_by_order_id(12345)
        assert bracket is not None
        assert str(bracket["trade_id"]) == trade_id_str
        assert bracket["ibkr_entry_order_id"] == 12345

    @pytest.mark.asyncio
    async def test_returns_none_for_unknown_order_id(self, db):
        repo = TradeRepository(db)
        bracket = await repo.find_bracket_by_order_id(99999)
        assert bracket is None

    @pytest.mark.asyncio
    async def test_prefers_newer_trade_when_orderid_collides_across_sessions(self, db):
        """REGRESSION: 2026-05-08 prod bug on trade aac28ad7.

        TWS recycled orderId 9 / 12 on a new session. Without ORDER BY
        opened_at DESC, the lookup matched a stale bracket whose
        ``trade_id`` belonged to a closed trade from a prior session,
        so ``on_entry_fill``'s consistency check
        (``bracket['trade_id'] != passed_trade_id``) fired and the
        bracket never advanced from awaiting_entry.
        """
        old_opened = datetime(2026, 3, 26, 14, 41, tzinfo=timezone.utc)
        new_opened = datetime(2026, 4, 24, 4, 7, tzinfo=timezone.utc)
        # Old (closed) trade with the same orderId — would shadow without ordering
        await insert_test_trade(db, ibkr_entry_order_id=9, status="closed", opened_at=old_opened)
        new_id = await insert_test_trade(
            db, ibkr_entry_order_id=9, status="open", opened_at=new_opened
        )
        repo = TradeRepository(db)

        bracket = await repo.find_bracket_by_order_id(9)
        assert bracket is not None
        assert str(bracket["trade_id"]) == new_id, (
            f"must return the most-recent bracket holding orderId=9; "
            f"got trade_id={bracket['trade_id']}"
        )

    @pytest.mark.asyncio
    async def test_prefers_newer_trade_even_when_older_still_open(self, db):
        """Recency beats status — even if the old trade is somehow still
        marked 'open' (stale state from an unrelated bug), the newer
        trade owns the freshly-recycled orderId.
        """
        old_opened = datetime(2026, 3, 26, 14, 41, tzinfo=timezone.utc)
        new_opened = datetime(2026, 5, 8, 17, 2, tzinfo=timezone.utc)
        await insert_test_trade(db, ibkr_entry_order_id=12, status="open", opened_at=old_opened)
        new_id = await insert_test_trade(
            db, ibkr_entry_order_id=12, status="open", opened_at=new_opened
        )
        repo = TradeRepository(db)

        bracket = await repo.find_bracket_by_order_id(12)
        assert bracket is not None
        assert str(bracket["trade_id"]) == new_id


# NOTE: The pre-migration `TestAppendExitOrderId` class was deleted.
# Post-migration 145: trades.exit_order_ids[] was dropped; Keryx-issued
# exit orders now live on keryx_orders rows with order_role='exit'.
# Exit-order attribution is covered above in `test_finds_trade_by_exit_order_id`
# and friends, which insert directly into keryx_orders.


class TestReconcileExitPrice:
    """Tests for TradeRepository.reconcile_exit_price()."""

    @pytest.mark.asyncio
    async def test_reconciles_exit_price_and_pnl(self, db):
        """reconcile_exit_price updates exit_price, pnl_points, and trade_exits."""
        trade_id_str = await insert_test_trade(
            db,
            status="closed",
            entry_price=6000.0,
            direction="long",
            pnl_points=10.0,
            closed_at=datetime(2026, 2, 10, 14, 0, tzinfo=timezone.utc),
        )
        trade_uuid = (
            await db.fetchrow("SELECT id FROM keryx_trades WHERE id = $1::uuid", trade_id_str)
        )["id"]

        # Insert a trade_exits row (the final close)
        await db.execute(
            """
            INSERT INTO trade_exits (trade_id, exit_sequence, quantity, exit_price, exit_reason, pnl_points, closed_at)
            VALUES ($1, 1, 1, 6010.00, 'stop_loss', 10.0, $2)
            """,
            trade_uuid,
            datetime(2026, 2, 10, 14, 0, tzinfo=timezone.utc),
        )

        repo = TradeRepository(db)
        result = await repo.reconcile_exit_price(trade_uuid, 6012.50)

        assert result is not None
        assert result["exit_price"] == Decimal("6012.50")
        # pnl_points should be recalculated: (6012.50 - 6000) = 12.50
        assert result["pnl_points"] == Decimal("12.50")

        # Verify trade_exits row was also updated
        exit_row = await db.fetchrow(
            "SELECT exit_price, pnl_points FROM trade_exits WHERE trade_id = $1", trade_uuid
        )
        assert exit_row["exit_price"] == Decimal("6012.50")
        assert exit_row["pnl_points"] == Decimal("12.50")

    @pytest.mark.asyncio
    async def test_reconciles_short_direction(self, db):
        """reconcile_exit_price correctly handles short trades."""
        trade_id_str = await insert_test_trade(
            db,
            status="closed",
            entry_price=6000.0,
            direction="short",
            pnl_points=10.0,
            closed_at=datetime(2026, 2, 10, 14, 0, tzinfo=timezone.utc),
        )
        trade_uuid = (
            await db.fetchrow("SELECT id FROM keryx_trades WHERE id = $1::uuid", trade_id_str)
        )["id"]
        await db.execute(
            """
            INSERT INTO trade_exits (trade_id, exit_sequence, quantity, exit_price, exit_reason, pnl_points, closed_at)
            VALUES ($1, 1, 1, 5990.00, 'stop_loss', 10.0, $2)
            """,
            trade_uuid,
            datetime(2026, 2, 10, 14, 0, tzinfo=timezone.utc),
        )

        repo = TradeRepository(db)
        result = await repo.reconcile_exit_price(trade_uuid, 5985.00)

        assert result is not None
        assert result["exit_price"] == Decimal("5985.00")
        # pnl_points for short: (6000 - 5985) = 15.0
        assert result["pnl_points"] == Decimal("15.00")

    @pytest.mark.asyncio
    async def test_does_not_update_open_trade(self, db):
        """reconcile_exit_price returns None for open trades."""
        trade_id_str = await insert_test_trade(db, status="open")
        repo = TradeRepository(db)
        trade_uuid = (
            await db.fetchrow("SELECT id FROM keryx_trades WHERE id = $1::uuid", trade_id_str)
        )["id"]

        result = await repo.reconcile_exit_price(trade_uuid, 6010.50)

        assert result is None

    @pytest.mark.asyncio
    async def test_returns_none_for_nonexistent_trade(self, db):
        """reconcile_exit_price returns None for a nonexistent trade ID."""
        repo = TradeRepository(db)

        result = await repo.reconcile_exit_price(uuid4(), 6010.50)
        assert result is None


class TestLinkOrphanedFills:
    """Tests for link_orphaned_fills() — retroactive fill-to-trade linking."""

    @pytest.mark.asyncio
    async def test_links_orphaned_fill_by_order_id(self, db):
        """Orphaned fill matching order_id and time gets linked to trade."""
        repo = IbkrExecutionsRepository(db)
        trade_id = UUID(await insert_test_trade(db))
        opened_at = datetime(2026, 2, 10, 15, 0, 0, tzinfo=timezone.utc)

        # Insert orphaned fill (trade_id=None)
        data = _make_execution_data(
            ibkr_exec_id="orphan-001",
            ibkr_order_id=35,
            executed_at=datetime(2026, 2, 10, 15, 0, 5, tzinfo=timezone.utc),
        )
        await repo.upsert(data)

        linked = await repo.link_orphaned_fills(trade_id, [35], opened_at)
        assert linked == 1

        # Verify fill is now linked
        row = await db.fetchrow(
            "SELECT keryx_trade_id FROM ibkr_executions WHERE ibkr_exec_id = $1",
            "orphan-001",
        )
        assert row["keryx_trade_id"] == trade_id

    @pytest.mark.asyncio
    async def test_ignores_fills_before_since(self, db):
        """Fills executed before 'since' are not linked (stale session protection)."""
        repo = IbkrExecutionsRepository(db)
        trade_id = UUID(await insert_test_trade(db))
        opened_at = datetime(2026, 2, 10, 15, 0, 0, tzinfo=timezone.utc)

        # Insert fill from BEFORE opened_at (stale session)
        data = _make_execution_data(
            ibkr_exec_id="stale-001",
            ibkr_order_id=35,
            executed_at=datetime(2026, 2, 10, 14, 0, 0, tzinfo=timezone.utc),
        )
        await repo.upsert(data)

        linked = await repo.link_orphaned_fills(trade_id, [35], opened_at)
        assert linked == 0

        # Verify fill still orphaned
        row = await db.fetchrow(
            "SELECT keryx_trade_id FROM ibkr_executions WHERE ibkr_exec_id = $1",
            "stale-001",
        )
        assert row["keryx_trade_id"] is None

    @pytest.mark.asyncio
    async def test_skips_already_linked_fills(self, db):
        """Fills already linked to another trade are not re-linked."""
        repo = IbkrExecutionsRepository(db)
        trade_1 = UUID(await insert_test_trade(db))
        trade_2 = UUID(await insert_test_trade(db))
        opened_at = datetime(2026, 2, 10, 15, 0, 0, tzinfo=timezone.utc)

        # Insert fill already linked to trade_1
        data = _make_execution_data(
            ibkr_exec_id="linked-001",
            ibkr_order_id=35,
            keryx_trade_id=trade_1,
            executed_at=datetime(2026, 2, 10, 15, 0, 5, tzinfo=timezone.utc),
        )
        await repo.upsert(data)

        linked = await repo.link_orphaned_fills(trade_2, [35], opened_at)
        assert linked == 0

        # Verify fill still linked to trade_1
        row = await db.fetchrow(
            "SELECT keryx_trade_id FROM ibkr_executions WHERE ibkr_exec_id = $1",
            "linked-001",
        )
        assert row["keryx_trade_id"] == trade_1

    @pytest.mark.asyncio
    async def test_links_multiple_order_ids(self, db):
        """Links fills for both entry and stop order IDs."""
        repo = IbkrExecutionsRepository(db)
        trade_id = UUID(await insert_test_trade(db))
        opened_at = datetime(2026, 2, 10, 15, 0, 0, tzinfo=timezone.utc)

        # Entry fill
        await repo.upsert(
            _make_execution_data(
                ibkr_exec_id="entry-fill",
                ibkr_order_id=35,
                executed_at=datetime(2026, 2, 10, 15, 0, 5, tzinfo=timezone.utc),
            )
        )
        # Stop fill
        await repo.upsert(
            _make_execution_data(
                ibkr_exec_id="stop-fill",
                ibkr_order_id=36,
                executed_at=datetime(2026, 2, 10, 15, 30, 0, tzinfo=timezone.utc),
            )
        )

        linked = await repo.link_orphaned_fills(trade_id, [35, 36], opened_at)
        assert linked == 2

    @pytest.mark.asyncio
    async def test_empty_order_ids_returns_zero(self, db):
        """Empty order_ids list returns 0 without querying."""
        repo = IbkrExecutionsRepository(db)
        trade_id = UUID(await insert_test_trade(db))

        linked = await repo.link_orphaned_fills(
            trade_id, [], datetime(2026, 2, 10, 15, 0, 0, tzinfo=timezone.utc)
        )
        assert linked == 0


# =============================================================================
# Tests: get_order_vwap
# =============================================================================


class TestGetOrderVwap:
    """Tests for IbkrExecutionsRepository.get_order_vwap()."""

    @pytest.mark.asyncio
    async def test_single_fill_returns_price_as_vwap(self, db):
        """Single fill → VWAP equals fill price."""
        repo = IbkrExecutionsRepository(db)
        trade_id = UUID(await insert_test_trade(db))

        await repo.upsert(
            _make_execution_data(
                keryx_trade_id=trade_id,
                ibkr_order_id=251,
                price=24920.75,
                quantity=2.0,
                executed_at=datetime(2026, 3, 5, 19, 25, 4, tzinfo=timezone.utc),
            )
        )

        result = await repo.get_order_vwap(251, trade_id)
        assert result is not None
        assert result["vwap"] == pytest.approx(24920.75)
        assert result["total_qty"] == pytest.approx(2.0)

    @pytest.mark.asyncio
    async def test_multiple_fills_computes_correct_vwap(self, db):
        """Multiple partial fills → VWAP is quantity-weighted average."""
        repo = IbkrExecutionsRepository(db)
        trade_id = UUID(await insert_test_trade(db))

        # Recreate the exact MNQ scenario: order 251 filled as 2+6+1
        await repo.upsert(
            _make_execution_data(
                keryx_trade_id=trade_id,
                ibkr_exec_id="fill-251-a",
                ibkr_order_id=251,
                price=24920.75,
                quantity=2.0,
                executed_at=datetime(2026, 3, 5, 19, 25, 4, tzinfo=timezone.utc),
            )
        )
        await repo.upsert(
            _make_execution_data(
                keryx_trade_id=trade_id,
                ibkr_exec_id="fill-251-b",
                ibkr_order_id=251,
                price=24896.00,
                quantity=6.0,
                executed_at=datetime(2026, 3, 5, 19, 25, 9, tzinfo=timezone.utc),
            )
        )
        await repo.upsert(
            _make_execution_data(
                keryx_trade_id=trade_id,
                ibkr_exec_id="fill-251-c",
                ibkr_order_id=251,
                price=24896.00,
                quantity=1.0,
                executed_at=datetime(2026, 3, 5, 19, 25, 14, tzinfo=timezone.utc),
            )
        )

        result = await repo.get_order_vwap(251, trade_id)
        assert result is not None
        assert result["total_qty"] == pytest.approx(9.0)
        # VWAP = (2*24920.75 + 6*24896 + 1*24896) / 9 = 224417.50 / 9 ≈ 24935.28
        # Actually: (49841.50 + 149376.00 + 24896.00) / 9 = 224113.50 / 9 = 24901.50
        expected_vwap = (2 * 24920.75 + 6 * 24896.00 + 1 * 24896.00) / 9
        assert result["vwap"] == pytest.approx(expected_vwap, abs=0.01)

    @pytest.mark.asyncio
    async def test_no_fills_returns_none(self, db):
        """No fills for order → returns None."""
        repo = IbkrExecutionsRepository(db)
        result = await repo.get_order_vwap(99999, uuid4())
        assert result is None

    @pytest.mark.asyncio
    async def test_reused_order_id_scoped_by_trade(self, db):
        """IBKR Paper reuses order IDs — VWAP must be scoped to the correct trade."""
        repo = IbkrExecutionsRepository(db)
        trade_a = UUID(await insert_test_trade(db))
        trade_b = UUID(await insert_test_trade(db))

        # Same order_id (53) used by two different trades on different dates
        await repo.upsert(
            _make_execution_data(
                keryx_trade_id=trade_a,
                ibkr_exec_id="old-fill-53",
                ibkr_order_id=53,
                price=6938.00,
                quantity=2.0,
                executed_at=datetime(2026, 2, 25, 15, 6, 4, tzinfo=timezone.utc),
            )
        )
        await repo.upsert(
            _make_execution_data(
                keryx_trade_id=trade_b,
                ibkr_exec_id="new-fill-53",
                ibkr_order_id=53,
                price=6809.50,
                quantity=3.0,
                executed_at=datetime(2026, 3, 10, 18, 14, 44, tzinfo=timezone.utc),
            )
        )

        # trade_b's VWAP should be 6809.50, not contaminated by trade_a's fill
        result = await repo.get_order_vwap(53, trade_b)
        assert result is not None
        assert result["vwap"] == pytest.approx(6809.50)
        assert result["total_qty"] == pytest.approx(3.0)

        # trade_a's VWAP should be 6938.00
        result_a = await repo.get_order_vwap(53, trade_a)
        assert result_a is not None
        assert result_a["vwap"] == pytest.approx(6938.00)
        assert result_a["total_qty"] == pytest.approx(2.0)


# =============================================================================
# Tests: reconcile_exit_by_order_id
# =============================================================================


class TestReconcileExitByOrderId:
    """Tests for TradeRepository.reconcile_exit_by_order_id()."""

    @pytest.mark.asyncio
    async def test_matches_exit_row_by_order_id(self, db):
        """Exit row with matching exit_order_id is updated."""
        trade_id_str = await insert_test_trade(
            db,
            status="open",
            entry_price=24870.0,
            direction="long",
            quantity=12,
            remaining_quantity=3,
            initial_quantity=12,
        )
        trade_uuid = (
            await db.fetchrow("SELECT id FROM keryx_trades WHERE id = $1::uuid", trade_id_str)
        )["id"]

        # Insert two exit rows with different order IDs
        await db.execute(
            """
            INSERT INTO trade_exits (trade_id, exit_sequence, quantity, exit_price, exit_reason,
                                     pnl_points, closed_at, ibkr_exit_order_id)
            VALUES ($1, 1, 9, 24972.75, 'tp:remainder', 102.75, $2, 251)
            """,
            trade_uuid,
            datetime(2026, 3, 5, 19, 25, 4, tzinfo=timezone.utc),
        )
        await db.execute(
            """
            INSERT INTO trade_exits (trade_id, exit_sequence, quantity, exit_price, exit_reason,
                                     pnl_points, closed_at, ibkr_exit_order_id)
            VALUES ($1, 2, 3, 24970.50, 'tp:remainder', 100.50, $2, 252)
            """,
            trade_uuid,
            datetime(2026, 3, 5, 19, 25, 8, tzinfo=timezone.utc),
        )

        repo = TradeRepository(db)
        old_price = await repo.reconcile_exit_by_order_id(trade_uuid, 251, 24901.50)

        assert old_price is not None
        assert float(old_price) == 24972.75

        # Verify only the order-251 row was updated
        row_251 = await db.fetchrow(
            "SELECT exit_price, pnl_points FROM trade_exits WHERE trade_id = $1 AND ibkr_exit_order_id = 251",
            trade_uuid,
        )
        assert row_251["exit_price"] == Decimal("24901.50")
        assert row_251["pnl_points"] == Decimal("31.50")  # 24901.50 - 24870.0

        # Order-252 row unchanged
        row_252 = await db.fetchrow(
            "SELECT exit_price FROM trade_exits WHERE trade_id = $1 AND ibkr_exit_order_id = 252",
            trade_uuid,
        )
        assert row_252["exit_price"] == Decimal("24970.50")

    @pytest.mark.asyncio
    async def test_falls_back_to_latest_row_without_order_id(self, db):
        """Pre-migration exit rows (no exit_order_id) → falls back to latest row."""
        trade_id_str = await insert_test_trade(
            db,
            status="closed",
            entry_price=6000.0,
            direction="long",
            pnl_points=10.0,
            closed_at=datetime(2026, 2, 10, 14, 0, tzinfo=timezone.utc),
        )
        trade_uuid = (
            await db.fetchrow("SELECT id FROM keryx_trades WHERE id = $1::uuid", trade_id_str)
        )["id"]

        # Exit row without exit_order_id (pre-migration)
        await db.execute(
            """
            INSERT INTO trade_exits (trade_id, exit_sequence, quantity, exit_price, exit_reason,
                                     pnl_points, closed_at)
            VALUES ($1, 1, 1, 6010.00, 'stop_loss', 10.0, $2)
            """,
            trade_uuid,
            datetime(2026, 2, 10, 14, 0, tzinfo=timezone.utc),
        )

        repo = TradeRepository(db)
        old_price = await repo.reconcile_exit_by_order_id(trade_uuid, 101, 6012.50)

        assert old_price is not None
        assert float(old_price) == 6010.00

        row = await db.fetchrow(
            "SELECT exit_price, pnl_points FROM trade_exits WHERE trade_id = $1",
            trade_uuid,
        )
        assert row["exit_price"] == Decimal("6012.50")
        assert row["pnl_points"] == Decimal("12.50")

    @pytest.mark.asyncio
    async def test_short_direction_calculates_correctly(self, db):
        """Short trade reconciliation computes pnl as entry - exit."""
        trade_id_str = await insert_test_trade(
            db,
            status="closed",
            entry_price=6000.0,
            direction="short",
            pnl_points=10.0,
            closed_at=datetime(2026, 2, 10, 14, 0, tzinfo=timezone.utc),
        )
        trade_uuid = (
            await db.fetchrow("SELECT id FROM keryx_trades WHERE id = $1::uuid", trade_id_str)
        )["id"]

        await db.execute(
            """
            INSERT INTO trade_exits (trade_id, exit_sequence, quantity, exit_price, exit_reason,
                                     pnl_points, closed_at, ibkr_exit_order_id)
            VALUES ($1, 1, 1, 5990.00, 'stop_loss', 10.0, $2, 101)
            """,
            trade_uuid,
            datetime(2026, 2, 10, 14, 0, tzinfo=timezone.utc),
        )

        repo = TradeRepository(db)
        old_price = await repo.reconcile_exit_by_order_id(trade_uuid, 101, 5985.00)

        assert old_price is not None
        row = await db.fetchrow(
            "SELECT exit_price, pnl_points FROM trade_exits WHERE trade_id = $1",
            trade_uuid,
        )
        assert row["exit_price"] == Decimal("5985.00")
        assert row["pnl_points"] == Decimal("15.00")  # 6000 - 5985

    @pytest.mark.asyncio
    async def test_returns_none_for_nonexistent_trade(self, db):
        """Nonexistent trade → returns None."""
        repo = TradeRepository(db)
        result = await repo.reconcile_exit_by_order_id(uuid4(), 101, 6010.50)
        assert result is None


# =============================================================================
# Tests: recalculate_trade_pnl
# =============================================================================


class TestRecalculateTradePnl:
    """Tests for TradeRepository.recalculate_trade_pnl()."""

    @pytest.mark.asyncio
    async def test_aggregates_multiple_exit_rows(self, db):
        """Recalculates weighted pnl_points from all trade_exits rows."""
        trade_id_str = await insert_test_trade(
            db,
            status="closed",
            entry_price=24870.0,
            direction="long",
            quantity=12,
            initial_quantity=12,
            remaining_quantity=0,
            pnl_points=63.31,  # Stale value
            closed_at=datetime(2026, 3, 5, 19, 25, 8, tzinfo=timezone.utc),
        )
        trade_uuid = (
            await db.fetchrow("SELECT id FROM keryx_trades WHERE id = $1::uuid", trade_id_str)
        )["id"]

        # Exit 1: 9 contracts at corrected VWAP
        await db.execute(
            """
            INSERT INTO trade_exits (trade_id, exit_sequence, quantity, exit_price, exit_reason,
                                     pnl_points, closed_at, ibkr_exit_order_id)
            VALUES ($1, 1, 9, 24901.50, 'tp:remainder', 31.50, $2, 251)
            """,
            trade_uuid,
            datetime(2026, 3, 5, 19, 25, 4, tzinfo=timezone.utc),
        )
        # Exit 2: 3 contracts at corrected price
        await db.execute(
            """
            INSERT INTO trade_exits (trade_id, exit_sequence, quantity, exit_price, exit_reason,
                                     pnl_points, closed_at, ibkr_exit_order_id)
            VALUES ($1, 2, 3, 24896.00, 'tp:remainder', 26.00, $2, 252)
            """,
            trade_uuid,
            datetime(2026, 3, 5, 19, 25, 8, tzinfo=timezone.utc),
        )

        repo = TradeRepository(db)
        result = await repo.recalculate_trade_pnl(trade_uuid)

        assert result is not None
        # Expected pnl_dollars = (31.50 * 2 * 9) + (26.00 * 2 * 3) = 567 + 156 = 723
        # Expected pnl_points = 723 / (2 * 12) = 30.125
        # MES multiplier = 5, MNQ multiplier = 2. Our test trade is MES (default).
        # Actually MES multiplier is 5: pnl_dollars = (31.50*5*9) + (26.00*5*3) = 1417.5 + 390 = 1807.5
        # pnl_points = 1807.5 / (5 * 12) = 30.125
        assert float(result["pnl_points"]) == pytest.approx(30.13, abs=0.01)

        # Verify exit_price is weighted average
        # (24901.50*9 + 24896.00*3) / 12 = (224113.50 + 74688.00) / 12 ≈ 24900.12
        assert float(result["exit_price"]) == pytest.approx(24900.12, abs=0.02)

    @pytest.mark.asyncio
    async def test_single_exit_row(self, db):
        """Single exit row → pnl equals that row's pnl."""
        trade_id_str = await insert_test_trade(
            db,
            status="closed",
            entry_price=6000.0,
            direction="long",
            pnl_points=10.0,
            closed_at=datetime(2026, 2, 10, 14, 0, tzinfo=timezone.utc),
        )
        trade_uuid = (
            await db.fetchrow("SELECT id FROM keryx_trades WHERE id = $1::uuid", trade_id_str)
        )["id"]

        await db.execute(
            """
            INSERT INTO trade_exits (trade_id, exit_sequence, quantity, exit_price, exit_reason,
                                     pnl_points, closed_at)
            VALUES ($1, 1, 1, 6015.00, 'stop_loss', 15.0, $2)
            """,
            trade_uuid,
            datetime(2026, 2, 10, 14, 0, tzinfo=timezone.utc),
        )

        repo = TradeRepository(db)
        result = await repo.recalculate_trade_pnl(trade_uuid)

        assert result is not None
        assert float(result["pnl_points"]) == pytest.approx(15.0)
        assert float(result["exit_price"]) == pytest.approx(6015.0)

    @pytest.mark.asyncio
    async def test_returns_none_for_nonexistent_trade(self, db):
        """Nonexistent trade → returns None."""
        repo = TradeRepository(db)
        result = await repo.recalculate_trade_pnl(uuid4())
        assert result is None


# =============================================================================
# Tests: set_exit_order_id
# =============================================================================


class TestSetExitOrderId:
    """Tests for TradeRepository.set_exit_order_id()."""

    @pytest.mark.asyncio
    async def test_sets_order_id_on_exit_row(self, db):
        """Sets exit_order_id on a trade_exits row."""
        trade_id_str = await insert_test_trade(db, status="open")
        trade_uuid = (
            await db.fetchrow("SELECT id FROM keryx_trades WHERE id = $1::uuid", trade_id_str)
        )["id"]

        exit_id = uuid4()
        await db.execute(
            """
            INSERT INTO trade_exits (id, trade_id, exit_sequence, quantity, exit_price, exit_reason,
                                     pnl_points, closed_at)
            VALUES ($1, $2, 1, 3, 6010.00, 'tp:prior_rth_high', 10.0, $3)
            """,
            exit_id,
            trade_uuid,
            datetime(2026, 2, 10, 14, 0, tzinfo=timezone.utc),
        )

        repo = TradeRepository(db)
        await repo.set_exit_order_id(exit_id, 251)

        row = await db.fetchrow(
            "SELECT ibkr_exit_order_id FROM trade_exits WHERE id = $1",
            exit_id,
        )
        assert row["ibkr_exit_order_id"] == 251


# =============================================================================
# Tests: create_partial_exit with exit_order_id
# =============================================================================


class TestCreatePartialExitWithOrderId:
    """Tests that create_partial_exit stores exit_order_id."""

    @pytest.mark.asyncio
    async def test_stores_exit_order_id(self, db):
        """create_partial_exit with exit_order_id stores it in DB."""
        from repositories.trades import PartialExitInput

        trade_id_str = await insert_test_trade(db, status="open", quantity=5, remaining_quantity=5)
        trade_uuid = (
            await db.fetchrow("SELECT id FROM keryx_trades WHERE id = $1::uuid", trade_id_str)
        )["id"]

        repo = TradeRepository(db)
        exit_data = PartialExitInput(
            trade_id=trade_uuid,
            quantity=3,
            exit_price=6010.0,
            exit_reason="tp:remainder",
            pnl_points=10.0,
            closed_at=datetime(2026, 2, 10, 14, 0, tzinfo=timezone.utc),
            ibkr_exit_order_id=251,
        )
        result = await repo.create_partial_exit(exit_data)

        assert result["ibkr_exit_order_id"] == 251

        row = await db.fetchrow(
            "SELECT ibkr_exit_order_id FROM trade_exits WHERE trade_id = $1",
            trade_uuid,
        )
        assert row["ibkr_exit_order_id"] == 251

    @pytest.mark.asyncio
    async def test_stores_null_when_no_order_id(self, db):
        """create_partial_exit without exit_order_id stores NULL."""
        from repositories.trades import PartialExitInput

        trade_id_str = await insert_test_trade(db, status="open", quantity=5, remaining_quantity=5)
        trade_uuid = (
            await db.fetchrow("SELECT id FROM keryx_trades WHERE id = $1::uuid", trade_id_str)
        )["id"]

        repo = TradeRepository(db)
        exit_data = PartialExitInput(
            trade_id=trade_uuid,
            quantity=3,
            exit_price=6010.0,
            exit_reason="tp:remainder",
            pnl_points=10.0,
            closed_at=datetime(2026, 2, 10, 14, 0, tzinfo=timezone.utc),
        )
        result = await repo.create_partial_exit(exit_data)

        row = await db.fetchrow(
            "SELECT ibkr_exit_order_id FROM trade_exits WHERE id = $1",
            result["id"],
        )
        assert row["ibkr_exit_order_id"] is None


# =============================================================================
# Tests: Full multi-fill reconciliation scenario (the original bug)
# =============================================================================


class TestMultiFillReconciliationScenario:
    """
    End-to-end test recreating the trade 91669499 bug.

    12 contracts, 2 exit orders:
    - Order 251 (9 contracts): filled as 2@24920.75 + 6@24896 + 1@24896
    - Order 252 (3 contracts): filled as 3@24896

    Verifies that each exit row gets the correct VWAP and aggregate P&L is correct.
    """

    @pytest.mark.asyncio
    async def test_two_exit_orders_with_partial_fills(self, db):
        """Each exit order's fills produce correct VWAP per exit row."""
        exec_repo = IbkrExecutionsRepository(db)
        trade_repo = TradeRepository(db)

        trade_id_str = await insert_test_trade(
            db,
            ticker="MNQ",
            status="closed",
            entry_price=24869.88,
            direction="long",
            quantity=12,
            initial_quantity=12,
            remaining_quantity=0,
            pnl_points=63.31,  # Stale — will be corrected
            closed_at=datetime(2026, 3, 5, 19, 25, 8, tzinfo=timezone.utc),
        )
        trade_uuid = (
            await db.fetchrow("SELECT id FROM keryx_trades WHERE id = $1::uuid", trade_id_str)
        )["id"]

        # Exit row 1: 9 contracts via order 251 (initially at TP target price)
        await db.execute(
            """
            INSERT INTO trade_exits (trade_id, exit_sequence, quantity, exit_price, exit_reason,
                                     pnl_points, closed_at, ibkr_exit_order_id)
            VALUES ($1, 1, 9, 24972.75, 'tp:remainder', 102.87, $2, 251)
            """,
            trade_uuid,
            datetime(2026, 3, 5, 19, 25, 4, tzinfo=timezone.utc),
        )
        # Exit row 2: 3 contracts via order 252 (initially at TP target price)
        await db.execute(
            """
            INSERT INTO trade_exits (trade_id, exit_sequence, quantity, exit_price, exit_reason,
                                     pnl_points, closed_at, ibkr_exit_order_id)
            VALUES ($1, 2, 3, 24970.50, 'tp:remainder', 100.62, $2, 252)
            """,
            trade_uuid,
            datetime(2026, 3, 5, 19, 25, 8, tzinfo=timezone.utc),
        )

        # Store IBKR fills for order 251: 2@24920.75, 6@24896, 1@24896
        for ibkr_exec_id, price, qty in [
            ("fill-251-a", 24920.75, 2.0),
            ("fill-251-b", 24896.00, 6.0),
            ("fill-251-c", 24896.00, 1.0),
        ]:
            await exec_repo.upsert(
                _make_execution_data(
                    keryx_trade_id=trade_uuid,
                    ibkr_exec_id=ibkr_exec_id,
                    ibkr_order_id=251,
                    ticker="MNQ",
                    side="SLD",
                    price=price,
                    quantity=qty,
                    executed_at=datetime(2026, 3, 5, 19, 25, 4, tzinfo=timezone.utc),
                )
            )

        # Store IBKR fills for order 252: 3@24896
        await exec_repo.upsert(
            _make_execution_data(
                keryx_trade_id=trade_uuid,
                ibkr_exec_id="fill-252-a",
                ibkr_order_id=252,
                ticker="MNQ",
                side="SLD",
                price=24896.00,
                quantity=3.0,
                executed_at=datetime(2026, 3, 5, 19, 25, 19, tzinfo=timezone.utc),
            )
        )

        # Step 1: Compute VWAPs
        vwap_251 = await exec_repo.get_order_vwap(251, trade_uuid)
        vwap_252 = await exec_repo.get_order_vwap(252, trade_uuid)

        assert vwap_251 is not None
        expected_vwap_251 = (2 * 24920.75 + 6 * 24896.00 + 1 * 24896.00) / 9
        assert vwap_251["vwap"] == pytest.approx(expected_vwap_251, abs=0.01)
        assert vwap_252 is not None
        assert vwap_252["vwap"] == pytest.approx(24896.00)

        # Step 2: Reconcile each exit row
        old_251 = await trade_repo.reconcile_exit_by_order_id(trade_uuid, 251, vwap_251["vwap"])
        old_252 = await trade_repo.reconcile_exit_by_order_id(trade_uuid, 252, vwap_252["vwap"])

        assert float(old_251) == pytest.approx(24972.75)
        assert float(old_252) == pytest.approx(24970.50)

        # Step 3: Recalculate aggregate P&L
        result = await trade_repo.recalculate_trade_pnl(trade_uuid)

        assert result is not None

        # Verify exit rows are correct
        rows = await db.fetch(
            "SELECT exit_sequence, exit_price, pnl_points, quantity FROM trade_exits "
            "WHERE trade_id = $1 ORDER BY exit_sequence",
            trade_uuid,
        )
        assert len(rows) == 2

        # Exit 1: 9 contracts at VWAP ≈ 24901.50
        assert float(rows[0]["exit_price"]) == pytest.approx(expected_vwap_251, abs=0.01)
        assert float(rows[0]["pnl_points"]) == pytest.approx(expected_vwap_251 - 24869.88, abs=0.01)

        # Exit 2: 3 contracts at 24896.00
        assert float(rows[1]["exit_price"]) == pytest.approx(24896.00)
        assert float(rows[1]["pnl_points"]) == pytest.approx(24896.00 - 24869.88, abs=0.01)

        # Verify aggregate P&L on trades row
        # MNQ multiplier = 2
        # Total pnl_dollars = (31.62 * 2 * 9) + (26.12 * 2 * 3) = 569.16 + 156.72 = 725.88
        # pnl_points = 725.88 / (2 * 12) = 30.245
        pnl_251 = expected_vwap_251 - 24869.88
        pnl_252 = 24896.00 - 24869.88
        expected_total_pnl_dollars = (pnl_251 * 2 * 9) + (pnl_252 * 2 * 3)
        expected_pnl_points = expected_total_pnl_dollars / (2 * 12)
        assert float(result["pnl_points"]) == pytest.approx(expected_pnl_points, abs=0.01)


# =============================================================================
# Tests: get_open_position_fills
# =============================================================================


class TestGetOpenTradeFills:
    """Tests for get_open_trade_fills() — fills from open/closing Keryx trades."""

    @pytest.mark.asyncio
    async def test_returns_fills_from_open_trade(self, db):
        """Fills linked to an open trade are returned."""
        repo = IbkrExecutionsRepository(db)
        trade_id = UUID(await insert_test_trade(db, status="open"))

        await repo.upsert(
            _make_execution_data(
                keryx_trade_id=trade_id,
                ibkr_exec_id="open-fill-1",
                ibkr_order_id=10,
                ticker="MES",
                side="BOT",
                quantity=3.0,
                price=6000.00,
                executed_at=datetime(2026, 3, 10, 15, 0, 0, tzinfo=timezone.utc),
            )
        )

        fills = await repo.get_open_trade_fills()

        assert len(fills) == 1
        assert fills[0]["side"] == "BOT"
        assert float(fills[0]["quantity"]) == 3.0
        assert fills[0]["trade_direction"] == "long"
        assert fills[0]["trade_status"] == "open"

    @pytest.mark.asyncio
    async def test_returns_fills_from_closing_trade(self, db):
        """Fills linked to a closing trade are returned."""
        repo = IbkrExecutionsRepository(db)
        trade_id = UUID(await insert_test_trade(db, status="closing"))

        await repo.upsert(
            _make_execution_data(
                keryx_trade_id=trade_id,
                ibkr_exec_id="closing-fill-1",
                ibkr_order_id=11,
                ticker="MES",
                side="BOT",
                quantity=2.0,
                price=6050.00,
                executed_at=datetime(2026, 3, 10, 15, 0, 0, tzinfo=timezone.utc),
            )
        )

        fills = await repo.get_open_trade_fills()

        assert len(fills) == 1
        assert fills[0]["trade_status"] == "closing"

    @pytest.mark.asyncio
    async def test_excludes_closed_trade_fills(self, db):
        """Fills linked to closed trades are NOT returned."""
        repo = IbkrExecutionsRepository(db)
        closed_id = UUID(
            await insert_test_trade(
                db,
                status="closed",
                pnl_points=10.0,
                closed_at=datetime(2026, 3, 10, 16, 0, 0, tzinfo=timezone.utc),
            )
        )
        open_id = UUID(await insert_test_trade(db, status="open"))

        await repo.upsert(
            _make_execution_data(
                keryx_trade_id=closed_id,
                ibkr_exec_id="closed-fill",
                ibkr_order_id=20,
                ticker="MES",
                side="BOT",
                quantity=1.0,
                price=6000.00,
                executed_at=datetime(2026, 3, 10, 14, 0, 0, tzinfo=timezone.utc),
            )
        )
        await repo.upsert(
            _make_execution_data(
                keryx_trade_id=open_id,
                ibkr_exec_id="open-fill",
                ibkr_order_id=21,
                ticker="MES",
                side="BOT",
                quantity=2.0,
                price=6010.00,
                executed_at=datetime(2026, 3, 10, 15, 0, 0, tzinfo=timezone.utc),
            )
        )

        fills = await repo.get_open_trade_fills()

        assert len(fills) == 1
        assert fills[0]["ibkr_exec_id"] == "open-fill"

    @pytest.mark.asyncio
    async def test_excludes_orphaned_fills(self, db):
        """Fills with no trade_id are NOT returned (INNER JOIN)."""
        repo = IbkrExecutionsRepository(db)

        await repo.upsert(
            _make_execution_data(
                keryx_trade_id=None,
                ibkr_exec_id="orphan-fill",
                ibkr_order_id=30,
                ticker="MES",
                side="BOT",
                quantity=1.0,
                price=6000.00,
                executed_at=datetime(2026, 3, 10, 15, 0, 0, tzinfo=timezone.utc),
            )
        )

        fills = await repo.get_open_trade_fills()
        assert fills == []

    @pytest.mark.asyncio
    async def test_multi_ticker_returns_all(self, db):
        """Fills from open trades across multiple tickers are all returned."""
        repo = IbkrExecutionsRepository(db)
        mes_trade = UUID(await insert_test_trade(db, ticker="MES", status="open"))
        mnq_trade = UUID(
            await insert_test_trade(db, ticker="MNQ", status="open", entry_price=24000.0)
        )

        await repo.upsert(
            _make_execution_data(
                keryx_trade_id=mes_trade,
                ibkr_exec_id="mes-open-fill",
                ibkr_order_id=40,
                ticker="MES",
                side="BOT",
                quantity=3.0,
                price=6000.00,
                executed_at=datetime(2026, 3, 10, 15, 0, 0, tzinfo=timezone.utc),
            )
        )
        await repo.upsert(
            _make_execution_data(
                keryx_trade_id=mnq_trade,
                ibkr_exec_id="mnq-open-fill",
                ibkr_order_id=41,
                ticker="MNQ",
                side="BOT",
                quantity=2.0,
                price=24000.00,
                executed_at=datetime(2026, 3, 10, 15, 30, 0, tzinfo=timezone.utc),
            )
        )

        fills = await repo.get_open_trade_fills()

        assert len(fills) == 2
        tickers = {f["ticker"] for f in fills}
        assert tickers == {"MES", "MNQ"}

    @pytest.mark.asyncio
    async def test_enriched_with_trade_context(self, db):
        """Fills include trade_direction, trade_entry_price, trade_status."""
        repo = IbkrExecutionsRepository(db)
        trade_id = UUID(
            await insert_test_trade(db, direction="short", entry_price=6100.0, status="open")
        )

        await repo.upsert(
            _make_execution_data(
                keryx_trade_id=trade_id,
                ibkr_exec_id="ctx-fill",
                ibkr_order_id=50,
                ticker="MES",
                side="SLD",
                quantity=2.0,
                price=6100.00,
                executed_at=datetime(2026, 3, 10, 15, 0, 0, tzinfo=timezone.utc),
            )
        )

        fills = await repo.get_open_trade_fills()

        assert len(fills) == 1
        assert fills[0]["trade_direction"] == "short"
        assert float(fills[0]["trade_entry_price"]) == 6100.0
        assert fills[0]["trade_status"] == "open"

    @pytest.mark.asyncio
    async def test_ordered_by_executed_at(self, db):
        """Fills are returned in chronological order."""
        repo = IbkrExecutionsRepository(db)
        trade_id = UUID(await insert_test_trade(db, status="open"))

        await repo.upsert(
            _make_execution_data(
                keryx_trade_id=trade_id,
                ibkr_exec_id="later-fill",
                ibkr_order_id=60,
                ticker="MES",
                side="BOT",
                quantity=1.0,
                price=6010.00,
                executed_at=datetime(2026, 3, 10, 16, 0, 0, tzinfo=timezone.utc),
            )
        )
        await repo.upsert(
            _make_execution_data(
                keryx_trade_id=trade_id,
                ibkr_exec_id="earlier-fill",
                ibkr_order_id=61,
                ticker="MES",
                side="BOT",
                quantity=1.0,
                price=6000.00,
                executed_at=datetime(2026, 3, 10, 14, 0, 0, tzinfo=timezone.utc),
            )
        )

        fills = await repo.get_open_trade_fills()

        assert len(fills) == 2
        assert fills[0]["ibkr_exec_id"] == "earlier-fill"
        assert fills[1]["ibkr_exec_id"] == "later-fill"

    @pytest.mark.asyncio
    async def test_excludes_backtest_trade_fills(self, db):
        """Fills linked to backtest trades are NOT returned."""
        from tests.unit.conftest import insert_backtest_run

        repo = IbkrExecutionsRepository(db)
        backtest_run_id = str(uuid4())
        await insert_backtest_run(db, run_id=backtest_run_id)
        trade_id = UUID(await insert_test_trade(db, status="open", backtest_run_id=backtest_run_id))

        await repo.upsert(
            _make_execution_data(
                keryx_trade_id=trade_id,
                ibkr_exec_id="bt-fill",
                ibkr_order_id=70,
                ticker="MES",
                side="BOT",
                quantity=1.0,
                price=6000.00,
                executed_at=datetime(2026, 3, 10, 15, 0, 0, tzinfo=timezone.utc),
            )
        )

        fills = await repo.get_open_trade_fills()
        assert fills == []

    @pytest.mark.asyncio
    async def test_no_open_trades_returns_empty(self, db):
        """When no open/closing trades exist, returns empty list."""
        repo = IbkrExecutionsRepository(db)
        fills = await repo.get_open_trade_fills()
        assert fills == []


# =============================================================================
# Tests: attribute_fills_to_trade — idempotent attribution
# =============================================================================


class TestAttributeFillsToTrade:
    """``attribute_fills_to_trade`` claims unattributed fills and is idempotent
    for fills already attributed to the same trade. Fills attributed to
    OTHER trades are never overwritten — that's a hard race the caller
    detects via ``returned < requested``.
    """

    @pytest.mark.asyncio
    async def test_claims_unattributed_fills(self, db):
        """Newly attributing NULL trade_id fills returns the count claimed."""
        repo = IbkrExecutionsRepository(db)
        trade_id = UUID(await insert_test_trade(db, status="open"))

        row_id_a = await repo.upsert(_make_execution_data(ibkr_exec_id="ex-A", ibkr_order_id=900))
        row_id_b = await repo.upsert(_make_execution_data(ibkr_exec_id="ex-B", ibkr_order_id=901))
        assert row_id_a is not None and row_id_b is not None

        claimed = await repo.attribute_fills_to_trade(trade_id, [row_id_a, row_id_b])
        assert claimed == 2, f"both unattributed fills must be claimed; got {claimed}"

        rows = await db.fetch(
            "SELECT keryx_trade_id FROM ibkr_executions WHERE id = ANY($1)",
            [row_id_a, row_id_b],
        )
        assert all(r["keryx_trade_id"] == trade_id for r in rows), (
            f"both rows must now be attributed to {trade_id}; got {[r['keryx_trade_id'] for r in rows]}"
        )

    @pytest.mark.asyncio
    async def test_idempotent_for_same_trade(self, db):
        """Re-attributing fills already linked to this trade returns full count.

        The eager-fill path attributes at fill time; the reconciler later
        calls attribute_fills_to_trade on the same set during auto-close.
        Without idempotent semantics that second call would return 0,
        and the caller's strict equality check would bail.
        """
        repo = IbkrExecutionsRepository(db)
        trade_id = UUID(await insert_test_trade(db, status="open"))

        row_id = await repo.upsert(
            _make_execution_data(keryx_trade_id=trade_id, ibkr_exec_id="ex-pre", ibkr_order_id=910)
        )
        assert row_id is not None

        claimed = await repo.attribute_fills_to_trade(trade_id, [row_id])
        assert claimed == 1, (
            f"already-attributed-to-this-trade fill must count as claimed; got {claimed}"
        )

    @pytest.mark.asyncio
    async def test_does_not_overwrite_other_trade_attribution(self, db):
        """Fills attributed to a DIFFERENT trade are never re-claimed."""
        repo = IbkrExecutionsRepository(db)
        trade_a = UUID(await insert_test_trade(db, status="open"))
        trade_b = UUID(await insert_test_trade(db, status="open"))

        row_id = await repo.upsert(
            _make_execution_data(
                keryx_trade_id=trade_a, ibkr_exec_id="ex-conflict", ibkr_order_id=920
            )
        )
        assert row_id is not None

        claimed = await repo.attribute_fills_to_trade(trade_b, [row_id])
        assert claimed == 0, f"must not overwrite trade_a attribution; got {claimed}"

        row = await db.fetchrow("SELECT keryx_trade_id FROM ibkr_executions WHERE id = $1", row_id)
        assert row["keryx_trade_id"] == trade_a, (
            f"original attribution must be preserved; got {row['keryx_trade_id']}"
        )


# =============================================================================
# Tests: get_attributable_close_fills — query covers eager-attributed + null
# =============================================================================


class TestGetAttributableCloseFills:
    """``get_attributable_close_fills`` returns close-side fills the reconciler
    should consider for ``trade_id``: unattributed candidates plus fills
    already eagerly attributed to this same trade.
    """

    @pytest.mark.asyncio
    async def test_returns_unattributed_candidate(self, db):
        """An unattributed SLD fill on the right ticker since opened_at returns."""
        repo = IbkrExecutionsRepository(db)
        trade_id = UUID(await insert_test_trade(db, direction="long", status="open"))

        await repo.upsert(
            _make_execution_data(
                ibkr_exec_id="ex-null",
                ibkr_order_id=930,
                ticker="MES",
                side="SLD",
                quantity=1.0,
                executed_at=datetime(2026, 2, 11, 14, 0, 0, tzinfo=timezone.utc),
            )
        )

        fills = await repo.get_attributable_close_fills(
            trade_id=trade_id,
            contract_ticker=None,
            ticker="MES",
            direction="long",
            since=datetime(2026, 2, 10, 0, 0, 0, tzinfo=timezone.utc),
        )
        assert len(fills) == 1, f"unattributed candidate must be returned; got {fills}"
        assert fills[0]["ibkr_exec_id"] == "ex-null"
        assert fills[0]["keryx_trade_id"] is None

    @pytest.mark.asyncio
    async def test_returns_eagerly_attributed_to_this_trade(self, db):
        """Fills already attributed to this trade are still in the result set.

        Without this, the eager-attribution path would hide manual fills from
        the reconciler's auto-close-on-flat sweep.
        """
        repo = IbkrExecutionsRepository(db)
        trade_id = UUID(await insert_test_trade(db, direction="long", status="open"))

        await repo.upsert(
            _make_execution_data(
                keryx_trade_id=trade_id,
                ibkr_exec_id="ex-eager",
                ibkr_order_id=940,
                ticker="MES",
                side="SLD",
                quantity=1.0,
                executed_at=datetime(2026, 2, 11, 14, 5, 0, tzinfo=timezone.utc),
            )
        )

        fills = await repo.get_attributable_close_fills(
            trade_id=trade_id,
            contract_ticker=None,
            ticker="MES",
            direction="long",
            since=datetime(2026, 2, 10, 0, 0, 0, tzinfo=timezone.utc),
        )
        assert len(fills) == 1, (
            f"eagerly-attributed fill must be returned for the same trade; got {fills}"
        )
        assert fills[0]["ibkr_exec_id"] == "ex-eager"
        assert fills[0]["keryx_trade_id"] == trade_id

    @pytest.mark.asyncio
    async def test_excludes_fills_attributed_to_other_trade(self, db):
        """Fills attributed to a different open trade do NOT leak into our result."""
        repo = IbkrExecutionsRepository(db)
        trade_a = UUID(await insert_test_trade(db, direction="long", status="open"))
        trade_b = UUID(await insert_test_trade(db, direction="long", status="open"))

        await repo.upsert(
            _make_execution_data(
                keryx_trade_id=trade_b,
                ibkr_exec_id="ex-other",
                ibkr_order_id=950,
                ticker="MES",
                side="SLD",
                quantity=1.0,
                executed_at=datetime(2026, 2, 11, 14, 10, 0, tzinfo=timezone.utc),
            )
        )

        fills = await repo.get_attributable_close_fills(
            trade_id=trade_a,
            contract_ticker=None,
            ticker="MES",
            direction="long",
            since=datetime(2026, 2, 10, 0, 0, 0, tzinfo=timezone.utc),
        )
        assert fills == [], f"trade_a query must not see fills attributed to trade_b; got {fills}"

    @pytest.mark.asyncio
    async def test_excludes_keryx_issued_fills(self, db):
        """``client_id = 1`` (Keryx-issued) fills are filtered out."""
        repo = IbkrExecutionsRepository(db)
        trade_id = UUID(await insert_test_trade(db, direction="long", status="open"))

        # Keryx-issued (client_id=1) — must NOT match
        await db.execute(
            """
            INSERT INTO ibkr_executions (
                ibkr_exec_id, ibkr_order_id, ibkr_perm_id, acct_number, ticker, side, quantity,
                price, avg_price, cum_qty, exchange, executed_at, client_id, keryx_trade_id
            ) VALUES ($1, $2, $3, 'DU', 'MES', 'SLD', 1.0, 6010, 6010, 1.0, 'CME',
                      $4, 1, NULL)
            """,
            "ex-keryx",
            960,
            961,
            datetime(2026, 2, 11, 14, 15, 0, tzinfo=timezone.utc),
        )

        fills = await repo.get_attributable_close_fills(
            trade_id=trade_id,
            contract_ticker=None,
            ticker="MES",
            direction="long",
            since=datetime(2026, 2, 10, 0, 0, 0, tzinfo=timezone.utc),
        )
        assert fills == [], f"Keryx-issued fills (client_id=1) must be filtered out; got {fills}"


class TestGetRealizedPnlForTrade:
    """get_realized_pnl_for_trade returns (realized_pnl_dollars, fill_count).

    realized_pnl is async-populated via IBKR CommissionReport. The tuple
    semantics: callers use a non-None realized to mean "broker truth is
    ready" and fall back to derived P&L otherwise.
    """

    @pytest.mark.asyncio
    async def test_no_fills_returns_none_zero(self, db):
        repo = IbkrExecutionsRepository(db)
        trade_id = UUID(await insert_test_trade(db))
        realized, count = await repo.get_realized_pnl_for_trade(trade_id)
        assert realized is None
        assert count == 0

    @pytest.mark.asyncio
    async def test_fills_with_realized_pnl_returns_sum(self, db):
        repo = IbkrExecutionsRepository(db)
        trade_id = UUID(await insert_test_trade(db))
        await repo.upsert(
            _make_execution_data(
                keryx_trade_id=trade_id,
                ibkr_exec_id="rpnl-fill-1",
                side="BUY",
                realized_pnl=None,  # entry fills carry NULL realized_pnl
            )
        )
        await repo.upsert(
            _make_execution_data(
                keryx_trade_id=trade_id,
                ibkr_exec_id="rpnl-fill-2",
                side="SLD",
                commission=0.62,
                realized_pnl=125.50,
            )
        )
        await repo.upsert(
            _make_execution_data(
                keryx_trade_id=trade_id,
                ibkr_exec_id="rpnl-fill-3",
                side="SLD",
                commission=0.62,
                realized_pnl=32.00,
            )
        )

        realized, count = await repo.get_realized_pnl_for_trade(trade_id)
        # SUM ignores NULL — entry fill doesn't pull the sum to NULL. Both
        # closing fills carry commission (their reports landed), so broker
        # truth is complete.
        assert realized == 157.50
        assert count == 3

    @pytest.mark.asyncio
    async def test_closing_fill_missing_commission_returns_none(self, db):
        # A closing fill whose CommissionReport was dropped: realized landed on
        # the sibling but this one's commission/realized never arrived, so the
        # SUM is non-NULL yet understated. Broker truth is incomplete → None,
        # so the caller falls back to derived P&L (cc593d7c, 2026-06-04).
        repo = IbkrExecutionsRepository(db)
        trade_id = UUID(await insert_test_trade(db))
        await repo.upsert(
            _make_execution_data(
                keryx_trade_id=trade_id,
                ibkr_exec_id="drop-entry",
                side="BUY",
                commission=0.62,
                realized_pnl=None,
            )
        )
        await repo.upsert(
            _make_execution_data(
                keryx_trade_id=trade_id,
                ibkr_exec_id="drop-good-close",
                side="SLD",
                commission=0.62,
                realized_pnl=125.50,
            )
        )
        await repo.upsert(
            _make_execution_data(
                keryx_trade_id=trade_id,
                ibkr_exec_id="drop-missing-close",
                side="SLD",
                commission=None,  # dropped report
                realized_pnl=None,
            )
        )

        realized, count = await repo.get_realized_pnl_for_trade(trade_id)
        assert realized is None
        assert count == 3

    @pytest.mark.asyncio
    async def test_all_null_realized_pnl_returns_none(self, db):
        # Freshly-closed trade: fills are stored but CommissionReport
        # hasn't landed yet. SUM(NULL) = NULL → caller falls back to
        # derived P&L.
        repo = IbkrExecutionsRepository(db)
        trade_id = UUID(await insert_test_trade(db))
        await repo.upsert(
            _make_execution_data(
                keryx_trade_id=trade_id,
                ibkr_exec_id="pending-cr-1",
                side="BUY",
                realized_pnl=None,
            )
        )
        await repo.upsert(
            _make_execution_data(
                keryx_trade_id=trade_id,
                ibkr_exec_id="pending-cr-2",
                side="SLD",
                realized_pnl=None,
            )
        )

        realized, count = await repo.get_realized_pnl_for_trade(trade_id)
        assert realized is None
        assert count == 2

    @pytest.mark.asyncio
    async def test_other_trades_fills_excluded(self, db):
        repo = IbkrExecutionsRepository(db)
        target_trade = UUID(await insert_test_trade(db))
        other_trade = UUID(await insert_test_trade(db))

        await repo.upsert(
            _make_execution_data(
                keryx_trade_id=target_trade,
                ibkr_exec_id="target-1",
                realized_pnl=50.0,
            )
        )
        await repo.upsert(
            _make_execution_data(
                keryx_trade_id=other_trade,
                ibkr_exec_id="other-1",
                realized_pnl=200.0,
            )
        )

        realized, count = await repo.get_realized_pnl_for_trade(target_trade)
        assert realized == 50.0
        assert count == 1
