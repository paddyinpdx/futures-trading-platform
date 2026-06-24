"""Safety tests for BracketController._send_market_exit.

The chokepoint for all close-side market orders. Five guards must hold:

1. Re-fetch the trade row before reading remaining_quantity. The snapshot
   passed in by request_close goes stale across step 1 (cancel-TPs loop).
2. Re-run the unreflected-fills check inside the chokepoint. Catches fills
   that landed after the position guard ran.
3. Explicit None-aware quantity handling. The legacy `0 or X` chain was a
   Python footgun on a legitimate zero remaining.
4. IBKR-position reality check. Refuse to close if the broker shows
   insufficient position in the trade's direction — catches off-Keryx
   fills (mobile/third-party) that flattened the position FIFO-style.
   The b2865371 2026-05-10 incident path bypassed the upstream
   TradeService guard and would have over-closed without this.
5. orderRef-tagged retry with status check. Closes the lost-response
   double-send window.

See plans/naked-position-structural-fix.md F5a/b/c + F12 and §1 invariant.

Test style — Guards 1/2/3 use the real DB (testcontainers `unit_db_pool`)
because they're trade-state assertions where mocks would risk drifting
from the real schema. Guard 4 is inherently mock-shaped — it tests
behavior under a simulated lost-response from IBKR that real DB state
can't reproduce. The IBKR client is always mocked (external API per
CLAUDE-testing.md guidelines).
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import cast
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest

from domain.types import TradeRow
from repositories import Repositories
from repositories.trades import TradeRepository
from services.trading.bracket_controller import BracketController
from services.trading.trade_logger import TradeLogger, disable_skip_mode, enable_skip_mode
from utils.exceptions import PartialCloseMisalignedError


@pytest.fixture(autouse=True)
def _skip_trade_logs():
    enable_skip_mode()
    yield
    disable_skip_mode()


# =============================================================================
# Real-DB helpers
# =============================================================================


async def _insert_trade(
    pool,
    *,
    quantity: int = 2,
    remaining_quantity: int = 2,
    status: str = "closing",
    direction: str = "long",
) -> UUID:
    """Insert an open trade with two qty=1 brackets (orderIds 200/201, 210/211).

    Post-migration 145: trades.quantity / bracket_state / keryx_brackets.bracket_state
    are all dropped. Per-bracket state is derived from keryx_orders +
    ibkr_orders (see services.trading.bracket_state_derivation).
    """
    targets = [
        {"level": "tp1", "points": 10.0, "level_price": 6060.0, "quantity": 1, "status": "pending"},
        {"level": "tp2", "points": 25.0, "level_price": 6075.0, "quantity": 1, "status": "pending"},
    ]
    exit_settings = json.dumps({"stop_loss": {"price": 6040.0}, "targets": targets})
    trade_id = uuid4()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO keryx_trades (
                id, ticker, direction, entry_price, trading_account, status,
                remaining_quantity, initial_quantity, opened_at, exit_settings
            ) VALUES (
                $1, 'MES', $2, $3, 'Test', $4,
                $5, $6, NOW(), $7::jsonb
            )
            """,
            trade_id,
            direction,
            Decimal("6050.00"),
            status,
            remaining_quantity,
            quantity,
            exit_settings,
        )
        # tp_rank values 1/2 (post-migration 145 — was 0/1).
        for spec in [
            (100, 200, 201, 1),
            (110, 210, 211, 2),
        ]:
            entry, stop, tp, tp_rank = spec
            bracket_row = await conn.fetchrow(
                """
                INSERT INTO keryx_brackets (trade_id, tp_rank, quantity)
                VALUES ($1, $2, 1)
                RETURNING id
                """,
                trade_id,
                tp_rank,
            )
            bracket_id = bracket_row["id"]
            for role, oid, otype in (
                ("entry", entry, "MKT"),
                ("stop_loss", stop, "STP"),
                ("take_profit", tp, "LMT"),
            ):
                await conn.execute(
                    """
                    INSERT INTO keryx_orders (
                        trade_id, bracket_id, order_role, order_type,
                        intended_quantity, tif, ibkr_order_id
                    ) VALUES ($1, $2, $3, $4, 1, 'GTC', $5)
                    """,
                    trade_id,
                    bracket_id,
                    role,
                    otype,
                    oid,
                )
    return trade_id


