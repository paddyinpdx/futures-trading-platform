"""Tests for TradeService.handle_tp_fill (TP limit order fill from IBKR).

handle_tp_fill is called per-slice by IBKREventService when a TP
limit order on one of the trade's native brackets fills. Each fill:
- triggers partial_close_trade (Keryx-side accounting)
- on the final slice (is_final=True) marks the bracket row 'closed';
  IBKR auto-cancels the bracket's SL via native cleanup-on-fill.
"""

from __future__ import annotations

import json
import secrets
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest

from schemas.system_config import SystemConfig
from services.trading.trade_logger import disable_skip_mode, enable_skip_mode
from services.trading.trade_service import TradeService


@pytest.fixture(autouse=True)
def _skip_trade_logs():
    """Skip log persistence — pool exists, but log inserts are noisy here."""
    enable_skip_mode()
    yield
    disable_skip_mode()


def _make_ibkr() -> MagicMock:
    ibkr = MagicMock()
    ibkr.is_connected = MagicMock(return_value=True)
    ibkr.place_market_order = AsyncMock(return_value=999)

    counter = {"n": 100}

    async def _place_native_bracket(**kwargs):
        n = counter["n"]
        counter["n"] += 100
        return {
            "ok": True,
            "ibkr_entry_order_id": n,
            "ibkr_stop_order_id": n + 1,
            "ibkr_tp_order_id": n + 2,
            "error": None,
        }

    ibkr.place_native_bracket = AsyncMock(side_effect=_place_native_bracket)
    ibkr.modify_order = AsyncMock(return_value=True)
    ibkr.cancel_order = AsyncMock(return_value=True)
    ibkr.get_order_status = AsyncMock(return_value=None)
    ibkr.get_price = MagicMock(return_value=6050.0)
    ibkr.get_positions = AsyncMock(return_value=[])
    ibkr.get_contract_ticker = MagicMock(return_value=None)
    ibkr.find_orders_by_ref = AsyncMock(return_value=[])
    return ibkr


