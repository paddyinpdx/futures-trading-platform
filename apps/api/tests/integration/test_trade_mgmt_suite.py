"""Comprehensive trade open/management integration suite.

Drives the REAL FastAPI app (router → service → BracketController →
IBKRClient → FakeIB → testcontainer DB) over in-process ASGI. The only
substitution is ib_async.IB → FakeIB at the broker boundary; everything
above it is production code running unchanged.

Two assertions matter per case:
  1. Happy paths: the request succeeds AND the broker received the right
     calls (brackets placed, modify applied, cancel issued).
  2. Sad paths: the request is REJECTED with the right HTTP status AND
     — for validation/state errors — the broker received ZERO calls.
     This pins the "an invalid request must never reach IBKR" invariant.

The suite shares one app boot + one event loop for the whole module
(``loop_scope="module"``). Between tests, ``app`` wipes the trade tables
and resets FakeIB so each test starts clean.

Env (set by the harness before importing main):
    KERYX_FAKE_BROKER=1    — swap ib_async.IB for FakeIB
    KERYX_ENVIRONMENT=test — same mode the docker test stack runs in:
                             disables Cognito auth AND keeps the startup
                             safety check active (DB must be named
                             'keryx_test', so a misconfigured DATABASE_URL
                             can never silently hit a non-test DB)
    DISABLE_TTS=1          — skips the boto3/Polly startup import
    DATABASE_URL=<keryx_test testcontainer>
"""

from __future__ import annotations

import asyncio
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, cast
from uuid import UUID, uuid4

import asyncpg
import httpx
import psycopg2
import pytest
import pytest_asyncio
from testcontainers.postgres import PostgresContainer

from sim.fake_ib import _TERMINAL_STATUSES
from tests.unit.conftest import init_database_sync

pytestmark = pytest.mark.asyncio(loop_scope="module")

# A snapshot of the prod active DEFAULT profile (MNQ qty 2, nested
# stop_loss/take_profit). The app refuses to start without a valid active
# profile, and the canonical db/seeds/seed_default_profile.sql has drifted
# out of schema-compatibility — so the suite seeds this known-good snapshot
# instead. Refresh from prod when the profile schema changes:
#   psql ... -c "SELECT settings FROM trading_profiles WHERE is_active" \
#     > tests/fixtures/default_profile.json
_DEFAULT_PROFILE_FIXTURE = Path(__file__).parent.parent / "fixtures" / "default_profile.json"


# ---------------------------------------------------------------------
# Harness
# ---------------------------------------------------------------------


@pytest.fixture(scope="module")
def keryx_test_container():
    """A dedicated Postgres container named ``keryx_test``.

    The app boots as KERYX_ENVIRONMENT=test (matching the docker test
    stack), whose startup safety check refuses any DB not named
    'keryx_test'. The shared ``postgres_container`` fixture uses the
    default name 'test', so this suite spins its own correctly-named one
    rather than weakening the env to bypass the guardrail.
    """
    with PostgresContainer("postgres:16", dbname="keryx_test") as pg:
        host = pg.get_container_host_ip()
        port = pg.get_exposed_port(5432)
        init_database_sync(host, port, pg.username, pg.password, pg.dbname)
        _seed_default_profile(host, port, pg.username, pg.password, pg.dbname)
        yield pg


def _seed_default_profile(host, port, user, password, database) -> None:
    """Insert the active DEFAULT trading profile so the app's startup
    profile-validation passes."""
    settings = _DEFAULT_PROFILE_FIXTURE.read_text()
    conn = psycopg2.connect(host=host, port=port, user=user, password=password, database=database)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO trading_profiles
                    (name, settings, is_active, is_system, description)
                VALUES ('DEFAULT', %s, true, true, 'Test snapshot of prod default')
                ON CONFLICT (name) DO UPDATE
                    SET settings = EXCLUDED.settings, is_active = true
                """,
                (settings,),
            )
    finally:
        conn.close()


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def _booted_app(keryx_test_container):
    """Boot the real app once for the module against the keryx_test
    container, with FakeIB at the broker seam. Yields (client, fake, main)."""
    pg = keryx_test_container
    host = pg.get_container_host_ip()
    port = pg.get_exposed_port(5432)
    db_url = f"postgresql://{pg.username}:{pg.password}@{host}:{port}/{pg.dbname}"
    # Snapshot env so the suite is hermetic — these mutations must not bleed
    # into other test files sharing the pytest session.
    _saved_env = {
        k: os.environ.get(k)
        for k in ("KERYX_FAKE_BROKER", "KERYX_ENVIRONMENT", "DISABLE_TTS", "DATABASE_URL")
    }
    os.environ["KERYX_FAKE_BROKER"] = "1"
    os.environ["KERYX_ENVIRONMENT"] = "test"
    os.environ["DISABLE_TTS"] = "1"
    os.environ["DATABASE_URL"] = db_url

    import main

    await main.startup_event()
    fake = main._get_ibkr_client()._ib
    transport = httpx.ASGITransport(app=main.app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client, fake, main
    finally:
        await main.shutdown_event()
        for k, v in _saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


@pytest_asyncio.fixture(loop_scope="module")
async def app(_booted_app):
    """Per-test wrapper: clean trade tables + reset all price state before each test.

    Price isolation is load-bearing for the no-price sad path. A price seeded
    by one test must not bleed into the next via any of three caches:
      1. FakeIB's ticker `last` / `_last_prices` — cleared by reset_for_test()
         (sets the shared Ticker objects IBKRClient reads to nan).
      2. IBKRPriceIngestPubService.latest_prices — the in-memory dict
         DbPriceProvider checks FIRST (30s freshness). The background poll
         loop only WRITES it on a non-None read, so it never self-clears a
         stale entry — we clear it here.
      3. The `prices` table — DbPriceProvider's DB fallback (also 30s). The
         60s flush loop could otherwise carry a buffered tick into it.

    Order matters: reset FakeIB (→ nan) BEFORE clearing latest_prices, so a
    poll tick landing in the gap reads None and can't repopulate the dict.
    """
    client, fake, main = _booted_app
    fake.reset_for_test()

    from services.price_service import get_ibkr_ingest_service

    ingest = get_ibkr_ingest_service()
    if ingest is not None:
        ingest.latest_prices.clear()
        ingest._price_buffer.clear()

    pool = main._get_db_pool()
    async with pool.acquire() as conn:
        # CASCADE from keryx_trades clears brackets/orders/exits/executions/
        # ibkr_orders/trade_logs via their FKs. Retry on deadlock: the booted
        # app's background loops (price poll, reconcilers, monitors) hold pooled
        # connections and query concurrently, so TRUNCATE ... CASCADE — which takes
        # AccessExclusiveLock across the whole cascade set — can deadlock with a
        # concurrent reader. Postgres aborts one party; retrying the victim clears it.
        for attempt in range(6):
            try:
                await conn.execute("TRUNCATE keryx_trades CASCADE")
                await conn.execute("TRUNCATE prices")
                break
            except asyncpg.exceptions.DeadlockDetectedError:
                if attempt == 5:
                    raise
                await asyncio.sleep(0.1 * (attempt + 1))
    yield client, fake, main


# No clock-pinning fixture is needed: KERYX_FAKE_BROKER=1 (set in _booted_app)
# makes the live trading-hours gates time-independent — is_market_open() reports
# open, the manual pre-ON block is skipped, and the monitor's pre-ON/Friday
# forced-flats are suppressed (for live, non-backtest checks). So this LIVE-path
# suite is deterministic at any wall-clock time/weekday. See the KERYX_FAKE_BROKER
# guards in utils/instruments.py, routers/trading.py, trade_monitoring_service.py.


# ---------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------


async def _seed_price(client: httpx.AsyncClient, ticker: str, price: float) -> None:
    """Seed FakeIB's price AND wait for the poll loop to populate the
    price_cache the manual-open path reads from."""
    r = await client.post("/admin/fake/push_price", json={"ticker": ticker, "price": price})
    assert r.status_code == 200, r.text
    # The price-polling loop runs every 1s and copies FakeIB.get_price into
    # the price_cache. Poll the price endpoint until it reflects the seed.
    import asyncio

    for _ in range(60):
        pr = await client.get(f"/trades/price/{ticker}")
        if pr.status_code == 200 and pr.json().get("price") == price:
            return
        await asyncio.sleep(0.25)
    raise AssertionError(f"price_cache never reflected {ticker}={price}")


async def _open_market_trade(
    client: httpx.AsyncClient,
    *,
    ticker: str = "MNQ",
    direction: str = "long",
    price: float = 28937.00,
    quantity: int = 2,
    stop: float = 28900.00,
    targets: list[dict[str, Any]] | None = None,
) -> httpx.Response:
    if targets is None:
        targets = [
            {"points": 10, "quantity": 1},
            {"points": 25, "quantity": 1},
        ]
    return await client.post(
        "/trades/manual",
        json={
            "ticker": ticker,
            "direction": direction,
            "price": price,
            "quantity": quantity,
            "order_type": "market",
            "price_stop_loss": stop,
            "targets": targets,
        },
    )


async def _open_limit_trade(
    client: httpx.AsyncClient,
    *,
    ticker: str = "MNQ",
    direction: str = "long",
    limit: float = 28900.00,
    current: float = 28937.00,
    stop: float = 28850.00,
    quantity: int = 2,
    targets: list[dict[str, Any]] | None = None,
) -> httpx.Response:
    """Open a non-marketable LMT (BUY below market) → a pending trade whose
    LMT bracket rests at FakeIB without filling. ``current`` is seeded first
    so the marketability guard sees the limit on the passive side."""
    await _seed_price(client, ticker, current)
    if targets is None:
        targets = [
            {"points": 10, "quantity": 1},
            {"points": 25, "quantity": 1},
        ]
    return await client.post(
        "/trades/manual",
        json={
            "ticker": ticker,
            "direction": direction,
            "price": limit,
            "quantity": quantity,
            "order_type": "limit",
            "price_stop_loss": stop,
            "targets": targets,
        },
    )


# ---------------------------------------------------------------------
# DB / FakeIB inspection + polling
# ---------------------------------------------------------------------


async def _order_ids(main: Any, trade_id: str, role: str) -> list[int]:
    """IBKR orderIds bound to a trade's keryx_orders legs for ``role``
    (entry / stop_loss / take_profit / exit)."""
    pool = main._get_db_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT ibkr_order_id FROM keryx_orders "
            "WHERE trade_id = $1 AND order_role = $2 AND ibkr_order_id IS NOT NULL "
            "ORDER BY ibkr_order_id",
            UUID(trade_id),
            role,
        )
    return [int(r["ibkr_order_id"]) for r in rows]


async def _set_capacity(client: httpx.AsyncClient, n: int) -> None:
    """Raise the DEFAULT profile's per-trade quantity AND the RTH/overnight
    contract caps to ``n`` so an n-contract open clears both the per-trade and
    margin guards. Applied via PATCH (takes effect immediately)."""
    got = await client.get("/trading-profiles/DEFAULT")
    assert got.status_code == 200, got.text
    settings = got.json()["settings"]
    settings["position"]["quantity"] = n
    settings["management"]["max_open_contracts_rth"] = n
    settings["management"]["max_open_contracts_overnight"] = n
    r = await client.patch("/trading-profiles/DEFAULT", json={"settings": settings})
    assert r.status_code == 200, r.text


async def _role_qty_sum(main: Any, trade_id: str, role: str) -> int:
    """Sum of intended_quantity across a trade's keryx_orders legs for ``role``
    — i.e. how many contracts the broker bracket covers for that role."""
    pool = main._get_db_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT intended_quantity FROM keryx_orders WHERE trade_id = $1 AND order_role = $2",
            UUID(trade_id),
            role,
        )
    return sum(int(r["intended_quantity"]) for r in rows)


async def _trade_status(main: Any, trade_id: str) -> str | None:
    pool = main._get_db_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT status FROM keryx_trades WHERE id = $1", UUID(trade_id))
    return row["status"] if row else None


async def _trade_remaining(main: Any, trade_id: str) -> int | None:
    pool = main._get_db_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT remaining_quantity FROM keryx_trades WHERE id = $1", UUID(trade_id)
        )
    return int(row["remaining_quantity"]) if row else None


async def _trade_pnl_points(main: Any, trade_id: str) -> float | None:
    pool = main._get_db_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT pnl_points FROM keryx_trades WHERE id = $1", UUID(trade_id)
        )
    return float(row["pnl_points"]) if row and row["pnl_points"] is not None else None


async def _trade_exits(main: Any, trade_id: str) -> list[dict[str, Any]]:
    pool = main._get_db_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT exit_price, quantity, exit_reason, ibkr_exit_order_id "
            "FROM trade_exits WHERE trade_id = $1 ORDER BY id",
            UUID(trade_id),
        )
    return [dict(r) for r in rows]


async def _seed_db_price(main: Any, ticker: str, price: float) -> None:
    """Insert a row into the `prices` table.

    The manual-close path (``get_ticker_price``) reads the latest `prices`
    row directly, not the in-memory latest_prices DbPriceProvider serves — and
    the 60s flush loop won't have written one inside a fast test. This mirrors
    the continuously-populated prod table without waiting for a flush.
    """
    pool = main._get_db_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO prices (ticker, price, source, created_at) VALUES ($1, $2, 'IBKR', now())",
            ticker,
            price,
        )


async def _poll(
    fn: Callable[[], Any], predicate: Callable[[Any], bool], *, timeout: float = 10.0
) -> Any:
    """Poll ``fn`` (async) until ``predicate`` holds or ``timeout`` elapses.
    Returns the last observed value either way — callers assert on it."""
    deadline = time.monotonic() + timeout
    last = await fn()
    while not predicate(last) and time.monotonic() < deadline:
        await asyncio.sleep(0.1)
        last = await fn()
    return last


def _fake_prices(fake: Any, oids: list[int], attr: str) -> list[float]:
    """The price ``attr`` (lmtPrice / auxPrice) FakeIB currently holds for
    each order — i.e. what the broker actually has after a modify."""
    return sorted(round(float(getattr(fake._trades[o].order, attr)), 2) for o in oids)


def _fake_position(fake: Any, symbol: str = "MNQ") -> int:
    """Net position FakeIB currently holds for ``symbol`` (signed; 0 if flat)."""
    pos = fake._positions.get(symbol)
    return int(pos["qty"]) if pos else 0


_TERMINAL_ORDER_STATUSES = ("Cancelled", "ApiCancelled", "Filled", "Inactive")


def _fake_status(fake: Any, oid: int) -> str:
    """The order status FakeIB currently holds for ``oid`` (Submitted, Filled,
    Cancelled, …)."""
    return str(fake._trades[int(oid)].orderStatus.status)


def _spy_pushes(monkeypatch: Any) -> list[dict[str, Any]]:
    """Capture send_push calls. finalize_close imports send_push locally, so
    patching the module attribute intercepts it at call time."""
    calls: list[dict[str, Any]] = []

    async def _capture(*args: Any, **kwargs: Any) -> None:
        calls.append({"args": args, "kwargs": kwargs})

    import services.pushover_service as ps

    monkeypatch.setattr(ps, "send_push", _capture)
    return calls


def _close_blocked_pushes(pushes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Subset of captured pushes that are the B1 'missing IBKR exit leg' alert."""
    return [p for p in pushes if "missing IBKR exit leg" in str(p["kwargs"].get("title", ""))]


