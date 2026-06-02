"""Phase 3 Chunk 3: fill handlers read exit_reason from keryx_orders.

Tests the B3 fix that resolves trade_exits.exit_reason from the new
`keryx_orders.exit_reason` column (written at placement / stop-management
modify time) instead of recomputing from `exit_settings.targets` per fill.

The pure-function `_legacy_compute_exit_reason` fallback covers pre-Chunk-2
trades whose keryx_orders rows still have NULL exit_reason. It can be
deleted once those trades close out.
"""

from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest

from domain.types import BracketRow, TradeRow
from schemas.system_config import SystemConfig
from services.trading.trade_logger import disable_skip_mode, enable_skip_mode
from services.trading.trade_service import TradeService, _legacy_compute_exit_reason
from utils.time import now_pt, session_range_utc, trading_date_for


@pytest.fixture(autouse=True)
def _skip_trade_logs():
    enable_skip_mode()
    yield
    disable_skip_mode()


def _make_ibkr() -> MagicMock:
    ibkr = MagicMock()
    ibkr.is_connected = MagicMock(return_value=True)
    ibkr.get_positions = AsyncMock(return_value=[])
    ibkr.cancel_order = AsyncMock(return_value=True)
    return ibkr


async def _insert_trade_with_sl_bracket(
    pool,
    *,
    sl_exit_reason: str | None,
    tp_exit_reason: str | None = None,
    direction: str = "long",
    entry_price: float = 6050.0,
    stop_price: float = 6040.0,
) -> tuple[UUID, dict[str, int]]:
    """Single-bracket open trade with explicit per-leg exit_reason values."""
    trade_id = uuid4()
    targets = [
        {
            "level": "tp1",
            "points": 10.0,
            "level_price": entry_price + 10.0,
            "quantity": 1,
            "status": "pending",
        }
    ]
    exit_settings = json.dumps({"stop_loss": {"price": stop_price}, "targets": targets})
    order_ids = {"entry": 100, "stop_loss": 101, "take_profit": 102}

    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO keryx_trades (
                id, ticker, direction, entry_price, trading_account, status,
                remaining_quantity, initial_quantity, opened_at, exit_settings
            ) VALUES ($1, 'MES', $2, $3, 'Test', 'open', 1, 1, NOW(), $4::jsonb)
            """,
            trade_id,
            direction,
            Decimal(str(entry_price)),
            exit_settings,
        )
        bracket_row = await conn.fetchrow(
            """
            INSERT INTO keryx_brackets (trade_id, tp_rank, quantity)
            VALUES ($1, 1, 1) RETURNING id
            """,
            trade_id,
        )
        bracket_id = bracket_row["id"]

        # Entry leg: no exit_reason.
        await conn.execute(
            """
            INSERT INTO keryx_orders (trade_id, bracket_id, order_role, order_type,
                intended_quantity, tif, ibkr_order_id)
            VALUES ($1, $2, 'entry', 'MKT', 1, 'GTC', $3)
            """,
            trade_id,
            bracket_id,
            order_ids["entry"],
        )
        # SL leg: parameterized exit_reason.
        await conn.execute(
            """
            INSERT INTO keryx_orders (trade_id, bracket_id, order_role, order_type,
                intended_quantity, tif, ibkr_order_id, exit_reason)
            VALUES ($1, $2, 'stop_loss', 'STP', 1, 'GTC', $3, $4)
            """,
            trade_id,
            bracket_id,
            order_ids["stop_loss"],
            sl_exit_reason,
        )
        # TP leg: parameterized exit_reason.
        await conn.execute(
            """
            INSERT INTO keryx_orders (trade_id, bracket_id, order_role, order_type,
                intended_quantity, tif, ibkr_order_id, exit_reason)
            VALUES ($1, $2, 'take_profit', 'LMT', 1, 'GTC', $3, $4)
            """,
            trade_id,
            bracket_id,
            order_ids["take_profit"],
            tp_exit_reason,
        )

    return trade_id, order_ids


async def _insert_path_3_exit_leg(pool, trade_id: UUID, exit_reason: str | None) -> int:
    """Add an order_role='exit' keryx_orders row simulating a Path-3 close."""
    async with pool.acquire() as conn:
        bracket = await conn.fetchrow(
            "SELECT id FROM keryx_brackets WHERE trade_id = $1 LIMIT 1", trade_id
        )
        exit_oid = 9000 + (hash(str(trade_id)) & 0xFFFF)
        await conn.execute(
            """
            INSERT INTO keryx_orders (trade_id, bracket_id, order_role, order_type,
                intended_quantity, tif, ibkr_order_id, exit_reason)
            VALUES ($1, $2, 'exit', 'MKT', 1, 'GTC', $3, $4)
            """,
            trade_id,
            bracket["id"],
            exit_oid,
            exit_reason,
        )
    return exit_oid


async def _cleanup_trade(pool, trade_id: UUID) -> None:
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM trade_logs WHERE trade_id = $1", trade_id)
        await conn.execute("DELETE FROM trade_exits WHERE trade_id = $1", trade_id)
        await conn.execute("DELETE FROM keryx_brackets WHERE trade_id = $1", trade_id)
        await conn.execute("DELETE FROM keryx_trades WHERE id = $1", trade_id)


class TestLegacyComputeExitReason:
    def test_sl_kind_returns_stop_loss(self):
        result = _legacy_compute_exit_reason(
            "sl", BracketRow(tp_rank=1), TradeRow(exit_settings={})
        )
        assert result == "stop_loss"

    def test_tp_kind_resolves_level_from_targets(self):
        bracket = BracketRow(tp_rank=1)
        trade = TradeRow(exit_settings={"targets": [{"level": "D8EMA"}, {"level": "Settlement"}]})
        assert _legacy_compute_exit_reason("tp", bracket, trade) == "tp:D8EMA"

    def test_tp_rank_2_picks_second_target(self):
        bracket = BracketRow(tp_rank=2)
        trade = TradeRow(exit_settings={"targets": [{"level": "D8EMA"}, {"level": "Settlement"}]})
        assert _legacy_compute_exit_reason("tp", bracket, trade) == "tp:Settlement"

    def test_tp_with_string_exit_settings_json(self):
        # asyncpg returns JSONB as str by default; helper handles it.
        bracket = BracketRow(tp_rank=1)
        trade = TradeRow(exit_settings=json.dumps({"targets": [{"level": "VWAP"}]}))
        assert _legacy_compute_exit_reason("tp", bracket, trade) == "tp:VWAP"

    def test_tp_missing_targets_falls_back_to_unknown(self):
        bracket = BracketRow(tp_rank=1)
        trade = TradeRow(exit_settings={})
        assert _legacy_compute_exit_reason("tp", bracket, trade) == "tp:unknown"

    def test_tp_rank_out_of_range_falls_back_to_unknown(self):
        bracket = BracketRow(tp_rank=5)
        trade = TradeRow(exit_settings={"targets": [{"level": "D8EMA"}]})
        assert _legacy_compute_exit_reason("tp", bracket, trade) == "tp:unknown"


async def _insert_exit_slice(pool, trade_id: UUID, *, exit_sequence: int, exit_reason: str) -> None:
    """Book a trade_exits slice carrying a per-leg exit_reason (Path 1/2)."""
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO trade_exits (trade_id, exit_sequence, quantity, exit_price,
                exit_reason, pnl_points, closed_at)
            VALUES ($1, $2, 1, 6060.0, $3, 10.0, NOW())
            """,
            trade_id,
            exit_sequence,
            exit_reason,
        )


