"""Fixtures for TWS integration tests.

These tests need a running TWS paper-account instance on 127.0.0.1:7497 plus
the production migration set (testcontainers postgres). They never run in CI
and are skipped unless `pytest --tws` is passed.

Pattern:
  - `--tws` pytest flag opts the suite in.
  - `tws_ib_client` connects to TWS once per session (slow handshake) and
    yields a fully wired IBKRClient + IBKRExecutionService + BracketController
    matching the production wiring in main.py.
  - `tws_clean` flattens any residual MES/MNQ position and cancels every open
    order both before AND after each test, so a crashed test cannot poison
    the next one.
  - DB fixtures (`db_pool`, `tws_repos`) come from a session-scoped
    testcontainer with the full migration set applied.
"""

from __future__ import annotations

import asyncio
import socket
from typing import AsyncIterator

import asyncpg
import pytest
from testcontainers.postgres import PostgresContainer

# Reuse the schema-loading helpers from the unit conftest. They walk
# db/init.sql + db/migrations/ and apply them in order — same path
# production uses.
from tests.unit.conftest import (
    init_database_sync,
)


TWS_HOST = "127.0.0.1"
TWS_PAPER_PORT = 7497
TWS_CLIENT_ID = 911  # Avoid colliding with prod (1) and the probe script (rare).
TWS_TICKERS_TO_FLATTEN = ("MES", "MNQ")


# =============================================================================
# Opt-in: --tws flag
# =============================================================================


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--tws",
        action="store_true",
        default=False,
        help=(
            "Enable TWS integration tests (require localhost:7497 paper account). "
            "Tests are skipped without this flag."
        ),
    )