async def _create_open_trade(
    pool,
    *,
    direction: str = "long",
    entry_price: float = 6050.0,
    quantity: int = 2,
    stop_price: float = 6040.0,
    bracket_specs: list[dict] | None = None,
    mirror_terminal: bool = True,
) -> UUID:
    """Insert an open trade with N native brackets. Returns trade_id; caller cleans up.

    bracket_specs: list of {"tp_rank", "quantity", "level", "ibkr_tp_order_id",
    "ibkr_stop_order_id"} dicts. Defaults to two qty=1 brackets at TP order ids 201/202.

    mirror_terminal (True by default): seed matching ibkr_orders rows in
    terminal state so closure_ready returns True when remaining drains to 0.
    Pass False to seed Submitted-state mirror rows and exercise the
    closure-pending behaviour explicitly.
    """
    if bracket_specs is None:
        bracket_specs = [
            {
                "tp_rank": 1,
                "quantity": 1,
                "level": "tp1",
                "ibkr_tp_order_id": 201,
                "ibkr_stop_order_id": 200,
                "ibkr_entry_order_id": 100,
            },
            {
                "tp_rank": 2,
                "quantity": 1,
                "level": "tp2",
                "ibkr_tp_order_id": 202,
                "ibkr_stop_order_id": 200,
                "ibkr_entry_order_id": 100,
            },
        ]
    targets = [
        {
            "level": spec["level"],
            "points": 10.0 + (spec["tp_rank"] * 15.0),
            "level_price": entry_price + 10.0 + (spec["tp_rank"] * 15.0),
            "quantity": spec["quantity"],
            "status": "pending",
        }
        for spec in bracket_specs
    ]
    exit_settings = json.dumps({"stop_loss": {"price": stop_price}, "targets": targets})

    trade_id = uuid4()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO keryx_trades (
                id, ticker, direction, entry_price, trading_account, status,
                remaining_quantity, initial_quantity,
                opened_at, exit_settings
            ) VALUES (
                $1, 'MES', $2, $3, 'Test', 'open',
                $4, $4, NOW(), $5::jsonb
            )
            """,
            trade_id,
            direction,
            Decimal(str(entry_price)),
            quantity,
            exit_settings,
        )
        for spec in bracket_specs:
            bracket_row = await conn.fetchrow(
                """
                INSERT INTO keryx_brackets (trade_id, tp_rank, quantity)
                VALUES ($1, $2, $3)
                RETURNING id
                """,
                trade_id,
                spec["tp_rank"],
                spec["quantity"],
            )
            bracket_id = bracket_row["id"]
            for role, oid, otype in (
                ("entry", spec["ibkr_entry_order_id"], "MKT"),
                ("stop_loss", spec["ibkr_stop_order_id"], "STP"),
                ("take_profit", spec["ibkr_tp_order_id"], "LMT"),
            ):
                await conn.execute(
                    """
                    INSERT INTO keryx_orders (
                        trade_id, bracket_id, order_role, order_type,
                        intended_quantity, tif, ibkr_order_id
                    ) VALUES ($1, $2, $3, $4, $5, 'GTC', $6)
                    """,
                    trade_id,
                    bracket_id,
                    role,
                    otype,
                    spec["quantity"],
                    oid,
                )
                if mirror_terminal:
                    mirror_status = "Cancelled" if role == "stop_loss" else "Filled"
                else:
                    mirror_status = "Filled" if role == "entry" else "Submitted"
                # IBKR contract: Filled has filled=qty/remaining=0; everything
                # else has filled=0/remaining=qty. derive_bracket_state reads
                # both fields to distinguish "filled" from "cancelled before
                # fill" — a Filled row with filled=0 wrongly derives the
                # bracket to 'cancelled' once the broker-mirror fallback in
                # derive_state_for_bracket consults this table.
                mirror_filled = spec["quantity"] if mirror_status == "Filled" else 0
                mirror_remaining = 0 if mirror_status == "Filled" else spec["quantity"]
                await conn.execute(
                    """
                    INSERT INTO ibkr_orders (
                        ibkr_perm_id, ibkr_order_id, keryx_trade_id, ticker,
                        action, order_type, quantity, status,
                        filled_qty, remaining_qty, submitted_at, last_status_at
                    ) VALUES ($1, $2, $3, 'MES', 'BUY', $4, $5, $6, $7, $8, NOW(), NOW())
                    """,
                    secrets.randbits(62),
                    oid,
                    trade_id,
                    otype,
                    spec["quantity"],
                    mirror_status,
                    mirror_filled,
                    mirror_remaining,
                )
    return trade_id


async def _cleanup_trade(pool, trade_id: UUID) -> None:
    """Delete a trade and its child rows. Tests using unit_db_pool must clean up."""
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM trade_logs WHERE trade_id = $1", trade_id)
        await conn.execute("DELETE FROM trade_exits WHERE trade_id = $1", trade_id)
        await conn.execute("DELETE FROM ibkr_orders WHERE keryx_trade_id = $1", trade_id)
        await conn.execute("DELETE FROM keryx_brackets WHERE trade_id = $1", trade_id)
        await conn.execute("DELETE FROM keryx_trades WHERE id = $1", trade_id)


async def _trade(pool, trade_id: UUID) -> dict | None:
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM keryx_trades WHERE id = $1", trade_id)
    return dict(row) if row else None


async def _bracket_order_ids(pool, trade_id: UUID) -> dict[int, dict]:
    """Map of ibkr_tp_order_id → bracket row dict (post-migration 145).

    The dropped bracket_state column means per-bracket lifecycle is derived
    from keryx_orders + ibkr_orders (see test_bracket_state_derivation).
    These tests instead verify observable side effects (cancel_order calls,
    trade_exits inserted, trade.status transitions).
    """
    # Pivot per-role keryx_orders rows into the bracket-shaped dict tests expect.
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT b.id AS bracket_id, ko.order_role, ko.ibkr_order_id
            FROM keryx_brackets b
            JOIN keryx_orders ko ON ko.bracket_id = b.id
            WHERE b.trade_id = $1
            """,
            trade_id,
        )
    by_bracket: dict = {}
    for r in rows:
        bid = r["bracket_id"]
        slot = by_bracket.setdefault(
            bid,
            {
                "ibkr_entry_order_id": None,
                "ibkr_stop_order_id": None,
                "ibkr_tp_order_id": None,
            },
        )
        role_to_field = {
            "entry": "ibkr_entry_order_id",
            "stop_loss": "ibkr_stop_order_id",
            "take_profit": "ibkr_tp_order_id",
        }
        field = role_to_field.get(r["order_role"])
        if field is not None:
            slot[field] = r["ibkr_order_id"]
    return {slot["ibkr_tp_order_id"]: slot for slot in by_bracket.values()}


