"""TDD red tests — reproduction of the 2026-05-26 orphan-trade incident.

The bug, from production telemetry:

  At 01:05 PT a FVGREV bearish MNQ alert qualified. Two distinct
  bracket-placement attempts went out to IBKR ~1.2 seconds apart:

    01:05:02.953  orderIds 415-420  parents FILLED at IBKR, 2 SHORT MNQ
                                    contracts opened — NO ``keryx_orders``,
                                    NO ``keryx_trades`` row for the trade
                                    UUID the "Trade Opened" push announced
                                    (phantom ``b63eda90``).
    01:05:04.153  ``keryx_trades`` row ``6f975761`` created.
    01:05:04.173  orderIds 421-426  placed at IBKR — all REJECTED as
                                    ``Inactive`` (margin already consumed
                                    by the 415 / 418 fills).

  The same shape repeated at 01:16 PT for a second FVGREV alert (orphan
  set 427-432, then trade ``420535ac`` set 433-438, all rejected because
  the 01:05 orphan fills still held the margin). The 2 short MNQM6
  contracts from the orphan fills remained open at IBKR with active
  STP/TP children — completely invisible to Keryx.

Root cause is a three-bug stack:

  1. ``TradeService.trigger_pending_orders`` falls back to ``entry_price``
     when ``limit_price`` is missing. Every MKT-entry trade is briefly
     in ``status='pending'`` (between row insert and entry fill), and its
     ``entry_price`` is the price that JUST satisfied the alert
     condition — so the next price tick almost always re-satisfies
     ``current_price >= entry_price`` (short) or ``current_price <=
     entry_price`` (long). The "limit hit" check is effectively a yes.

  2. The only guard against this firing on MKT-entry trades is
     ``trade_has_brackets(trade_id)``, which SELECTs from ``keryx_orders``
     WHERE ``ibkr_order_id IS NOT NULL``. During the window between
     ``BracketController.submit_bracket``'s ``keryx_orders`` INSERT (with
     ``ibkr_order_id=NULL``) and the ``bind_ibkr_order_id`` UPDATE, this
     check returns FALSE even though brackets ARE live at the broker —
     a race-window false-negative.

  3. The ``IBKREventService._store_order_event`` resolver
     (``find_by_order_id``) queries ``keryx_orders.ibkr_order_id``.
     IBKR's openOrder events arriving during the same race window can't
     resolve, so ``ibkr_orders`` rows are inserted with
     ``keryx_trade_id=NULL``. That NULL is load-bearing for the orphan:
     when ``trigger_pending_orders`` calls ``delete_pending_trade``, the
     CASCADE on ``keryx_trades`` deletes ``keryx_orders`` and
     ``keryx_brackets`` — but ``ibkr_orders`` rows with a NULL FK
     survive. They remain at the broker mirror, untouched, with
     untracked positions behind them.

These tests pin the CURRENT broken behavior. They are expected to FAIL
once the fix lands; the assertions should then be flipped to expect the
correct behavior (trade row preserved, IBKR orders bound, no orphans).

Test strategy — deterministic race-window reproduction
-------------------------------------------------------
The live race window is microseconds. We make it observable
deterministically by patching ``KeryxOrdersRepository.bind_ibkr_order_id``
to a no-op, freezing ``keryx_orders.ibkr_order_id`` at NULL after
submit_bracket has already placed orders at IBKR. From that state we
synchronously invoke ``trigger_pending_orders`` to simulate the price
tick that arrives during the window in prod.

The patched no-op is the minimum perturbation that makes the bug
observable: every other code path runs unmodified production code
through the real FastAPI app, real ``BracketController``, real
``TradeService``, real repository, and the FakeIB broker sim.
"""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from typing import Any, Callable
from uuid import UUID

import httpx
import psycopg2
import pytest
import pytest_asyncio
from testcontainers.postgres import PostgresContainer

from tests.unit.conftest import init_database_sync

pytestmark = pytest.mark.asyncio(loop_scope="module")


# The same prod-default profile snapshot used by test_trade_mgmt_suite —
# the app's startup guard refuses to boot without an active DEFAULT.
_DEFAULT_PROFILE_FIXTURE = Path(__file__).parent.parent / "fixtures" / "default_profile.json"


# ---------------------------------------------------------------------
# Harness — same shape as test_trade_mgmt_suite, scoped to this module
# so neither fixture leaks into the other's testcontainer/app boot.
# ---------------------------------------------------------------------


