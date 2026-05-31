"""HTFMR end-to-end integration: alert → setup → tag → trigger → IBKR bracket.

Boots the real FastAPI app against a postgres testcontainer with
``KERYX_FAKE_BROKER=1`` so the IBKR seam is the in-process FakeIB. Every
component above that (event bus, alert handler, trade alert service,
HTFMR setup subscriber, trigger monitor, TradeOpeningSubscriber,
TradeService, BracketController) is production code.

The state machine normally consumes live 5s ticks aggregated to 1m bars.
Driving that through wall-clock time would take minutes per test, so each
case fabricates `PriceUpdatedEvent`s with controlled timestamps and
publishes them on the same bus the live ticks would. This mirrors the
behavior of the live monitor exactly — `OneMinuteBarAggregator` is
deterministic over a tick stream.

Cases covered:
  - LRCTAG alert → setup → tag bar → trigger bar → IBKR bracket placement.
  - Same-direction FVGREV in the trailing 2h → setup dropped, NO trade.
  - Recent same-direction HTFMR trade → trigger fires but dedup blocks it.
  - 24h expiry without trigger → setup dropped, NO trade.

The HTFMR settings are injected by patching the active profile snapshot
in place before the alert flows. The default fixture profile does not
enable HTFMR.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

import httpx
import psycopg2
import pytest
import pytest_asyncio
from testcontainers.postgres import PostgresContainer

from tests.unit.conftest import init_database_sync

pytestmark = pytest.mark.asyncio(loop_scope="module")

_DEFAULT_PROFILE_FIXTURE = Path(__file__).parent.parent / "fixtures" / "default_profile.json"


def _profile_with_htfmr_enabled() -> dict[str, Any]:
    """Load the default profile snapshot and switch on HTFMR + sources."""
    data = json.loads(_DEFAULT_PROFILE_FIXTURE.read_text())
    data["htfmr"] = {
        "enabled": True,
        "sources": {
            "lrctag": {
                "enabled": True,
                "sides": ["upper", "lower"],
                "require_slope_with_trend": False,
                "tp1_pts": 120.0,
                "tp2_pts": 240.0,
                "sl_pad_pts": 60.0,
            },
            "htfpvtswp": {
                "enabled": True,
                "sides": ["upper", "lower"],
                "require_slope_with_trend": False,
                "tp1_pts": 150.0,
                "tp2_pts": 300.0,
                "sl_pad_pts": 40.0,
            },
        },
        "zone": {"width_pts": 50.0, "near_offset_pts": 5.0},
        "window_hr": 24.0,
        "fvg_overlap_lookback_hr": 2.0,
        "source_dedup_window_min": 180.0,
    }
    assert isinstance(data, dict)
    return data


@pytest.fixture(scope="module")
def keryx_test_container():
    with PostgresContainer("postgres:16", dbname="keryx_test") as pg:
        host = pg.get_container_host_ip()
        port = pg.get_exposed_port(5432)
        init_database_sync(host, port, pg.username, pg.password, pg.dbname)
        # Seed an HTFMR-enabled DEFAULT profile.
        settings = json.dumps(_profile_with_htfmr_enabled())
        conn = psycopg2.connect(
            host=host, port=port, user=pg.username, password=pg.password, database=pg.dbname
        )
        conn.autocommit = True
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO trading_profiles (name, settings, is_active, is_system, description)
                    VALUES ('DEFAULT', %s, true, true, 'HTFMR e2e test snapshot')
                    ON CONFLICT (name) DO UPDATE
                        SET settings = EXCLUDED.settings, is_active = true
                    """,
                    (settings,),
                )
        finally:
            conn.close()
        yield pg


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
    """Per-test wrapper: wipe trade tables + reset FakeIB + clear HTFMR setups."""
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
        await conn.execute("TRUNCATE trade_alerts CASCADE")
        await conn.execute("TRUNCATE prices")

    # Clear any pending HTFMR setups from a prior test.
    monitor = getattr(main.app.state, "htfmr_monitor", None)
    if monitor is not None:
        monitor._setups_by_ticker.clear()  # noqa: SLF001
        monitor._aggregator._current.clear()  # noqa: SLF001

    yield client, fake, main