async def _insert_unreflected_fill(pool, trade_id: UUID, order_id: int) -> None:
    """Insert a ibkr_executions row whose ibkr_order_id matches a live
    bracket. find_unreflected_bracket_fills will return this as unreflected
    until the bracket's broker-side state is terminal.

    Post-migration 145: the "is the bracket still alive at broker?" predicate
    is enforced via the JOIN to ibkr_orders (status IN alive states).
    Without a matching IBKR-side order row, the EXISTS clause returns false
    and the fill would not be classified as unreflected. We insert a
    Submitted-status row so the predicate fires.
    """
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO ibkr_executions (
                keryx_trade_id, ibkr_exec_id, ibkr_order_id, ibkr_perm_id, acct_number,
                ticker, side, quantity, price, avg_price, cum_qty,
                exchange, executed_at
            ) VALUES (
                $1, $2, $3, $4, 'TEST',
                'MES', 'SLD', 1, 6040.0, 6040.0, 1,
                'GLOBEX', NOW()
            )
            """,
            trade_id,
            f"exec-{uuid4().hex[:8]}",
            order_id,
            order_id * 10000,
        )
        await conn.execute(
            """
            INSERT INTO ibkr_orders (
                ibkr_perm_id, ibkr_order_id, keryx_trade_id, ticker,
                action, order_type, quantity, status, filled_qty, remaining_qty,
                submitted_at, last_status_at
            ) VALUES (
                $1, $2, $3, 'MES', 'SELL', 'STP', 1, 'Submitted', 0, 1,
                NOW(), NOW()
            )
            ON CONFLICT (ibkr_perm_id) DO NOTHING
            """,
            order_id * 10000 + 1,
            order_id,
            trade_id,
        )


async def _cleanup_trade(pool, trade_id: UUID) -> None:
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM trade_logs WHERE trade_id = $1", trade_id)
        await conn.execute("DELETE FROM ibkr_executions WHERE keryx_trade_id = $1", trade_id)
        await conn.execute("DELETE FROM ibkr_orders WHERE keryx_trade_id = $1", trade_id)
        await conn.execute("DELETE FROM trade_exits WHERE trade_id = $1", trade_id)
        await conn.execute("DELETE FROM keryx_orders WHERE trade_id = $1", trade_id)
        await conn.execute("DELETE FROM keryx_brackets WHERE trade_id = $1", trade_id)
        await conn.execute("DELETE FROM keryx_trades WHERE id = $1", trade_id)


def _make_ibkr(
    *,
    place_returns: list,
    find_orders_returns=None,
    find_orders_raises=False,
    positions: list | None = None,
    positions_raises: bool = False,
):
    ibkr = MagicMock()
    ibkr.is_connected = MagicMock(return_value=True)
    ibkr.place_market_order = AsyncMock(side_effect=place_returns)
    if find_orders_raises:
        ibkr.find_orders_by_ref = AsyncMock(side_effect=RuntimeError("query failed"))
    else:
        ibkr.find_orders_by_ref = AsyncMock(side_effect=find_orders_returns or [[]])
    # Default IBKR position: MES long 2 — enough to satisfy the close that
    # _insert_trade's default trade (quantity=2, direction=long) requires.
    # Tests for the position guard override `positions` explicitly.
    if positions_raises:
        ibkr.get_positions = AsyncMock(side_effect=RuntimeError("portfolio unavailable"))
    else:
        ibkr.get_positions = AsyncMock(
            return_value=positions if positions is not None else [{"ticker": "MES", "quantity": 2}]
        )
    return ibkr


def _make_controller(pool, ibkr) -> BracketController:
    repos = Repositories(pool)
    return BracketController(
        ibkr,
        TradeRepository(pool),
        TradeLogger(repos),
        exec_repo=repos.ibkr_executions,
        keryx_orders_repo=repos.keryx_orders,
        ibkr_orders_repo=repos.ibkr_orders,
    )


# =============================================================================
# Guard 1: re-fetch trade row from DB
# =============================================================================


@pytest.mark.asyncio
async def test_refetches_trade_row_before_reading_quantity(unit_db_pool):
    """Stale snapshot says remaining=2; DB row says remaining=0 (mid-flight
    bracket fill scenario). Must NOT send a market order, and must return
    True (legitimate-flat — caller will reconcile status).
    """
    trade_id = await _insert_trade(unit_db_pool, remaining_quantity=0)
    try:
        ibkr = _make_ibkr(place_returns=[42])
        ctrl = _make_controller(unit_db_pool, ibkr)
        stale = {
            "id": trade_id,
            "ticker": "MES",
            "direction": "long",
            "remaining_quantity": 2,
        }

        result = await ctrl._send_market_exit(cast(TradeRow, stale), exit_reason="test_close")

        assert result is True
        ibkr.place_market_order.assert_not_called()
    finally:
        await _cleanup_trade(unit_db_pool, trade_id)


@pytest.mark.asyncio
async def test_aborts_when_trade_row_missing(unit_db_pool):
    """If the trade row vanished between request_close and now, abort
    fail-closed rather than send a blind market order.
    """
    bogus_id = uuid4()
    ibkr = _make_ibkr(place_returns=[42])
    ctrl = _make_controller(unit_db_pool, ibkr)
    stale = {
        "id": bogus_id,
        "ticker": "MES",
        "direction": "long",
        "remaining_quantity": 2,
    }

    result = await ctrl._send_market_exit(cast(TradeRow, stale), exit_reason="test_close")

    assert result is False
    ibkr.place_market_order.assert_not_called()


# =============================================================================
# Guard 2: re-check unreflected fills
# =============================================================================


@pytest.mark.asyncio
async def test_aborts_on_unreflected_fills(unit_db_pool):
    """Bracket fill landed during step 1 of request_close; per-bracket handler
    is mid-flight (fill row exists but bracket still 'open'). Refuse to send
    a market order on top of that.
    """
    trade_id = await _insert_trade(unit_db_pool)
    try:
        # Insert a fill row for bracket 0's ibkr_stop_order_id (200) — bracket
        # still 'open' so find_unreflected_bracket_fills will return it.
        await _insert_unreflected_fill(unit_db_pool, trade_id, order_id=200)

        ibkr = _make_ibkr(place_returns=[42])
        ctrl = _make_controller(unit_db_pool, ibkr)
        snapshot = {
            "id": trade_id,
            "ticker": "MES",
            "direction": "long",
            "remaining_quantity": 2,
        }

        result = await ctrl._send_market_exit(cast(TradeRow, snapshot), exit_reason="test_close")

        assert result is False
        ibkr.place_market_order.assert_not_called()
    finally:
        await _cleanup_trade(unit_db_pool, trade_id)


@pytest.mark.asyncio
async def test_unreflected_fills_query_failure_aborts_fail_closed(unit_db_pool):
    """If the unreflected-fills query raises, abort. Refusing to close on
    uncertain ledger state is the safe behavior.
    """
    trade_id = await _insert_trade(unit_db_pool)
    try:
        ibkr = _make_ibkr(place_returns=[42])
        ctrl = _make_controller(unit_db_pool, ibkr)
        # Inject a faulty exec_repo that raises on the call.
        ctrl._exec_repo = MagicMock()
        ctrl._exec_repo.find_unreflected_bracket_fills = AsyncMock(
            side_effect=RuntimeError("db down")
        )
        snapshot = {
            "id": trade_id,
            "ticker": "MES",
            "direction": "long",
            "remaining_quantity": 2,
        }

        result = await ctrl._send_market_exit(cast(TradeRow, snapshot), exit_reason="test_close")

        assert result is False
        ibkr.place_market_order.assert_not_called()
    finally:
        await _cleanup_trade(unit_db_pool, trade_id)


# =============================================================================
# Guard 4: IBKR-position reality check (b2865371 regression guard)
# =============================================================================


@pytest.mark.asyncio
async def test_aborts_when_ibkr_position_flat(unit_db_pool):
    """b2865371 2026-05-10 timeline: operator's IBKR-mobile buys FIFO-closed
    the short, but Keryx's cancel path still tried to BUY 2. With IBKR
    showing position=0, the chokepoint must refuse to send.
    """
    trade_id = await _insert_trade(unit_db_pool, direction="short")
    try:
        ibkr = _make_ibkr(place_returns=[42], positions=[])  # empty = flat at IBKR
        ctrl = _make_controller(unit_db_pool, ibkr)
        snapshot = {
            "id": trade_id,
            "ticker": "MES",
            "direction": "short",
            "remaining_quantity": 2,
        }

        result = await ctrl._send_market_exit(cast(TradeRow, snapshot), exit_reason="test_close")

        assert result is False
        ibkr.place_market_order.assert_not_called()
    finally:
        await _cleanup_trade(unit_db_pool, trade_id)


@pytest.mark.asyncio
async def test_aborts_when_ibkr_position_short_for_long_close(unit_db_pool):
    """Long trade wants to SELL 2; IBKR shows short -1. Closing would flip
    the sign — abort.
    """
    trade_id = await _insert_trade(unit_db_pool, direction="long")
    try:
        ibkr = _make_ibkr(place_returns=[42], positions=[{"ticker": "MES", "quantity": -1}])
        ctrl = _make_controller(unit_db_pool, ibkr)
        snapshot = {
            "id": trade_id,
            "ticker": "MES",
            "direction": "long",
            "remaining_quantity": 2,
        }

        result = await ctrl._send_market_exit(cast(TradeRow, snapshot), exit_reason="test_close")

        assert result is False
        ibkr.place_market_order.assert_not_called()
    finally:
        await _cleanup_trade(unit_db_pool, trade_id)


@pytest.mark.asyncio
async def test_aborts_when_ibkr_position_partial_for_short_close(unit_db_pool):
    """Short trade wants to BUY 2; IBKR shows short -1 (less than expected).
    Buying 2 would flip to +1 long — abort. Catches the case where ONE of
    the user's manual buys already partially closed the position.
    """
    trade_id = await _insert_trade(unit_db_pool, direction="short")
    try:
        ibkr = _make_ibkr(place_returns=[42], positions=[{"ticker": "MES", "quantity": -1}])
        ctrl = _make_controller(unit_db_pool, ibkr)
        snapshot = {
            "id": trade_id,
            "ticker": "MES",
            "direction": "short",
            "remaining_quantity": 2,
        }

        result = await ctrl._send_market_exit(cast(TradeRow, snapshot), exit_reason="test_close")

        assert result is False
        ibkr.place_market_order.assert_not_called()
    finally:
        await _cleanup_trade(unit_db_pool, trade_id)


@pytest.mark.asyncio
async def test_proceeds_when_ibkr_position_matches(unit_db_pool):
    """Long trade wants to SELL 2; IBKR shows long +2. Position guard
    passes; the market order is sent.
    """
    trade_id = await _insert_trade(unit_db_pool, direction="long")
    try:
        ibkr = _make_ibkr(place_returns=[42], positions=[{"ticker": "MES", "quantity": 2}])
        ctrl = _make_controller(unit_db_pool, ibkr)
        snapshot = {
            "id": trade_id,
            "ticker": "MES",
            "direction": "long",
            "remaining_quantity": 2,
        }

        result = await ctrl._send_market_exit(cast(TradeRow, snapshot), exit_reason="test_close")

        assert result is True
        ibkr.place_market_order.assert_called_once()
        call_kwargs = ibkr.place_market_order.call_args
        # Closing a long → SELL
        assert call_kwargs.args[1] == "SELL"
        assert call_kwargs.args[2] == 2
    finally:
        await _cleanup_trade(unit_db_pool, trade_id)


@pytest.mark.asyncio
async def test_position_query_failure_aborts_fail_closed(unit_db_pool):
    """IBKR get_positions raising aborts the close. A close we can't verify
    against the broker is safer deferred than fired blind.
    """
    trade_id = await _insert_trade(unit_db_pool)
    try:
        ibkr = _make_ibkr(place_returns=[42], positions_raises=True)
        ctrl = _make_controller(unit_db_pool, ibkr)
        snapshot = {
            "id": trade_id,
            "ticker": "MES",
            "direction": "long",
            "remaining_quantity": 2,
        }

        result = await ctrl._send_market_exit(cast(TradeRow, snapshot), exit_reason="test_close")

        assert result is False
        ibkr.place_market_order.assert_not_called()
    finally:
        await _cleanup_trade(unit_db_pool, trade_id)


# =============================================================================
# Guard 3: explicit None handling for quantity
# =============================================================================


@pytest.mark.asyncio
async def test_zero_remaining_does_not_fall_back_to_original_quantity(unit_db_pool):
    """Regression for the `0 or X` Python gotcha. Trade with quantity=2,
    remaining_quantity=0 (legitimate flat). Must NOT send a market order —
    the legacy `or` chain treated 0 as falsy and fell back to quantity=2.
    """
    trade_id = await _insert_trade(unit_db_pool, quantity=2, remaining_quantity=0)
    try:
        ibkr = _make_ibkr(place_returns=[42])
        ctrl = _make_controller(unit_db_pool, ibkr)
        snapshot = {
            "id": trade_id,
            "ticker": "MES",
            "direction": "long",
            "remaining_quantity": 0,
        }

        result = await ctrl._send_market_exit(cast(TradeRow, snapshot), exit_reason="test_close")

        assert result is True
        ibkr.place_market_order.assert_not_called()
    finally:
        await _cleanup_trade(unit_db_pool, trade_id)


# =============================================================================
# Guard 4: orderRef-tagged retry with status check (F12)
#
# These tests use mock-only setup — the SUT behavior depends on what IBKR
# returns from place_market_order/find_orders_by_ref under simulated
# response loss. That can't be reproduced via real DB state.
# =============================================================================


@pytest.mark.asyncio
async def test_first_attempt_passes_order_ref_to_place_market_order(unit_db_pool):
    """The first attempt must carry an orderRef so a lost-response retry can
    detect that the original order actually landed at IBKR.
    """
    trade_id = await _insert_trade(unit_db_pool)
    try:
        ibkr = _make_ibkr(place_returns=[42])
        ctrl = _make_controller(unit_db_pool, ibkr)
        snapshot = {
            "id": trade_id,
            "ticker": "MES",
            "direction": "long",
            "remaining_quantity": 2,
        }

        await ctrl._send_market_exit(cast(TradeRow, snapshot), exit_reason="test_close")

        ibkr.place_market_order.assert_awaited_once()
        call_kwargs = ibkr.place_market_order.await_args.kwargs
        assert "order_ref" in call_kwargs, (
            "_send_market_exit must pass order_ref kwarg to place_market_order; "
            "without it, the retry status check has nothing to look up."
        )
        assert call_kwargs["order_ref"].startswith(f"keryx-close-{trade_id}-")
    finally:
        await _cleanup_trade(unit_db_pool, trade_id)


@pytest.mark.asyncio
async def test_lost_response_skips_retry_when_order_ref_found_at_ibkr(unit_db_pool):
    """First attempt returns None but find_orders_by_ref returns a hit —
    the order actually landed at IBKR. Must NOT retry; capture the orderId
    and proceed.

    This is the test that catches F12 regression: blind retry would
    duplicate the order and over-sell.
    """
    trade_id = await _insert_trade(unit_db_pool)
    try:
        found_order = {
            "order_id": 99,
            "ticker": "MES",
            "action": "SELL",
            "quantity": 2.0,
        }
        ibkr = _make_ibkr(
            place_returns=[None],  # only one call expected
            find_orders_returns=[[found_order]],
        )
        ctrl = _make_controller(unit_db_pool, ibkr)
        snapshot = {
            "id": trade_id,
            "ticker": "MES",
            "direction": "long",
            "remaining_quantity": 2,
        }

        result = await ctrl._send_market_exit(cast(TradeRow, snapshot), exit_reason="test_close")

        assert result is True
        assert ibkr.place_market_order.await_count == 1, (
            "lost-response retry must be skipped when orderRef is already at IBKR"
        )
        # Post-migration 145: the recovered orderId is persisted to
        # keryx_orders (order_role='exit'), not the dropped
        # trades.exit_order_ids[] array.
        async with unit_db_pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT ibkr_order_id FROM keryx_orders
                WHERE trade_id = $1 AND order_role = 'exit'
                """,
                trade_id,
            )
        assert any(r["ibkr_order_id"] == 99 for r in rows)
    finally:
        await _cleanup_trade(unit_db_pool, trade_id)