async def _trade_exit_count(main: Any, trade_id: str) -> int:
    return len(await _trade_exits(main, trade_id))


async def _legs_by_oid(main: Any, trade_id: str) -> dict[int, str | None]:
    """{ibkr_order_id: keryx_orders.exit_reason} for the trade's broker-bound legs."""
    pool = main._get_db_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT ibkr_order_id, exit_reason FROM keryx_orders "
            "WHERE trade_id = $1 AND ibkr_order_id IS NOT NULL",
            UUID(trade_id),
        )
    return {int(r["ibkr_order_id"]): r["exit_reason"] for r in rows}


async def _stop_leg_state(main: Any, trade_id: str) -> list[dict[str, Any]]:
    """Intent + ack-state for a trade's stop_loss legs (keryx_orders)."""
    pool = main._get_db_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT ibkr_order_id, intended_price, pending_since, last_confirmed_at "
            "FROM keryx_orders WHERE trade_id = $1 AND order_role = 'stop_loss' "
            "ORDER BY ibkr_order_id",
            UUID(trade_id),
        )
    return [dict(r) for r in rows]


async def _mirror_aux(main: Any, oids: list[int]) -> list[float]:
    """The broker mirror's aux_price (ibkr_orders) for the given orderIds."""
    pool = main._get_db_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT aux_price FROM ibkr_orders WHERE ibkr_order_id = ANY($1::bigint[])",
            oids,
        )
    return sorted(float(r["aux_price"]) for r in rows if r["aux_price"] is not None)


async def _trade_logs(main: Any, trade_id: str) -> list[str]:
    """The trade_logs lines for a trade, oldest first."""
    pool = main._get_db_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT log FROM trade_logs WHERE trade_id = $1 ORDER BY context_time_at, created_at",
            UUID(trade_id),
        )
    return [r["log"] for r in rows]


async def _trades_by_direction(main: Any, direction: str) -> list[dict[str, Any]]:
    """All trade rows for ``direction`` ('long'/'short'), with id + status."""
    pool = main._get_db_pool()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT id, status FROM keryx_trades WHERE direction = $1 ORDER BY opened_at",
            direction,
        )
    return [dict(r) for r in rows]


async def _open_and_fill(
    client: httpx.AsyncClient,
    fake: Any,
    main: Any,
    *,
    direction: str = "long",
    price: float = 28937.00,
    quantity: int = 2,
    stop: float = 28900.00,
    targets: list[dict[str, Any]] | None = None,
) -> str:
    """Open a MKT trade and fill its entry parents so the trade promotes to
    'open' with live brackets. Returns the trade_id.

    A FakeIB MKT parent rests at PreSubmitted until filled (it does not
    auto-fill on placement), so the trade is created 'pending' and only
    becomes 'open' once we drive the entry fills here.
    """
    await _seed_price(client, "MNQ", price)
    r = await _open_market_trade(
        client, direction=direction, price=price, quantity=quantity, stop=stop, targets=targets
    )
    assert r.status_code in (200, 201), r.text
    trade_id: str = r.json()["trade_id"]
    entry_oids = await _order_ids(main, trade_id, "entry")
    assert entry_oids, "no entry orderIds bound after open"
    for oid in entry_oids:
        fake.fill_order(oid, price=price)
    status = await _poll(lambda: _trade_status(main, trade_id), lambda s: s == "open")
    assert status == "open", f"trade did not reach 'open' after entry fills (status={status})"
    return trade_id


# =====================================================================
# OPEN TRADE — POST /trades/manual
# =====================================================================


class TestOpenTrade:
    async def test_market_open_places_two_brackets(self, app):
        """Happy path: a 2-contract MKT open places 2 native brackets at the
        broker (parent+SL+TP each = 6 orders)."""
        client, fake, _ = app
        await _seed_price(client, "MNQ", 28937.00)
        fake.reset_call_counts()

        r = await _open_market_trade(client, quantity=2)
        assert r.status_code in (200, 201), r.text
        body = r.json()
        assert body.get("status") in ("opened", "pending")
        # 2 brackets × 3 legs = 6 placeOrder calls.
        assert fake.calls["place"] == 6, fake.calls

    async def test_market_open_qty3_covers_all_three_contracts(self, app):
        """qty>2 bug regression: a 3-contract open whose two TP legs sum to only
        2 must still bracket all 3 contracts at the broker — the surplus contract
        is distributed across the two existing legs, never left naked.

        Pre-fix, enforce_bracket_invariant raised "partition mismatch" on the
        qty=3 / tp(1+1) combo, so the open failed outright; the silent-naked
        variant showed up in backtests (the qty=4 mirage). Both legs (TP and SL)
        must cover exactly 3 contracts."""
        client, fake, main = app
        await _seed_price(client, "MNQ", 28937.00)
        await _set_capacity(client, 3)
        try:
            trade_id = await _open_and_fill(
                client,
                fake,
                main,
                quantity=3,
                targets=[{"points": 10, "quantity": 1}, {"points": 25, "quantity": 1}],
            )
            tp_qty = await _role_qty_sum(main, trade_id, "take_profit")
            sl_qty = await _role_qty_sum(main, trade_id, "stop_loss")
            assert tp_qty == 3, f"TP coverage {tp_qty} != 3 — a contract is naked"
            assert sl_qty == 3, f"stop coverage {sl_qty} != 3 — a contract is unprotected"
        finally:
            await _set_capacity(client, 2)

    async def test_open_with_no_price_never_reaches_broker(self, app):
        """Sad: no market price → rejected, ZERO broker calls.

        The per-test reset clears FakeIB's price state, so MNQ has no price
        until a test seeds one. This test deliberately skips _seed_price.
        """
        client, fake, _ = app
        fake.reset_call_counts()

        r = await _open_market_trade(client, ticker="MNQ")
        assert r.status_code >= 400, r.text
        assert "price" in r.text.lower()
        assert fake.total_broker_calls == 0, (
            f"no-price open must not reach IBKR; calls={fake.calls}"
        )

    async def test_open_too_many_targets_never_reaches_broker(self, app):
        """Sad: 3 TP targets → 400 INVALID_TARGETS, ZERO broker calls."""
        client, fake, _ = app
        await _seed_price(client, "MNQ", 28937.00)
        fake.reset_call_counts()

        r = await _open_market_trade(
            client,
            targets=[
                {"points": 5, "quantity": 1},
                {"points": 10, "quantity": 1},
                {"points": 15, "quantity": 1},
            ],
        )
        assert r.status_code == 400, r.text
        assert "target" in r.text.lower()
        assert fake.total_broker_calls == 0, fake.calls

    async def test_open_zero_quantity_never_reaches_broker(self, app):
        """Sad: quantity 0 → rejected at validation, ZERO broker calls."""
        client, fake, _ = app
        await _seed_price(client, "MNQ", 28937.00)
        fake.reset_call_counts()

        r = await _open_market_trade(client, quantity=0)
        assert r.status_code >= 400, r.text
        assert fake.total_broker_calls == 0, fake.calls

    async def test_open_cross_ticker_supported_reaches_broker(self, app):
        """Happy: manual MES open succeeds while the active profile is MNQ.
        Manual trades may use any IBKR-qualified ticker. 2 MES brackets ×
        3 legs = 6 placeOrder calls, same as MNQ."""
        client, fake, _ = app
        await _seed_price(client, "MNQ", 28937.00)
        await _seed_price(client, "MES", 5900.00)
        fake.reset_call_counts()

        r = await _open_market_trade(client, ticker="MES", price=5900.00, stop=5870.00, quantity=2)
        assert r.status_code in (200, 201), r.text
        body = r.json()
        assert body.get("status") in ("opened", "pending")
        assert fake.calls["place"] == 6, fake.calls

    async def test_open_ibkr_unqualified_ticker_rejected(self, app):
        """Sad: SPY passes pydantic ticker validation but is not in IBKR's
        qualified-contract map → 400 UNSUPPORTED_TICKER, ZERO broker calls."""
        client, fake, _ = app
        await _seed_price(client, "MNQ", 28937.00)
        fake.reset_call_counts()

        r = await _open_market_trade(client, ticker="SPY", price=600.00, stop=590.00)
        assert r.status_code == 400, r.text
        assert "supported" in r.text.lower() or "UNSUPPORTED_TICKER" in r.text
        assert fake.total_broker_calls == 0, fake.calls

    async def test_open_cross_ticker_blocked_by_account_margin_cap(self, app):
        """Margin cap is account-level (cross-ticker). With max_open_contracts
        = 2 from the default profile, an open MNQ qty=1 leaves room for only 1
        more contract. A manual MES qty=2 (1 MNQ + 2 MES = 3 > 2) is rejected;
        MES qty=1 (1 MNQ + 1 MES = 2 = cap) is accepted."""
        client, fake, main = app
        await _seed_price(client, "MES", 5900.00)

        # FakeIB doesn't auto-fill MKT parents — the MNQ trade rests at
        # status='pending' until we drive the entry fill. Only status='open'
        # trades count toward the margin cap, so use _open_and_fill which
        # polls until the trade reaches 'open'.
        single = [{"points": 10, "quantity": 1}]
        await _open_and_fill(client, fake, main, quantity=1, targets=single)

        fake.reset_call_counts()

        # 1 MNQ + 2 MES = 3 > 2 → rejected at the margin gate, no broker calls.
        r_reject = await _open_market_trade(
            client, ticker="MES", price=5900.00, stop=5870.00, quantity=2
        )
        assert r_reject.status_code == 400, r_reject.text
        assert "QUANTITY_EXCEEDS_MARGIN" in r_reject.text, r_reject.text
        assert fake.total_broker_calls == 0, fake.calls

        # 1 MNQ + 1 MES = 2 = cap → accepted.
        r_accept = await _open_market_trade(
            client,
            ticker="MES",
            price=5900.00,
            stop=5870.00,
            quantity=1,
            targets=single,
        )
        assert r_accept.status_code in (200, 201), r_accept.text

    async def test_order_capacity_endpoint_reflects_open_contracts(self, app):
        """GET /trades/order-capacity reports the same headroom the margin gate
        enforces (shared compute_order_capacity). Flat → available == cap;
        after one contract opens → available drops by one."""
        client, fake, main = app
        await _seed_price(client, "MNQ", 28937.00)

        r_flat = await client.get("/trades/order-capacity?ticker=MNQ")
        assert r_flat.status_code == 200, r_flat.text
        flat = r_flat.json()
        assert flat["open_contracts"] == 0
        assert flat["available"] == flat["cap"]

        await _open_and_fill(
            client, fake, main, quantity=1, targets=[{"points": 10, "quantity": 1}]
        )

        r_after = await client.get("/trades/order-capacity?ticker=MNQ")
        assert r_after.status_code == 200, r_after.text
        after = r_after.json()
        assert after["open_contracts"] == 1
        assert after["available"] == after["cap"] - 1

    async def test_open_stop_wrong_side_never_reaches_broker(self, app):
        """Sad: long with a stop ABOVE entry → 422 at schema validation,
        ZERO broker calls (the request never reaches the handler)."""
        client, fake, _ = app
        await _seed_price(client, "MNQ", 28937.00)
        fake.reset_call_counts()

        r = await _open_market_trade(client, direction="long", price=28937.00, stop=28950.00)
        assert r.status_code == 422, r.text
        assert fake.total_broker_calls == 0, fake.calls

    async def test_limit_open_places_pending_bracket(self, app):
        """Happy: a non-marketable LMT open creates a pending trade and rests
        2 native brackets (6 orders) at the broker without filling."""
        client, fake, main = app
        r = await _open_limit_trade(client, limit=28900.00, current=28937.00, stop=28850.00)
        assert r.status_code in (200, 201), r.text
        body = r.json()
        assert body["status"] == "pending"
        assert fake.calls["place"] == 6, fake.calls
        # The LMT parents must NOT have filled — trade stays pending.
        status = await _trade_status(main, body["trade_id"])
        assert status == "pending", status


# =====================================================================
# MODIFY TAKE PROFIT — PATCH /trades/{id}/price-profit-target
#
# The router→bracket error mapping (no-live-brackets→409, partial-fail→502,
# timeout→504) is exhaustively unit-tested with a mocked engine in
# tests/unit/routers/test_trading_router_tp_edit.py. This suite covers what
# only the full stack can: a real modify reaching FakeIB (happy), and the
# validation/state guards proving the request never reaches the broker (sad).
# =====================================================================