@pytest.fixture(scope="module")
def keryx_test_container():
    with PostgresContainer("postgres:16", dbname="keryx_test") as pg:
        host = pg.get_container_host_ip()
        port = pg.get_exposed_port(5432)
        init_database_sync(host, port, pg.username, pg.password, pg.dbname)
        _seed_default_profile(host, port, pg.username, pg.password, pg.dbname)
        yield pg


def _seed_default_profile(host, port, user, password, database) -> None:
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
    pg = keryx_test_container
    host = pg.get_container_host_ip()
    port = pg.get_exposed_port(5432)
    db_url = f"postgresql://{pg.username}:{pg.password}@{host}:{port}/{pg.dbname}"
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
    """Per-test reset — same pattern as test_trade_mgmt_suite."""
    client, fake, main = _booted_app
    fake.reset_for_test()

    from services.price_service import get_ibkr_ingest_service

    ingest = get_ibkr_ingest_service()
    if ingest is not None:
        ingest.latest_prices.clear()
        ingest._price_buffer.clear()

    pool = main._get_db_pool()
    async with pool.acquire() as conn:
        await conn.execute("TRUNCATE keryx_trades CASCADE")
        await conn.execute("TRUNCATE ibkr_orders CASCADE")
        await conn.execute("TRUNCATE prices")
    yield client, fake, main


# ---------------------------------------------------------------------
# Helpers — minimal local copies; we deliberately avoid importing from
# test_trade_mgmt_suite to keep this file decoupled from that file's
# in-progress edits.
# ---------------------------------------------------------------------


async def _seed_price(client: httpx.AsyncClient, ticker: str, price: float) -> None:
    r = await client.post("/admin/fake/push_price", json={"ticker": ticker, "price": price})
    assert r.status_code == 200, r.text
    for _ in range(60):
        pr = await client.get(f"/trades/price/{ticker}")
        if pr.status_code == 200 and pr.json().get("price") == price:
            return
        await asyncio.sleep(0.25)
    raise AssertionError(f"price_cache never reflected {ticker}={price}")


async def _open_short_market_trade(
    client: httpx.AsyncClient,
    *,
    ticker: str = "MNQ",
    price: float = 29765.00,
    quantity: int = 2,
    stop: float = 29900.00,
) -> httpx.Response:
    """Short MKT entry — the FVGREV-bearish-alert shape from the prod incident."""
    return await client.post(
        "/trades/manual",
        json={
            "ticker": ticker,
            "direction": "short",
            "price": price,
            "quantity": quantity,
            "order_type": "market",
            "price_stop_loss": stop,
            "targets": [
                {"points": 75, "quantity": 1},
                {"points": 1500, "quantity": 1},  # placeholder TP — mirrors prod
            ],
        },
    )


async def _trade_status(main: Any, trade_id: str) -> str | None:
    pool = main._get_db_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow("SELECT status FROM keryx_trades WHERE id = $1", UUID(trade_id))
    return row["status"] if row else None


async def _count(pool: Any, sql: str, *params: Any) -> int:
    async with pool.acquire() as conn:
        return int(await conn.fetchval(sql, *params))


async def _poll(
    fn: Callable[[], Any], predicate: Callable[[Any], bool], *, timeout: float = 5.0
) -> Any:
    deadline = time.monotonic() + timeout
    last = await fn()
    while not predicate(last) and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
        last = await fn()
    return last


# ---------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------