class TestResolveCloseReason:
    @pytest.mark.asyncio
    async def test_returns_column_value_when_exit_leg_present(self, unit_db_pool):
        trade_id, _ = await _insert_trade_with_sl_bracket(unit_db_pool, sl_exit_reason=None)
        try:
            await _insert_path_3_exit_leg(unit_db_pool, trade_id, exit_reason="eod_close")
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=_make_ibkr())

            assert await svc._resolve_close_reason(trade_id) == "eod_close"
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_returns_unknown_when_no_exit_leg_and_no_slices(self, unit_db_pool):
        trade_id, _ = await _insert_trade_with_sl_bracket(unit_db_pool, sl_exit_reason=None)
        try:
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=_make_ibkr())
            assert await svc._resolve_close_reason(trade_id) == "unknown"
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_bracket_close_uses_shared_slice_reason(self, unit_db_pool):
        # Path 1/2: no exit leg, both booked slices share a reason — the
        # paired stop-out case that previously logged "CLOSED: unknown".
        trade_id, _ = await _insert_trade_with_sl_bracket(unit_db_pool, sl_exit_reason=None)
        try:
            await _insert_exit_slice(
                unit_db_pool, trade_id, exit_sequence=1, exit_reason="tighten_on_in_profit"
            )
            await _insert_exit_slice(
                unit_db_pool, trade_id, exit_sequence=2, exit_reason="tighten_on_in_profit"
            )
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=_make_ibkr())
            assert await svc._resolve_close_reason(trade_id) == "tighten_on_in_profit"
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_bracket_close_with_divergent_slices_returns_mixed(self, unit_db_pool):
        trade_id, _ = await _insert_trade_with_sl_bracket(unit_db_pool, sl_exit_reason=None)
        try:
            await _insert_exit_slice(
                unit_db_pool, trade_id, exit_sequence=1, exit_reason="tp:D8EMA"
            )
            await _insert_exit_slice(
                unit_db_pool, trade_id, exit_sequence=2, exit_reason="stop_loss"
            )
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=_make_ibkr())
            assert await svc._resolve_close_reason(trade_id) == "mixed"
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_exit_leg_null_falls_back_to_slice_reason(self, unit_db_pool):
        # Exit leg exists but its exit_reason is NULL; the booked slices still
        # carry the real reason and win over a bare "unknown".
        trade_id, _ = await _insert_trade_with_sl_bracket(unit_db_pool, sl_exit_reason=None)
        try:
            await _insert_path_3_exit_leg(unit_db_pool, trade_id, exit_reason=None)
            await _insert_exit_slice(
                unit_db_pool, trade_id, exit_sequence=1, exit_reason="stop_loss"
            )
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=_make_ibkr())
            assert await svc._resolve_close_reason(trade_id) == "stop_loss"
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)