class TestModifyProfitTarget:
    async def test_modify_tp_reaches_broker(self, app):
        """Happy: editing TPs on an open bracketed trade issues an in-place
        modify per bracket; FakeIB's TP children reflect the new prices."""
        client, fake, main = app
        trade_id = await _open_and_fill(client, fake, main, price=28937.00, quantity=2)
        tp_oids = await _order_ids(main, trade_id, "take_profit")
        assert len(tp_oids) == 2
        fake.reset_call_counts()

        r = await client.patch(
            f"/trades/{trade_id}/price-profit-target",
            json={
                "targets": [
                    {"points": 8, "quantity": 1, "level": "custom"},
                    {"points": 20, "quantity": 1, "level": "custom"},
                ]
            },
        )
        assert r.status_code == 200, r.text
        assert fake.calls["modify"] >= 2, fake.calls
        # entry 28937 + {8, 20} → {28945, 28957} now live at the broker.
        assert _fake_prices(fake, tp_oids, "lmtPrice") == [28945.00, 28957.00]

    async def test_slow_broker_confirm_does_not_504_a_submitted_modify(self, app):
        """Regression for prod trade 9726d926 (2026-06-08): the operator edited
        TP prices, the modify reached IBKR, but the synchronous broker-truth
        confirm (_confirm_modify_against_broker → get_open_orders →
        reqOpenOrders) hung. reqOpenOrders had no timeout, so it blew past
        request_modify's 5s budget and the operator got an HTTP 504 on a modify
        that had actually been submitted (the SL edit a minute earlier worked
        only because the broker happened to answer reqOpenOrders quickly then).

        A slow open-orders query must NOT turn a submitted modify into a 504.
        get_open_orders is now bounded by OPEN_ORDERS_QUERY_TIMEOUT_S; on timeout
        it degrades to "no broker data" (leg stays pending, reconciler retries)
        and the request returns success well inside its budget.
        """
        client, fake, main = app
        trade_id = await _open_and_fill(client, fake, main, price=28937.00, quantity=2)
        tp_oids = await _order_ids(main, trade_id, "take_profit")
        assert len(tp_oids) == 2
        fake.reset_call_counts()

        # Make the broker's open-orders query stall longer than the whole
        # MODIFY_TOTAL_TIMEOUT_MS (5s) request budget — the prod hang. Only the
        # confirm round-trip is affected; placeOrder (the actual modify) is not.
        fake.set_open_orders_delay(6.0)

        r = await client.patch(
            f"/trades/{trade_id}/price-profit-target",
            json={
                "targets": [
                    {"points": 8, "quantity": 1, "level": "custom"},
                    {"points": 20, "quantity": 1, "level": "custom"},
                ]
            },
        )
        assert r.status_code == 200, r.text
        assert fake.calls["modify"] >= 2, fake.calls
        # The modify reached the broker despite the un-readable confirm.
        assert _fake_prices(fake, tp_oids, "lmtPrice") == [28945.00, 28957.00]

    async def test_one_good_edit_then_hang_does_not_wedge_modify_worker(self, app):
        """Faithful repro of prod trade 9726d926 (2026-06-08): the operator got
        ONE successful edit, then every edit after timed out at 504 — for 17
        minutes, across both SL and TP.

        Reconstructed sequence: a healthy SL edit confirmed in 250ms; the next
        edit's broker-truth confirm (get_open_orders → reqOpenOrders) hung and
        never returned, leaving NO result log line. Because the per-trade modify
        worker awaits _perform_modify, that hung confirm wedged the worker
        forever — the 30s idle timeout only covers queue.get(), not a blocked
        _perform_modify — so every later edit queued behind it and timed out.

        With get_open_orders bounded, the hung confirm can't outlast its budget:
        the wedging edit returns, the worker frees, and subsequent edits still
        go through.
        """
        client, fake, main = app
        trade_id = await _open_and_fill(client, fake, main, price=28937.00, quantity=2)
        tp_oids = await _order_ids(main, trade_id, "take_profit")
        assert len(tp_oids) == 2

        # 1) One healthy edit — broker answers instantly (the 04:13 SL edit).
        good = await client.patch(
            f"/trades/{trade_id}/price-profit-target",
            json={
                "targets": [
                    {"points": 8, "quantity": 1, "level": "custom"},
                    {"points": 20, "quantity": 1, "level": "custom"},
                ]
            },
        )
        assert good.status_code == 200, good.text
        assert _fake_prices(fake, tp_oids, "lmtPrice") == [28945.00, 28957.00]

        # 2) The broker goes dark on reqOpenOrders (the 04:14 wedging edit).
        fake.set_open_orders_delay(30.0)
        wedging = await client.patch(
            f"/trades/{trade_id}/price-profit-target",
            json={
                "targets": [
                    {"points": 10, "quantity": 1, "level": "custom"},
                    {"points": 25, "quantity": 1, "level": "custom"},
                ]
            },
        )
        assert wedging.status_code == 200, wedging.text

        # 3) The next edit (prod: the 04:31 SL retries) must NOT inherit a wedged
        #    worker. Pre-fix this is a 504; post-fix the worker is free.
        after = await client.patch(
            f"/trades/{trade_id}/price-profit-target",
            json={
                "targets": [
                    {"points": 12, "quantity": 1, "level": "custom"},
                    {"points": 30, "quantity": 1, "level": "custom"},
                ]
            },
        )
        assert after.status_code == 200, after.text
        assert _fake_prices(fake, tp_oids, "lmtPrice") == [28949.00, 28967.00]

    async def test_modify_tp_not_found_never_reaches_broker(self, app):
        client, fake, _ = app
        fake.reset_call_counts()
        r = await client.patch(
            f"/trades/{uuid4()}/price-profit-target",
            json={"price_profit_target": 29000.00},
        )
        assert r.status_code == 404, r.text
        assert fake.total_broker_calls == 0, fake.calls

    async def test_modify_tp_not_open_never_reaches_broker(self, app):
        """Sad: modifying TP on a pending (not yet filled) trade → 400,
        ZERO broker calls."""
        client, fake, main = app
        r = await _open_limit_trade(client)
        trade_id = r.json()["trade_id"]
        fake.reset_call_counts()

        r = await client.patch(
            f"/trades/{trade_id}/price-profit-target",
            json={"price_profit_target": 29000.00},
        )
        assert r.status_code == 400, r.text
        assert fake.total_broker_calls == 0, fake.calls

    async def test_modify_tp_too_many_targets_never_reaches_broker(self, app):
        """Sad: >2 targets → 422 (caught after the open-trade check, before
        any broker modify), ZERO broker calls for this request."""
        client, fake, main = app
        trade_id = await _open_and_fill(client, fake, main)
        fake.reset_call_counts()

        r = await client.patch(
            f"/trades/{trade_id}/price-profit-target",
            json={
                "targets": [
                    {"points": 5, "quantity": 1, "level": "custom"},
                    {"points": 10, "quantity": 1, "level": "custom"},
                    {"points": 15, "quantity": 1, "level": "custom"},
                ]
            },
        )
        assert r.status_code == 422, r.text
        assert fake.total_broker_calls == 0, fake.calls


# =====================================================================
# ORDER-CACHE RECOVERY AFTER RECONNECT — pins the 2026-05-25 outage fix
#
# Trade d6c0cad1: after the API reconnected/restarted, the IBKR open-orders
# cache (_ibkr_trades_cache) was empty and _recover_open_orders() (which only
# called reqOpenOrders) did not bring the still-live bracket orders back. Every
# TP/SL modify then 409'd with "no live brackets to modify" while the orders
# were working fine at IBKR (prices kept flowing; only order state was blind).
#
# Fix: _recover_open_orders() now uses reqAllOpenOrdersAsync + ib.trades(),
# so the cache is populated from the broker's broader open-orders snapshot
# rather than just what the current-client reqOpenOrders returns. age_out_order
# simulates the post-reconnect failure mode where reqOpenOrders alone returns
# empty for these orderIds.
# =====================================================================


class TestOrderCacheRecoveryAfterReconnect:
    async def test_modify_succeeds_after_cache_wipe_and_recovery(self, app):
        """Cache wipe + recovery → a TP modify reaches the broker and both
        bracket TP children are repriced."""
        client, fake, main = app
        trade_id = await _open_and_fill(client, fake, main, price=28937.00, quantity=2)
        tp_oids = await _order_ids(main, trade_id, "take_profit")
        assert len(tp_oids) == 2
        all_oids = (
            tp_oids
            + await _order_ids(main, trade_id, "stop_loss")
            + await _order_ids(main, trade_id, "entry")
        )

        # Reproduce the post-reconnect state: cache wiped (process restart),
        # and reqOpenOrders no longer returns these orders (the prod symptom).
        # Recovery must still bring them back via the broader fetch.
        for oid in all_oids:
            fake.age_out_order(oid)
        ibkr = main._get_ibkr_client()
        ibkr._ibkr_trades_cache.clear()
        await ibkr._recover_open_orders()
        fake.reset_call_counts()

        r = await client.patch(
            f"/trades/{trade_id}/price-profit-target",
            json={
                "targets": [
                    {"points": 8, "quantity": 1, "level": "custom"},
                    {"points": 20, "quantity": 1, "level": "custom"},
                ]
            },
        )
        assert r.status_code == 200, r.text
        assert fake.calls["modify"] >= 2, fake.calls
        # entry 28937 + {8, 20} → {28945, 28957} now live at the broker.
        assert _fake_prices(fake, tp_oids, "lmtPrice") == [28945.00, 28957.00]

    async def test_recover_open_orders_populates_cache_after_wipe(self, app):
        """_recover_open_orders() repopulates _ibkr_trades_cache so
        get_order_status returns a live status for each leg, even when
        reqOpenOrders alone would return empty (the prod failure mode)."""
        client, fake, main = app
        trade_id = await _open_and_fill(client, fake, main, price=28937.00, quantity=2)
        tp_oids = await _order_ids(main, trade_id, "take_profit")
        assert len(tp_oids) == 2

        for oid in tp_oids:
            fake.age_out_order(oid)
        ibkr = main._get_ibkr_client()
        ibkr._ibkr_trades_cache.clear()
        await ibkr._recover_open_orders()

        for oid in tp_oids:
            status = await ibkr.get_order_status(oid)
            assert status is not None, f"order {oid} not recovered into cache"
            assert status["status"] in ("Submitted", "PreSubmitted"), status

    async def test_get_open_orders_sees_entry_dropped_from_narrow_feed(self, app):
        """get_open_orders() must reflect the broker's FULL open-orders snapshot
        (reqAllOpenOrders + ib.trades()), not just the narrow current-client
        reqOpenOrders feed.

        Pins the dea8ba67 (2026-06-16) false-phantom: a resting manual LMT
        entry that IBKR still held had dropped out of the narrow reqOpenOrders
        feed (post-reconnect / zombie-socket symptom, same shape as d6c0cad1).
        The phantom-pending reconciler reads get_open_orders to decide whether
        a pending entry is still working; when it went blind to the live entry,
        it cancelled the trade in Keryx and orphaned the live bracket at IBKR.
        """
        client, fake, main = app
        r = await _open_limit_trade(client, quantity=2)
        assert r.status_code == 200, r.text
        trade_id = r.json()["trade_id"]
        entry_oids = await _order_ids(main, trade_id, "entry")
        assert len(entry_oids) == 2

        ibkr = main._get_ibkr_client()
        before = {o["order_id"] for o in await ibkr.get_open_orders()}
        assert set(entry_oids) <= before, "resting entry not visible even before age-out"

        # Drop the entries from the narrow reqOpenOrders feed; they are still
        # live at IBKR (status unchanged, returned by ib.trades()).
        for oid in entry_oids:
            fake.age_out_order(oid)

        after = {o["order_id"] for o in await ibkr.get_open_orders()}
        assert set(entry_oids) <= after, (
            "get_open_orders went blind to a live resting entry dropped from the "
            "narrow reqOpenOrders feed — the dea8ba67 false-phantom vector"
        )


# =====================================================================
# MODIFY STOP LOSS — PATCH /trades/{id}/price-stop-loss
# =====================================================================


class TestModifyStopLoss:
    async def test_modify_stop_reaches_broker(self, app):
        """Happy: editing the stop on an open bracketed trade modifies every
        bracket's SL child at FakeIB."""
        client, fake, main = app
        trade_id = await _open_and_fill(client, fake, main, price=28937.00, stop=28900.00)
        sl_oids = await _order_ids(main, trade_id, "stop_loss")
        assert len(sl_oids) == 2
        fake.reset_call_counts()

        r = await client.patch(
            f"/trades/{trade_id}/price-stop-loss",
            json={"price_stop_loss": 28910.00},
        )
        assert r.status_code == 200, r.text
        assert fake.calls["modify"] >= 2, fake.calls
        assert _fake_prices(fake, sl_oids, "auxPrice") == [28910.00, 28910.00]

        # Honest log: the broker confirmed the new price, so the result line
        # reads CONFIRMED — never the old optimistic "BROKER STOP ADJUSTED",
        # and never a false UNCONFIRMED when the openOrder event clears the
        # pending flag before the synchronous confirm runs.
        logs = await _trade_logs(main, trade_id)
        assert any(line.startswith("BROKER MODIFY CONFIRMED") for line in logs), logs
        assert not any("UNCONFIRMED" in line for line in logs), logs
        assert not any("BROKER STOP ADJUSTED" in line for line in logs), logs

    async def test_modify_stop_not_found_never_reaches_broker(self, app):
        client, fake, _ = app
        fake.reset_call_counts()
        r = await client.patch(
            f"/trades/{uuid4()}/price-stop-loss",
            json={"price_stop_loss": 28800.00},
        )
        assert r.status_code == 404, r.text
        assert fake.total_broker_calls == 0, fake.calls

    async def test_modify_stop_not_open_never_reaches_broker(self, app):
        client, fake, main = app
        r = await _open_limit_trade(client)
        trade_id = r.json()["trade_id"]
        fake.reset_call_counts()

        r = await client.patch(
            f"/trades/{trade_id}/price-stop-loss",
            json={"price_stop_loss": 28800.00},
        )
        assert r.status_code == 400, r.text
        assert fake.total_broker_calls == 0, fake.calls

    async def test_modify_stop_after_filled_entry_evicted_from_cache(self, app):
        """Regression: post-reconnect, the Filled entry is gone from
        `IBKRClient._ibkr_trades_cache` (reqAllOpenOrders only returns alive
        orders). SL/TP children are still alive at IBKR and in the cache.
        The DB mirror `ibkr_orders` still has the entry's Filled row.

        Before the derive-fallback fix, derive_state_for_bracket only
        consults the in-memory cache, sees entry_broker=None, and returns
        'pending' for every bracket → _perform_modify returns "no live
        brackets to modify" → router maps to HTTP 409. After the fix,
        derive_state_for_bracket merges the ibkr_orders mirror into
        broker_orders, sees the entry as Filled, and the bracket derives
        to 'open' → modify reaches the broker."""
        client, fake, main = app
        trade_id = await _open_and_fill(client, fake, main, price=28937.00, stop=28900.00)
        sl_oids = await _order_ids(main, trade_id, "stop_loss")
        entry_oids = await _order_ids(main, trade_id, "entry")
        assert len(sl_oids) == 2 and len(entry_oids) == 2

        # Simulate post-reconnect: cache lost the Filled entries; SL/TP are
        # still cached (alive at broker, would be re-added by
        # reqAllOpenOrders). The ibkr_orders DB mirror keeps the Filled
        # entry rows (persisted by IBKREventService at fill time).
        ibkr_cache = main._get_ibkr_client()._ibkr_trades_cache
        for oid in entry_oids:
            ibkr_cache.pop(oid, None)
        fake.reset_call_counts()

        r = await client.patch(
            f"/trades/{trade_id}/price-stop-loss",
            json={"price_stop_loss": 28910.00},
        )
        assert r.status_code == 200, r.text
        assert fake.calls["modify"] >= 2, fake.calls
        assert _fake_prices(fake, sl_oids, "auxPrice") == [28910.00, 28910.00]

    async def test_silent_dropped_stop_modify_is_not_falsely_confirmed(self, app):
        """Regression for trade b45775ca (2026-06-01): the operator tightened a
        short's stop, IBKR silently dropped the modify, but Keryx confirmed it
        anyway — clearing pending_since and stamping last_confirmed_at against
        its own optimistic local-cache echo. The stop stayed 52pts looser than
        the UI showed and never fired; the operator had to close by hand.

        Confirmation must read AUTHORITATIVE broker state (get_open_orders). When
        the broker silently drops the modify, the leg MUST stay pending
        (unconfirmed) and the broker mirror MUST keep the old price — so the
        stuck-pending reconciler can surface the divergence instead of it hiding
        behind a false confirmation.
        """
        client, fake, main = app
        # SHORT: the protective stop is a BUY STP above entry (28937).
        trade_id = await _open_and_fill(
            client, fake, main, direction="short", price=28937.00, stop=28950.00
        )
        sl_oids = await _order_ids(main, trade_id, "stop_loss")
        assert len(sl_oids) == 2
        assert _fake_prices(fake, sl_oids, "auxPrice") == [28950.00, 28950.00]
        assert await _mirror_aux(main, sl_oids) == [28950.00, 28950.00]

        # IBKR silently drops every SL modify (transmit=False carryover).
        for oid in sl_oids:
            fake.drop_modify_silently(oid)
        fake.reset_call_counts()

        new_stop = 28944.00
        r = await client.patch(
            f"/trades/{trade_id}/price-stop-loss",
            json={"price_stop_loss": new_stop},
        )
        assert r.status_code == 200, r.text
        assert fake.calls["modify"] >= 2, fake.calls

        legs = await _stop_leg_state(main, trade_id)
        assert len(legs) == 2
        for leg in legs:
            # Intent records what the operator asked for...
            assert float(leg["intended_price"]) == new_stop
            # ...but the broker never accepted it, so the leg MUST stay pending.
            # Against the bug, the local-cache read echoed 28944 and
            # confirm_pending_if_matches cleared pending_since here.
            assert leg["pending_since"] is not None, (
                "stop modify falsely confirmed despite IBKR silently dropping it"
            )
            assert (
                leg["last_confirmed_at"] is None or leg["last_confirmed_at"] < leg["pending_since"]
            ), "last_confirmed_at advanced on an unconfirmed modify"

        # Broker truth — both the persisted mirror and the live order book —
        # still holds the OLD stop. The modify never moved it.
        assert await _mirror_aux(main, sl_oids) == [28950.00, 28950.00]
        broker_now = await main._get_ibkr_client().get_open_orders()
        sl_now = sorted(o["aux_price"] for o in broker_now if o["order_id"] in sl_oids)
        assert sl_now == [28950.00, 28950.00]

        # Honest log: the result line says UNCONFIRMED, and nothing claims the
        # broker adjusted the stop (the b45775ca deception).
        logs = await _trade_logs(main, trade_id)
        assert any(line.startswith("BROKER MODIFY UNCONFIRMED") for line in logs), logs
        assert not any(line.startswith("BROKER MODIFY CONFIRMED") for line in logs), logs
        assert not any("BROKER STOP ADJUSTED" in line for line in logs), logs


