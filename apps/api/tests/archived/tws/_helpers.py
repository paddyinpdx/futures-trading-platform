"""Shared helpers for TWS integration tests.

Kept separate from conftest.py so they're easy to find when writing new tests.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import asyncpg
from ib_async import CommissionReport, Execution, Fill

ALIVE_STATUSES: tuple[str, ...] = ("Submitted", "PreSubmitted", "PendingSubmit", "ApiPending")
TERMINAL_STATUSES: tuple[str, ...] = ("Cancelled", "ApiCancelled", "Inactive", "Filled")


def mnq_round(price: float) -> float:
    """Round to MNQ tick size (0.25). IBKR rejects sub-tick prices."""
    return round(price * 4) / 4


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
    """Insert a trade row the way production does (status='open').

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

    # Inserts status='pending' to match what production's create_trade leaves
    # behind before submit_bracket places the broker side. The test then calls
    # submit_bracket, waits for the MKT entry to fill at IBKR, and the exec
    # callback flips status to 'open' via activate_pending_to_open.
    trade_id = uuid4()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO trades (
                id, ticker, direction, entry_price, trading_account, status,
                remaining_quantity, initial_quantity,
                opened_at, exit_settings
            ) VALUES (
                $1, $2, $3, $4, 'TwsTest', 'pending',
                $5, $5, NOW(), $6::jsonb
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


async def insert_pending_trade_row(
    pool: asyncpg.Pool,
    *,
    ticker: str = "MNQ",
    direction: str = "long",
    limit_price: float = 27000.0,
    quantity: int = 1,
    stop_price: float | None = None,
    tp1_price: float | None = None,
    tp2_price: float | None = None,
) -> UUID:
    """Insert a status='pending' LMT trade matching what `create_pending_trade`
    produces in live mode: limit_price set, exit_settings populated with two
    qty>0 targets that partition `quantity`, no trade_brackets rows yet.
    """
    is_long = direction in ("long", "bullish")
    if stop_price is None:
        stop_price = limit_price - 30.0 if is_long else limit_price + 30.0
    if tp1_price is None:
        tp1_price = limit_price + 30.0 if is_long else limit_price - 30.0
    if tp2_price is None:
        tp2_price = limit_price + 60.0 if is_long else limit_price - 60.0

    if quantity >= 2:
        tp1_qty = quantity // 2
        tp2_qty = quantity - tp1_qty
    else:
        # Single-contract path: TP1 owns the position, placeholder fills slot 2;
        # bracket controller's trim drops the placeholder before broker placement.
        tp1_qty = 1
        tp2_qty = 1

    targets = [
        {
            "level": "tp1",
            "points": abs(tp1_price - limit_price),
            "level_price": tp1_price,
            "quantity": tp1_qty,
            "origin": "manual",
            "status": "pending",
        },
        {
            "level": "tp2",
            "points": abs(tp2_price - limit_price),
            "level_price": tp2_price,
            "quantity": tp2_qty,
            "origin": "manual",
            "status": "pending",
        },
    ]
    exit_settings = json.dumps({"stop_loss": {"price": stop_price}, "targets": targets})

    # Production inserts the trade_orders_keryx entry leg (with limit_price as
    # intended_price) during submit_bracket — which the test calls itself after
    # this helper returns — so we don't insert it here. entry_price carries the
    # LMT price on the trades row.
    trade_id = uuid4()
    async with pool.acquire() as conn:
        await conn.execute(
            """
            INSERT INTO trades (
                id, ticker, direction, entry_price, trading_account,
                status, remaining_quantity, initial_quantity,
                opened_at, exit_settings
            ) VALUES (
                $1, $2, $3, $4, 'TwsTest',
                'pending', $5, $5,
                NOW(), $6::jsonb
            )
            """,
            trade_id,
            ticker,
            direction,
            Decimal(str(limit_price)),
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
    """Poll until trades.status == expected (or timeout).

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
            last_state = trade.get("status", "<null>")
            if last_state == expected:
                return trade
        await asyncio.sleep(poll)
    raise AssertionError(
        f"trade.status never reached {expected!r} within {timeout}s "
        f"(last seen={last_state!r}) for trade {trade_id}"
    )


async def fetch_brackets(pool: asyncpg.Pool, trade_id: UUID) -> list[dict[str, Any]]:
    """Snapshot trade_brackets rows for a trade, ordered by tp_rank."""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT * FROM trade_brackets WHERE trade_id = $1 ORDER BY tp_rank",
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


async def wait_for_portfolio_position(
    ibkr,
    ticker: str,
    expected_qty: int,
    timeout: float = 10.0,
    poll: float = 0.25,
) -> int:
    """Poll ``ibkr.get_positions()`` — the production cache-read path — until
    it reports a net quantity matching ``expected_qty``.

    Two-phase failure diagnostic:

    1. First confirm via ``ib.reqPositionsAsync()`` (direct broker request)
       that the broker actually has the position. If not, fail fast — the
       fill never landed.
    2. Then poll ``ibkr.get_positions()`` (the production code path that
       reads ``ib.portfolio()``). The portfolio cache is fed by
       ``reqAccountUpdates`` events. ``IBKRClient.connect()`` does not
       currently call ``reqAccountUpdates``, so this cache is sometimes
       empty even when the broker has the position. If the broker has the
       position but the production cache stays empty, surface that
       specifically — that's the actual production bug, not test noise.

    Returns the observed qty when the production cache matches. Raises
    AssertionError with a diagnostic distinguishing "broker missing the
    position" from "cache subscription not warming" so the right thing
    gets fixed.
    """
    ib = ibkr._ib

    # Phase 1: confirm broker truth via direct request. Fast — usually <100ms.
    broker_qty = 0
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        positions = await ib.reqPositionsAsync()
        broker_qty = 0
        for pos in positions:
            if pos.contract.symbol == ticker and pos.position != 0:
                broker_qty = int(pos.position)
                break
        if broker_qty == expected_qty:
            break
        await asyncio.sleep(poll)
    else:
        raise AssertionError(
            f"wait_for_portfolio_position: broker (reqPositionsAsync) never "
            f"reported {ticker}={expected_qty} within {timeout}s (last seen "
            f"{broker_qty}). The fill never landed at IBKR — not a cache issue."
        )

    # Phase 2: confirm the production cache reflects broker truth.
    last_cache = 0
    cache_deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < cache_deadline:
        positions = await ibkr.get_positions()
        last_cache = 0
        for pos in positions:
            if pos.get("ticker") == ticker:
                last_cache = int(pos.get("quantity", 0))
                break
        if last_cache == expected_qty:
            return last_cache
        await asyncio.sleep(poll)
    raise AssertionError(
        f"wait_for_portfolio_position: broker confirms {ticker}={expected_qty} "
        f"but production cache (ibkr.get_positions → ib.portfolio()) shows "
        f"{last_cache} after {timeout}s. PRODUCTION BUG: IBKRClient.connect() "
        f"does not call reqAccountUpdates(True, account), so the portfolio "
        f"cache is unsubscribed. Production guards that read this cache will "
        f"misbehave (e.g., position guards block legitimate closes). Fix in "
        f"production, not in the test."
    )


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


async def force_tp_fill(ibkr, ibkr_tp_order_id: int, direction: str, ticker: str = "MNQ") -> None:
    """Force a bracket's TP to fill immediately by modifying it to a marketable price.

    For a long trade, the TP is a SELL LMT above market. Setting its limit price
    well below the current bid makes it a marketable sell — IBKR matches it
    against the bid and reports Filled within a tick or two.

    Caller waits for the fill via `wait_for_order_status`. This helper just
    issues the modify; the test owns the assertion that the fill propagated
    through Keryx's handle_tp_fill callback chain.

    Replaces the previous "place TP +0.5 then wait 180s for MNQ to traverse"
    pattern — that one depended on market motion and was flaky outside RTH.
    """
    from tests.tws._probes import wait_for_price

    market = await wait_for_price(ibkr, ticker)
    is_long = direction in ("long", "bullish")
    # 10pt either side of market is comfortably marketable on MNQ; the tick
    # size is 0.25 so this is ~40 ticks of cushion.
    new_lmt = mnq_round(market - 10.0 if is_long else market + 10.0)
    ok = await ibkr.modify_order(int(ibkr_tp_order_id), new_limit_price=new_lmt)
    if not ok:
        raise AssertionError(
            f"force_tp_fill: modify_order returned False for TP {ibkr_tp_order_id} — "
            f"order may have already terminated or client is disconnected"
        )


def inject_synthetic_fill(
    exec_service,
    ibkr,
    *,
    order_id: int,
    ticker: str,
    side: str,
    quantity: float,
    price: float,
    order_ref: str | None = None,
) -> None:
    """Synthesize a Fill and inject it into exec_service.on_fill.

    Used for deterministic Keryx-side fill testing where IBKR's matcher
    won't reliably leave one bracket parent unfilled (e.g., the LMT
    first-fill cancellation test). Submitting both parents at deeply
    non-marketable LMTs guarantees neither fills at IBKR; the injected
    fill makes Keryx think parent A filled, triggering on_entry_fill →
    _maybe_cancel_lmt_siblings, which cancels parent B at IBKR.

    The fill is processed by `on_fill` exactly as a real IBKR
    `execDetailsEvent` would be — same code path, same callbacks fired,
    same DB writes. The only difference is the source of the Fill
    object.

    NOTE: this does NOT fill the order at IBKR. The IBKR-side order
    remains in its actual state (Submitted/PendingSubmit). After the
    test exercises the Keryx logic, callers should cancel the still-
    pending IBKR order via `cancel_oid` or rely on tws_clean cleanup.
    """
    contract = ibkr._qualified_contracts.get(ticker)
    if contract is None:
        raise RuntimeError(
            f"inject_synthetic_fill: {ticker} not in _qualified_contracts — "
            f"test wiring should restrict to MNQ (see conftest._CONTRACT_MAP)."
        )

    ibkr_exec_id = f"synthetic-{uuid4().hex[:16]}"
    now = datetime.now(timezone.utc)
    execution = Execution(
        execId=ibkr_exec_id,
        time=now,
        acctNumber="DU000000",
        exchange="CME",
        side=side,
        shares=float(quantity),
        price=float(price),
        permId=int(order_id) * 100000,
        clientId=ibkr._client_id,
        orderId=int(order_id),
        liquidation=0,
        cumQty=float(quantity),
        avgPrice=float(price),
        orderRef=order_ref or "",
        evRule="",
        evMultiplier=0.0,
        modelCode="",
        lastLiquidity=0,
        pendingPriceRevision=False,
    )
    fill = Fill(
        contract=contract,
        execution=execution,
        commissionReport=CommissionReport(),
        time=now,
    )
    exec_service.on_fill(fill)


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