def pytest_configure(config: pytest.Config) -> None:
    """When --tws is in play, force -s (capture=no) so live broker logs stream.

    These tests are operator-driven, not CI: you want to watch the bracket
    lifecycle progress in real time. Capturing output hides the connect /
    fill / OCA-placement log lines until the test ends — which defeats the
    point of running against real TWS.
    """
    if config.getoption("--tws"):
        config.option.capture = "no"


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Skip tests/tws/* unless --tws is passed, and apply a baseline flaky retry.

    Baseline retry policy: IBKR paper is intermittently noisy during high-vol
    or overnight thin-liquidity sessions (modify drops, validation rejections,
    portfolio-cache stalls, parent-MKT queue lag). One retry catches that
    without trivializing real regressions. Tests that need a stronger policy
    (e.g., 30s natural-downtick reruns) keep their explicit `@pytest.mark.flaky`
    decorator — pytest-rerunfailures honors the closest marker, so test-level
    decoration wins over this default.
    """
    if config.getoption("--tws"):
        for item in items:
            if "tests/tws/" in str(item.fspath) and item.get_closest_marker("flaky") is None:
                item.add_marker(pytest.mark.flaky(reruns=1, reruns_delay=10))
        return
    skip_marker = pytest.mark.skip(reason="TWS integration tests require --tws flag")
    for item in items:
        if "tests/tws/" in str(item.fspath):
            item.add_marker(skip_marker)


# =============================================================================
# DB: session-scoped testcontainer (separate from unit-test container)
# =============================================================================


@pytest.fixture(scope="session")
def tws_postgres_container():
    """Spin up a postgres for the TWS test session.

    Separate from the unit-test container so cleanup semantics don't tangle —
    TWS tests use a pool (no transaction rollback), unit tests use connections
    in transactions.
    """
    with PostgresContainer("postgres:16") as postgres:
        host = postgres.get_container_host_ip()
        port = postgres.get_exposed_port(5432)
        init_database_sync(host, port, postgres.username, postgres.password, postgres.dbname)
        yield postgres


@pytest.fixture
async def db_pool(tws_postgres_container) -> AsyncIterator[asyncpg.Pool]:
    """asyncpg.Pool against the TWS testcontainer. Tests must clean up own data."""
    host = tws_postgres_container.get_container_host_ip()
    port = tws_postgres_container.get_exposed_port(5432)
    pool = await asyncpg.create_pool(
        host=host,
        port=int(port),
        user=tws_postgres_container.username,
        password=tws_postgres_container.password,
        database=tws_postgres_container.dbname,
        min_size=1,
        max_size=4,
    )
    try:
        yield pool
    finally:
        await pool.close()


# =============================================================================
# TWS: connection precheck + wired client
# =============================================================================


def _tws_reachable(host: str, port: int, timeout: float = 1.0) -> bool:
    """TCP-connect to TWS to decide whether to run or skip. No IB handshake."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


@pytest.fixture(scope="session")
def tws_available() -> bool:
    """Resolved once per session. Tests skip cleanly if TWS isn't up."""
    return _tws_reachable(TWS_HOST, TWS_PAPER_PORT)


class TwsHarness:
    """Production-shape wiring of IBKRClient + IBKRExecutionService + BracketController.

    Tests use this to drive the real code paths. Holds references so tests
    can poke individual pieces (e.g., bracket.request_modify).
    """

    def __init__(self, ibkr, exec_service, bracket, repos, trade_repo, db_pool, trade_service=None):
        self.ibkr = ibkr
        self.exec_service = exec_service
        self.bracket = bracket
        self.repos = repos
        self.trade_repo = trade_repo
        self.db_pool = db_pool
        # Optional — tests that exercise the full Keryx fill-handling lifecycle
        # (handle_sl_fill / handle_tp_fill / finalize_close) wire a TradeService.
        # Tests that only exercise raw IBKR primitives leave it None.
        self.trade_service = trade_service


@pytest.fixture
async def tws_harness(tws_available, db_pool: asyncpg.Pool) -> AsyncIterator[TwsHarness]:
    """Wire IBKRClient → IBKRExecutionService → BracketController against TWS.

    Mirrors main.py's startup wiring: fill callback registered on IBKRClient,
    finalize/tp/entry-fill callbacks chained onto IBKRExecutionService.
    """
    if not tws_available:
        pytest.skip(
            f"TWS not reachable at {TWS_HOST}:{TWS_PAPER_PORT} — "
            "start TWS paper account and enable API on this port"
        )

    # Defer imports so collection doesn't fail when ib_async/etc. aren't ready.
    import brokers.ibkr.client as ibkr_client_mod
    from brokers.ibkr.client import IBKRClient
    from repositories import Repositories
    from repositories.trades import TradeRepository
    from schemas.system_config import SystemConfig
    from services.ibkr_execution_service import IBKRExecutionService
    from services.trading.bracket_controller import BracketController
    from services.trading.trade_logger import TradeLogger
    from services.trading.trade_service import TradeService

    # Restrict market-data subscriptions to MNQ only — the platform's sole
    # active ticker. Subscribing to MES/SPX wastes IBKR data slots and adds
    # noise to test logs. Saved/restored so other tests in the same session
    # see the original map.
    original_contract_map = ibkr_client_mod._CONTRACT_MAP
    mnq_only = {k: v for k, v in original_contract_map.items() if k == "MNQ"}
    if not mnq_only:
        pytest.skip("MNQ not present in _CONTRACT_MAP — broker module changed; update test")
    ibkr_client_mod._CONTRACT_MAP = mnq_only

    ibkr = IBKRClient(host=TWS_HOST, port=TWS_PAPER_PORT, client_id=TWS_CLIENT_ID)
    await ibkr.connect()

    repos = Repositories(db_pool)
    trade_repo = TradeRepository(db_pool)
    logger = TradeLogger(repos)
    bracket = BracketController(
        ibkr,
        trade_repo,
        logger,
        exec_repo=repos.trade_executions_ibkr,
        keryx_orders_repo=repos.trade_orders_keryx,
    )

    exec_service = IBKRExecutionService(db_pool)
    ibkr.set_fill_callback(exec_service.on_fill)
    ibkr.set_commission_callback(exec_service.on_commission)
    ibkr.set_order_event_callback(exec_service.on_order_event)
    exec_service.set_entry_fill_callback(bracket.on_entry_fill)

    # TradeService provides the per-bracket fill handlers (handle_tp_fill,
    # handle_sl_fill) and the finalize_close path. Wiring them here means TWS
    # tests exercise the SAME callback contract main.py uses in production.
    # Without these wired, a bracket SL fill at IBKR would silently log an
    # error in IBKRExecutionService (refusal-to-fall-back guard) and Keryx
    # state would never update — the test would catch that as a missing CAS,
    # but better to fail in a way that mirrors prod misconfiguration.
    trade_service = TradeService(db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")
    trade_service.bracket = bracket
    exec_service.set_finalize_callback(trade_service.finalize_close)
    exec_service.set_tp_fill_callback(trade_service.handle_tp_fill)
    exec_service.set_sl_fill_callback(trade_service.handle_sl_fill)
    exec_service.set_manual_close_fill_callback(trade_service.handle_manual_close_fill)

    harness = TwsHarness(
        ibkr=ibkr,
        exec_service=exec_service,
        bracket=bracket,
        repos=repos,
        trade_repo=trade_repo,
        db_pool=db_pool,
        trade_service=trade_service,
    )

    try:
        yield harness
    finally:
        try:
            await ibkr.disconnect()
        except Exception:  # noqa: BLE001 - best-effort teardown
            pass
        # Restore _CONTRACT_MAP so other consumers in the same process see prod shape.
        ibkr_client_mod._CONTRACT_MAP = original_contract_map


# =============================================================================
# Cleanup: flatten any residual position + cancel any open orders
# =============================================================================


def _format_contract(c) -> str:
    """One-line dump of a contract for diagnostics."""
    return (
        f"sym={c.symbol} secType={getattr(c, 'secType', '')} "
        f"exchange={getattr(c, 'exchange', '')!r} "
        f"lastTrade={getattr(c, 'lastTradeDateOrContractMonth', '')!r} "
        f"conId={getattr(c, 'conId', 0)}"
    )


def _format_trade_brief(trade) -> str:
    """Status + last log entries from a Trade — used to surface why an order didn't fill."""
    status = trade.orderStatus.status
    log_lines = []
    for entry in (list(getattr(trade, "log", []) or []))[-3:]:
        msg = (getattr(entry, "message", "") or "").strip()
        code = getattr(entry, "errorCode", None)
        prefix = f"  [{entry.status}]"
        if code:
            prefix += f" code={code}"
        log_lines.append(f"{prefix} {msg}")
    log_block = "\n".join(log_lines) if log_lines else "  (no log)"
    return f"orderId={trade.order.orderId} status={status}\n{log_block}"


async def _flatten_and_cancel(ibkr, label: str = "") -> None:
    """Cancel all open orders and flatten MES/MNQ positions.

    ib_async's ``Position.contract`` typically has ``exchange=""`` (IB's
    position response omits exchange). Posting a market order against that
    raw contract silently fails to route — the order sits in PendingSubmit
    and never fills, looking exactly like "broker is slow." So we route
    flatten orders through the **same qualified contracts** the live
    IBKRClient uses (``_qualified_contracts``). For tickers not in that
    map, fall back to ``qualifyContractsAsync`` on the position's contract.

    Polls until the position drops to 0 (30s timeout). Surfaces each
    flatten order's IBKR-side log on timeout so a future stuck residual
    tells us *why* (rejection reason / errorCode), not just "still 16."
    """
    from ib_async import MarketOrder

    ib = ibkr._ib  # underlying ib_async.IB
    prefix = f"[tws_clean {label}]" if label else "[tws_clean]"

    await ib.reqAllOpenOrdersAsync()
    await ib.reqPositionsAsync()

    cancelled_count = 0
    for trade in list(ib.openTrades()):
        if trade.orderStatus.status not in ("Cancelled", "Filled", "Inactive", "ApiCancelled"):
            try:
                ib.cancelOrder(trade.order)
                cancelled_count += 1
            except Exception as e:  # noqa: BLE001
                print(f"{prefix} cancel failed for orderId={trade.order.orderId}: {e}")
    if cancelled_count:
        print(f"{prefix} cancelled {cancelled_count} working orders")
        await asyncio.sleep(1.0)

    await ib.reqPositionsAsync()

    flatten_orders: list = []
    for pos in ib.positions():
        sym = pos.contract.symbol
        if sym not in TWS_TICKERS_TO_FLATTEN:
            continue
        net = int(pos.position)
        if net == 0:
            continue

        # Resolve a fully-routable contract. Prefer the IBKRClient's
        # qualified contract (same one used in production); else qualify
        # the position's contract on the fly. ib_async positions return
        # contracts with exchange='' which IB silently ignores.
        contract = ibkr._qualified_contracts.get(sym)
        if contract is None:
            qualified = await ib.qualifyContractsAsync(pos.contract)
            contract = qualified[0] if qualified else pos.contract

        action = "SELL" if net > 0 else "BUY"
        qty = abs(net)
        print(f"{prefix} flattening {sym} net={net} via {action} {qty} MKT")
        print(f"{prefix}   contract: {_format_contract(contract)}")
        try:
            mkt = ib.placeOrder(contract, MarketOrder(action, qty))
            flatten_orders.append((sym, mkt))
        except Exception as e:  # noqa: BLE001
            print(f"{prefix} flatten failed for {sym}: {e}")

    if not flatten_orders:
        return

    # 30s timeout: paper account fills MNQ MKT in <1s during RTH but can
    # be slower for large quantities or off-hours. The previous 10s was
    # too tight for the 16-contract residual case.
    deadline = asyncio.get_event_loop().time() + 30.0
    while asyncio.get_event_loop().time() < deadline:
        await ib.reqPositionsAsync()
        residual = {
            pos.contract.symbol: int(pos.position)
            for pos in ib.positions()
            if pos.contract.symbol in TWS_TICKERS_TO_FLATTEN and int(pos.position) != 0
        }
        if not residual:
            print(f"{prefix} flattened — all targets at 0")
            return
        await asyncio.sleep(0.25)

    final_residual = {
        pos.contract.symbol: int(pos.position)
        for pos in ib.positions()
        if pos.contract.symbol in TWS_TICKERS_TO_FLATTEN and int(pos.position) != 0
    }
    # Dump each flatten order's status + last log entries — this is what
    # tells us *why* IBKR didn't fill (bad contract, no buying power,
    # rejected, or just lagging).
    order_diag = "\n".join(
        f"{prefix}   {sym} flatten: {_format_trade_brief(trade)}" for sym, trade in flatten_orders
    )
    raise RuntimeError(
        f"{prefix} timeout flattening positions; residual={final_residual}.\n"
        f"Flatten-order diagnostics:\n{order_diag}\n"
        f"If the contracts above show empty exchange or unexpected month, the position\n"
        f"is on a contract Keryx doesn't know about — flatten manually in TWS UI."
    )


@pytest.fixture
async def tws_clean(tws_harness: TwsHarness) -> AsyncIterator[None]:
    """Flatten + cancel before AND after each test.

    Use as a fixture dependency on every test — the post-clean is what makes
    a crashed test recoverable without a manual TWS sweep. The pre-clean
    is what makes today's test robust against residue from yesterday's test.
    """
    await _flatten_and_cancel(tws_harness.ibkr, label="pre")
    try:
        yield
    finally:
        await _flatten_and_cancel(tws_harness.ibkr, label="post")