# =====================================================================
# UPDATE PENDING — PATCH /trades/{id}/pending
# =====================================================================


class TestUpdatePending:
    async def test_pending_stop_edit_is_config_only(self, app):
        """Happy: a stop-only edit on a pending trade updates exit_settings
        JSONB without touching the broker (the LMT has no live SL yet — it's
        built when the entry fills)."""
        client, fake, main = app
        r = await _open_limit_trade(client, stop=28850.00)
        trade_id = r.json()["trade_id"]
        fake.reset_call_counts()

        r = await client.patch(
            f"/trades/{trade_id}/pending",
            json={"price_stop_loss": 28840.00},
        )
        assert r.status_code == 200, r.text
        assert fake.total_broker_calls == 0, fake.calls
        assert await _trade_status(main, trade_id) == "pending"

    async def test_pending_broker_recreate_stop_shows_on_dashboard(self, app):
        """RED before fix, GREEN after: editing a pending LMT via the
        broker-recreate path (the ManualTradeDialog always sends limit_price +
        price_stop_loss + qty + direction together) places the new stop at the
        broker but left exit_settings.stop_loss.price stale. The pending-list
        read falls back to exit_settings (get_pending_trades has no sl_display
        LATERAL), so the card re-displayed the pre-edit stop — the operator saw
        a green toast then the original stop. The fix writes the resolved stop
        back into exit_settings so the read-back matches what was placed."""
        client, fake, main = app
        r = await _open_limit_trade(client, stop=28850.00)
        trade_id = r.json()["trade_id"]

        new_stop = 28825.00
        r = await client.patch(
            f"/trades/{trade_id}/pending",
            json={"limit_price": 28900.00, "price_stop_loss": new_stop},
        )
        assert r.status_code == 200, r.text
        assert await _trade_status(main, trade_id) == "pending"

        got = await client.get("/trades/pending")
        assert got.status_code == 200, got.text
        card = next(t for t in got.json()["pending_trades"] if t["id"] == trade_id)
        assert card["stop"]["price"] == pytest.approx(new_stop), (
            "pending card shows the pre-edit stop, not the edited one",
            card["stop"],
        )

    async def test_pending_edit_not_pending_never_reaches_broker(self, app):
        """Sad: editing an open (filled) trade via the pending endpoint → 400,
        ZERO broker calls."""
        client, fake, main = app
        trade_id = await _open_and_fill(client, fake, main)
        fake.reset_call_counts()

        r = await client.patch(
            f"/trades/{trade_id}/pending",
            json={"price_stop_loss": 28840.00},
        )
        assert r.status_code == 400, r.text
        assert fake.total_broker_calls == 0, fake.calls

    async def test_pending_edit_not_found_never_reaches_broker(self, app):
        client, fake, _ = app
        fake.reset_call_counts()
        r = await client.patch(
            f"/trades/{uuid4()}/pending",
            json={"price_stop_loss": 28840.00},
        )
        assert r.status_code == 404, r.text
        assert fake.total_broker_calls == 0, fake.calls

    async def test_limit_price_edit_repads_targets_for_resubmit(self, app):
        """RED before fix, GREEN after: a pending trade whose
        ``exit_settings.targets`` carries only 1 qty>0 entry (because the
        manual-entry / approval flow stored it that way, or an earlier
        targets edit stripped a placeholder) MUST still accept a limit-price
        edit. Today this 500s with
        ``ValueError: Bracket invariant violated at placement time: trade
        ... has 1 qty>0 targets, expected 2``.

        Repro: 2026-05-27 trade ``71c0d02c-eb28-451a-8423-9cc3c77e96a2`` —
        operator tried to nudge the limit on a 2-contract MNQ short with
        one fallback target stored in exit_settings. The edit flow cancels
        the LMT at IBKR, resets pending state, then calls
        ``_place_broker_orders_for_trade`` which invokes the bracket
        invariant on the un-padded targets list. Invariant fires, 500
        bubbles, the trade is force-cancelled — operator has lost the LMT
        slot AND has no edited replacement.

        The fix: the edit path must call
        ``enforce_bracket_invariant(exit_settings, position_qty)`` (or
        equivalently ``pad_targets_with_placeholders``) on the resolved
        ``exit_settings`` before ``_place_broker_orders_for_trade`` — same
        guard the trade-creation path uses. Limit-price edits should not
        be sensitive to whether the placeholder is materialized in JSONB.

        This test forces the un-padded state directly so the test is
        independent of whichever upstream code path produces it in prod
        (the bug is in the edit-pending consumer, not in the creator).
        """
        client, fake, main = app
        r = await _open_limit_trade(
            client,
            direction="short",
            limit=29935.00,
            current=29900.00,
            stop=29976.50,
            quantity=2,
            targets=[{"points": 75, "quantity": 1, "level": "fallback"}],
        )
        assert r.status_code in (200, 201), r.text
        trade_id = r.json()["trade_id"]

        # Confirm the trade reached the broker as 2 native brackets — the
        # bracket controller pads internally even when JSONB doesn't.
        entry_oids = await _order_ids(main, trade_id, "entry")
        assert len(entry_oids) == 2, (
            f"expected 2 entry orders for a 2-contract trade, got {len(entry_oids)}"
        )

        # Force the un-padded JSONB state. In prod we've observed trades
        # reach this state via at least one creation/approval branch; the
        # test seeds it directly so the assertion is independent of root
        # cause.
        pool = main._get_db_pool()
        async with pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE keryx_trades
                SET exit_settings = jsonb_set(
                    exit_settings,
                    '{targets}',
                    '[{"level":"fallback","origin":"manual","points":75.0,"status":"pending","quantity":1}]'::jsonb
                )
                WHERE id = $1
                """,
                UUID(trade_id),
            )

        # Edit the limit price. Currently this 500s on the invariant check
        # at trade_service.py:_place_broker_orders_for_trade; after the fix
        # (re-pad targets before resubmit), it must return 200.
        fake.reset_call_counts()
        r = await client.patch(
            f"/trades/{trade_id}/pending",
            json={"limit_price": 29940.00},
        )
        assert r.status_code == 200, (
            f"limit-price edit on a pending trade must succeed regardless of "
            f"whether exit_settings.targets carries a materialized placeholder; "
            f"got {r.status_code}: {r.text}"
        )
        # Trade must remain pending (the edit cancel-and-recreates the LMT
        # at IBKR; the row stays alive).
        assert await _trade_status(main, trade_id) == "pending"
        # New LMT must be placed at FakeIB.
        new_entry_oids = await _order_ids(main, trade_id, "entry")
        assert new_entry_oids != entry_oids, (
            "limit-price edit should have cancelled the old LMT and placed "
            "a fresh one with new orderIds"
        )

    async def test_qty1_limit_price_edit_succeeds(self, app):
        """RED before fix, GREEN after: a 1-contract pending LMT must accept a
        limit-price edit. A 1-lot is a single native bracket → exactly ONE
        qty>0 TP, but the create path padded to the OCA-era [q1,q1] pair and
        the edit re-padded it to [q1,q0] (the 2-real auto-distribute branch
        fires for position_qty=1), which the placement invariant rejected with
        "has 1 qty>0 targets, expected 2". Repro: 2026-06-22 trade 734d9ad1,
        qty=1 MNQ short — edit limit → HTTP 500, LMT slot orphaned.
        """
        client, fake, main = app
        r = await _open_limit_trade(
            client,
            direction="short",
            limit=29935.00,
            current=29900.00,
            stop=29976.50,
            quantity=1,
            targets=[{"points": 75, "quantity": 1, "level": "fallback"}],
        )
        assert r.status_code in (200, 201), r.text
        trade_id = r.json()["trade_id"]

        # A 1-lot is a single native bracket — exactly one entry order.
        entry_oids = await _order_ids(main, trade_id, "entry")
        assert len(entry_oids) == 1, (
            f"expected 1 entry order for a 1-contract trade, got {len(entry_oids)}"
        )

        fake.reset_call_counts()
        r = await client.patch(
            f"/trades/{trade_id}/pending",
            json={"limit_price": 29940.00},
        )
        assert r.status_code == 200, (
            f"limit-price edit on a 1-contract pending LMT must succeed; "
            f"got {r.status_code}: {r.text}"
        )
        assert await _trade_status(main, trade_id) == "pending"
        new_entry_oids = await _order_ids(main, trade_id, "entry")
        assert len(new_entry_oids) == 1, "edit must keep the single native bracket"
        assert new_entry_oids != entry_oids, (
            "limit-price edit should have cancelled the old LMT and placed a fresh one"
        )


# =====================================================================
# APPROVE — POST /trades/{id}/approve
#
# The happy approve (pending_approval → LMT bracket placed) routes through
# the same _submit_limit_bracket_for_trade exercised by the limit-open happy
# path (TestOpenTrade.test_limit_open_places_pending_bracket). Manufacturing
# a real pending_approval trade requires the qualifier's approval-window gate,
# so the integration tier covers the approve endpoint's state guards here;
# the placement mechanics are proven by the limit-open test.
# =====================================================================


class TestApproveTrade:
    async def test_approve_not_found_never_reaches_broker(self, app):
        client, fake, _ = app
        fake.reset_call_counts()
        r = await client.post(f"/trades/{uuid4()}/approve", json={})
        assert r.status_code == 404, r.text
        assert fake.total_broker_calls == 0, fake.calls

    async def test_approve_not_pending_approval_never_reaches_broker(self, app):
        """Sad: approving a plain pending trade (never in pending_approval) →
        400, ZERO broker calls."""
        client, fake, main = app
        r = await _open_limit_trade(client)
        trade_id = r.json()["trade_id"]
        fake.reset_call_counts()

        r = await client.post(f"/trades/{trade_id}/approve", json={})
        assert r.status_code == 400, r.text
        assert fake.total_broker_calls == 0, fake.calls


# =====================================================================
# GATED ALERT → APPROVAL REQUIRED (the live half of the gated routing)
#
# A trade alert the indicator flagged as gated (metadata.gated) must route to
# approval-required: a pending_approval trade with ZERO broker contact (the
# broker is only touched on operator approve). is_inside_window is pinned False
# so the approval *window* cannot be the trigger — the gated flag alone drives
# the route. Before the gated wiring this alert opened a MKT trade and hit the
# broker, so this test is the integration-tier proof of the gap.
# =====================================================================


class TestGatedAlertApprovalRouting:
    async def test_gated_alert_creates_pending_approval_without_broker_contact(self, app):
        from datetime import datetime, timezone
        from decimal import Decimal
        from unittest.mock import patch
        from uuid import uuid4

        from events.types import TradeAlertQualifiedEvent
        from subscribers.alert_subscriber import TradeOpeningSubscriber

        client, fake, main = app

        alert_id = uuid4()
        qual_id = uuid4()
        pool = main._get_db_pool()
        async with pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO trade_alerts
                    (id, ticker, source, bias, price, tv_alert_message, metadata)
                VALUES ($1, 'MNQ', 'FVGREV', 'bullish', $2, $3, $4::jsonb)
                """,
                alert_id,
                Decimal("28937.00"),
                "FVGREV|MNQ|bullish|28937.0",
                '{"gated": true, "gate_reason": "lrc_opp_band"}',
            )
            await conn.execute(
                """
                INSERT INTO trade_alert_qualifications
                    (id, trade_alert_id, qualification_details, backtest_run_id)
                VALUES ($1, $2, '{"action": "trade", "tags": []}'::jsonb, NULL)
                """,
                qual_id,
                alert_id,
            )

        subscriber = TradeOpeningSubscriber(
            get_trading_engine=main._get_trading_engine,
            get_profile_config_service=lambda: main.app.state.profile_config_service,
            get_db_pool=main._get_db_pool,
        )
        event = TradeAlertQualifiedEvent(
            alert_id=str(alert_id),
            ticker="MNQ",
            source="FVGREV",
            message="FVGREV|MNQ|bullish|28937.0",
            direction="long",
            price=28937.0,
            icons="",
            timestamp=datetime.now(timezone.utc),
            trade_alert_qualification_id=str(qual_id),
            qualification_details={"action": "trade", "tags": []},
            qualification_tags=[],
            metadata={"gated": True, "gate_reason": "lrc_opp_band"},
        )

        fake.reset_call_counts()
        with patch("utils.time.is_inside_window", return_value=False):
            await subscriber.handle(event)

        assert fake.total_broker_calls == 0, fake.calls
        async with pool.acquire() as conn:
            rows = await conn.fetch("SELECT status FROM keryx_trades")
        assert len(rows) == 1, f"expected exactly one trade, got {len(rows)}"
        assert rows[0]["status"] == "pending_approval", rows[0]["status"]


# =====================================================================
# CANCEL PENDING — POST /trades/{id}/cancel
# =====================================================================