class TestPendingTradeDeletionRace:
    """Regression tests for the 2026-05-26 orphan-trade incident.

    Before the fix, ``trigger_pending_orders`` would delete a freshly-
    placed pending MKT-entry trade mid-``submit_bracket`` because:
      (a) its ``limit_price`` fallback to ``entry_price`` tautologically
          satisfied the price-hit condition, and
      (b) its only guard, ``trade_has_brackets``, returned False during
          the bind window.

    The fix lives in ``TradeService.trigger_pending_orders``: skip the
    pending trade entirely when ``limit_price`` is NULL (i.e., MKT
    entry — there is no broker LMT to be hit). That removes both the
    tautology and the reliance on the racy bracket-existence guard.

    These tests now assert the fixed behavior; they should stay green.
    The race-window false-negative in ``trade_has_brackets`` (test 3
    below) is left as a documented internal quirk — the deletion path
    no longer reaches it, so it's no longer load-bearing.
    """

    async def test_baseline_happy_path_pending_trade_not_deleted_when_brackets_bound(self, app):
        """Sanity baseline — without any patches, a freshly-opened MKT
        trade is in 'pending' with ``ibkr_order_id`` bound on its entry
        leg, so ``trade_has_brackets`` returns True and
        ``trigger_pending_orders`` correctly SKIPS it.

        This is the path the code is supposed to take. If this test
        ever fails on its own (no patches), the bug has gotten worse —
        the race is firing without even needing to be widened.
        """
        client, fake, main = app
        await _seed_price(client, "MNQ", 29765.00)
        fake.reset_call_counts()

        r = await _open_short_market_trade(client, price=29765.00, quantity=2)
        assert r.status_code in (200, 201), r.text
        trade_id = r.json()["trade_id"]

        # The trade is 'pending' until we drive FakeIB to fill the entry
        # parents. We deliberately do NOT fill — we want to test the
        # in-flight pending window itself.
        assert await _trade_status(main, trade_id) == "pending"

        # Real bind ran → entry leg has ibkr_order_id populated.
        pool = main._get_db_pool()
        bound_entries = await _count(
            pool,
            "SELECT COUNT(*) FROM keryx_orders WHERE trade_id = $1 "
            "AND order_role = 'entry' AND ibkr_order_id IS NOT NULL",
            UUID(trade_id),
        )
        assert bound_entries == 2, "expected 2 bound entry legs (one per bracket)"

        engine = main._get_trading_engine()
        await engine.trigger_pending_orders("MNQ", current_price=29765.00)

        # Trade row must still exist after trigger_pending_orders runs.
        assert await _trade_status(main, trade_id) == "pending"

    async def test_pending_mkt_trade_preserved_during_bind_window(self, app, monkeypatch):
        """Regression — the 2026-05-26 orphan-trade incident.

        Freezes ``bind_ibkr_order_id`` to a no-op so the race window
        between ``keryx_orders`` INSERT and the IBKR-orderId bind stays
        open indefinitely. Then synchronously invokes
        ``trigger_pending_orders`` — exactly what a price tick from
        ``PriceUpdatedSubscriber`` does in prod.

        Pre-fix this deleted the trade row and orphaned the IBKR
        brackets. Post-fix the trade row survives because
        ``trigger_pending_orders`` skips entries with NULL
        ``limit_price`` (no broker LMT to compare against — MKT entries
        are promoted by ``on_entry_fill``, not by this loop).
        """
        client, fake, main = app

        # --- Freeze the race window ---
        # bind_ibkr_order_id is the UPDATE that closes the window.
        # No-op it so the post-INSERT, pre-bind state is observable.
        import repositories.keryx_orders as keryx_orders_module

        async def _no_op_bind(self, leg_id: UUID, ibkr_order_id: int) -> bool:
            return False

        monkeypatch.setattr(
            keryx_orders_module.KeryxOrdersRepository,
            "bind_ibkr_order_id",
            _no_op_bind,
        )

        await _seed_price(client, "MNQ", 29765.00)
        fake.reset_call_counts()

        # Open the MKT short — submit_bracket inserts keryx_orders,
        # calls FakeIB (orderIds assigned), but the bind no-ops, so
        # keryx_orders stays unbound. The trade row exists at 'pending'.
        r = await _open_short_market_trade(client, price=29765.00, quantity=2)
        assert r.status_code in (200, 201), r.text
        trade_id = r.json()["trade_id"]

        assert await _trade_status(main, trade_id) == "pending"

        pool = main._get_db_pool()
        unbound = await _count(
            pool,
            "SELECT COUNT(*) FROM keryx_orders WHERE trade_id = $1 AND ibkr_order_id IS NULL",
            UUID(trade_id),
        )
        assert unbound == 6, f"expected 6 unbound keryx_orders, got {unbound}"

        # --- The price tick that fired the bug in prod ---
        engine = main._get_trading_engine()
        await engine.trigger_pending_orders("MNQ", current_price=29765.00)

        # === FIXED BEHAVIOR =============================================
        # Trade row survives. The MKT entry's NULL limit_price causes
        # trigger_pending_orders to `continue` without considering
        # deletion. ``on_entry_fill`` will promote 'pending' → 'open'
        # when IBKR fills the entry parent — that's the only legitimate
        # state transition out of 'pending' for a MKT entry.
        status_after = await _trade_status(main, trade_id)
        assert status_after == "pending", (
            f"Regression: trigger_pending_orders deleted (or otherwise "
            f"mutated) a MKT-entry pending trade during the bind window. "
            f"Expected 'pending', got {status_after!r}. The fix is in "
            f"TradeService.trigger_pending_orders — see the 2026-05-26 "
            f"orphan-trade incident notes there."
        )

        # CASCADE never fired — keryx_orders + keryx_brackets stay put.
        async with pool.acquire() as conn:
            ko_remaining = await conn.fetchval(
                "SELECT COUNT(*) FROM keryx_orders WHERE trade_id = $1",
                UUID(trade_id),
            )
            kb_remaining = await conn.fetchval(
                "SELECT COUNT(*) FROM keryx_brackets WHERE trade_id = $1",
                UUID(trade_id),
            )
        assert ko_remaining == 6, (
            f"Regression: keryx_orders for this trade were CASCADE-deleted. "
            f"Expected 6, got {ko_remaining}."
        )
        assert kb_remaining == 2, (
            f"Regression: keryx_brackets for this trade were CASCADE-deleted. "
            f"Expected 2, got {kb_remaining}."
        )

    async def test_trade_has_brackets_false_when_entry_leg_unbound(self, app, monkeypatch):
        """Documents a related (but no longer load-bearing) quirk.

        ``trade_has_brackets`` returns False during the bind window
        because its predicate gates on ``ko.ibkr_order_id IS NOT NULL``.
        Before the trigger_pending_orders fix, this false-negative was
        the only thing standing between a freshly-placed pending trade
        and ``delete_pending_trade``. After the fix the deletion path
        no longer asks this question for MKT entries (NULL limit_price
        skips the loop body entirely), so this quirk is harmless.

        Test left in place to:
          1. Document the existing semantic of ``trade_has_brackets``
             (= "any bracket bound at IBKR?" not "any bracket placed?").
          2. Flag regressions if any future caller assumes the broader
             "intent declared" reading.

        If you ever want ``trade_has_brackets`` to also catch the
        race-window, audit the other callers in
        ``routers/trading.py`` / ``dynamic_level_subscriber.py`` —
        they're using the "bound at IBKR" reading to gate modify /
        close paths that need the orderId.
        """
        client, fake, main = app

        import repositories.keryx_orders as keryx_orders_module

        async def _no_op_bind(self, leg_id: UUID, ibkr_order_id: int) -> bool:
            # Pretend the UPDATE matched zero rows — the visible effect
            # of the live race is that the bind hadn't taken effect yet.
            return False

        monkeypatch.setattr(
            keryx_orders_module.KeryxOrdersRepository,
            "bind_ibkr_order_id",
            _no_op_bind,
        )

        await _seed_price(client, "MNQ", 29765.00)
        r = await _open_short_market_trade(client, price=29765.00, quantity=2)
        assert r.status_code in (200, 201), r.text
        trade_id = r.json()["trade_id"]

        # Brackets exist in keryx_brackets and keryx_orders, but with
        # NULL ibkr_order_id.
        pool = main._get_db_pool()
        async with pool.acquire() as conn:
            brackets = await conn.fetchval(
                "SELECT COUNT(*) FROM keryx_brackets WHERE trade_id = $1",
                UUID(trade_id),
            )
            unbound_entries = await conn.fetchval(
                "SELECT COUNT(*) FROM keryx_orders WHERE trade_id = $1 "
                "AND order_role = 'entry' AND ibkr_order_id IS NULL",
                UUID(trade_id),
            )
        assert brackets == 2
        assert unbound_entries == 2

        # The predicate the bug rides on.
        from main import _get_db_pool
        from repositories.trades import TradeRepository

        repo = TradeRepository(_get_db_pool())
        has_brackets = await repo.trade_has_brackets(UUID(trade_id))

        # === PINNED BROKEN BEHAVIOR =====================================
        # trade_has_brackets gates on ``ibkr_order_id IS NOT NULL``, so
        # the race window reports "no brackets" even with 2 live ones
        # at IBKR.
        assert has_brackets is False, (
            "PIN: trade_has_brackets returns False during the bind window. "
            "After the fix, expect True (bracket existence should be "
            "detectable without requiring the ibkr_order_id bind to have "
            "completed)."
        )
