"""Shared helpers for TWS integration tests.

Kept separate from conftest.py so they're easy to find when writing new tests.
"""

from __future__ import annotations

import asyncio
import json
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import asyncpg


async def insert_trade_row_default(
    pool: asyncpg.Pool,
    *,
    ticker: str = "MNQ",
    direction: str = "long",
    entry_price: float = 27000.0,
    quantity: int = 2,
    stop_price: float | None = None,
    tp1_price: float | None = None,
    tp2_price: float | None = None,
) -> UUID:
    """Insert a trade row the way production does.

    Critically: does NOT set bracket_state. The column default applies. This
    is the path that broke today — every test should exercise it instead of
    pre-setting bracket_state to 'pending' (which masks the regression).

    Target qty allocation matches the bracket invariant
    (pad_targets_with_placeholders): for quantity>=2 we emit 2 real targets
    that partition the position; for quantity==1 we emit a single real
    target and let the bracket controller pad with a placeholder.
    """
    is_long = direction in ("long", "bullish")
    if stop_price is None:
        stop_price = entry_price - 10.0 if is_long else entry_price + 10.0
    if tp1_price is None:
        tp1_price = entry_price + 20.0 if is_long else entry_price - 20.0
    if tp2_price is None:
        tp2_price = entry_price + 40.0 if is_long else entry_price - 40.0

    if quantity >= 2:
        tp1_qty = quantity // 2
        tp2_qty = quantity - tp1_qty
        targets = [
            {
                "level": "tp1",
                "points": abs(tp1_price - entry_price),
                "level_price": tp1_price,
                "quantity": tp1_qty,
                "status": "pending",
            },
            {
                "level": "tp2",
                "points": abs(tp2_price - entry_price),
                "level_price": tp2_price,
                "quantity": tp2_qty,
                "status": "pending",
            },
        ]
    else:
        targets = [
            {
                "level": "tp1",
                "points": abs(tp1_price - entry_price),
                "level_price": tp1_price,
                "quantity": 1,
                "status": "pending",
            },
        ]
    exit_settings = json.dumps({"stop_loss": {"price": stop_price}, "targets": targets})

    trade_id = uuid4()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO trades (
                id, ticker, direction, entry_price, trading_account, status,
                quantity, remaining_quantity, initial_quantity,
                opened_at, exit_settings
            ) VALUES (
                $1, $2, $3, $4, 'TwsTest', 'open',
                $5, $5, $5, NOW(), $6::jsonb
            )
            """,
            trade_id,
            ticker,
            direction,
            Decimal(str(entry_price)),
            quantity,
            exit_settings,
        )
    return trade_id


async def fetch_trade(pool: asyncpg.Pool, trade_id: UUID) -> dict[str, Any] | None:
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT * FROM trades WHERE id = $1", trade_id)
    return dict(row) if row else None


def stop_price_from(trade: dict[str, Any]) -> float:
    """Extract exit_settings.stop_loss.price from a trade row for submit_bracket calls.

    submit_bracket requires stop_price; the value lives on the trade row's
    exit_settings JSONB. Reading it once at the test boundary keeps the call
    sites compact.
    """
    raw = trade["exit_settings"]
    settings = json.loads(raw) if isinstance(raw, str) else raw
    return float(settings["stop_loss"]["price"])


async def wait_for_bracket_state(
    pool: asyncpg.Pool,
    trade_id: UUID,
    expected: str,
    timeout: float = 15.0,
    poll: float = 0.1,
) -> dict[str, Any]:
    """Poll until trades.bracket_state == expected (or timeout).

    Returns the trade row when matched. Raises AssertionError on timeout
    with the last-seen state to help triage flakiness.
    """
    deadline = asyncio.get_event_loop().time() + timeout
    last_state = "<not-fetched>"
    while asyncio.get_event_loop().time() < deadline:
        trade = await fetch_trade(pool, trade_id)
        if trade is None:
            last_state = "<missing>"
        else:
            last_state = trade.get("bracket_state", "<null>")
            if last_state == expected:
                return trade
        await asyncio.sleep(poll)
    raise AssertionError(
        f"bracket_state never reached {expected!r} within {timeout}s "
        f"(last seen={last_state!r}) for trade {trade_id}"
    )


async def fetch_brackets(pool: asyncpg.Pool, trade_id: UUID) -> list[dict[str, Any]]:
    """Snapshot trade_brackets rows for a trade, ordered by target_index."""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT * FROM trade_brackets WHERE trade_id = $1 ORDER BY target_index",
            trade_id,
        )
    return [dict(r) for r in rows]


async def fetch_exits(pool: asyncpg.Pool, trade_id: UUID) -> list[dict[str, Any]]:
    """Snapshot trade_exits rows for a trade, ordered by exit_sequence."""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT * FROM trade_exits WHERE trade_id = $1 ORDER BY exit_sequence",
            trade_id,
        )
    return [dict(r) for r in rows]


async def wait_for_order_status(
    ibkr,
    order_id: int,
    statuses: tuple[str, ...],
    timeout: float = 5.0,
    poll: float = 0.1,
) -> str:
    """Poll until orderId reaches one of `statuses`. Returns the status seen.

    Raises AssertionError on timeout with the last-seen status. Used across
    the TWS suite to await fill / cancel / terminal transitions on broker
    orders the test placed earlier.
    """
    deadline = asyncio.get_event_loop().time() + timeout
    last = "<not-found>"
    while asyncio.get_event_loop().time() < deadline:
        by_id = find_orders_by_id(ibkr, [order_id])
        if order_id in by_id:
            last = str(by_id[order_id].orderStatus.status)
            if last in statuses:
                return last
        await asyncio.sleep(poll)
    raise AssertionError(
        f"orderId={order_id} did not reach any of {statuses} within {timeout}s (last seen={last!r})"
    )


async def cleanup_trade_rows(pool: asyncpg.Pool, trade_ids: list[UUID]) -> None:
    """Delete test-inserted rows + dependent records."""
    if not trade_ids:
        return
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM trade_logs WHERE trade_id = ANY($1::uuid[])", trade_ids)
        await conn.execute("DELETE FROM trade_exits WHERE trade_id = ANY($1::uuid[])", trade_ids)
        await conn.execute("DELETE FROM trades WHERE id = ANY($1::uuid[])", trade_ids)


def open_orders_for_ticker(ibkr, ticker: str) -> list[Any]:
    """Active orders the broker is currently holding for `ticker`."""
    ib = ibkr._ib
    return [
        t
        for t in ib.openTrades()
        if t.contract.symbol == ticker
        and t.orderStatus.status not in ("Cancelled", "Filled", "Inactive", "ApiCancelled")
    ]


def find_orders_by_id(ibkr, order_ids: list[int]) -> dict[int, Any]:
    """Return a dict {orderId: Trade} for the requested IDs.

    Uses ib.trades() (all trades this session), not openTrades(), so an order
    that briefly toggles through Submitted → Filled → Cancelled during a fast
    test still resolves. Tests should then assert orderType / status on the
    looked-up Trade rather than scanning openTrades for an exact-list match —
    that approach is flaky because IB's openTrades cache lags fill events and
    the parent MKT may still appear briefly after filling.
    """
    ib = ibkr._ib
    by_id: dict[int, Any] = {}
    for t in ib.trades():
        oid = t.order.orderId
        if oid in order_ids:
            by_id[oid] = t
    return by_id