class TestCancelPending:
    async def test_cancel_pending_cancels_parents_at_broker(self, app):
        """Happy: cancelling a pending LMT trade cancels its resting parent
        order(s) at FakeIB and flips the row to cancelled."""
        client, fake, main = app
        r = await _open_limit_trade(client, quantity=2)
        trade_id = r.json()["trade_id"]
        fake.reset_call_counts()

        r = await client.post(f"/trades/{trade_id}/cancel")
        assert r.status_code == 200, r.text
        assert fake.calls["cancel"] >= 2, fake.calls
        assert fake.calls["place"] == 0
        status = await _poll(lambda: _trade_status(main, trade_id), lambda s: s == "cancelled")
        assert status == "cancelled", status

    async def test_cancel_not_pending_never_reaches_broker(self, app):
        """Sad: cancelling an open (filled) trade via the pending-cancel
        endpoint → 400, ZERO broker calls."""
        client, fake, main = app
        trade_id = await _open_and_fill(client, fake, main)
        fake.reset_call_counts()

        r = await client.post(f"/trades/{trade_id}/cancel")
        assert r.status_code == 400, r.text
        assert fake.total_broker_calls == 0, fake.calls

    async def test_cancel_not_found_never_reaches_broker(self, app):
        client, fake, _ = app
        fake.reset_call_counts()
        r = await client.post(f"/trades/{uuid4()}/cancel")
        assert r.status_code == 404, r.text
        assert fake.total_broker_calls == 0, fake.calls

    async def test_cancel_pending_all_legs_fail_at_broker_returns_502(self, app):
        """Sad: every entry-leg cancel fails → 502, row stays 'pending' so
        the reconciler can retry. The production shape the user hit."""
        client, fake, main = app
        r = await _open_limit_trade(client, quantity=2)
        trade_id = r.json()["trade_id"]
        entry_oids = await _order_ids(main, trade_id, "entry")
        assert len(entry_oids) == 2, entry_oids
        for oid in entry_oids:
            fake.fail_cancel(oid)
        fake.reset_call_counts()

        r = await client.post(f"/trades/{trade_id}/cancel")
        assert r.status_code == 502, r.text
        assert fake.calls["cancel"] == 2, fake.calls
        assert fake.calls["place"] == 0
        assert await _trade_status(main, trade_id) == "pending"
        for oid in entry_oids:
            assert fake._trades[oid].orderStatus.status not in _TERMINAL_STATUSES, (
                oid,
                fake._trades[oid].orderStatus.status,
            )

    async def test_cancel_pending_partial_failure_exposes_asymmetric_state(self, app):
        """Sad (bug shape worth pinning): when N>1 brackets and only some
        cancels fail, the successful cancels land at IBKR irreversibly while
        the 502 says "remains live at IBKR" — half the trade is not live."""
        client, fake, main = app
        r = await _open_limit_trade(client, quantity=2)
        trade_id = r.json()["trade_id"]
        entry_oids = await _order_ids(main, trade_id, "entry")
        assert len(entry_oids) == 2, entry_oids
        succeed_oid, fail_oid = entry_oids
        fake.fail_cancel(fail_oid)
        fake.reset_call_counts()

        r = await client.post(f"/trades/{trade_id}/cancel")
        assert r.status_code == 502, r.text
        assert fake.calls["cancel"] == 2, fake.calls
        assert await _trade_status(main, trade_id) == "pending"

        assert fake._trades[succeed_oid].orderStatus.status == "Cancelled"
        assert fake._trades[fail_oid].orderStatus.status not in _TERMINAL_STATUSES, fake._trades[
            fail_oid
        ].orderStatus.status

    async def test_cancel_pending_retry_after_partial_failure_short_circuits(self, app):
        """Retry path: after a partial-failure 502 (one leg already Cancelled
        at IBKR), clearing the failure knob and re-issuing cancels only the
        still-live leg — _cancel_pending_brackets short-circuits brackets
        whose derived state is in TERMINAL_STATES."""
        client, fake, main = app
        r = await _open_limit_trade(client, quantity=2)
        trade_id = r.json()["trade_id"]
        succeed_oid, fail_oid = await _order_ids(main, trade_id, "entry")
        fake.fail_cancel(fail_oid)
        r = await client.post(f"/trades/{trade_id}/cancel")
        assert r.status_code == 502, r.text

        fake.clear_fail_cancel(fail_oid)
        fake.reset_call_counts()
        r = await client.post(f"/trades/{trade_id}/cancel")
        assert r.status_code == 200, r.text
        assert fake.calls["cancel"] == 1, fake.calls
        status = await _poll(lambda: _trade_status(main, trade_id), lambda s: s == "cancelled")
        assert status == "cancelled", status


# =====================================================================
# CLOSE — POST /trades/{id}/close
# =====================================================================


class TestCloseTrade:
    async def test_full_close_sends_market_exit_and_finalizes(self, app):
        """Happy: full close on an open bracketed trade cancels the bracket
        children, sends ONE MKT exit, and (once that exit fills) finalizes to
        'closed' with a broker-linked trade_exits row."""
        client, fake, main = app
        trade_id = await _open_and_fill(client, fake, main, price=28937.00, quantity=2)
        await _seed_db_price(main, "MNQ", 28940.00)
        fake.reset_call_counts()

        r = await client.post(f"/trades/{trade_id}/close")
        assert r.status_code == 202, r.text
        assert r.json()["status"] == "closing"
        assert fake.calls["place"] == 1, ("exactly one MKT exit", fake.calls)
        assert fake.calls["cancel"] >= 1, fake.calls

        exit_oids = await _order_ids(main, trade_id, "exit")
        assert exit_oids, "no exit orderId recorded"
        for oid in exit_oids:
            fake.fill_order(oid, price=28940.00)

        status = await _poll(lambda: _trade_status(main, trade_id), lambda s: s == "closed")
        assert status == "closed", status
        exits = await _trade_exits(main, trade_id)
        # No fan-out: a single 2-contract exit fill books exactly ONE row,
        # never one-per-cancelled-bracket-child (trades d4c5bc3e / 828bcd70,
        # 2026-05-22, where concurrent finalize triggers each wrote a row).
        assert len(exits) == 1, f"full close must book exactly one exit row, got {exits}"
        assert exits[0]["ibkr_exit_order_id"] is not None, exits[0]
        assert int(exits[0]["quantity"]) == 2, exits[0]
        # Trade-level P&L is computed once (not summed across duplicate rows):
        # entry 28937 → exit 28940 long = +3.0 pts, not doubled.
        assert await _trade_pnl_points(main, trade_id) == pytest.approx(3.0)

    async def test_full_close_finalizes_when_exit_orderstatus_dropped(self, app):
        """RED before fix, GREEN after. Reproduces prod trade 33120060
        (2026-06-25): two manual closes fired back-to-back; one exit MKT's fill
        arrived via execDetails (ibkr_executions written) but its terminal
        ``Filled`` orderStatus event was dropped, so the ibkr_orders mirror
        stuck at PreSubmitted. ``closure_ready`` requires every leg's mirror to
        be terminal, so finalize (and the stuck-closing recovery, which shares
        the gate) deferred forever — the trade wedged in 'closing' with the
        position actually flat at the broker.

        The fill drives ``_reconcile_exit_fill``'s cum_qty>=remaining fallback,
        which DOES call finalize — but finalize's own ``closure_ready`` re-check
        reads the same stuck mirror and vetoes. The fix lets ``closure_ready``
        treat a leg as terminal when a full execution covers it, so a dropped
        terminal orderStatus can no longer wedge the close.

        Models the dropped event with ``emit_order_status=False``: execDetails
        + commission fire, but no orderStatus, so the mirror never advances."""
        client, fake, main = app
        trade_id = await _open_and_fill(client, fake, main, price=28937.00, quantity=2)
        await _seed_db_price(main, "MNQ", 28940.00)

        r = await client.post(f"/trades/{trade_id}/close")
        assert r.status_code == 202, r.text
        assert r.json()["status"] == "closing"

        exit_oids = await _order_ids(main, trade_id, "exit")
        assert exit_oids, "no exit orderId recorded"
        # Fill via execDetails ONLY — the terminal orderStatus never arrives, so
        # the exit leg's ibkr_orders mirror stays PreSubmitted (the prod wedge).
        for oid in exit_oids:
            fake.fill_order(oid, price=28940.00, emit_order_status=False)
        assert _fake_status(fake, exit_oids[0]) != "Filled", (
            "test setup invalid: the exit order's status must stay non-terminal "
            "to model the dropped orderStatus event"
        )

        status = await _poll(lambda: _trade_status(main, trade_id), lambda s: s == "closed")
        assert status == "closed", (
            "trade wedged in 'closing': closure_ready vetoed finalize because the "
            "exit leg's mirror stuck at PreSubmitted, even though the fill is "
            f"recorded in ibkr_executions (status={status})"
        )
        exits = await _trade_exits(main, trade_id)
        assert len(exits) == 1, f"expected exactly one exit row, got {exits}"
        assert exits[0]["ibkr_exit_order_id"] is not None, exits[0]
        assert int(exits[0]["quantity"]) == 2, exits[0]
        assert await _trade_pnl_points(main, trade_id) == pytest.approx(3.0)

    async def test_partial_close_on_bracketed_sends_partial_mkt(self, app):
        """Happy: partial close (1 of 2) on a bracketed trade cancels ONLY the
        target bracket's SL+TP, sends ONE MKT for 1 contract, leaves the
        surviving bracket's SL+TP live, and (once the MKT fills) decrements to
        remaining=1 with the trade STILL OPEN and a broker-linked trade_exits
        row tagged 'operator_partial'. IBKR ends holding the 1 kept contract."""
        client, fake, main = app
        trade_id = await _open_and_fill(
            client,
            fake,
            main,
            price=28937.00,
            quantity=2,
            stop=28900.00,
            targets=[{"points": 10, "quantity": 1}, {"points": 25, "quantity": 1}],
        )
        await _seed_db_price(main, "MNQ", 28940.00)
        sl_oids = await _order_ids(main, trade_id, "stop_loss")
        tp_oids = await _order_ids(main, trade_id, "take_profit")
        assert len(sl_oids) == 2 and len(tp_oids) == 2, (sl_oids, tp_oids)
        fake.reset_call_counts()

        r = await client.post(f"/trades/{trade_id}/close", params={"quantity": 1})
        assert r.status_code == 202, r.text
        body = r.json()
        assert body["status"] == "partial_close_initiated", body
        assert body["quantity_closing"] == 1, body

        # Cancel-then-MKT: exactly ONE MKT placed (for the 1 contract) and
        # exactly TWO cancels (the target bracket's SL + TP). The surviving
        # bracket is never touched.
        assert fake.calls["place"] == 1, ("one partial MKT exit", fake.calls)
        assert fake.calls["cancel"] == 2, ("only target bracket's SL+TP", fake.calls)

        # One bracket's pair is terminal, the other bracket's pair stays live —
        # the kept contract is never left unprotected.
        sl_states = [_fake_status(fake, o) for o in sl_oids]
        tp_states = [_fake_status(fake, o) for o in tp_oids]
        assert sl_states.count("Cancelled") == 1, sl_states
        assert tp_states.count("Cancelled") == 1, tp_states
        assert sum(s not in _TERMINAL_ORDER_STATUSES for s in sl_states) == 1, sl_states
        assert sum(s not in _TERMINAL_ORDER_STATUSES for s in tp_states) == 1, tp_states

        # The trade must NOT flip to closing/closed — it stays open on the
        # surviving bracket until the partial MKT fills.
        assert await _trade_status(main, trade_id) == "open"

        # Fill the partial MKT → decrement, trade_exits row, trade stays open.
        exit_oids = await _order_ids(main, trade_id, "exit")
        assert len(exit_oids) == 1, exit_oids
        fake.fill_order(exit_oids[0], price=28940.00)

        remaining = await _poll(lambda: _trade_remaining(main, trade_id), lambda r: r == 1)
        assert remaining == 1, remaining
        assert await _trade_status(main, trade_id) == "open", (
            "partial close must not close the trade"
        )

        exits = await _trade_exits(main, trade_id)
        assert len(exits) == 1, exits
        assert exits[0]["ibkr_exit_order_id"] is not None, exits[0]
        assert int(exits[0]["quantity"]) == 1, exits[0]
        assert exits[0]["exit_reason"] == "operator_partial", exits[0]

        # IBKR now holds exactly the 1 kept contract, still protected.
        assert _fake_position(fake, "MNQ") == 1, "IBKR should hold the 1 kept contract"

    async def test_close_already_terminal_never_reaches_broker(self, app):
        """Sad: closing a cancelled trade (status not open/closing) → 400,
        ZERO broker calls."""
        client, fake, main = app
        r = await _open_limit_trade(client)
        trade_id = r.json()["trade_id"]
        await client.post(f"/trades/{trade_id}/cancel")
        await _poll(lambda: _trade_status(main, trade_id), lambda s: s == "cancelled")
        fake.reset_call_counts()

        r = await client.post(f"/trades/{trade_id}/close")
        assert r.status_code == 400, r.text
        assert fake.total_broker_calls == 0, fake.calls

    async def test_close_not_found_never_reaches_broker(self, app):
        client, fake, _ = app
        fake.reset_call_counts()
        r = await client.post(f"/trades/{uuid4()}/close")
        assert r.status_code == 404, r.text
        assert fake.total_broker_calls == 0, fake.calls


# =====================================================================
# CLOSE ALL — POST /trades/close-all
# =====================================================================


class TestCloseAll:
    async def test_close_all_closes_open_trade(self, app):
        """Happy: close-all flattens every open trade (one here)."""
        client, fake, main = app
        await _open_and_fill(client, fake, main, quantity=2)
        await _seed_db_price(main, "MNQ", 28940.00)

        r = await client.post("/trades/close-all")
        assert r.status_code == 200, r.text
        assert r.json()["count"] == 1, r.text

    async def test_close_all_empty_set_no_broker(self, app):
        """Happy/edge: no open trades → count 0, ZERO broker calls."""
        client, fake, _ = app
        fake.reset_call_counts()
        r = await client.post("/trades/close-all")
        assert r.status_code == 200, r.text
        assert r.json()["count"] == 0
        assert fake.total_broker_calls == 0, fake.calls


# =====================================================================
# FULL LIFECYCLE — the phantom-exit incident, proven correct end-to-end
# =====================================================================


class TestFullLifecycle:
    async def test_open_fill_modify_tp_then_price_through_closes_correctly(self, app):
        """open → fill entries → modify TPs → tick price through both TPs.

        The opposite of the 2026-05-19 a075354f phantom-exit incident: every
        trade_exits row is driven by a real FakeIB TP fill, so each carries a
        non-NULL ibkr_exit_order_id and the broker's fill price — never a
        forged Keryx-side price-tick close.
        """
        client, fake, main = app
        trade_id = await _open_and_fill(client, fake, main, price=28937.00, quantity=2)
        tp_oids = await _order_ids(main, trade_id, "take_profit")

        # Pull both TPs in to reachable distances: entry 28937 + {5, 8}.
        r = await client.patch(
            f"/trades/{trade_id}/price-profit-target",
            json={
                "targets": [
                    {"points": 5, "quantity": 1, "level": "custom"},
                    {"points": 8, "quantity": 1, "level": "custom"},
                ]
            },
        )
        assert r.status_code == 200, r.text
        assert _fake_prices(fake, tp_oids, "lmtPrice") == [28942.00, 28945.00]

        # One tick crosses both LMT TPs → both fill at their limit price.
        fake.push_price("MNQ", 28945.50)

        status = await _poll(
            lambda: _trade_status(main, trade_id), lambda s: s == "closed", timeout=15.0
        )
        assert status == "closed", status

        exits = await _trade_exits(main, trade_id)
        assert len(exits) == 2, exits
        for ex in exits:
            assert ex["ibkr_exit_order_id"] is not None, ex
        assert sorted(round(float(e["exit_price"]), 2) for e in exits) == [28942.00, 28945.00]