@pytest.mark.asyncio
async def test_lost_response_retries_when_order_ref_not_at_ibkr(unit_db_pool):
    """First attempt returns None, find_orders_by_ref returns []. The order
    really did fail to reach IBKR; retry is appropriate. Both attempts must
    use the SAME orderRef so the property is stable across retries.
    """
    trade_id = await _insert_trade(unit_db_pool)
    try:
        ibkr = _make_ibkr(place_returns=[None, 77], find_orders_returns=[[]])
        ctrl = _make_controller(unit_db_pool, ibkr)
        snapshot = {
            "id": trade_id,
            "ticker": "MES",
            "direction": "long",
            "remaining_quantity": 2,
        }

        result = await ctrl._send_market_exit(cast(TradeRow, snapshot), exit_reason="test_close")

        assert result is True
        assert ibkr.place_market_order.await_count == 2
        refs = [c.kwargs.get("order_ref") for c in ibkr.place_market_order.await_args_list]
        assert refs[0] == refs[1], "retry must reuse the same orderRef as the first attempt"
    finally:
        await _cleanup_trade(unit_db_pool, trade_id)


@pytest.mark.asyncio
async def test_status_check_query_failure_aborts_retry_fail_closed(unit_db_pool):
    """find_orders_by_ref raises. Refuse to retry — sending a duplicate on
    uncertain state is the F12 vector.
    """
    trade_id = await _insert_trade(unit_db_pool)
    try:
        ibkr = _make_ibkr(
            place_returns=[None],  # would be retried if we didn't abort
            find_orders_raises=True,
        )
        ctrl = _make_controller(unit_db_pool, ibkr)
        snapshot = {
            "id": trade_id,
            "ticker": "MES",
            "direction": "long",
            "remaining_quantity": 2,
        }

        result = await ctrl._send_market_exit(cast(TradeRow, snapshot), exit_reason="test_close")

        assert result is False
        assert ibkr.place_market_order.await_count == 1, (
            "must abort retry when status check fails — never duplicate on uncertain state"
        )
    finally:
        await _cleanup_trade(unit_db_pool, trade_id)