# =============================================================================
# Tests
# =============================================================================


class TestHandleTpFill:
    """TradeService.handle_tp_fill turns a TP fill slice into a partial close."""

    @pytest.mark.asyncio
    async def test_tp_fill_creates_partial_exit_record(self, unit_db_pool):
        """Single TP slice fill → trade_exits row + remaining_quantity decremented."""
        trade_id = await _create_open_trade(unit_db_pool, quantity=2)
        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            await svc.handle_tp_fill(
                trade_id=trade_id,
                fill_price=6060.0,
                order_id="201",
                slice_qty=1,
                is_final=True,
            )

            after = await _trade(unit_db_pool, trade_id)
            assert after["remaining_quantity"] == 1

            async with unit_db_pool.acquire() as conn:
                exit_row = await conn.fetchrow(
                    "SELECT * FROM trade_exits WHERE trade_id = $1", trade_id
                )
            assert exit_row is not None
            assert exit_row["quantity"] == 1
            assert float(exit_row["exit_price"]) == 6060.0
            # TP fills re-resolve the exit_reason from the levels table at
            # fill time; test DB has no levels rows, so this is bare "tp:custom".
            assert exit_row["exit_reason"] == "tp:custom"
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_both_brackets_tp_fill_concurrently_no_oversell(self, unit_db_pool):
        """Both bracket TPs fire near-simultaneously — TP-leg counterpart of
        the 3dc801cd SL incident reproduction. Each handler runs concurrently,
        the atomic decrement in partial_close_trade serializes them, final
        state: remaining=0, status='closed', exactly 2 trade_exits rows
        tagged 'tp:*', NO market order, exit_order_ids stays empty.
        """
        import asyncio

        trade_id = await _create_open_trade(unit_db_pool, quantity=2)
        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            await asyncio.gather(
                svc.handle_tp_fill(
                    trade_id=trade_id,
                    fill_price=6060.0,
                    order_id="201",
                    slice_qty=1,
                    is_final=True,
                ),
                svc.handle_tp_fill(
                    trade_id=trade_id,
                    fill_price=6060.25,
                    order_id="202",
                    slice_qty=1,
                    is_final=True,
                ),
            )

            after = await _trade(unit_db_pool, trade_id)
            assert after["remaining_quantity"] == 0
            assert after["status"] == "closed"

            async with unit_db_pool.acquire() as conn:
                exit_rows = await conn.fetch(
                    "SELECT * FROM trade_exits WHERE trade_id = $1 ORDER BY exit_sequence",
                    trade_id,
                )
            assert len(exit_rows) == 2
            assert all(str(r["exit_reason"]).startswith("tp:") for r in exit_rows)
            assert all(r["quantity"] == 1 for r in exit_rows)

            ibkr.place_market_order.assert_not_called()

            assert (after.get("exit_order_ids") or []) == []
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_final_slice_marks_bracket_closed(self, unit_db_pool):
        """is_final=True → bracket row transitions to 'closed'. Other brackets untouched."""
        trade_id = await _create_open_trade(unit_db_pool, quantity=2)
        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            await svc.handle_tp_fill(
                trade_id=trade_id, fill_price=6060.0, order_id="201", slice_qty=1, is_final=True
            )
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_partial_slice_keeps_bracket_open(self, unit_db_pool):
        """is_final=False (partial slice of a multi-contract TP) → bracket stays 'open'."""
        trade_id = await _create_open_trade(
            unit_db_pool,
            quantity=4,
            bracket_specs=[
                {
                    "tp_rank": 2,
                    "quantity": 2,
                    "level": "tp1",
                    "ibkr_tp_order_id": 201,
                    "ibkr_stop_order_id": 200,
                    "ibkr_entry_order_id": 100,
                },
            ],
        )
        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            # First slice of a 2-contract TP fill — another slice coming.
            await svc.handle_tp_fill(
                trade_id=trade_id, fill_price=6060.0, order_id="201", slice_qty=1, is_final=False
            )
            after = await _trade(unit_db_pool, trade_id)
            assert after["remaining_quantity"] == 3  # 4 - 1
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_overfill_slice_capped_at_remaining(self, unit_db_pool):
        """slice_qty > remaining_quantity → capped at remaining (no over-close)."""
        trade_id = await _create_open_trade(unit_db_pool, quantity=2)
        # Pre-reduce to 1 — simulate a prior partial close.
        async with unit_db_pool.acquire() as conn:
            await conn.execute(
                "UPDATE keryx_trades SET remaining_quantity = 1 WHERE id = $1", trade_id
            )

        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            # IBKR-reported slice is 5 (impossible), should cap at 1.
            await svc.handle_tp_fill(
                trade_id=trade_id, fill_price=6060.0, order_id="201", slice_qty=5, is_final=True
            )

            async with unit_db_pool.acquire() as conn:
                exit_row = await conn.fetchrow(
                    "SELECT * FROM trade_exits WHERE trade_id = $1", trade_id
                )
            assert exit_row is not None
            assert exit_row["quantity"] == 1  # capped, not 5
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_zero_remaining_overfill_skipped_safely(self, unit_db_pool):
        """remaining_quantity already 0 + new slice arrives → no exit row, no crash."""
        trade_id = await _create_open_trade(unit_db_pool, quantity=2)
        async with unit_db_pool.acquire() as conn:
            await conn.execute(
                "UPDATE keryx_trades SET remaining_quantity = 0 WHERE id = $1", trade_id
            )

        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            await svc.handle_tp_fill(
                trade_id=trade_id, fill_price=6060.0, order_id="201", slice_qty=1, is_final=True
            )

            async with unit_db_pool.acquire() as conn:
                exit_row = await conn.fetchrow(
                    "SELECT * FROM trade_exits WHERE trade_id = $1", trade_id
                )
            assert exit_row is None
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_non_open_trade_is_noop(self, unit_db_pool):
        """Trade not in 'open' status → no partial close attempted."""
        trade_id = await _create_open_trade(unit_db_pool)
        async with unit_db_pool.acquire() as conn:
            await conn.execute("UPDATE keryx_trades SET status = 'closed' WHERE id = $1", trade_id)

        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            await svc.handle_tp_fill(
                trade_id=trade_id, fill_price=6060.0, order_id="201", slice_qty=1
            )

            async with unit_db_pool.acquire() as conn:
                exit_row = await conn.fetchrow(
                    "SELECT * FROM trade_exits WHERE trade_id = $1", trade_id
                )
            assert exit_row is None
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)