# =====================================================================
# B1 GUARD — bracket-close finalize must not page (regression for the
# 2026-05-20 c672d411 "Trade close blocked: missing IBKR exit leg" false
# positive). Per exits-sequence.puml, the B1 fail-loud is a Path-3 concern
# (status='closing' — set atomically with the exit-leg INSERT). A bracket
# close (Path 1/2) reaches finalize_close via the cancel-side
# _finalize_if_ready hook (closure-check site 2), which can fire with
# remaining>0 before the fill-side booking drains it — status still 'open',
# no exit leg expected. That must NOT page.
# =====================================================================


class TestFinalizeBracketRaceGuard:
    async def test_finalize_on_open_bracket_does_not_page(self, app, monkeypatch):
        """RED before the fix: finalize_close on an OPEN bracket trade
        (remaining>0, no order_role='exit' leg) is the bracket-close race —
        it must defer silently, not page. The deferral is non-destructive."""
        client, fake, main = app
        trade_id = await _open_and_fill(client, fake, main, price=28937.00, quantity=2)

        pushes = _spy_pushes(monkeypatch)
        engine = main._get_trading_engine()
        result = await engine.finalize_close(UUID(trade_id), 28937.00)

        assert result is None, "must defer (return None), never write a NULL-oid exit"
        assert not _close_blocked_pushes(pushes), _close_blocked_pushes(pushes)
        assert await _trade_status(main, trade_id) == "open", "deferral must not mutate the trade"

    async def test_finalize_on_closing_without_exit_leg_still_pages(self, app, monkeypatch):
        """Guards the fix against over-suppression: a genuine Path-3 miss
        (status='closing' with no exit leg — the 884fc701 class) MUST still
        fail loud."""
        client, fake, main = app
        trade_id = await _open_and_fill(client, fake, main, price=28937.00, quantity=2)
        pool = main._get_db_pool()
        async with pool.acquire() as conn:
            await conn.execute(
                "UPDATE keryx_trades SET status='closing' WHERE id=$1", UUID(trade_id)
            )

        pushes = _spy_pushes(monkeypatch)
        engine = main._get_trading_engine()
        result = await engine.finalize_close(UUID(trade_id), 28937.00)

        assert result is None
        assert _close_blocked_pushes(pushes), "Path-3 missing exit leg must still page"

    async def test_double_stop_out_closes_clean(self, app, monkeypatch):
        """End-to-end double-stop: one tick crosses both bracket STPs. Trade
        closes with two stop_loss exits carrying ibkr_exit_order_id, and no
        spurious 'close blocked' page anywhere in the flow."""
        client, fake, main = app
        trade_id = await _open_and_fill(
            client, fake, main, price=28937.00, quantity=2, stop=28900.00
        )

        pushes = _spy_pushes(monkeypatch)
        fake.push_price("MNQ", 28899.00)

        status = await _poll(
            lambda: _trade_status(main, trade_id), lambda s: s == "closed", timeout=15.0
        )
        assert status == "closed", status
        exits = await _trade_exits(main, trade_id)
        assert len(exits) == 2, exits
        for ex in exits:
            assert ex["exit_reason"] == "stop_loss", ex
            assert ex["ibkr_exit_order_id"] is not None, ex
        assert not _close_blocked_pushes(pushes), _close_blocked_pushes(pushes)


# =====================================================================
# STAGGERED DOUBLE-TP — regression for prod trade 83839a2a (2026-05-20).
# That FVGREV short booked a phantom 2nd exit (29167.00 / tp:on_high /
# NULL oid) at current_price instead of the real bracket TP fill, because
# the two TPs filled 90s apart and the (old, undeployed-fix) Keryx monitor
# forged a close in the gap. Asserts the working-tree fix books both exits
# from broker truth with no phantom.
# =====================================================================


class TestStaggeredDoubleTP:
    async def test_staggered_double_tp_books_real_fills_no_phantom(self, app, monkeypatch):
        """TP1 fills, monitor ticks in the gap, TP2 fills later. Must book
        exactly two broker-linked exits — real fill prices, non-NULL
        ibkr_exit_order_id, exit_reason copied from the closing leg (B3) — and
        no Keryx-forged phantom (no NULL-oid row, no off-fill price)."""
        client, fake, main = app
        trade_id = await _open_and_fill(
            client,
            fake,
            main,
            price=28937.00,
            quantity=2,
            targets=[{"points": 5, "quantity": 1}, {"points": 10, "quantity": 1}],
        )
        tp_oids = await _order_ids(main, trade_id, "take_profit")
        assert len(tp_oids) == 2, tp_oids

        pushes = _spy_pushes(monkeypatch)

        # TP1 (entry+5 = 28942) fills; TP2 (entry+10 = 28947) stays working.
        fake.push_price("MNQ", 28942.50)
        await _poll(lambda: _trade_exit_count(main, trade_id), lambda n: n >= 1)
        # A tick between the two TPs — the spot where old code forged a phantom.
        fake.push_price("MNQ", 28945.00)
        # TP2 fills later (staggered).
        fake.push_price("MNQ", 28947.50)

        status = await _poll(
            lambda: _trade_status(main, trade_id), lambda s: s == "closed", timeout=15.0
        )
        assert status == "closed", status

        exits = await _trade_exits(main, trade_id)
        assert len(exits) == 2, ("phantom/extra exit", exits)
        legs = await _legs_by_oid(main, trade_id)
        for ex in exits:
            assert ex["ibkr_exit_order_id"] is not None, ("phantom NULL-oid exit", ex)
            assert ex["exit_reason"] == legs.get(ex["ibkr_exit_order_id"]), (
                "exit_reason must come from the closing leg (B3)",
                ex,
                legs,
            )
        assert sorted(round(float(e["exit_price"]), 2) for e in exits) == [28942.00, 28947.00]
        assert not _close_blocked_pushes(pushes), _close_blocked_pushes(pushes)


# =====================================================================
# NO VESTIGIAL REMAINDER — when the real TP targets already cover every
# contract, the qty-0 "remainder" sentinel must not be emitted into
# exit_settings.targets (it maps to no IBKR order and confuses the card —
# seen on 83839a2a where 2 KL TPs covered both contracts).
# =====================================================================


async def _exit_settings_targets(main: Any, trade_id: str) -> list[dict[str, Any]]:
    import json

    pool = main._get_db_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT exit_settings FROM keryx_trades WHERE id = $1", UUID(trade_id)
        )
    es = row["exit_settings"]
    es = json.loads(es) if isinstance(es, str) else es
    return list((es or {}).get("targets", []))


class TestNoVestigialRemainder:
    async def test_fully_covered_targets_emit_no_remainder(self, app):
        """RED before fix: a 2-contract trade whose resolved targets cover both
        contracts must not carry a qty-0 'remainder' target. Opens with NO
        explicit targets so KL/fallback resolution runs (the path 83839a2a's
        FVGREV alert took)."""
        client, fake, main = app
        trade_id = await _open_and_fill(
            client,
            fake,
            main,
            price=28937.00,
            quantity=2,
            targets=[],
        )
        targets = await _exit_settings_targets(main, trade_id)
        assert targets, "trade has no targets"
        assert [t for t in targets if t.get("level") == "remainder"] == [], (
            "vestigial remainder target emitted despite full coverage",
            targets,
        )
        assert all(int(t.get("quantity", 0) or 0) > 0 for t in targets), targets


# =====================================================================
# UNPROTECTED-POSITION RECONCILER — regression for prod trade 9e70be0f
# (2026-05-22). One bracket closed via its native TP fill (sibling SL
# auto-cancelled); the live position lived entirely on the OTHER bracket,
# whose SL was alive the whole time. The reconciler nonetheless paged
# "unprotected position" every poll because the closed bracket had neither
# SL nor TP alive — it failed to recognize that a Filled child means the
# bracket's contract was exited, not left naked.
# =====================================================================


async def _unprotected_issues(main: Any, trade_id: str) -> list[Any]:
    """Run the reconciler's unprotected-position check against real FakeIB order
    statuses, mirroring how run_once() builds its inputs. Returns the
    unprotected_position issues for the trade."""
    from services.ibkr_positions_reconciliation_service import (
        IBKRPositionsReconciliationService,
    )

    engine = main._get_trading_engine()
    recon = IBKRPositionsReconciliationService(
        main._get_ibkr_client(),
        engine.trade_repo,
        contracts={"MNQ"},
        executions_repo=engine.repos.ibkr_executions,
        trade_service=engine,
        ibkr_orders_repo=engine.repos.ibkr_orders,
    )
    open_trades = [
        t
        for t in await engine.trade_repo.get_active_trades()
        if t.get("status") == "open" and not t.get("backtest_run_id")
    ]
    bracket_map = await engine.trade_repo.get_brackets_for_trades([UUID(trade_id)])
    issues = await recon._check_unprotected_positions(open_trades, bracket_map)
    return [i for i in issues if i.kind == "unprotected_position"]


class TestUnprotectedPositionReconciler:
    async def test_closed_bracket_not_flagged_unprotected(self, app):
        """RED before fix: a bracket whose TP filled (SL auto-cancelled) is
        flagged as a naked position. GREEN after: a Filled child marks the
        bracket closed, so only genuinely-cancelled-both-children brackets
        page."""
        client, fake, main = app
        trade_id = await _open_and_fill(client, fake, main, price=28937.00, quantity=2)

        # Close ONE bracket via its native TP child; FakeIB auto-cancels the
        # sibling SL. remaining 2 -> 1, trade stays open; the other bracket's
        # SL+TP remain alive at the broker.
        tp_oids = await _order_ids(main, trade_id, "take_profit")
        fake.fill_order(tp_oids[0], price=28947.00)
        remaining = await _poll(lambda: _trade_remaining(main, trade_id), lambda r: r == 1)
        assert remaining == 1, remaining
        assert await _trade_status(main, trade_id) == "open"

        naked = await _unprotected_issues(main, trade_id)
        assert naked == [], f"closed bracket (TP filled) wrongly flagged unprotected: {naked}"

    async def test_genuinely_naked_bracket_still_flagged(self, app):
        """Guards against over-suppression: if BOTH a bracket's children are
        Cancelled (not Filled) while the position is still open, that is a real
        naked position and MUST still page."""
        client, fake, main = app
        trade_id = await _open_and_fill(client, fake, main, price=28937.00, quantity=2)

        # Cancel one bracket's SL and TP at the broker WITHOUT filling either —
        # the contract stays open but unprotected (the bdb706db pattern).
        # cancel_bracket_children sets the FakeIB statuses synchronously.
        entry_oids = await _order_ids(main, trade_id, "entry")
        fake.cancel_bracket_children(entry_oids[0])
        assert await _trade_status(main, trade_id) == "open"
        assert await _trade_remaining(main, trade_id) == 2

        naked = await _unprotected_issues(main, trade_id)
        assert len(naked) == 1, f"genuinely naked bracket must page exactly once: {naked}"


# =====================================================================
# STUCK-CLOSING RECOVERY — regression for the 4 MNQ trades wedged in
# 'closing' for up to 11 days (investigated 2026-05-30, see
# plans/ibkr-stale-order-321-oca-null.md). All were flat (remaining=0,
# both bracket slices booked in trade_exits with non-NULL
# ibkr_exit_order_id) but never finalized to 'closed'. Two coupled gaps
# in the stuck-closing recovery loop kept them stranded:
#
#   1. DETECTION BLINDNESS (primary). get_stuck_closing_trades only finds
#      trades with an order_role='exit' leg carrying pending_since — i.e.
#      Path-3 Keryx-initiated MKT closes. A native-bracket stop-out / TP
#      fill (Path 1/2) has NO exit leg, so the recovery loop never even
#      sees it. Verified against prod: all 4 had zero exit legs.
#   2. CLOSURE-READY GATE (secondary). Even when detected, the loop gates
#      finalize on closure_ready(), which requires every bracket leg
#      terminal in the ibkr_orders mirror. A missed terminal Cancelled
#      event (disconnect during the native-bracket sibling cancel — the
#      daily 14:45 PT gateway restart is exactly such a window) leaves a
#      TP leg stuck at PendingCancel, pinning closure_ready false forever.
#      Verified against prod: trades 4606d3cc / 44e232b2 had a TP leg at
#      PendingCancel.
#
# Both tests drive a REAL double stop-out (authentic trade_exits +
# ibkr_orders mirror), then reproduce the wedged artifact via the same
# direct-UPDATE technique TestFinalizeBracketRaceGuard uses, and assert
# the recovery loop finalizes the flat trade. A flat stuck trade is no
# capital risk, but it strands P&L bookkeeping and needs a manual SQL
# unstick — the loop should self-heal it.
# =====================================================================


def _build_stuck_closing_recon(main: Any) -> Any:
    """A reconciler wired to the real engine/FakeIB, as the live one is."""
    from services.ibkr_positions_reconciliation_service import (
        IBKRPositionsReconciliationService,
    )

    engine = main._get_trading_engine()
    return IBKRPositionsReconciliationService(
        main._get_ibkr_client(),
        engine.trade_repo,
        contracts={"MNQ"},
        executions_repo=engine.repos.ibkr_executions,
        trade_service=engine,
        ibkr_orders_repo=engine.repos.ibkr_orders,
    )


async def _drive_double_stop_out(client: httpx.AsyncClient, fake: Any, main: Any) -> str:
    """Open + fill a 2-contract trade, then cross both bracket STPs so it
    closes cleanly through real code. Returns the trade_id (status='closed',
    two stop_loss exits booked from broker truth)."""
    trade_id = await _open_and_fill(client, fake, main, price=28937.00, quantity=2, stop=28900.00)
    fake.push_price("MNQ", 28899.00)
    status = await _poll(
        lambda: _trade_status(main, trade_id), lambda s: s == "closed", timeout=15.0
    )
    assert status == "closed", status
    assert await _trade_exit_count(main, trade_id) == 2
    return trade_id


async def _wedge_in_closing(main: Any, trade_id: str, *, pending_cancel_tp: bool = False) -> None:
    """Reproduce the prod wedged state on an already-closed trade: revert it
    to 'closing' with finalize never having landed (closed_at / pnl_points
    cleared). The two stop_loss exits and bracket mirror rows are left intact
    — exactly the shape the 4 prod trades were found in. With
    ``pending_cancel_tp``, also flip one take_profit mirror leg back to a
    non-terminal status (the missed-Cancelled-event case, prod legs 230/261)
    so closure_ready() returns false."""
    pool = main._get_db_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE keryx_trades SET status='closing', closed_at=NULL, pnl_points=NULL WHERE id=$1",
            UUID(trade_id),
        )
        if pending_cancel_tp:
            tp_oids = await _order_ids(main, trade_id, "take_profit")
            assert tp_oids, "no take_profit legs to wedge"
            await conn.execute(
                "UPDATE ibkr_orders SET status='PendingCancel' WHERE ibkr_order_id=$1",
                tp_oids[0],
            )