# =============================================================================
# Partial close: _send_market_exit parametrization + request_partial_close guards
# =============================================================================


@pytest.mark.asyncio
async def test_send_market_exit_partial_sizes_to_close_qty_and_stays_open(unit_db_pool):
    """Parametrized partial close: `close_qty` sizes the MKT to the slice (1,
    not the full 2) and `mark_closing=False` leaves the trade 'open' so the
    fill routes through the partial-exit bookkeeping path, not finalize."""
    trade_id = await _insert_trade(unit_db_pool, status="open", remaining_quantity=2)
    try:
        ibkr = _make_ibkr(place_returns=[42])
        ctrl = _make_controller(unit_db_pool, ibkr)
        snapshot = {
            "id": trade_id,
            "ticker": "MES",
            "direction": "long",
            "remaining_quantity": 2,
        }

        result = await ctrl._send_market_exit(
            cast(TradeRow, snapshot),
            exit_reason="operator_partial",
            close_qty=1,
            mark_closing=False,
        )

        assert result is True
        assert ibkr.place_market_order.await_count == 1
        # Sized to the slice (1), not full remaining (2). Positional args are
        # (ticker, action, quantity, ...).
        assert ibkr.place_market_order.await_args.args[2] == 1, ibkr.place_market_order.await_args
        # mark_closing=False: the trade is NOT flipped to 'closing'.
        async with unit_db_pool.acquire() as conn:
            status = await conn.fetchval("SELECT status FROM keryx_trades WHERE id = $1", trade_id)
        assert status == "open", status
    finally:
        await _cleanup_trade(unit_db_pool, trade_id)