class TestBracketExitFillReadsColumn:
    """B3 regression: trade_exits.exit_reason comes from keryx_orders.exit_reason,
    not from recomputed exit_settings.targets at fill time.
    """

    @pytest.mark.asyncio
    async def test_sl_fill_uses_column_value_over_static_label(self, unit_db_pool):
        # Stop-management retag: SL leg's exit_reason is 'tighter_stop' from
        # a prior tighter-stop modify. Fill must surface that, not 'stop_loss'.
        trade_id, oids = await _insert_trade_with_sl_bracket(
            unit_db_pool, sl_exit_reason="tighten_on_in_profit"
        )
        try:
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=_make_ibkr())

            await svc.handle_sl_fill(
                trade_id=trade_id,
                fill_price=6040.0,
                order_id=str(oids["stop_loss"]),
                slice_qty=1,
                is_final=True,
            )

            async with unit_db_pool.acquire() as conn:
                exit_row = await conn.fetchrow(
                    "SELECT exit_reason FROM trade_exits WHERE trade_id = $1", trade_id
                )
            assert exit_row is not None
            assert exit_row["exit_reason"] == "tighten_on_in_profit"
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_sl_fill_falls_back_to_legacy_when_column_null(self, unit_db_pool):
        trade_id, oids = await _insert_trade_with_sl_bracket(unit_db_pool, sl_exit_reason=None)
        try:
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=_make_ibkr())

            await svc.handle_sl_fill(
                trade_id=trade_id,
                fill_price=6040.0,
                order_id=str(oids["stop_loss"]),
                slice_qty=1,
                is_final=True,
            )

            async with unit_db_pool.acquire() as conn:
                exit_row = await conn.fetchrow(
                    "SELECT exit_reason FROM trade_exits WHERE trade_id = $1", trade_id
                )
            assert exit_row is not None
            assert exit_row["exit_reason"] == "stop_loss"
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_tp_fill_override_supersedes_column_value(self, unit_db_pool):
        # TP fills always re-resolve from the levels table at fill time,
        # so the intent-time keryx_orders.exit_reason is ignored. Test DB
        # has no levels rows for the trade's trading date, so the override
        # resolves to bare "tp:custom".
        trade_id, oids = await _insert_trade_with_sl_bracket(
            unit_db_pool, sl_exit_reason=None, tp_exit_reason="tp:D8EMA"
        )
        try:
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=_make_ibkr())

            await svc.handle_tp_fill(
                trade_id=trade_id,
                fill_price=6060.0,
                order_id=str(oids["take_profit"]),
                slice_qty=1,
                is_final=True,
            )

            async with unit_db_pool.acquire() as conn:
                exit_row = await conn.fetchrow(
                    "SELECT exit_reason FROM trade_exits WHERE trade_id = $1", trade_id
                )
            assert exit_row is not None
            assert exit_row["exit_reason"] == "tp:custom"
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_tp_fill_override_matches_nearest_level(self, unit_db_pool):
        # Insert a level at exactly the fill price; the override should
        # produce "tp:<level> (+0.00)".
        trade_id, oids = await _insert_trade_with_sl_bracket(
            unit_db_pool, sl_exit_reason=None, tp_exit_reason="tp:D8EMA"
        )
        try:
            # Insert a level visible to get_levels_for_date for the trade's
            # trading session. The handler resolves the session from
            # trading_date_for(opened_at); a literal NOW() created_at lands
            # outside that window on weekends (trading_date_for skips Sat/Sun
            # forward to Monday, whose session starts Sunday 15:00 PT). Anchor
            # the level inside the resolved session window so the test is
            # day-of-week independent.
            session_start, _ = session_range_utc(trading_date_for(now_pt()))
            level_ts = session_start + timedelta(hours=1)
            async with unit_db_pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO levels (ticker, name, price, display_name, created_at)
                    VALUES ('MES', 'D8EMA', 6060.0, 'D8EMA', $1)
                    """,
                    level_ts,
                )

            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=_make_ibkr())
            await svc.handle_tp_fill(
                trade_id=trade_id,
                fill_price=6060.0,
                order_id=str(oids["take_profit"]),
                slice_qty=1,
                is_final=True,
            )

            async with unit_db_pool.acquire() as conn:
                exit_row = await conn.fetchrow(
                    "SELECT exit_reason FROM trade_exits WHERE trade_id = $1", trade_id
                )
                # Clean up the inserted level so other tests in this module
                # aren't affected.
                await conn.execute("DELETE FROM levels WHERE ticker = 'MES' AND name = 'D8EMA'")

            assert exit_row is not None
            assert exit_row["exit_reason"] == "tp:D8EMA (+0.00)"
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)