# ---------------------------------------------------------------------
# Helpers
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


async def _post_alert(
    client: httpx.AsyncClient,
    *,
    source: str,
    ticker: str,
    direction: str,
    price: float,
    side: str,
    slope_dir: str | None = None,
) -> httpx.Response:
    """POST a TV-style alert into the webhook router."""
    if source == "LRCTAG":
        msg = f"LRCTAG|{ticker}1!|{direction}|{price:.2f}|{side}|1.5|60|trend|{slope_dir or 'bull'}"
    elif source == "HTFPVTSWP":
        msg = f"HTFPVTSWP|tvid-test|{ticker}1!|{direction}|{price:.2f}|1h"
    else:
        raise ValueError(f"unsupported origin source {source!r}")
    return await client.post("/webhook/alert", json={"message": msg})


async def _emit_bar(
    main: Any, *, ticker: str, ts: datetime, ohlc: tuple[float, float, float, float]
) -> None:
    """Emit a synthesized 1m bar to the HTFMR monitor.

    The aggregator only emits a closed bar when a tick crosses into the
    next minute. To get exactly one closed bar with the requested OHLC:

      1. Reset the aggregator's per-ticker in-progress bar so this call's
         "open" tick truly opens a fresh bar (no spillover open/close
         from a prior _emit_bar call).
      2. Publish 4 ticks inside the target minute (open, high, low, close).
      3. Publish one extra tick in the next minute. That tick crosses the
         boundary and forces the just-described bar to close and run
         through the state machine.

    The "spillover" tick seeds a fresh in-progress bar that the next
    _emit_bar call resets, so callers don't have to think about it.
    """
    from events import PriceUpdatedEvent, get_event_bus

    monitor = main.app.state.htfmr_monitor
    # 1. Wipe the ticker's in-progress bar so OHLC is exactly what we pass.
    monitor._aggregator._current.pop(ticker, None)  # noqa: SLF001

    bus = get_event_bus()
    open_p, high_p, low_p, close_p = ohlc
    samples = [
        (ts + timedelta(seconds=5), open_p),
        (ts + timedelta(seconds=20), high_p),
        (ts + timedelta(seconds=40), low_p),
        (ts + timedelta(seconds=55), close_p),
        # Boundary-crossing tick triggers emission of the bar above.
        (ts + timedelta(minutes=1, seconds=2), close_p),
    ]
    for tick_ts, price in samples:
        await bus.publish(
            "PriceUpdatedEvent",
            PriceUpdatedEvent(
                ticker=ticker,
                price=float(price),
                timestamp=tick_ts.astimezone(timezone.utc),
            ),
        )


async def _poll(
    fn: Callable[[], Any], predicate: Callable[[Any], bool], *, timeout: float = 10.0
) -> Any:
    deadline = time.monotonic() + timeout
    last = await fn()
    while not predicate(last) and time.monotonic() < deadline:
        await asyncio.sleep(0.1)
        last = await fn()
    return last