@pytest.mark.asyncio
async def test_request_partial_close_rejects_out_of_range(unit_db_pool):
    """close_qty must be a strict partial (0 < close_qty < remaining). A full
    or empty request raises before any broker contact — full close is
    request_close's job, not this method's."""
    ibkr = _make_ibkr(place_returns=[42])
    ctrl = _make_controller(unit_db_pool, ibkr)
    snapshot = {"id": uuid4(), "ticker": "MES", "direction": "long", "remaining_quantity": 2}

    for bad in (0, 2, 3):
        with pytest.raises(PartialCloseMisalignedError):
            await ctrl.request_partial_close(
                cast(TradeRow, snapshot), bad, exit_reason="operator_partial"
            )
    ibkr.place_market_order.assert_not_called()


@pytest.mark.asyncio
async def test_request_partial_close_rejects_misaligned_slice(unit_db_pool):
    """A slice that falls INSIDE a bracket (one live qty-2 bracket, close 1) is
    rejected — cancelling that bracket would over-shed protection on a contract
    still held. No SL/TP cancel and no MKT are sent (the guard fires first)."""
    ibkr = _make_ibkr(place_returns=[42])
    ctrl = _make_controller(unit_db_pool, ibkr)
    ctrl._trade_repo.get_brackets_for_trade = AsyncMock(
        return_value=[
            {
                "id": uuid4(),
                "tp_rank": 1,
                "quantity": 2,
                "ibkr_stop_order_id": 200,
                "ibkr_tp_order_id": 201,
            }
        ]
    )
    ctrl.derive_state_for_bracket = AsyncMock(return_value="open")
    snapshot = {"id": uuid4(), "ticker": "MES", "direction": "long", "remaining_quantity": 2}

    with pytest.raises(PartialCloseMisalignedError):
        await ctrl.request_partial_close(
            cast(TradeRow, snapshot), 1, exit_reason="operator_partial"
        )
    ibkr.place_market_order.assert_not_called()