async def _trade_closed_at(main: Any, trade_id: str) -> Any:
    pool = main._get_db_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT closed_at FROM keryx_trades WHERE id = $1", UUID(trade_id)
        )
    return row["closed_at"] if row else None


class TestStuckClosingRecovery:
    async def test_bracket_closed_trade_with_no_exit_leg_is_recovered(self, app):
        """DETECTION BLINDNESS: a flat trade wedged in 'closing' from a native
        bracket stop-out (no order_role='exit' leg) — closure_ready is TRUE,
        yet get_stuck_closing_trades can't see it. RED today (loop returns 0,
        trade stays 'closing'); GREEN once recovery detects remaining=0
        'closing' trades regardless of exit leg and finalizes from trade_exits.
        """
        client, fake, main = app
        trade_id = await _drive_double_stop_out(client, fake, main)
        await _wedge_in_closing(main, trade_id)

        engine = main._get_trading_engine()
        assert await engine.trade_repo.closure_ready(UUID(trade_id)) is True, (
            "all bracket legs terminal — closure_ready should be true; this trade is "
            "stuck purely because the recovery loop can't see it"
        )
        assert await _trade_status(main, trade_id) == "closing"

        recovered = await _build_stuck_closing_recon(main)._check_and_recover_stuck_closing(0)

        assert recovered == 1, "recovery loop must finalize a flat bracket-closed trade"
        assert await _trade_status(main, trade_id) == "closed"
        assert await _trade_exit_count(main, trade_id) == 2, "no phantom/duplicate exit row"
        assert await _trade_pnl_points(main, trade_id) is not None, "trade-level P&L must be set"
        assert await _trade_closed_at(main, trade_id) is not None, "closed_at must be stamped"

    async def test_pending_cancel_leg_does_not_block_recovery(self, app):
        """CLOSURE-READY GATE: same flat wedged trade, but a missed terminal
        Cancelled event leaves a TP leg at PendingCancel, so closure_ready is
        FALSE. The recovery must finalize anyway — the trade_exits already
        prove the position is flat. RED today; GREEN once recovery finalizes
        from existing exits without gating on closure_ready."""
        client, fake, main = app
        trade_id = await _drive_double_stop_out(client, fake, main)
        await _wedge_in_closing(main, trade_id, pending_cancel_tp=True)

        engine = main._get_trading_engine()
        assert await engine.trade_repo.closure_ready(UUID(trade_id)) is False, (
            "the PendingCancel leg should pin closure_ready false (the prod 230/261 case)"
        )
        assert await _trade_status(main, trade_id) == "closing"

        recovered = await _build_stuck_closing_recon(main)._check_and_recover_stuck_closing(0)

        assert recovered == 1, "recovery must not gate on closure_ready when exits cover the trade"
        assert await _trade_status(main, trade_id) == "closed"
        assert await _trade_exit_count(main, trade_id) == 2, "no phantom/duplicate exit row"
        assert await _trade_pnl_points(main, trade_id) is not None


# =====================================================================
# DIRECTION-CHANGE CLOSE-THEN-OPEN — sequential at the broker
# =====================================================================


class TestDirectionChangeOpenRace:
    """A direction-change open must close the opposing trade AND open the new
    one — not just close.

    The opposing close is a Path-3 MKT exit: async at the broker, with the flat
    position landing seconds later via execDetails. Before the wait-for-flat fix
    the new entry raced ahead, the open-position guard saw the not-yet-closed
    opposite position, and the entry was aborted — the opposing trade closed but
    the new one never opened, leaving the account flat. This is the 2026-06-02
    HTFPVTSWP-short-after-FVGREV-long incident, reproduced over the manual path
    (which shares ``_create_trade``'s close-then-open code with the alert path).

    qty=1 per leg keeps the pair (1+1=2) at the account margin cap so the
    router's pre-open margin gate doesn't reject the second open before the race
    can be exercised.
    """

    async def test_opposing_open_waits_for_close_then_opens(self, app):
        """GREEN behavior: the short parks until the long flattens at IBKR, then
        opens cleanly to a -1 net. RED before the fix (short aborts → flat)."""
        client, fake, main = app
        price = 28937.00
        single = [{"points": 10, "quantity": 1}]
        long_id = await _open_and_fill(
            client,
            fake,
            main,
            direction="long",
            price=price,
            quantity=1,
            stop=price - 50,
            targets=single,
        )
        assert _fake_position(fake) == 1

        # _create_trade closes the long (Path-3 MKT exit, async) then blocks in
        # wait-for-flat. Drive it as a task so we can fill the close mid-flight.
        short_task = asyncio.create_task(
            _open_market_trade(
                client,
                direction="short",
                price=price,
                quantity=1,
                stop=price + 50,
                targets=single,
            )
        )

        # The DC close placed a MKT exit on the long. Until we fill it FakeIB
        # still holds +1, so the short open must stay parked.
        exit_oids = await _poll(
            lambda: _order_ids(main, long_id, "exit"), lambda x: len(x) == 1, timeout=10
        )
        assert exit_oids, "direction-change close never placed an exit order"
        assert not short_task.done(), (
            "short open must park in wait-for-flat until the long flattens at IBKR"
        )

        for oid in exit_oids:
            fake.fill_order(oid, price=price)

        r = await short_task
        assert r.status_code in (200, 201), r.text
        short_id = r.json()["trade_id"]
        assert short_id != long_id

        short_entry = await _poll(
            lambda: _order_ids(main, short_id, "entry"), lambda x: len(x) == 1
        )
        assert short_entry, "short never placed an entry order after the long flattened"
        for oid in short_entry:
            fake.fill_order(oid, price=price)

        assert await _poll(lambda: _trade_status(main, short_id), lambda s: s == "open") == "open"
        assert (
            await _poll(lambda: _trade_status(main, long_id), lambda s: s == "closed") == "closed"
        )
        assert _fake_position(fake) == -1, "net should be the new short, not flat"

    async def test_stuck_close_cancels_orphan_entry(self, app, monkeypatch):
        """When the close never confirms flat, wait-for-flat times out and the
        open guard aborts — and must clean up the phantom 'pending' entry row it
        would otherwise leave behind. RED before the fix (row left 'pending')."""
        import services.trading.trade_service as ts

        monkeypatch.setattr(ts, "DIRECTION_CHANGE_FLAT_TIMEOUT_S", 0.5)
        monkeypatch.setattr(ts, "DIRECTION_CHANGE_FLAT_POLL_S", 0.1)

        client, fake, main = app
        price = 28937.00
        single = [{"points": 10, "quantity": 1}]
        long_id = await _open_and_fill(
            client,
            fake,
            main,
            direction="long",
            price=price,
            quantity=1,
            stop=price - 50,
            targets=single,
        )
        assert _fake_position(fake) == 1

        # Fire the opposing short but NEVER fill the long's close → IBKR stays
        # +1. wait-for-flat times out; the guard then sees the opposing +1.
        r = await _open_market_trade(
            client,
            direction="short",
            price=price,
            quantity=1,
            stop=price + 50,
            targets=single,
        )
        assert r.status_code >= 400, r.text
        assert "broker entry order failed" in r.text.lower() or "TRADE_OPEN_FAILED" in r.text, (
            r.text
        )

        assert await _trade_status(main, long_id) == "closing", (
            "the DC close should have placed the (unfilled) exit, leaving the long closing"
        )

        shorts = await _trades_by_direction(main, "short")
        assert shorts, "the aborted short row should exist (cancelled), proving cleanup ran"
        assert all(s["status"] == "cancelled" for s in shorts), (
            f"orphan: aborted short must be 'cancelled', not left dangling — {shorts}"
        )

        assert _fake_position(fake) == 1, "no short entry should have reached the broker"


# =====================================================================
# PARTIAL-CLOSED TRADE MANAGEMENT — regression for prod trade 89194921
# (2026-06-03). A 2-bracket trade where one bracket TP-filled (its sibling
# SL auto-cancelled) and the OTHER bracket stayed open. Two distinct bugs
# bit the surviving bracket:
#
#   1. The dashboard SL panel kept showing the closed bracket's stale,
#      now-cancelled stop instead of the surviving bracket's edited one.
#      The monitoring read (get_open_trades_by_ticker) was already fixed
#      to prefer broker-alive SL legs (trade bf2452b0), but the dashboard
#      _TRADE_SELECT LATERAL still did `ORDER BY ko.created_at ASC LIMIT 1`,
#      so the two read paths disagreed and the card stayed stale.
#   2. Every manual close 409'd. The unreflected-fills position guard's
#      "bracket not terminal" EXISTS was scoped to the whole trade, so the
#      closed bracket's already-reconciled TP fill perpetually matched the
#      surviving bracket's still-live legs — the guard read it as a
#      mid-flight fill and aborted the close.
# =====================================================================


async def _partial_close_via_tp(
    client: httpx.AsyncClient, fake: Any, main: Any, *, stop: float = 28900.00
) -> str:
    """Open+fill a 2-contract long, then fill the OLDEST bracket's TP so its
    sibling SL auto-cancels. Leaves the trade open with remaining=1 living
    entirely on the surviving (younger) bracket. Returns the trade_id."""
    trade_id = await _open_and_fill(
        client,
        fake,
        main,
        price=28937.00,
        quantity=2,
        stop=stop,
        targets=[{"points": 10, "quantity": 1}, {"points": 25, "quantity": 1}],
    )
    tp_oids = await _order_ids(main, trade_id, "take_profit")
    assert len(tp_oids) == 2, tp_oids
    # tp_oids is sorted by orderId; [0] is the first-created bracket — the one
    # the buggy `ORDER BY created_at ASC` dashboard LATERAL latches onto.
    fake.fill_order(tp_oids[0], price=28947.00)
    remaining = await _poll(lambda: _trade_remaining(main, trade_id), lambda r: r == 1)
    assert remaining == 1, remaining
    assert await _trade_status(main, trade_id) == "open"
    return trade_id


class TestPartialClosedTradeManagement:
    async def test_stop_edit_after_partial_close_shows_on_dashboard(self, app):
        """RED before fix: after one bracket TP-closes, editing the stop moves
        only the surviving bracket's SL, but the dashboard card keeps showing
        the closed bracket's stale stop. GREEN once the _TRADE_SELECT sl_display
        LATERAL prefers broker-alive SL legs (matching the monitoring path)."""
        client, fake, main = app
        trade_id = await _partial_close_via_tp(client, fake, main, stop=28900.00)

        new_stop = 28925.00
        r = await client.patch(
            f"/trades/{trade_id}/price-stop-loss",
            json={"price_stop_loss": new_stop},
        )
        assert r.status_code == 200, r.text

        # The surviving bracket's SL is the only live one; the closed bracket's
        # SL keeps its stale 28900 intent. The dashboard read must surface the
        # armed stop the operator is actually protected by.
        got = await client.get("/trades/open", params={"exclude_backtest": True})
        assert got.status_code == 200, got.text
        card = next(t for t in got.json()["trades"] if t["id"] == trade_id)
        assert card["stop"]["price"] == pytest.approx(new_stop), (
            "dashboard SL panel shows the closed bracket's stale stop, not the "
            "surviving bracket's edited one",
            card["stop"],
        )

    async def test_manual_close_after_partial_close_succeeds(self, app):
        """RED before fix: the closed bracket's already-reflected TP fill trips
        the unreflected-fills guard (its 'not terminal' EXISTS is trade-scoped),
        so the manual close 409s. GREEN once the EXISTS is scoped to the fill's
        OWN bracket — a fully-terminal bracket no longer blocks the close."""
        client, fake, main = app
        trade_id = await _partial_close_via_tp(client, fake, main)
        await _seed_db_price(main, "MNQ", 28945.00)
        fake.reset_call_counts()

        r = await client.post(f"/trades/{trade_id}/close")
        assert r.status_code == 202, ("partial-closed trade must be closeable", r.text)
        assert r.json()["status"] == "closing"
        assert fake.calls["place"] == 1, ("exactly one MKT exit for the remainder", fake.calls)

        # The guard never logged an abort — the close went through cleanly.
        logs = await _trade_logs(main, trade_id)
        assert not any("Position guard ABORTED" in line for line in logs), logs

        exit_oids = await _order_ids(main, trade_id, "exit")
        assert exit_oids, "no exit orderId recorded"
        for oid in exit_oids:
            fake.fill_order(oid, price=28945.00)
        status = await _poll(lambda: _trade_status(main, trade_id), lambda s: s == "closed")
        assert status == "closed", status

    async def test_path3_close_does_not_finalize_at_partial_price(self, app):
        """Regression for the 2026-06-04 manual-close-after-partial race.

        A Path-3 close of a partially-exited trade must not finalize at the
        prior partial-exit price while the flattening MKT exit is still live.
        The cancel-side _finalize_if_ready clears its closure_ready gate before
        _send_market_exit inserts the exit leg (the just-cancelled brackets are
        all terminal, no exit leg yet); by the time _finalize_close_impl re-reads
        the legs the exit leg exists, so the has-exit-leg guard is bypassed.
        _finalize_close_impl must re-assert closure_ready so a finalize firing
        with the exit MKT in flight defers instead of closing the trade at a
        stale VWAP. RED before the fix: the direct finalize_close below proceeds
        and closes at 99999; GREEN after: it defers."""
        client, fake, main = app
        trade_id = await _partial_close_via_tp(client, fake, main)  # remaining=1, TP1 @ 28947

        await _seed_db_price(main, "MNQ", 28945.00)
        r = await client.post(f"/trades/{trade_id}/close")
        assert r.status_code == 202, ("close must defer to the live MKT exit", r.text)
        assert await _trade_status(main, trade_id) == "closing"

        # Simulate the cancel-side finalize that bypassed the closure gate: the
        # exit leg now exists but its MKT is unfilled. A deliberately wrong price
        # proves a premature close would mis-price the trade — the guard must
        # defer, never close at 99999.
        engine = main._get_trading_engine()
        result = await engine.finalize_close(UUID(trade_id), 99999.0)
        assert result is None, "finalize must defer while the exit MKT is in flight"
        assert await _trade_status(main, trade_id) == "closing", (
            "trade must stay closing until the MKT exit actually fills"
        )

        # The real close completes when the MKT exit fills — at its price, not 99999.
        exit_oids = await _order_ids(main, trade_id, "exit")
        assert exit_oids, "no exit orderId recorded"
        for oid in exit_oids:
            fake.fill_order(oid, price=28945.00)
        status = await _poll(lambda: _trade_status(main, trade_id), lambda s: s == "closed")
        assert status == "closed", status
        exits = await _trade_exits(main, trade_id)
        assert all(float(e["exit_price"]) != 99999.0 for e in exits), (
            "remaining contract must close at the MKT fill price, not the stale finalize price",
            exits,
        )

    async def test_edit_surviving_tp_after_partial_routes_to_live_bracket(self, app):
        """Regression for prod trade b8052806 (2026-06-05): "TP2 would not take".

        After the rank-1 bracket TP-closes, the only live bracket is rank-2.
        Editing the remaining contract's TP builds new_tp_prices as
        [real, placeholder] (real-first), but the modify mapped positionally by
        absolute tp_rank (new_tp_prices[tp_rank-1]). With rank-2 the survivor,
        that indexes [1] — the +1500 placeholder — so the operator's real price
        was routed to the dead rank-1 slot and the live TP child kept being
        re-set to its unreachable placeholder. In prod the contract then
        stopped out at -75 instead of taking profit.

        RED before fix: the surviving TP child sits at the +1500 placeholder
        (entry+1500 = 30437) instead of the operator's price.
        GREEN after: real targets map to LIVE brackets in rank order, so the
        survivor's TP child (broker truth) and its keryx_orders intent both
        move to entry+40 = 28977."""
        client, fake, main = app
        trade_id = await _partial_close_via_tp(client, fake, main, stop=28900.00)

        tp_oids = await _order_ids(main, trade_id, "take_profit")
        assert len(tp_oids) == 2, tp_oids
        # tp_oids sorted ascending; [0] = rank-1 (already TP-filled), [1] = the
        # surviving rank-2 bracket whose TP the operator is now editing.
        surviving_tp = tp_oids[1]
        fake.reset_call_counts()

        r = await client.patch(
            f"/trades/{trade_id}/price-profit-target",
            json={"targets": [{"points": 40, "quantity": 1, "level": "custom"}]},
        )
        assert r.status_code == 200, r.text

        # Broker truth: FakeIB's TP child for the live bracket must hold the
        # operator's price, not the +1500 placeholder (entry 28937 + 1500).
        assert _fake_prices(fake, [surviving_tp], "lmtPrice") == [28977.00], (
            "operator's TP edit must reach the surviving bracket's live TP child, "
            "not be swallowed by the +1500 placeholder slot",
            _fake_prices(fake, [surviving_tp], "lmtPrice"),
        )

        # Intent side (keryx_orders.intended_price) uses the same mapping; it
        # too must reflect the operator's price on the surviving TP leg.
        pool = main._get_db_pool()
        async with pool.acquire() as conn:
            intended = await conn.fetchval(
                "SELECT intended_price FROM keryx_orders WHERE ibkr_order_id = $1",
                surviving_tp,
            )
        assert float(intended) == pytest.approx(28977.00), (
            "surviving TP leg intent must record the operator's price, not the placeholder",
            intended,
        )


