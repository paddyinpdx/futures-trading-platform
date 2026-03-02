"""
Unit tests for TradeExecutionIBKRRepository.

Tests upsert, update_commission, get_by_trade_id, and get_by_date
using testcontainers with auto-rollback transactions.
"""

from datetime import date, datetime, timezone
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from domain.types import TradeExecutionIBKRInput
from repositories.trade_executions_ibkr import TradeExecutionIBKRRepository
from repositories.trades import TradeRepository

from tests.unit.conftest import insert_test_trade


def _make_execution_data(
    *,
    trade_id=None,
    exec_id=None,
    order_id=100,
    perm_id=200,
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
) -> TradeExecutionIBKRInput:
    """Build an execution data dict with sensible defaults."""
    return {
        "trade_id": trade_id,
        "exec_id": exec_id or f"exec-{uuid4().hex[:8]}",
        "order_id": order_id,
        "perm_id": perm_id,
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
        repo = TradeExecutionIBKRRepository(db)
        data = _make_execution_data(
            exec_id="exec-new-001",
            order_id=101,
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
            "SELECT * FROM trade_executions_ibkr WHERE exec_id = $1",
            "exec-new-001",
        )
        assert row is not None
        assert row["order_id"] == 101
        assert row["side"] == "BUY"
        assert row["quantity"] == Decimal("2.00")
        assert row["price"] == Decimal("6050.2500")
        assert row["exchange"] == "GLOBEX"
        assert row["trade_id"] is None  # No trade linked
        assert row["commission"] is None  # Not yet received

    @pytest.mark.asyncio
    async def test_insert_with_trade_id(self, db):
        """Execution linked to a Keryx trade stores the FK correctly."""
        repo = TradeExecutionIBKRRepository(db)
        trade_id_str = await insert_test_trade(db, entry_order_id="101")
        trade_uuid = (await db.fetchrow("SELECT id FROM trades WHERE id = $1::uuid", trade_id_str))[
            "id"
        ]

        data = _make_execution_data(trade_id=trade_uuid, order_id=101)
        row_id = await repo.upsert(data)
        assert row_id is not None

        row = await db.fetchrow("SELECT trade_id FROM trade_executions_ibkr WHERE id = $1", row_id)
        assert row["trade_id"] == trade_uuid

    @pytest.mark.asyncio
    async def test_upsert_updates_commission_on_conflict(self, db):
        """Re-upserting same exec_id updates commission fields (ON CONFLICT)."""
        repo = TradeExecutionIBKRRepository(db)
        exec_id = "exec-conflict-001"

        # First insert — no commission
        data = _make_execution_data(exec_id=exec_id)
        await repo.upsert(data)

        row = await db.fetchrow(
            "SELECT commission, realized_pnl FROM trade_executions_ibkr WHERE exec_id = $1",
            exec_id,
        )
        assert row["commission"] is None
        assert row["realized_pnl"] is None

        # Second upsert — with commission
        data2 = _make_execution_data(
            exec_id=exec_id,
            commission=2.50,
            commission_currency="USD",
            realized_pnl=125.00,
        )
        await repo.upsert(data2)

        row = await db.fetchrow(
            "SELECT commission, commission_currency, realized_pnl FROM trade_executions_ibkr WHERE exec_id = $1",
            exec_id,
        )
        assert row["commission"] == Decimal("2.5000")
        assert row["commission_currency"] == "USD"
        assert row["realized_pnl"] == Decimal("125.0000")

    @pytest.mark.asyncio
    async def test_upsert_does_not_overwrite_commission_with_null(self, db):
        """COALESCE logic: re-upserting with NULL commission keeps existing value."""
        repo = TradeExecutionIBKRRepository(db)
        exec_id = "exec-coalesce-001"

        # Insert with commission
        data = _make_execution_data(
            exec_id=exec_id,
            commission=3.25,
            commission_currency="USD",
            realized_pnl=50.0,
        )
        await repo.upsert(data)

        # Re-upsert without commission (simulates execution details arriving again)
        data2 = _make_execution_data(exec_id=exec_id)
        await repo.upsert(data2)

        row = await db.fetchrow(
            "SELECT commission, commission_currency, realized_pnl FROM trade_executions_ibkr WHERE exec_id = $1",
            exec_id,
        )
        assert row["commission"] == Decimal("3.2500"), (
            "Commission should not be overwritten with NULL"
        )
        assert row["commission_currency"] == "USD"
        assert row["realized_pnl"] == Decimal("50.0000")

    @pytest.mark.asyncio
    async def test_upsert_updates_trade_id_on_conflict(self, db):
        """Re-upserting with a trade_id links an orphan execution to a trade."""
        repo = TradeExecutionIBKRRepository(db)
        exec_id = "exec-orphan-link-001"

        # Insert as orphan (no trade_id)
        data = _make_execution_data(exec_id=exec_id, trade_id=None)
        await repo.upsert(data)

        row = await db.fetchrow(
            "SELECT trade_id FROM trade_executions_ibkr WHERE exec_id = $1", exec_id
        )
        assert row["trade_id"] is None

        # Re-upsert with trade_id
        trade_id_str = await insert_test_trade(db)
        trade_uuid = (await db.fetchrow("SELECT id FROM trades WHERE id = $1::uuid", trade_id_str))[
            "id"
        ]

        data2 = _make_execution_data(exec_id=exec_id, trade_id=trade_uuid)
        await repo.upsert(data2)

        row = await db.fetchrow(
            "SELECT trade_id FROM trade_executions_ibkr WHERE exec_id = $1", exec_id
        )
        assert row["trade_id"] == trade_uuid

    @pytest.mark.asyncio
    async def test_exec_id_uniqueness(self, db):
        """Two inserts with different exec_ids create separate rows."""
        repo = TradeExecutionIBKRRepository(db)
        await repo.upsert(_make_execution_data(exec_id="exec-a"))
        await repo.upsert(_make_execution_data(exec_id="exec-b"))

        count = await db.fetchval(
            "SELECT COUNT(*) FROM trade_executions_ibkr WHERE exec_id IN ($1, $2)",
            "exec-a",
            "exec-b",
        )
        assert count == 2


class TestUpdateCommission:
    """Tests for update_commission() — async commission report updates."""

    @pytest.mark.asyncio
    async def test_updates_existing_execution(self, db):
        """update_commission sets commission, currency, and realized_pnl."""
        repo = TradeExecutionIBKRRepository(db)
        exec_id = "exec-comm-001"
        await repo.upsert(_make_execution_data(exec_id=exec_id))

        updated = await repo.update_commission(
            exec_id=exec_id,
            commission=1.85,
            commission_currency="USD",
            realized_pnl=-25.50,
        )
        assert updated is True

        row = await db.fetchrow(
            "SELECT commission, commission_currency, realized_pnl FROM trade_executions_ibkr WHERE exec_id = $1",
            exec_id,
        )
        assert row["commission"] == Decimal("1.8500")
        assert row["commission_currency"] == "USD"
        assert row["realized_pnl"] == Decimal("-25.5000")

    @pytest.mark.asyncio
    async def test_returns_false_for_nonexistent(self, db):
        """update_commission returns False when exec_id doesn't exist."""
        repo = TradeExecutionIBKRRepository(db)
        updated = await repo.update_commission(
            exec_id="nonexistent-exec",
            commission=1.0,
            commission_currency="USD",
            realized_pnl=None,
        )
        assert updated is False

    @pytest.mark.asyncio
    async def test_updates_with_null_realized_pnl(self, db):
        """update_commission handles NULL realized_pnl (e.g. for entry fills)."""
        repo = TradeExecutionIBKRRepository(db)
        exec_id = "exec-comm-null-pnl"
        await repo.upsert(_make_execution_data(exec_id=exec_id))

        updated = await repo.update_commission(
            exec_id=exec_id,
            commission=2.00,
            commission_currency="USD",
            realized_pnl=None,
        )
        assert updated is True

        row = await db.fetchrow(
            "SELECT commission, realized_pnl FROM trade_executions_ibkr WHERE exec_id = $1",
            exec_id,
        )
        assert row["commission"] == Decimal("2.0000")
        assert row["realized_pnl"] is None


class TestGetByTradeId:
    """Tests for get_by_trade_id() — per-trade fill lookup."""

    @pytest.mark.asyncio
    async def test_returns_executions_for_trade(self, db):
        """get_by_trade_id returns all fills linked to a trade, ordered by executed_at."""
        repo = TradeExecutionIBKRRepository(db)
        trade_id_str = await insert_test_trade(db)
        trade_uuid = (await db.fetchrow("SELECT id FROM trades WHERE id = $1::uuid", trade_id_str))[
            "id"
        ]

        # Insert two fills at different times
        await repo.upsert(
            _make_execution_data(
                trade_id=trade_uuid,
                exec_id="fill-trade-1",
                side="BUY",
                price=6000.0,
                executed_at=datetime(2026, 2, 10, 15, 30, 0, tzinfo=timezone.utc),
            )
        )
        await repo.upsert(
            _make_execution_data(
                trade_id=trade_uuid,
                exec_id="fill-trade-2",
                side="SELL",
                price=6010.0,
                executed_at=datetime(2026, 2, 10, 16, 0, 0, tzinfo=timezone.utc),
            )
        )

        results = await repo.get_by_trade_id(trade_uuid)
        assert len(results) == 2
        assert results[0]["exec_id"] == "fill-trade-1"
        assert results[1]["exec_id"] == "fill-trade-2"
        assert results[0]["side"] == "BUY"
        assert results[1]["side"] == "SELL"
        assert results[0]["price"] == Decimal("6000.0000")
        assert results[1]["price"] == Decimal("6010.0000")

    @pytest.mark.asyncio
    async def test_returns_empty_for_trade_with_no_fills(self, db):
        """get_by_trade_id returns empty list when no fills exist for trade."""
        repo = TradeExecutionIBKRRepository(db)
        trade_id_str = await insert_test_trade(db)
        trade_uuid = (await db.fetchrow("SELECT id FROM trades WHERE id = $1::uuid", trade_id_str))[
            "id"
        ]

        results = await repo.get_by_trade_id(trade_uuid)
        assert results == []

    @pytest.mark.asyncio
    async def test_does_not_return_other_trades_fills(self, db):
        """get_by_trade_id only returns fills for the requested trade."""
        repo = TradeExecutionIBKRRepository(db)
        trade_a = await insert_test_trade(db)
        trade_b = await insert_test_trade(db)
        uuid_a = (await db.fetchrow("SELECT id FROM trades WHERE id = $1::uuid", trade_a))["id"]
        uuid_b = (await db.fetchrow("SELECT id FROM trades WHERE id = $1::uuid", trade_b))["id"]

        await repo.upsert(_make_execution_data(trade_id=uuid_a, exec_id="fill-a"))
        await repo.upsert(_make_execution_data(trade_id=uuid_b, exec_id="fill-b"))

        results = await repo.get_by_trade_id(uuid_a)
        assert len(results) == 1
        assert results[0]["exec_id"] == "fill-a"


class TestGetByDate:
    """Tests for get_by_date() — day-level fill query."""

    @pytest.mark.asyncio
    async def test_returns_fills_for_date(self, db):
        """get_by_date returns fills matching the target date and ticker."""
        repo = TradeExecutionIBKRRepository(db)

        # Insert fill on 2026-02-10 (UTC 15:30 = PT 07:30)
        await repo.upsert(
            _make_execution_data(
                exec_id="date-fill-1",
                ticker="MES",
                executed_at=datetime(2026, 2, 10, 15, 30, 0, tzinfo=timezone.utc),
            )
        )
        # Insert fill on different date
        await repo.upsert(
            _make_execution_data(
                exec_id="date-fill-other",
                ticker="MES",
                executed_at=datetime(2026, 2, 11, 15, 30, 0, tzinfo=timezone.utc),
            )
        )

        results = await repo.get_by_date(date(2026, 2, 10), "MES")
        assert len(results) == 1
        assert results[0]["exec_id"] == "date-fill-1"

    @pytest.mark.asyncio
    async def test_filters_by_ticker(self, db):
        """get_by_date only returns fills for the requested ticker."""
        repo = TradeExecutionIBKRRepository(db)
        ts = datetime(2026, 2, 10, 15, 30, 0, tzinfo=timezone.utc)

        await repo.upsert(_make_execution_data(exec_id="ticker-mes", ticker="MES", executed_at=ts))
        await repo.upsert(_make_execution_data(exec_id="ticker-mnq", ticker="MNQ", executed_at=ts))

        results = await repo.get_by_date(date(2026, 2, 10), "MES")
        assert len(results) == 1
        assert results[0]["ticker"] == "MES"

    @pytest.mark.asyncio
    async def test_returns_empty_for_date_with_no_fills(self, db):
        """get_by_date returns empty list when no fills exist for the date."""
        repo = TradeExecutionIBKRRepository(db)
        results = await repo.get_by_date(date(2099, 1, 1), "MES")
        assert results == []

    @pytest.mark.asyncio
    async def test_ordered_by_executed_at(self, db):
        """get_by_date returns fills ordered by execution time ascending."""
        repo = TradeExecutionIBKRRepository(db)

        await repo.upsert(
            _make_execution_data(
                exec_id="order-2",
                executed_at=datetime(2026, 2, 10, 17, 0, 0, tzinfo=timezone.utc),
            )
        )
        await repo.upsert(
            _make_execution_data(
                exec_id="order-1",
                executed_at=datetime(2026, 2, 10, 15, 0, 0, tzinfo=timezone.utc),
            )
        )

        results = await repo.get_by_date(date(2026, 2, 10), "MES")
        assert len(results) == 2
        assert results[0]["exec_id"] == "order-1"
        assert results[1]["exec_id"] == "order-2"


class TestGetDailyPnl:
    """Tests for get_daily_pnl() — aggregated daily P&L and unlinked fill count."""

    @pytest.mark.asyncio
    async def test_returns_zeros_for_date_with_no_fills(self, db):
        """Date with no fills returns zero P&L and zero unlinked count."""
        repo = TradeExecutionIBKRRepository(db)
        result = await repo.get_daily_pnl(date(2099, 1, 1), "MES")

        assert result.realized_pnl == 0.0
        assert result.commission == 0.0
        assert result.net_pnl == 0.0
        assert result.unlinked_fill_count == 0

    @pytest.mark.asyncio
    async def test_sums_realized_pnl_and_commission(self, db):
        """Multiple fills on same date: P&L and commission are summed correctly."""
        repo = TradeExecutionIBKRRepository(db)
        ts = datetime(2026, 2, 10, 15, 30, 0, tzinfo=timezone.utc)

        await repo.upsert(
            _make_execution_data(
                exec_id="pnl-fill-1",
                realized_pnl=100.0,
                commission=2.50,
                commission_currency="USD",
                executed_at=ts,
            )
        )
        await repo.upsert(
            _make_execution_data(
                exec_id="pnl-fill-2",
                realized_pnl=50.0,
                commission=2.50,
                commission_currency="USD",
                executed_at=datetime(2026, 2, 10, 16, 0, 0, tzinfo=timezone.utc),
            )
        )

        result = await repo.get_daily_pnl(date(2026, 2, 10), "MES")
        assert result.realized_pnl == 150.0
        assert result.commission == 5.0
        assert result.net_pnl == 145.0

    @pytest.mark.asyncio
    async def test_net_pnl_is_realized_minus_commission(self, db):
        """net_pnl = realized_pnl - commission."""
        repo = TradeExecutionIBKRRepository(db)
        await repo.upsert(
            _make_execution_data(
                exec_id="net-calc",
                realized_pnl=200.0,
                commission=8.25,
                commission_currency="USD",
                executed_at=datetime(2026, 2, 10, 15, 30, 0, tzinfo=timezone.utc),
            )
        )

        result = await repo.get_daily_pnl(date(2026, 2, 10), "MES")
        assert result.net_pnl == pytest.approx(191.75)

    @pytest.mark.asyncio
    async def test_filters_by_ticker(self, db):
        """Only fills matching the requested ticker are included."""
        repo = TradeExecutionIBKRRepository(db)
        ts = datetime(2026, 2, 10, 15, 30, 0, tzinfo=timezone.utc)

        await repo.upsert(
            _make_execution_data(
                exec_id="pnl-mes",
                ticker="MES",
                realized_pnl=100.0,
                commission=2.0,
                commission_currency="USD",
                executed_at=ts,
            )
        )
        await repo.upsert(
            _make_execution_data(
                exec_id="pnl-mnq",
                ticker="MNQ",
                realized_pnl=500.0,
                commission=3.0,
                commission_currency="USD",
                executed_at=ts,
            )
        )

        result = await repo.get_daily_pnl(date(2026, 2, 10), "MES")
        assert result.realized_pnl == 100.0
        assert result.commission == 2.0

    @pytest.mark.asyncio
    async def test_filters_by_date(self, db):
        """Only fills on the target date (in PT) are included."""
        repo = TradeExecutionIBKRRepository(db)

        await repo.upsert(
            _make_execution_data(
                exec_id="pnl-day-10",
                realized_pnl=100.0,
                commission=2.0,
                commission_currency="USD",
                executed_at=datetime(2026, 2, 10, 15, 30, 0, tzinfo=timezone.utc),
            )
        )
        await repo.upsert(
            _make_execution_data(
                exec_id="pnl-day-11",
                realized_pnl=999.0,
                commission=9.0,
                commission_currency="USD",
                executed_at=datetime(2026, 2, 11, 15, 30, 0, tzinfo=timezone.utc),
            )
        )

        result = await repo.get_daily_pnl(date(2026, 2, 10), "MES")
        assert result.realized_pnl == 100.0

    @pytest.mark.asyncio
    async def test_unlinked_fill_count_all_unlinked(self, db):
        """Fills with trade_id IS NULL are counted as unlinked."""
        repo = TradeExecutionIBKRRepository(db)
        ts = datetime(2026, 2, 10, 15, 30, 0, tzinfo=timezone.utc)

        # Two orphan fills (no trade_id)
        await repo.upsert(_make_execution_data(exec_id="orphan-1", trade_id=None, executed_at=ts))
        await repo.upsert(
            _make_execution_data(
                exec_id="orphan-2",
                trade_id=None,
                executed_at=datetime(2026, 2, 10, 16, 0, 0, tzinfo=timezone.utc),
            )
        )

        result = await repo.get_daily_pnl(date(2026, 2, 10), "MES")
        assert result.unlinked_fill_count == 2

    @pytest.mark.asyncio
    async def test_unlinked_fill_count_mixed(self, db):
        """Mix of linked and unlinked fills: only unlinked are counted."""
        repo = TradeExecutionIBKRRepository(db)
        ts = datetime(2026, 2, 10, 15, 30, 0, tzinfo=timezone.utc)

        # Create a trade to link to
        trade_id_str = await insert_test_trade(db)
        trade_uuid = (await db.fetchrow("SELECT id FROM trades WHERE id = $1::uuid", trade_id_str))[
            "id"
        ]

        # Linked fill
        await repo.upsert(
            _make_execution_data(
                exec_id="linked-fill",
                trade_id=trade_uuid,
                executed_at=ts,
            )
        )
        # Unlinked fill
        await repo.upsert(
            _make_execution_data(
                exec_id="unlinked-fill",
                trade_id=None,
                executed_at=datetime(2026, 2, 10, 16, 0, 0, tzinfo=timezone.utc),
            )
        )

        result = await repo.get_daily_pnl(date(2026, 2, 10), "MES")
        assert result.unlinked_fill_count == 1

    @pytest.mark.asyncio
    async def test_unlinked_fill_count_all_linked(self, db):
        """All fills linked to trades: unlinked count is zero."""
        repo = TradeExecutionIBKRRepository(db)
        trade_id_str = await insert_test_trade(db)
        trade_uuid = (await db.fetchrow("SELECT id FROM trades WHERE id = $1::uuid", trade_id_str))[
            "id"
        ]

        await repo.upsert(
            _make_execution_data(
                exec_id="all-linked",
                trade_id=trade_uuid,
                executed_at=datetime(2026, 2, 10, 15, 30, 0, tzinfo=timezone.utc),
            )
        )

        result = await repo.get_daily_pnl(date(2026, 2, 10), "MES")
        assert result.unlinked_fill_count == 0

    @pytest.mark.asyncio
    async def test_unlinked_count_filtered_by_ticker(self, db):
        """Unlinked fill count respects ticker filter."""
        repo = TradeExecutionIBKRRepository(db)
        ts = datetime(2026, 2, 10, 15, 30, 0, tzinfo=timezone.utc)

        await repo.upsert(
            _make_execution_data(exec_id="orphan-mes", ticker="MES", trade_id=None, executed_at=ts)
        )
        await repo.upsert(
            _make_execution_data(exec_id="orphan-mnq", ticker="MNQ", trade_id=None, executed_at=ts)
        )

        result = await repo.get_daily_pnl(date(2026, 2, 10), "MES")
        assert result.unlinked_fill_count == 1

    @pytest.mark.asyncio
    async def test_handles_negative_pnl(self, db):
        """Losing day: negative realized_pnl is summed correctly."""
        repo = TradeExecutionIBKRRepository(db)
        ts = datetime(2026, 2, 10, 15, 30, 0, tzinfo=timezone.utc)

        await repo.upsert(
            _make_execution_data(
                exec_id="loss-fill-1",
                realized_pnl=-200.0,
                commission=5.0,
                commission_currency="USD",
                executed_at=ts,
            )
        )
        await repo.upsert(
            _make_execution_data(
                exec_id="loss-fill-2",
                realized_pnl=50.0,
                commission=5.0,
                commission_currency="USD",
                executed_at=datetime(2026, 2, 10, 16, 0, 0, tzinfo=timezone.utc),
            )
        )

        result = await repo.get_daily_pnl(date(2026, 2, 10), "MES")
        assert result.realized_pnl == -150.0
        assert result.commission == 10.0
        assert result.net_pnl == -160.0

    @pytest.mark.asyncio
    async def test_null_pnl_and_commission_treated_as_zero(self, db):
        """Fills with NULL realized_pnl and NULL commission → treated as 0 by COALESCE."""
        repo = TradeExecutionIBKRRepository(db)
        await repo.upsert(
            _make_execution_data(
                exec_id="null-fields",
                realized_pnl=None,
                commission=None,
                executed_at=datetime(2026, 2, 10, 15, 30, 0, tzinfo=timezone.utc),
            )
        )

        result = await repo.get_daily_pnl(date(2026, 2, 10), "MES")
        assert result.realized_pnl == 0.0
        assert result.commission == 0.0
        assert result.net_pnl == 0.0


class TestFindByOrderId:
    """Tests for TradeRepository.find_by_order_id()."""

    @pytest.mark.asyncio
    async def test_finds_trade_by_entry_order_id(self, db):
        """find_by_order_id matches on entry_order_id."""
        trade_id_str = await insert_test_trade(db, entry_order_id="12345")
        repo = TradeRepository(db)

        trade = await repo.find_by_order_id("12345")
        assert trade is not None
        assert str(trade["id"]) == trade_id_str

    @pytest.mark.asyncio
    async def test_finds_trade_by_stop_order_id(self, db):
        """find_by_order_id matches on stop_order_id."""
        trade_id_str = await insert_test_trade(db, stop_order_id="67890")
        repo = TradeRepository(db)

        trade = await repo.find_by_order_id("67890")
        assert trade is not None
        assert str(trade["id"]) == trade_id_str

    @pytest.mark.asyncio
    async def test_returns_none_for_unknown_order_id(self, db):
        """find_by_order_id returns None when no trade has this order_id."""
        repo = TradeRepository(db)
        trade = await repo.find_by_order_id("99999")
        assert trade is None

    @pytest.mark.asyncio
    async def test_finds_trade_by_exit_order_id(self, db):
        """find_by_order_id matches on exit_order_ids array."""
        trade_id_str = await insert_test_trade(db)
        repo = TradeRepository(db)

        # Append an exit order ID
        trade_uuid = (await db.fetchrow("SELECT id FROM trades WHERE id = $1::uuid", trade_id_str))[
            "id"
        ]
        await repo.append_exit_order_id(trade_uuid, "77777")

        trade = await repo.find_by_order_id("77777")
        assert trade is not None
        assert str(trade["id"]) == trade_id_str

    @pytest.mark.asyncio
    async def test_finds_trade_with_multiple_exit_order_ids(self, db):
        """find_by_order_id matches any of the exit_order_ids in the array."""
        trade_id_str = await insert_test_trade(db)
        repo = TradeRepository(db)

        trade_uuid = (await db.fetchrow("SELECT id FROM trades WHERE id = $1::uuid", trade_id_str))[
            "id"
        ]
        await repo.append_exit_order_id(trade_uuid, "111")
        await repo.append_exit_order_id(trade_uuid, "222")

        # Should find by either exit order ID
        trade1 = await repo.find_by_order_id("111")
        assert trade1 is not None
        assert str(trade1["id"]) == trade_id_str

        trade2 = await repo.find_by_order_id("222")
        assert trade2 is not None
        assert str(trade2["id"]) == trade_id_str

    @pytest.mark.asyncio
    async def test_matches_closed_trade(self, db):
        """find_by_order_id matches closed trades (for late fill reconciliation)."""
        trade_id_str = await insert_test_trade(db, entry_order_id="55555", status="closed")
        repo = TradeRepository(db)

        trade = await repo.find_by_order_id("55555")
        assert trade is not None
        assert str(trade["id"]) == trade_id_str

    @pytest.mark.asyncio
    async def test_prefers_open_trade_over_closed(self, db):
        """When both open and closed trades share an order ID, prefers the open one."""
        await insert_test_trade(db, entry_order_id="66666", status="closed")
        open_id = await insert_test_trade(db, entry_order_id="66666", status="open")
        repo = TradeRepository(db)

        trade = await repo.find_by_order_id("66666")
        assert trade is not None
        assert str(trade["id"]) == open_id


class TestAppendExitOrderId:
    """Tests for TradeRepository.append_exit_order_id()."""

    @pytest.mark.asyncio
    async def test_appends_to_empty_array(self, db):
        """Appending to a trade with no exit order IDs creates a single-element array."""
        trade_id_str = await insert_test_trade(db)
        repo = TradeRepository(db)
        trade_uuid = (await db.fetchrow("SELECT id FROM trades WHERE id = $1::uuid", trade_id_str))[
            "id"
        ]

        await repo.append_exit_order_id(trade_uuid, "300")

        row = await db.fetchrow("SELECT exit_order_ids FROM trades WHERE id = $1", trade_uuid)
        assert row["exit_order_ids"] == ["300"]

    @pytest.mark.asyncio
    async def test_appends_multiple(self, db):
        """Multiple appends accumulate in the array in order."""
        trade_id_str = await insert_test_trade(db)
        repo = TradeRepository(db)
        trade_uuid = (await db.fetchrow("SELECT id FROM trades WHERE id = $1::uuid", trade_id_str))[
            "id"
        ]

        await repo.append_exit_order_id(trade_uuid, "400")
        await repo.append_exit_order_id(trade_uuid, "401")

        row = await db.fetchrow("SELECT exit_order_ids FROM trades WHERE id = $1", trade_uuid)
        assert row["exit_order_ids"] == ["400", "401"]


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
        trade_uuid = (await db.fetchrow("SELECT id FROM trades WHERE id = $1::uuid", trade_id_str))[
            "id"
        ]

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
        trade_uuid = (await db.fetchrow("SELECT id FROM trades WHERE id = $1::uuid", trade_id_str))[
            "id"
        ]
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
        trade_uuid = (await db.fetchrow("SELECT id FROM trades WHERE id = $1::uuid", trade_id_str))[
            "id"
        ]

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
        repo = TradeExecutionIBKRRepository(db)
        trade_id = UUID(await insert_test_trade(db))
        opened_at = datetime(2026, 2, 10, 15, 0, 0, tzinfo=timezone.utc)

        # Insert orphaned fill (trade_id=None)
        data = _make_execution_data(
            exec_id="orphan-001",
            order_id=35,
            executed_at=datetime(2026, 2, 10, 15, 0, 5, tzinfo=timezone.utc),
        )
        await repo.upsert(data)

        linked = await repo.link_orphaned_fills(trade_id, [35], opened_at)
        assert linked == 1

        # Verify fill is now linked
        row = await db.fetchrow(
            "SELECT trade_id FROM trade_executions_ibkr WHERE exec_id = $1",
            "orphan-001",
        )
        assert row["trade_id"] == trade_id

    @pytest.mark.asyncio
    async def test_ignores_fills_before_since(self, db):
        """Fills executed before 'since' are not linked (stale session protection)."""
        repo = TradeExecutionIBKRRepository(db)
        trade_id = UUID(await insert_test_trade(db))
        opened_at = datetime(2026, 2, 10, 15, 0, 0, tzinfo=timezone.utc)

        # Insert fill from BEFORE opened_at (stale session)
        data = _make_execution_data(
            exec_id="stale-001",
            order_id=35,
            executed_at=datetime(2026, 2, 10, 14, 0, 0, tzinfo=timezone.utc),
        )
        await repo.upsert(data)

        linked = await repo.link_orphaned_fills(trade_id, [35], opened_at)
        assert linked == 0

        # Verify fill still orphaned
        row = await db.fetchrow(
            "SELECT trade_id FROM trade_executions_ibkr WHERE exec_id = $1",
            "stale-001",
        )
        assert row["trade_id"] is None

    @pytest.mark.asyncio
    async def test_skips_already_linked_fills(self, db):
        """Fills already linked to another trade are not re-linked."""
        repo = TradeExecutionIBKRRepository(db)
        trade_1 = UUID(await insert_test_trade(db))
        trade_2 = UUID(await insert_test_trade(db))
        opened_at = datetime(2026, 2, 10, 15, 0, 0, tzinfo=timezone.utc)

        # Insert fill already linked to trade_1
        data = _make_execution_data(
            exec_id="linked-001",
            order_id=35,
            trade_id=trade_1,
            executed_at=datetime(2026, 2, 10, 15, 0, 5, tzinfo=timezone.utc),
        )
        await repo.upsert(data)

        linked = await repo.link_orphaned_fills(trade_2, [35], opened_at)
        assert linked == 0

        # Verify fill still linked to trade_1
        row = await db.fetchrow(
            "SELECT trade_id FROM trade_executions_ibkr WHERE exec_id = $1",
            "linked-001",
        )
        assert row["trade_id"] == trade_1

    @pytest.mark.asyncio
    async def test_links_multiple_order_ids(self, db):
        """Links fills for both entry and stop order IDs."""
        repo = TradeExecutionIBKRRepository(db)
        trade_id = UUID(await insert_test_trade(db))
        opened_at = datetime(2026, 2, 10, 15, 0, 0, tzinfo=timezone.utc)

        # Entry fill
        await repo.upsert(
            _make_execution_data(
                exec_id="entry-fill",
                order_id=35,
                executed_at=datetime(2026, 2, 10, 15, 0, 5, tzinfo=timezone.utc),
            )
        )
        # Stop fill
        await repo.upsert(
            _make_execution_data(
                exec_id="stop-fill",
                order_id=36,
                executed_at=datetime(2026, 2, 10, 15, 30, 0, tzinfo=timezone.utc),
            )
        )

        linked = await repo.link_orphaned_fills(trade_id, [35, 36], opened_at)
        assert linked == 2

    @pytest.mark.asyncio
    async def test_empty_order_ids_returns_zero(self, db):
        """Empty order_ids list returns 0 without querying."""
        repo = TradeExecutionIBKRRepository(db)
        trade_id = UUID(await insert_test_trade(db))

        linked = await repo.link_orphaned_fills(
            trade_id, [], datetime(2026, 2, 10, 15, 0, 0, tzinfo=timezone.utc)
        )
        assert linked == 0