async def _open_trade_count(main: Any, source: str) -> int:
    """Count trades whose originating alert had `source = <source>`. The
    `source` is looked up via JOIN through qualification → alert, since
    `keryx_trades` has no `source` column."""
    pool = main._get_db_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT COUNT(*) AS n
            FROM keryx_trades t
            JOIN trade_alert_qualifications q ON q.id = t.trade_alert_qualification_id
            JOIN trade_alerts a ON a.id = q.trade_alert_id
            WHERE a.source = $1
            """,
            source,
        )
    return int(row["n"]) if row else 0


async def _trade_alert_count(main: Any, source: str) -> int:
    pool = main._get_db_pool()
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT COUNT(*) AS n FROM trade_alerts WHERE source = $1",
            source,
        )
    return int(row["n"]) if row else 0


def _ts_today(*, hour: int, minute: int = 0) -> datetime:
    """A UTC timestamp shifted to today so the bar aggregator's PT minute
    bucketing has sensible values."""
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    return now.replace(hour=hour, minute=minute)


# ---------------------------------------------------------------------
# Cases
# ---------------------------------------------------------------------


class TestHTFMRBrackets:
    async def test_lrctag_tag_then_trigger_opens_bracket(self, app):
        """LRCTAG bearish → tag bar (wicks far edge) → trigger bar (closes
        below near edge) → IBKR bracket placement (6 placeOrder calls)."""
        client, fake, main = app
        ticker = "MNQ"
        alert_price = 30000.0
        # Seed the price source so TradeService.entry can resolve.
        await _seed_price(client, ticker, 29990.0)
        fake.reset_call_counts()

        # 1. Fire the LRCTAG alert.
        r = await _post_alert(
            client,
            source="LRCTAG",
            ticker=ticker,
            direction="bearish",
            price=alert_price,
            side="upper",
            slope_dir="bull",
        )
        assert r.status_code in (200, 201), r.text

        # 2. The monitor should now hold one setup.
        monitor = main.app.state.htfmr_monitor

        # Setup registration runs on the event-bus path; give it a tick.
        async def _setup_count() -> int:
            return len(monitor.active_setups(ticker))

        await _poll(_setup_count, lambda n: n >= 1, timeout=5.0)
        assert len(monitor.active_setups(ticker)) == 1

        # 3. Tag bar: wick UP through far_edge (30045).
        tag_ts = _ts_today(hour=14, minute=2)
        await _emit_bar(main, ticker=ticker, ts=tag_ts, ohlc=(30030.0, 30050.0, 30025.0, 30040.0))

        # 4. Trigger bar: close BELOW near_edge (29995).
        trig_ts = tag_ts + timedelta(minutes=1)
        await _emit_bar(main, ticker=ticker, ts=trig_ts, ohlc=(30000.0, 30005.0, 29985.0, 29990.0))

        # 5. The trade row that opens carries source='LRCTAG' (HTFMR is the
        #    mechanism, not a source). metadata.htfmr holds the geometry.
        await _poll(lambda: _open_trade_count(main, "LRCTAG"), lambda n: n >= 1, timeout=15.0)
        assert await _open_trade_count(main, "LRCTAG") == 1
        # No second alert row was synthesized for HTFMR.
        assert await _trade_alert_count(main, "HTFMR") == 0

        # 6. FakeIB should have received 6 placeOrder calls (2 native brackets × 3 legs).
        assert fake.calls["place"] == 6, fake.calls

    async def test_fvg_overlap_drops_setup(self, app):
        """A same-direction FVGREV alert inside the 2h window blocks setup
        registration. NO HTFMR setup, NO HTFMR trade, ZERO broker calls."""
        client, fake, main = app
        ticker = "MNQ"
        await _seed_price(client, ticker, 29990.0)
        # Insert an FVGREV bearish alert 30min before the LRCTAG fires.
        pool = main._get_db_pool()
        async with pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO trade_alerts (created_at, ticker, source, bias, price, tv_alert_message, icons)
                VALUES (NOW() - INTERVAL '30 minutes', $1, 'FVGREV', 'bearish', 30010, 'FVGREV|test', '⚡')
                """,
                ticker,
            )

        fake.reset_call_counts()
        r = await _post_alert(
            client,
            source="LRCTAG",
            ticker=ticker,
            direction="bearish",
            price=30000.0,
            side="upper",
            slope_dir="bull",
        )
        assert r.status_code in (200, 201), r.text

        # Give the subscriber a tick to run.
        await asyncio.sleep(0.5)

        monitor = main.app.state.htfmr_monitor
        assert len(monitor.active_setups(ticker)) == 0
        # No HTFMR-derived trade.
        assert await _open_trade_count(main, "LRCTAG") == 0
        # No broker calls.
        assert fake.total_broker_calls == 0, fake.calls

    async def test_source_dedup_blocks_trigger(self, app):
        """A same-direction LRCTAG or HTFPVTSWP trade opened in the last 180min
        causes the trigger to be dropped (no second trade). HTFMR dedup spans
        the origin pair."""
        client, fake, main = app
        ticker = "MNQ"
        await _seed_price(client, ticker, 29990.0)

        # Pre-insert a same-direction HTFMR-derived trade via the
        # alert → qualification → trade chain that the dedup query JOINs.
        # `keryx_trades.direction` is `long`/`short`, not bullish/bearish.
        pool = main._get_db_pool()
        async with pool.acquire() as conn:
            seed_alert_id = uuid4()
            await conn.execute(
                """
                INSERT INTO trade_alerts (id, created_at, ticker, source, bias, price, tv_alert_message)
                VALUES ($1, NOW() - INTERVAL '60 minutes', $2, 'LRCTAG', 'bearish', 30000, 'seed')
                """,
                seed_alert_id,
                ticker,
            )
            seed_qual_id = uuid4()
            await conn.execute(
                """
                INSERT INTO trade_alert_qualifications (id, trade_alert_id, qualification_details)
                VALUES ($1, $2, '{"action":"trade"}'::jsonb)
                """,
                seed_qual_id,
                seed_alert_id,
            )
            await conn.execute(
                """
                INSERT INTO keryx_trades (
                    id, ticker, direction, entry_price, trading_account,
                    status, initial_quantity, remaining_quantity,
                    tighter_stop_triggered, manual, opened_at,
                    trade_alert_qualification_id
                )
                VALUES ($1, $2, 'short', 30000, 'Paper', 'open', 2, 2, FALSE, FALSE,
                        NOW() - INTERVAL '60 minutes', $3)
                """,
                uuid4(),
                ticker,
                seed_qual_id,
            )

        fake.reset_call_counts()
        r = await _post_alert(
            client,
            source="LRCTAG",
            ticker=ticker,
            direction="bearish",
            price=30000.0,
            side="upper",
            slope_dir="bull",
        )
        assert r.status_code in (200, 201), r.text

        monitor = main.app.state.htfmr_monitor

        async def _setup_count() -> int:
            return len(monitor.active_setups(ticker))

        await _poll(_setup_count, lambda n: n >= 1, timeout=5.0)

        # Tag + trigger bars. Trigger should fire but dedup blocks the trade.
        tag_ts = _ts_today(hour=14, minute=2)
        await _emit_bar(main, ticker=ticker, ts=tag_ts, ohlc=(30030.0, 30050.0, 30025.0, 30040.0))
        trig_ts = tag_ts + timedelta(minutes=1)
        await _emit_bar(main, ticker=ticker, ts=trig_ts, ohlc=(30000.0, 30005.0, 29985.0, 29990.0))

        # Wait a beat — if dedup is broken we'd see a 2nd LRCTAG trade here.
        await asyncio.sleep(1.0)
        assert await _open_trade_count(main, "LRCTAG") == 1  # only the seeded one
        assert fake.total_broker_calls == 0, fake.calls

    async def test_window_expiry_drops_setup(self, app):
        """If no tag/trigger fires inside the 24h window, the setup is
        dropped on the next bar past the deadline. No trade."""
        client, fake, main = app
        ticker = "MNQ"
        await _seed_price(client, ticker, 29990.0)
        fake.reset_call_counts()

        r = await _post_alert(
            client,
            source="LRCTAG",
            ticker=ticker,
            direction="bearish",
            price=30000.0,
            side="upper",
            slope_dir="bull",
        )
        assert r.status_code in (200, 201), r.text

        monitor = main.app.state.htfmr_monitor

        async def _setup_count() -> int:
            return len(monitor.active_setups(ticker))

        await _poll(_setup_count, lambda n: n >= 1, timeout=5.0)

        # Backdate the setup's expires_at so a single fresh bar past it
        # triggers eviction inside on_price_event.
        setup = monitor.active_setups(ticker)[0]
        setup.expires_at = datetime.now(timezone.utc) - timedelta(minutes=2)

        late_ts = _ts_today(hour=14, minute=2)
        await _emit_bar(main, ticker=ticker, ts=late_ts, ohlc=(30030.0, 30050.0, 30025.0, 30040.0))

        await asyncio.sleep(0.5)
        assert len(monitor.active_setups(ticker)) == 0
        assert await _open_trade_count(main, "LRCTAG") == 0
        assert fake.total_broker_calls == 0, fake.calls