# =====================================================================
# PHANTOM PENDING ENTRY RECONCILER — regression for trade e7798dc5
# (2026-06-04). A bracket placeOrder was issued into a half-open
# ("zombie") IBKR socket: order ids 950-955 were consumed and bound to
# keryx_orders, placeOrder returned with no exception, but nothing
# reached IBKR (no openOrder, no fill, no errorEvent). The pending→open
# promotion never fired, so the trade sat in status='pending' for ~10h.
# No existing reconciler watched for a never-acked ENTRY (the stuck-
# pending check only covers pending MODIFICATIONS; the positions
# reconciler skips status='pending').
#
# Safety crux verified by test_resting_limit_pending_is_not_cancelled:
# a legit operator LMT resting below market is also status='pending',
# manual=False, bound to an oid — INDISTINGUISHABLE from a phantom by
# status/manual (manual is vestigial, always False). Only IBKR truth
# separates them: the resting LMT appears in get_open_orders; the
# phantom has zero broker footprint.
# =====================================================================


async def _backdate_pending(main: Any, trade_id: str, seconds: int = 150) -> None:
    """Age a pending trade's opened_at into the past so it crosses the
    phantom-pending detector's age threshold."""
    pool = main._get_db_pool()
    async with pool.acquire() as conn:
        await conn.execute(
            "UPDATE keryx_trades SET opened_at = NOW() - make_interval(secs => $2) WHERE id = $1",
            UUID(trade_id),
            float(seconds),
        )


class TestPhantomPendingReconciler:
    async def test_phantom_pending_never_reached_broker_is_cancelled(self, app):
        """A pending trade whose entry never reached IBKR (zombie socket) sits
        forever otherwise. The reconciler verifies IBKR has no open order (the
        broker truth from reqAllOpenOrders, NOT the local trades() cache that
        still holds the never-acked order) and no position, then auto-cancels
        after the confirm window.

        Per Fix B (dea8ba67 defense-in-depth) it cancels the bound bracket legs
        at the broker BEFORE the DB flip — a harmless no-op for a genuine zombie,
        but it prevents orphaning if the phantom classification is ever wrong."""
        client, fake, main = app
        await _seed_price(client, "MNQ", 28937.00)
        r = await _open_market_trade(client, price=28937.00, quantity=2)
        assert r.status_code in (200, 201), r.text
        trade_id = r.json()["trade_id"]

        entry_oids = await _order_ids(main, trade_id, "entry")
        assert entry_oids, "entry must be bound to an ibkr_order_id"
        assert await _trade_status(main, trade_id) == "pending"

        # Zombie socket: the broker has no record of these orders (absent from
        # reqAllOpenOrders broker truth, though the local trades() cache still
        # holds them — the e7798dc5 shape get_open_orders must NOT be fooled by).
        for oid in entry_oids:
            fake.broker_forget_order(oid)
        await _backdate_pending(main, trade_id, seconds=150)
        fake.reset_call_counts()

        recon = _build_stuck_closing_recon(main)

        # First pass: detect + record confirm-window tracker, do NOT cancel.
        await recon.run_once()
        assert await _trade_status(main, trade_id) == "pending", "must not cancel on first sighting"
        assert UUID(trade_id) in recon._phantom_first_seen_at

        # Backdate the confirm tracker, then a second pass cancels it.
        recon._phantom_first_seen_at[UUID(trade_id)] = recon._phantom_first_seen_at[
            UUID(trade_id)
        ] - timedelta(seconds=30)
        await recon.run_once()

        assert await _trade_status(main, trade_id) == "cancelled"
        # Fix B defense-in-depth: the bound bracket legs (2 brackets ×
        # entry+SL+TP = 6) are cancelled at the broker before the DB flip.
        # Harmless no-ops for a genuine zombie; the safety net is for a
        # misclassified live bracket.
        assert fake.calls["cancel"] == 6, fake.calls

    async def test_resting_limit_pending_is_not_cancelled(self, app):
        """The operator-LMT-pending safety repro: a non-marketable LMT resting
        live at IBKR, aged past the threshold, must NEVER be cancelled — it is
        spared by the working-at-IBKR classification, not by the age gate."""
        client, fake, main = app
        r = await _open_limit_trade(
            client, direction="long", limit=28000.00, current=28937.00, stop=27950.00, quantity=2
        )
        assert r.status_code in (200, 201), r.text
        trade_id = r.json()["trade_id"]

        entry_oids = await _order_ids(main, trade_id, "entry")
        assert entry_oids, "resting LMT entry must be bound to an ibkr_order_id"
        assert await _trade_status(main, trade_id) == "pending"

        # Age it into the candidate window — but the entry is still LIVE at the
        # broker (not aged out), so it must be classified working, not phantom.
        await _backdate_pending(main, trade_id, seconds=150)
        fake.reset_call_counts()

        recon = _build_stuck_closing_recon(main)
        await recon.run_once()
        # Force-backdate any tracker entry (there should be none) and re-run to
        # prove even past the confirm window it is never cancelled.
        recon._phantom_first_seen_at[UUID(trade_id)] = datetime.now(timezone.utc) - timedelta(
            seconds=60
        )
        await recon.run_once()

        assert await _trade_status(main, trade_id) == "pending", "resting LMT must stay pending"
        assert fake.calls["cancel"] == 0

    async def test_pending_with_broker_position_is_paged_not_cancelled(self, app):
        """The no-naked-cancel invariant: a pending trade whose entry is gone
        from the broker but a POSITION exists (entry filled, promotion event
        lost) must be paged, never cancelled."""
        from ib_async import Contract

        client, fake, main = app
        await _seed_price(client, "MNQ", 28937.00)
        r = await _open_market_trade(client, price=28937.00, quantity=2)
        assert r.status_code in (200, 201), r.text
        trade_id = r.json()["trade_id"]
        entry_oids = await _order_ids(main, trade_id, "entry")

        # Entry vanished from the broker's order book (no reqAllOpenOrders
        # record), but a real position exists — the entry filled and the
        # promotion event was lost. The dangerous case: page, never cancel.
        for oid in entry_oids:
            fake.broker_forget_order(oid)
        fake._positions["MNQ"] = {
            "qty": 2.0,
            "avg_cost": 28937.0,
            "contract": Contract(symbol="MNQ", exchange="CME", secType="FUT"),
        }
        await _backdate_pending(main, trade_id, seconds=150)
        fake.reset_call_counts()

        recon = _build_stuck_closing_recon(main)
        recon._phantom_first_seen_at[UUID(trade_id)] = datetime.now(timezone.utc) - timedelta(
            seconds=60
        )
        issues = await recon.run_once()

        assert await _trade_status(main, trade_id) == "pending", "positioned trade must not cancel"
        assert fake.calls["cancel"] == 0
        has_pos = [i for i in issues if i.kind == "phantom_pending_has_position"]
        assert len(has_pos) == 1, f"expected a has-position page: {[i.kind for i in issues]}"


# =====================================================================
# DROPPED COMMISSIONREPORT + FIXED-TP MISLABEL — prod trade cc593d7c
# (2026-06-04). Two card-visible regressions, surfaced end-to-end:
#   (A) IBKR dropped the commissionReport for ONE of two closing fills, so the
#       broker-truth headline P&L (SUM ibkr_executions.realized_pnl) counted a
#       single contract — about half the real P&L. The partial dropout also
#       slips past MissingBrokerPnlDetector, which only fires on a FULL
#       zero-sum dropout.
#   (B) A fixed-point TP (tp:fixed_tp1 / tp:fixed_tp2) is re-attributed at fill
#       time to the nearest structural level, clobbering the correct intent
#       label, so the card reads "Custom TP (...)" for a clean fixed-TP fill.
# All three assertions are RED until the read-model / detector / attribution
# fixes land.
# =====================================================================


async def _closed_trade(client: httpx.AsyncClient, trade_id: str) -> dict[str, Any]:
    """The /trades/closed row for ``trade_id`` (today's session)."""
    r = await client.get("/trades/closed", params={"exclude_backtest": True})
    assert r.status_code == 200, r.text
    for t in r.json()["trades"]:
        if t.get("id") == trade_id:
            return cast(dict[str, Any], t)
    raise AssertionError(
        f"{trade_id} not in /trades/closed: {[t.get('id') for t in r.json()['trades']]}"
    )


class TestDroppedCommissionReport:
    """Prod trade cc593d7c: a dropped commissionReport on one closing fill +
    a fixed-TP fill mislabelled as Custom TP."""

    async def _short_2lot_to_tp(
        self, client: Any, fake: Any, main: Any, *, tp_levels: list[str]
    ) -> tuple[str, list[int]]:
        """Open a 2-lot MNQ short (entry 30349, stop 30389) whose two TP legs
        sit at +100pts (30249), labelled by ``tp_levels``. Entries are filled;
        returns (trade_id, [tp_oid, tp_oid])."""
        targets = [
            {"points": 100, "quantity": 1, "level": tp_levels[0]},
            {"points": 100, "quantity": 1, "level": tp_levels[1]},
        ]
        trade_id = await _open_and_fill(
            client,
            fake,
            main,
            direction="short",
            price=30349.00,
            quantity=2,
            stop=30389.00,
            targets=targets,
        )
        tp_oids = await _order_ids(main, trade_id, "take_profit")
        assert len(tp_oids) == 2, tp_oids
        return trade_id, tp_oids

    async def _close_with_partial_dropout(self, client: Any, fake: Any, main: Any) -> str:
        """Open the 2-lot short, fill both TPs at +100pts but DROP the
        commissionReport on the second leg (the first reports a real
        one-contract realized P&L). Returns the closed trade_id."""
        trade_id, tp_oids = await self._short_2lot_to_tp(
            client, fake, main, tp_levels=["fixed_tp1", "fixed_tp2"]
        )
        fake.fill_order(tp_oids[0], price=30249.00, realized_pnl=199.01, commission=0.62)
        fake.fill_order(tp_oids[1], price=30249.00, emit_commission=False)
        status = await _poll(
            lambda: _trade_status(main, trade_id), lambda s: s == "closed", timeout=15.0
        )
        assert status == "closed", status
        return trade_id

    async def test_partial_dropped_commission_understates_pnl(self, app):
        """(A) One closing fill loses its commissionReport. The closed-trade
        P&L must reflect BOTH contracts (100pts × 2 × $2 = $400), not the
        single-contract broker sum. RED today: the read-model trusts the
        incomplete SUM(realized_pnl) and shows ~$199."""
        client, fake, main = app
        trade_id = await self._close_with_partial_dropout(client, fake, main)

        closed = await _closed_trade(client, trade_id)
        assert closed["pnl_dollars"] == pytest.approx(400.0, abs=1.0), (
            "two +100pt MNQ contracts = $400; a dropped commissionReport on one "
            f"closing fill must not halve the displayed P&L (got {closed['pnl_dollars']})"
        )

    async def test_partial_dropout_flagged_by_detector(self, app):
        """(A') MissingBrokerPnlDetector must flag the partial dropout so the
        operator knows to repair the durable record. RED today: its fingerprint
        only matches a FULL zero-sum dropout, so a partial one (realized sum
        ≠ 0) is silently missed."""
        client, fake, main = app
        trade_id = await self._close_with_partial_dropout(client, fake, main)

        from repositories.ibkr_executions import IbkrExecutionsRepository

        repo = IbkrExecutionsRepository(main._get_db_pool())
        suspects = await repo.find_closed_trades_missing_broker_pnl(
            grace_minutes=0, lookback_hours=24, min_abs_points=2.0
        )
        assert UUID(trade_id) in {s["id"] for s in suspects}, (
            "a closing fill with a dropped commissionReport must be flagged even "
            "when the realized_pnl sum is non-zero (partial dropout)"
        )

    async def test_fixed_tp_fill_keeps_intent_label(self, app):
        """(B) A fixed-point TP must keep its placement intent label
        (tp:fixed_tp1 / tp:fixed_tp2) — the card renders that as "Fixed TP".
        RED today: fill-time re-attribution snaps every TP to the nearest
        structural level, relabelling it "tp:custom"."""
        client, fake, main = app
        trade_id, tp_oids = await self._short_2lot_to_tp(
            client, fake, main, tp_levels=["fixed_tp1", "fixed_tp2"]
        )
        for oid in tp_oids:
            fake.fill_order(oid, price=30249.00)

        status = await _poll(
            lambda: _trade_status(main, trade_id), lambda s: s == "closed", timeout=15.0
        )
        assert status == "closed", status

        exits = await _trade_exits(main, trade_id)
        assert {e["exit_reason"] for e in exits} == {"tp:fixed_tp1", "tp:fixed_tp2"}, (
            "fixed-point TP fills must retain their intent label, not be "
            f"re-attributed to a structural level: {[e['exit_reason'] for e in exits]}"
        )