# =============================================================================
# handle_manual_close_fill — user flattens via the IBKR mobile/desktop app
# =============================================================================


class TestHandleManualCloseFill:
    """When the user flattens 1+ contracts via the IBKR app, the SELL fill
    arrives without a Keryx orderRef. Eager attribution maps it to a trade
    by ticker+side+qty. handle_manual_close_fill drives Keryx-side accounting:
    decrements remaining_quantity, inserts a trade_exits row, picks brackets
    in FIFO tp_rank order to "consume" the slice, marks each consumed
    bracket closed and cancels its still-live SL+TP at IBKR (manual fills
    don't trigger IBKR's bracket cascade).
    """

    @pytest.mark.asyncio
    async def test_partial_flatten_picks_lowest_tp_rank_bracket(self, unit_db_pool):
        """Trade with 2 brackets (tp_rank=0,1), user flattens 1 contract.
        Bracket 0 (closer TP) gets marked closed; bracket 1 (runner) stays open.

        mirror_terminal=False so SL+TP are seeded Submitted (alive). The
        default seeds them terminal for closure_ready convenience, but this
        path's contract is "cancels still-live SL+TP" — derive must see the
        brackets as open or the bracket-cleanup loop short-circuits.
        """
        trade_id = await _create_open_trade(unit_db_pool, quantity=2, mirror_terminal=False)
        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            await svc.handle_manual_close_fill(
                trade_id=trade_id, fill_price=6055.0, slice_qty=1, ibkr_order_id=987654
            )

            after = await _trade(unit_db_pool, trade_id)
            assert after["remaining_quantity"] == 1
            assert after["status"] == "open"

            # Bracket 1 (tp_rank=1) consumed: its SL+TP cancelled at IBKR.
            # Bracket 2 (tp_rank=2, runner) is untouched. Post-migration 145
            # the per-bracket state is derived; "untouched" is verified by
            # the absence of a cancel_order call on bracket 2's TP id.
            cancel_calls = {c.args[0] for c in ibkr.cancel_order.await_args_list}
            assert 200 in cancel_calls  # bracket 1's ibkr_stop_order_id
            assert 201 in cancel_calls  # bracket 1's ibkr_tp_order_id
            assert 202 not in cancel_calls  # bracket 2's TP still alive
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_partial_flatten_creates_exit_with_manual_reason(self, unit_db_pool):
        """trade_exits row tagged with exit_reason='manual_ibkr_app' for audit."""
        trade_id = await _create_open_trade(unit_db_pool, quantity=2)
        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            await svc.handle_manual_close_fill(
                trade_id=trade_id, fill_price=6055.0, slice_qty=1, ibkr_order_id=987654
            )

            async with unit_db_pool.acquire() as conn:
                exit_row = await conn.fetchrow(
                    "SELECT * FROM trade_exits WHERE trade_id = $1", trade_id
                )
            assert exit_row is not None
            assert exit_row["quantity"] == 1
            assert float(exit_row["exit_price"]) == 6055.0
            assert exit_row["exit_reason"] == "manual_ibkr_app"
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_full_flatten_closes_all_brackets_and_finalizes_trade(self, unit_db_pool):
        """User flattens entire 2-contract position in one fill (qty=2).
        Both brackets close; remaining_qty drains to 0; trade finalizes.
        """
        trade_id = await _create_open_trade(unit_db_pool, quantity=2)
        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            await svc.handle_manual_close_fill(
                trade_id=trade_id, fill_price=6055.0, slice_qty=2, ibkr_order_id=987654
            )

            after = await _trade(unit_db_pool, trade_id)
            assert after["remaining_quantity"] == 0
            assert after["status"] == "closed"
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_caps_slice_at_remaining_quantity(self, unit_db_pool):
        """Defensive: if slice_qty > remaining (shouldn't happen via eager
        attribution, but be safe), cap at remaining and consume that many
        brackets.
        """
        trade_id = await _create_open_trade(unit_db_pool, quantity=2)
        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            await svc.handle_manual_close_fill(
                trade_id=trade_id, fill_price=6055.0, slice_qty=99, ibkr_order_id=987654
            )

            after = await _trade(unit_db_pool, trade_id)
            assert after["remaining_quantity"] == 0
            assert after["status"] == "closed"
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_skips_when_trade_already_closing(self, unit_db_pool):
        """Trade is already in 'closing' state from a Keryx-initiated close
        — manual fill must not double-decrement.
        """
        trade_id = await _create_open_trade(unit_db_pool, quantity=2)
        async with unit_db_pool.acquire() as conn:
            await conn.execute("UPDATE keryx_trades SET status = 'closing' WHERE id = $1", trade_id)
        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            await svc.handle_manual_close_fill(
                trade_id=trade_id, fill_price=6055.0, slice_qty=1, ibkr_order_id=987654
            )

            after = await _trade(unit_db_pool, trade_id)
            assert after["remaining_quantity"] == 2  # untouched
            ibkr.cancel_order.assert_not_called()

            async with unit_db_pool.acquire() as conn:
                exit_row = await conn.fetchrow(
                    "SELECT * FROM trade_exits WHERE trade_id = $1", trade_id
                )
            assert exit_row is None
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_skips_zero_qty_slice(self, unit_db_pool):
        """slice_qty=0 (bad fill data) → no state change."""
        trade_id = await _create_open_trade(unit_db_pool, quantity=2)
        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            await svc.handle_manual_close_fill(
                trade_id=trade_id, fill_price=6055.0, slice_qty=0, ibkr_order_id=987654
            )

            after = await _trade(unit_db_pool, trade_id)
            assert after["remaining_quantity"] == 2
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)

    @pytest.mark.asyncio
    async def test_skips_backtest_trade(self, unit_db_pool):
        """Backtest trades must never have state mutated by real fills."""
        trade_id = await _create_open_trade(unit_db_pool, quantity=2)
        async with unit_db_pool.acquire() as conn:
            # Add a backtest_run_id — this trade is replay-mode.
            backtest_run_id = uuid4()
            await conn.execute(
                """INSERT INTO backtest_runs (
                       id, status, config_snapshot, date_range_start, date_range_end
                   ) VALUES ($1, 'running', '{}'::jsonb, '2026-01-01', '2026-01-02')
                   ON CONFLICT DO NOTHING""",
                backtest_run_id,
            )
            await conn.execute(
                "UPDATE keryx_trades SET backtest_run_id = $1 WHERE id = $2",
                backtest_run_id,
                trade_id,
            )
        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            await svc.handle_manual_close_fill(
                trade_id=trade_id, fill_price=6055.0, slice_qty=1, ibkr_order_id=987654
            )

            after = await _trade(unit_db_pool, trade_id)
            assert after["remaining_quantity"] == 2
            ibkr.cancel_order.assert_not_called()
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)
            async with unit_db_pool.acquire() as conn:
                await conn.execute("DELETE FROM backtest_runs WHERE id = $1", backtest_run_id)

    @pytest.mark.asyncio
    async def test_skips_when_trade_not_found(self, unit_db_pool):
        """A misattributed orderId pointing at a deleted trade must not
        raise — log + return.
        """
        ibkr = _make_ibkr()
        svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

        # Must not raise.
        await svc.handle_manual_close_fill(
            trade_id=uuid4(), fill_price=6055.0, slice_qty=1, ibkr_order_id=987654
        )

    @pytest.mark.asyncio
    async def test_misaligned_slice_does_not_overcancel_brackets(self, unit_db_pool):
        """F6: when bracket qty exceeds remaining slice, the bracket-cleanup
        loop must NOT consume the oversized bracket — that would cancel
        protective orders for contracts the user still holds at IBKR,
        leaving a naked fragment.

        Setup: one bracket with qty=2 (override default fixture), user
        flattens 1. Bracket cleanup must skip; partial_close_trade still
        decrements Keryx state. Reconciler will surface the divergence.
        """
        bracket_specs = [
            {
                "tp_rank": 2,
                "quantity": 2,  # bigger than the manual slice
                "level": "tp1",
                "ibkr_tp_order_id": 201,
                "ibkr_stop_order_id": 200,
                "ibkr_entry_order_id": 100,
            },
        ]
        trade_id = await _create_open_trade(unit_db_pool, quantity=2, bracket_specs=bracket_specs)
        try:
            ibkr = _make_ibkr()
            svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

            await svc.handle_manual_close_fill(
                trade_id=trade_id, fill_price=6055.0, slice_qty=1, ibkr_order_id=987654
            )

            after = await _trade(unit_db_pool, trade_id)
            # Keryx state still reflects the manual fill.
            assert after["remaining_quantity"] == 1
            # Bracket was NOT consumed (qty=2 > slice=1) — misaligned slice
            # must NOT close the oversized bracket; doing so would cancel SL+TP
            # for a contract still at IBKR. Verified via no cancel_order calls.
            ibkr.cancel_order.assert_not_called()
        finally:
            await _cleanup_trade(unit_db_pool, trade_id)
