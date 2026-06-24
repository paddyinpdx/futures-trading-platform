"""Structural invariant tests for the parallel-native-brackets close path.

These are meta-tests: they assert structural properties of the codebase
that must hold for the "no naked position" guarantee to be safe. They
fail loudly if a future refactor accidentally reintroduces one of the
patterns that caused the 2026-05-08 trade 3dc801cd incident.

Two invariants:

INV-1  No market-order callsite can bypass the position guard.
       Specifically: every place that calls IBKRClient.place_market_order
       (or BracketController.request_close, which calls it internally)
       must do so via _cancel_broker_orders_for_trade or via a path that
       runs _guard_close_against_ibkr_position first. The early-zero
       short-circuit + Keryx-side unreflected-fills check together close
       the cache-lag race window structurally.

INV-2  handle_sl_fill never sends a market order to IBKR.
       The whole point of the redesign: bracket SL fills are processed
       as bookkeeping ONLY. IBKR's native bracket has already done the
       broker-side close; any Keryx-side market order on top would risk
       over-sell. Verified via call-trace from a unit-level invocation.

INV-3..INV-6 are below, each pinning one safety property of the
_send_market_exit chokepoint. INV-6 was added after evidence that the
upstream position-direction guard in TradeService isn't on every close
path (the /trades/{id}/cancel endpoint reaches request_close directly) —
the chokepoint itself must verify IBKR's position before sending.
"""

from __future__ import annotations

import ast
import json
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest

from schemas.system_config import SystemConfig
from services.trading.trade_logger import disable_skip_mode, enable_skip_mode
from services.trading.trade_service import TradeService

REPO_ROOT = Path(__file__).resolve().parents[6]
APP_DIR = REPO_ROOT / "apps" / "api"


@pytest.fixture(autouse=True)
def _skip_trade_logs():
    enable_skip_mode()
    yield
    disable_skip_mode()


# =============================================================================
# INV-1 (AST-level): _cancel_broker_orders_for_trade is the gate
# =============================================================================


def _find_function(tree: ast.AST, name: str) -> ast.AsyncFunctionDef | ast.FunctionDef | None:
    for node in ast.walk(tree):
        if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)) and node.name == name:
            return node
    return None


def _calls(node: ast.AST, attr: str) -> list[ast.Call]:
    """Find ast.Call nodes whose function ends with .{attr}."""
    matches = []
    for child in ast.walk(node):
        if not isinstance(child, ast.Call):
            continue
        func = child.func
        if isinstance(func, ast.Attribute) and func.attr == attr:
            matches.append(child)
        elif isinstance(func, ast.Name) and func.id == attr:
            matches.append(child)
    return matches


def test_inv1_cancel_broker_orders_runs_guard_first():
    """INV-1: _cancel_broker_orders_for_trade must call
    _guard_close_against_ibkr_position before bracket.request_close, with the
    early-zero quantity short-circuit ahead of both. If a refactor moves
    request_close above the guard, this test fails loudly.
    """
    src = (APP_DIR / "services" / "trading" / "trade_service.py").read_text()
    tree = ast.parse(src)
    fn = _find_function(tree, "_cancel_broker_orders_for_trade")
    assert fn is not None, "missing _cancel_broker_orders_for_trade"

    # Walk function body in order. Capture (lineno, kind) for guard, request_close, early-return.
    events: list[tuple[int, str]] = []
    for node in ast.walk(fn):
        if isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Attribute):
                if f.attr == "_guard_close_against_ibkr_position":
                    events.append((node.lineno, "guard"))
                elif f.attr == "request_close":
                    events.append((node.lineno, "request_close"))
        if isinstance(node, ast.Return):
            # Early-zero short-circuit returns True under `if quantity <= 0`.
            # Heuristic: a Return appearing before the guard call.
            events.append((node.lineno, "return"))

    events.sort()
    # Filter to only the events of interest, ordered.
    kinds = [e[1] for e in events]
    # The guard MUST appear before request_close.
    if "guard" not in kinds or "request_close" not in kinds:
        pytest.fail(
            f"_cancel_broker_orders_for_trade body must invoke both "
            f"_guard_close_against_ibkr_position and bracket.request_close; "
            f"found events={kinds}"
        )
    guard_line = next(e[0] for e in events if e[1] == "guard")
    rc_line = next(e[0] for e in events if e[1] == "request_close")
    assert guard_line < rc_line, (
        f"INV-1 violation: bracket.request_close (line {rc_line}) must come AFTER "
        f"_guard_close_against_ibkr_position (line {guard_line}) in "
        f"_cancel_broker_orders_for_trade. Aborting after cancellation would leave "
        f"the trade open without stop/TP, and skipping the guard re-opens the "
        f"2026-05-08 oversell race."
    )


def test_inv1_position_guard_runs_unreflected_fills_check_first():
    """INV-1 (stage 1): _guard_close_against_ibkr_position must call
    find_unreflected_bracket_fills BEFORE _ibkr.get_positions. The Keryx-side
    ledger check closes the IBKR-portfolio-cache-lag race that caused the
    incident — if a future refactor swaps the order, the cache-lag race
    window reopens.
    """
    src = (APP_DIR / "services" / "trading" / "trade_service.py").read_text()
    tree = ast.parse(src)
    fn = _find_function(tree, "_guard_close_against_ibkr_position")
    assert fn is not None

    unreflected_line: int | None = None
    get_positions_line: int | None = None
    for node in ast.walk(fn):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "find_unreflected_bracket_fills" and unreflected_line is None:
                unreflected_line = node.lineno
            elif node.func.attr == "get_positions" and get_positions_line is None:
                get_positions_line = node.lineno

    assert unreflected_line is not None, (
        "Position guard must call find_unreflected_bracket_fills (Keryx-side check)."
    )
    assert get_positions_line is not None, (
        "Position guard must call _ibkr.get_positions (broker-side check)."
    )
    assert unreflected_line < get_positions_line, (
        f"INV-1 stage-1 violation: find_unreflected_bracket_fills (line "
        f"{unreflected_line}) must run BEFORE _ibkr.get_positions (line "
        f"{get_positions_line}). The Keryx-side check exists specifically to "
        f"close the IBKR-portfolio-cache-lag race; running it second defeats "
        f"the purpose."
    )


def test_inv1_check_live_orders_does_not_call_close_trade_for_sl():
    """INV-1: check_live_orders MUST NOT contain a call to self.close_trade
    in any branch reached from a stop_status='Filled' detection. The legacy
    code did exactly this and produced the 2026-05-08 oversell. The
    safety-net path now routes to handle_sl_fill instead.
    """
    src = (APP_DIR / "services" / "trading" / "trade_service.py").read_text()
    tree = ast.parse(src)
    fn = _find_function(tree, "check_live_orders")
    assert fn is not None

    # No call to self.close_trade anywhere in check_live_orders.
    close_calls = [
        n
        for n in ast.walk(fn)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "close_trade"
    ]
    if close_calls:
        lines = [c.lineno for c in close_calls]
        pytest.fail(
            f"INV-1 violation: check_live_orders contains close_trade call(s) at "
            f"line(s) {lines}. The SL safety-net must route to handle_sl_fill, "
            f"never close_trade. Re-introducing this is the exact bug pattern "
            f"that caused the 2026-05-08 trade 3dc801cd naked-position incident."
        )

    # Conversely, handle_sl_fill must be called from check_live_orders (the
    # safety net's correct dispatch target).
    sl_calls = [
        n
        for n in ast.walk(fn)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "handle_sl_fill"
    ]
    assert sl_calls, "check_live_orders must dispatch to handle_sl_fill for bracket SL fills."


# =============================================================================
# INV-2 (runtime): handle_sl_fill never sends a market order
# =============================================================================


async def _create_open_trade(pool, *, quantity: int = 2) -> UUID:
    import secrets as _secrets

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
                remaining_quantity, initial_quantity, opened_at,
                exit_settings
            ) VALUES (
                $1, 'MES', 'long', $2, 'Test', 'open',
                $3, $3, NOW(), $4::jsonb
            )
            """,
            trade_id,
            Decimal("6050.00"),
            quantity,
            exit_settings,
        )
        for spec in [
            (100, 200, 201, 1),
            (110, 210, 211, 2),
        ]:
            entry, stop, tp, ti = spec
            bracket_row = await conn.fetchrow(
                """
                INSERT INTO keryx_brackets (trade_id, tp_rank, quantity)
                VALUES ($1, $2, 1)
                RETURNING id
                """,
                trade_id,
                ti,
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
                # closure_ready joins keryx_orders to ibkr_orders; seed mirror
                # rows in terminal state so the finalize path can flip
                # status='closed' when the last bracket drains remaining.
                mirror_status = "Cancelled" if role == "stop_loss" else "Filled"
                await conn.execute(
                    """
                    INSERT INTO ibkr_orders (
                        ibkr_perm_id, ibkr_order_id, keryx_trade_id, ticker,
                        action, order_type, quantity, status,
                        filled_qty, remaining_qty, submitted_at, last_status_at
                    ) VALUES ($1, $2, $3, 'MES', 'BUY', $4, 1, $5, 0, 0, NOW(), NOW())
                    """,
                    _secrets.randbits(62),
                    oid,
                    trade_id,
                    otype,
                    mirror_status,
                )
    return trade_id


async def _cleanup(pool, trade_id: UUID) -> None:
    async with pool.acquire() as conn:
        await conn.execute("DELETE FROM trade_logs WHERE trade_id = $1", trade_id)
        await conn.execute("DELETE FROM trade_exits WHERE trade_id = $1", trade_id)
        await conn.execute("DELETE FROM ibkr_orders WHERE keryx_trade_id = $1", trade_id)
        await conn.execute("DELETE FROM keryx_brackets WHERE trade_id = $1", trade_id)
        await conn.execute("DELETE FROM keryx_trades WHERE id = $1", trade_id)


def _make_ibkr() -> MagicMock:
    ibkr = MagicMock()
    ibkr.is_connected = MagicMock(return_value=True)
    ibkr.place_market_order = AsyncMock(return_value=999)
    ibkr.get_order_status = AsyncMock(return_value=None)
    ibkr.get_positions = AsyncMock(return_value=[])
    ibkr.cancel_order = AsyncMock(return_value=True)
    ibkr.modify_order = AsyncMock(return_value=True)
    ibkr.find_orders_by_ref = AsyncMock(return_value=[])
    return ibkr


@pytest.mark.asyncio
async def test_inv2_handle_sl_fill_never_calls_place_market_order_partial(unit_db_pool):
    """INV-2: handle_sl_fill on a partial close (sibling alive) issues no orders.

    qty=2 trade, one bracket SL fills, the other still open. Keryx must
    update bookkeeping only — IBKR has already cancelled the sibling TP via
    native cleanup.
    """
    trade_id = await _create_open_trade(unit_db_pool, quantity=2)
    try:
        ibkr = _make_ibkr()
        svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

        await svc.handle_sl_fill(trade_id=trade_id, fill_price=6040.0, order_id="200", slice_qty=1)

        # The whole point: NO order to IBKR.
        ibkr.place_market_order.assert_not_called()
        ibkr.cancel_order.assert_not_called()
    finally:
        await _cleanup(unit_db_pool, trade_id)


@pytest.mark.asyncio
async def test_inv2_handle_sl_fill_never_calls_place_market_order_finalize(unit_db_pool):
    """INV-2: handle_sl_fill on the LAST bracket SL (remaining → 0) still
    issues no orders. The fresh-snapshot path through partial_close_trade
    →_cancel_broker_orders_for_trade → early-zero guard ensures no market
    exit goes out even on the trade-finalize branch.
    """
    trade_id = await _create_open_trade(unit_db_pool, quantity=1)
    try:
        # Drop one bracket so this trade has only one — qty=1 single-bracket.
        async with unit_db_pool.acquire() as conn:
            await conn.execute(
                "DELETE FROM keryx_brackets WHERE trade_id = $1 AND tp_rank = 2",
                trade_id,
            )

        ibkr = _make_ibkr()
        svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

        await svc.handle_sl_fill(trade_id=trade_id, fill_price=6040.0, order_id="200", slice_qty=1)

        async with unit_db_pool.acquire() as conn:
            row = await conn.fetchrow("SELECT status FROM keryx_trades WHERE id = $1", trade_id)
        assert row is not None and row["status"] == "closed"

        # Even though the trade finalized, no Keryx-issued market order.
        ibkr.place_market_order.assert_not_called()
    finally:
        await _cleanup(unit_db_pool, trade_id)


@pytest.mark.asyncio
async def test_inv2_handle_sl_fill_never_calls_place_market_order_concurrent(unit_db_pool):
    """INV-2: even under concurrent SL fills (the 2026-05-08 incident pattern),
    no market order goes out. This is the strongest form of the invariant.
    """
    import asyncio

    trade_id = await _create_open_trade(unit_db_pool, quantity=2)
    try:
        ibkr = _make_ibkr()
        svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

        await asyncio.gather(
            svc.handle_sl_fill(trade_id=trade_id, fill_price=6040.0, order_id="200", slice_qty=1),
            svc.handle_sl_fill(trade_id=trade_id, fill_price=6040.25, order_id="210", slice_qty=1),
        )

        async with unit_db_pool.acquire() as conn:
            row = await conn.fetchrow("SELECT status FROM keryx_trades WHERE id = $1", trade_id)
        assert row is not None and row["status"] == "closed"

        # THE invariant under the most stressful path.
        ibkr.place_market_order.assert_not_called()
    finally:
        await _cleanup(unit_db_pool, trade_id)


# =============================================================================
# INV-2 (runtime): handle_tp_fill never sends a market order
# =============================================================================


@pytest.mark.asyncio
async def test_inv2_handle_tp_fill_never_calls_place_market_order_partial(unit_db_pool):
    """INV-2 TP-leg twin: handle_tp_fill on a partial close (sibling alive)
    issues no orders. Per the 2026-05-08 structural fix, bracket TP fills are
    bookkeeping-only — IBKR's bracket cleanup handles the broker-side close
    and any Keryx-side market exit on top is the symmetric twin of the
    3dc801cd SL incident.
    """
    trade_id = await _create_open_trade(unit_db_pool, quantity=2)
    try:
        ibkr = _make_ibkr()
        svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

        await svc.handle_tp_fill(trade_id=trade_id, fill_price=6060.0, order_id="201", slice_qty=1)

        ibkr.place_market_order.assert_not_called()
        ibkr.cancel_order.assert_not_called()
    finally:
        await _cleanup(unit_db_pool, trade_id)


@pytest.mark.asyncio
async def test_inv2_handle_tp_fill_never_calls_place_market_order_finalize(unit_db_pool):
    """INV-2 TP-leg twin (finalize): even on the LAST TP fill (remaining → 0),
    no market order is issued. The fresh-snapshot path through partial_close_trade
    → _cancel_broker_orders_for_trade → early-zero guard ensures the trade
    finalizes via bookkeeping only.
    """
    trade_id = await _create_open_trade(unit_db_pool, quantity=1)
    try:
        async with unit_db_pool.acquire() as conn:
            await conn.execute(
                "DELETE FROM keryx_brackets WHERE trade_id = $1 AND tp_rank = 2",
                trade_id,
            )

        ibkr = _make_ibkr()
        svc = TradeService(unit_db_pool, SystemConfig(), ibkr_client=ibkr, ibkr_mode="live")

        await svc.handle_tp_fill(trade_id=trade_id, fill_price=6060.0, order_id="201", slice_qty=1)

        async with unit_db_pool.acquire() as conn:
            row = await conn.fetchrow("SELECT status FROM keryx_trades WHERE id = $1", trade_id)
        assert row is not None and row["status"] == "closed"
        ibkr.place_market_order.assert_not_called()
    finally:
        await _cleanup(unit_db_pool, trade_id)


# =============================================================================
# INV-3 (AST-level): no close-side place_market_order outside _send_market_exit
# =============================================================================


def _enclosing_function_name(tree: ast.Module, target: ast.AST) -> str | None:
    """Walk parents from `target` and return the nearest enclosing FunctionDef
    name. Uses parent-pointer back-tracking so we survive code motion within
    files (line numbers shift; enclosing function does not).
    """
    parents: dict[int, ast.AST] = {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[id(child)] = node
    cur: ast.AST | None = target
    while cur is not None:
        if isinstance(cur, (ast.AsyncFunctionDef, ast.FunctionDef)):
            return cur.name
        cur = parents.get(id(cur))
    return None


def _walk_py_files(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*.py") if "__pycache__" not in p.parts)


def test_inv3_no_close_side_place_market_order_outside_send_market_exit():
    """INV-3 (LOAD-BEARING): every `_ibkr.place_market_order` callsite under
    `services/trading/` must be enclosed by `BracketController._send_market_exit`.

    This is the structural enforcement of the "one chokepoint" property from
    plans/naked-position-structural-fix.md §1. A regression that adds a new
    `place_market_order` callsite anywhere else in the trading services
    fails this test — that is the entire point. If you have a legitimate
    new closing path, route it through the chokepoint by adding a
    `request_partial_close` (or similar) helper to BracketController, NOT
    by adding a new place_market_order callsite.
    """
    trading_dir = APP_DIR / "services" / "trading"
    violations: list[tuple[str, int, str | None]] = []
    for path in _walk_py_files(trading_dir):
        src = path.read_text()
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not isinstance(func, ast.Attribute):
                continue
            if func.attr != "place_market_order":
                continue
            enclosing = _enclosing_function_name(tree, node)
            if enclosing != "_send_market_exit":
                violations.append((str(path.relative_to(APP_DIR)), node.lineno, enclosing))
    if violations:
        details = "\n".join(f"  {p}:{ln} (enclosing function: {fn!r})" for p, ln, fn in violations)
        pytest.fail(
            "INV-3 violation: place_market_order callsites found outside "
            "BracketController._send_market_exit:\n"
            + details
            + "\n\nThis is the structural enforcement of the no-naked-position "
            "invariant. Route close-side market orders through "
            "BracketController._send_market_exit (or extend it with a new "
            "method that calls it internally). Do NOT add new direct callsites."
        )


# =============================================================================
# INV-4 (AST-level): evaluate_trade gates use KERYX_PRICE_EXIT_BLOCKED_STATES
# =============================================================================


def test_inv4_evaluate_trade_gates_use_keryx_price_exit_blocked_states():
    """INV-4: both price-tick exit gates in evaluate_trade
    (TP loop + SL branch) must reference `KERYX_PRICE_EXIT_BLOCKED_STATES`
    by name. Switching to a looser set (e.g., dropping `"closing"`, or
    falling back to `IBKR_OWNED_BRACKET_STATES`) reopens the F11 race
    window from plans/naked-position-structural-fix.md.
    """
    src = (APP_DIR / "services" / "trading" / "_exit_orchestration.py").read_text()
    tree = ast.parse(src)
    fn = _find_function(tree, "evaluate_trade")
    assert fn is not None, "missing evaluate_trade"

    name_refs = [
        n
        for n in ast.walk(fn)
        if isinstance(n, ast.Name) and n.id == "KERYX_PRICE_EXIT_BLOCKED_STATES"
    ]
    assert len(name_refs) >= 1, (
        "evaluate_trade must reference KERYX_PRICE_EXIT_BLOCKED_STATES — "
        "the gate constant. Found 0 references."
    )

    # Spot-check that IBKR_OWNED_BRACKET_STATES is NOT used inside
    # evaluate_trade (it would be the wrong constant for these gates —
    # missing the 'closing' state coverage).
    wrong_refs = [
        n for n in ast.walk(fn) if isinstance(n, ast.Name) and n.id == "IBKR_OWNED_BRACKET_STATES"
    ]
    if wrong_refs:
        lines = [n.lineno for n in wrong_refs]
        pytest.fail(
            f"INV-4 violation: evaluate_trade references "
            f"IBKR_OWNED_BRACKET_STATES at line(s) {lines}. The price-tick "
            f"gates must use KERYX_PRICE_EXIT_BLOCKED_STATES (superset that "
            f"also covers the 'closing' state). See "
            f"plans/naked-position-structural-fix.md F11."
        )


# =============================================================================
# INV-5 (AST-level): _send_market_exit passes order_ref to place_market_order
# =============================================================================


def test_inv5_send_market_exit_passes_order_ref_to_place_market_order():
    """INV-5: every `place_market_order` call inside `_send_market_exit` must
    pass an `order_ref` keyword argument. The retry-without-ref path is the
    F12 vector from plans/naked-position-structural-fix.md — without an
    orderRef, a lost-response retry can silently double-send and over-sell.
    """
    src = (APP_DIR / "services" / "trading" / "bracket_controller.py").read_text()
    tree = ast.parse(src)
    fn = _find_function(tree, "_send_market_exit")
    assert fn is not None, "missing _send_market_exit"

    bare_calls: list[int] = []
    for node in ast.walk(fn):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Attribute) and func.attr == "place_market_order"):
            continue
        kw_names = {kw.arg for kw in node.keywords}
        if "order_ref" not in kw_names:
            bare_calls.append(node.lineno)
    if bare_calls:
        pytest.fail(
            f"INV-5 violation: _send_market_exit has place_market_order "
            f"call(s) at line(s) {bare_calls} that do NOT pass `order_ref`. "
            f"Without an orderRef, the lost-response retry path can silently "
            f"double-send. See plans/naked-position-structural-fix.md F12."
        )


# =============================================================================
# INV-6 (AST-level): _send_market_exit calls get_positions before place_market_order
# =============================================================================


def test_inv6_send_market_exit_checks_ibkr_position_before_market_order():
    """INV-6: _send_market_exit must call `_ibkr.get_positions` BEFORE any
    `_ibkr.place_market_order` call. The IBKR-position reality check is the
    third guard from plans/naked-position-structural-fix.md §1 invariant
    ("early-zero short-circuit, unreflected-fills check, IBKR position
    check"). Without it, callers that bypass the upstream
    _guard_close_against_ibkr_position (e.g. the /trades/{id}/cancel
    endpoint, which goes directly to bracket.request_close) can drive
    Keryx into overshooting a fresh opposing position when external fills
    have already flattened the broker-side state.
    """
    src = (APP_DIR / "services" / "trading" / "bracket_controller.py").read_text()
    tree = ast.parse(src)
    fn = _find_function(tree, "_send_market_exit")
    assert fn is not None, "missing _send_market_exit"

    first_get_positions: int | None = None
    first_place_market_order: int | None = None
    for node in ast.walk(fn):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute):
            continue
        if func.attr == "get_positions" and first_get_positions is None:
            first_get_positions = node.lineno
        elif func.attr == "place_market_order" and first_place_market_order is None:
            first_place_market_order = node.lineno

    if first_get_positions is None:
        pytest.fail(
            "INV-6 violation: _send_market_exit must call `_ibkr.get_positions` "
            "as part of the IBKR-position reality check (3rd chokepoint guard). "
            "See plans/naked-position-structural-fix.md §1."
        )
    assert first_place_market_order is not None, "_send_market_exit must place a market order"
    if first_get_positions >= first_place_market_order:
        pytest.fail(
            f"INV-6 violation: _send_market_exit's first `get_positions` call "
            f"(line {first_get_positions}) is at or after the first "
            f"`place_market_order` call (line {first_place_market_order}). "
            f"The IBKR-position check must run BEFORE the market order is sent."
        )


# =============================================================================
# INV-7 (AST-level): every IBKR Order construction pins tif and outsideRth
# =============================================================================

_ORDER_CTOR_NAMES = ("Order", "MarketOrder", "StopOrder", "LimitOrder")
_REQUIRED_ORDER_KWARGS = ("tif", "outsideRth")


def test_inv7_all_ibkr_order_constructions_pin_tif_and_outside_rth():
    """INV-7: every Order / MarketOrder / StopOrder / LimitOrder construction
    in `apps/api/brokers/ibkr/` must explicitly pass `tif=` and `outsideRth=`.

    Background: ib_async's defaults are `tif=''` (IBKR maps to **Day**) and
    `outsideRth=False` (RTH-only). On 2026-05-11 a `MarketOrder(action, qty)`
    with no kwargs was placed for a Keryx-issued market close during the ON
    session; IBKR accepted it as Day/RTH-only and the operator saw an
    unfilled phantom in IBKR mobile. The trader does NOT use Day orders ever.

    This invariant pins the construction-side contract so the next forgotten
    kwarg fails CI instead of fails in production. Pair with the structural
    plan in plans/naked-position-structural-fix.md §14.
    """
    ibkr_dir = APP_DIR / "brokers" / "ibkr"
    violations: list[tuple[str, int, str, list[str]]] = []
    for path in _walk_py_files(ibkr_dir):
        src = path.read_text()
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            ctor_name: str | None = None
            if isinstance(func, ast.Name) and func.id in _ORDER_CTOR_NAMES:
                ctor_name = func.id
            elif isinstance(func, ast.Attribute) and func.attr in _ORDER_CTOR_NAMES:
                ctor_name = func.attr
            if ctor_name is None:
                continue
            kwarg_names = {kw.arg for kw in node.keywords if kw.arg is not None}
            missing = [k for k in _REQUIRED_ORDER_KWARGS if k not in kwarg_names]
            if missing:
                violations.append((str(path.relative_to(APP_DIR)), node.lineno, ctor_name, missing))
    if violations:
        details = "\n".join(
            f"  {p}:{ln} — {ctor}(...) missing kwarg(s): {miss}" for p, ln, ctor, miss in violations
        )
        pytest.fail(
            "INV-7 violation: IBKR Order constructions found without explicit "
            "`tif=` and/or `outsideRth=`. ib_async's defaults are Day / RTH-only "
            "— Keryx must pin these on every Order. See "
            "plans/naked-position-structural-fix.md §13:\n" + details
        )


# =============================================================================
# INV-9 (AST-level): every TradeStateService mutation verb publishes an event
# =============================================================================

# Every public method on TradeStateService MUST contain a call to
# `self._bus.publish(...)` somewhere in its body. The "state flip + publication"
# pairing is the entire point of the chokepoint — INV-9 makes "forgot to
# publish" structurally impossible. See plans/ibkr-airtight-structural-fix.md
# §4.6.
_TRADE_STATE_SERVICE_PATH = APP_DIR / "services" / "trading" / "trade_state_service.py"


def _public_async_methods(cls: ast.ClassDef) -> list[ast.AsyncFunctionDef]:
    return [
        n for n in cls.body if isinstance(n, ast.AsyncFunctionDef) and not n.name.startswith("_")
    ]


def _has_bus_publish_call(fn: ast.AsyncFunctionDef) -> bool:
    """True iff the function body contains a `self._bus.publish(...)` call.

    Matches the call expression structurally — `Call(func=Attribute(value=
    Attribute(value=Name('self'), attr='_bus'), attr='publish'))`. Tighter
    than a generic `.publish` match so an accidental `something_else.publish`
    doesn't satisfy the invariant.
    """
    for node in ast.walk(fn):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute) or func.attr != "publish":
            continue
        inner = func.value
        if not isinstance(inner, ast.Attribute) or inner.attr != "_bus":
            continue
        target = inner.value
        if isinstance(target, ast.Name) and target.id == "self":
            return True
    return False


def test_inv9_trade_state_service_verbs_publish_an_event():
    """INV-9: every public async method on TradeStateService must call
    `self._bus.publish(...)` inside its body.

    This is the structural enforcement of the "mutation + publication
    chokepoint" property from plans/ibkr-airtight-structural-fix.md §4.6.
    Adding a new verb without a publish call (or removing the publish call
    from an existing verb) fails this test — that is the entire point. If
    a verb genuinely should mutate without publishing, name it with a `_`
    prefix to mark it private; the invariant scope is public-method only.
    """
    src = _TRADE_STATE_SERVICE_PATH.read_text()
    tree = ast.parse(src)

    cls: ast.ClassDef | None = None
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == "TradeStateService":
            cls = node
            break
    assert cls is not None, "TradeStateService class not found"

    methods = _public_async_methods(cls)
    assert methods, (
        "TradeStateService must expose at least one public async verb. "
        "If you've stripped the service back to dormant, INV-9 has no work "
        "to do — delete or revisit this test."
    )

    missing = [m.name for m in methods if not _has_bus_publish_call(m)]
    if missing:
        pytest.fail(
            "INV-9 violation: TradeStateService method(s) without a "
            "`self._bus.publish(...)` call: "
            + ", ".join(missing)
            + ". Every state-mutation verb must pair the DB write with event "
            "publication — that is the entire point of the chokepoint. See "
            "plans/ibkr-airtight-structural-fix.md §4.6."
        )


# =============================================================================
# INV-10 (AST-level): request_close cancels bracket children + awaits acks BEFORE
# placing the MKT exit
# =============================================================================


def test_inv10_request_close_cancels_and_awaits_before_market_exit():
    """INV-10 (LOAD-BEARING): ``BracketController.request_close`` must:

      1. Issue cancels for the live bracket SL+TP children (calls to
         ``self._ibkr.cancel_order``), AND
      2. Await terminal status on those orders (call to
         ``self._await_orders_terminal``), AND
      3. THEN call ``self._send_market_exit``.

    This pins the cancel-and-await-then-MKT ordering that closes the
    Keryx-vs-broker race that drove the 2026-05-26 trade ``5cfce2cc``
    naked-short incident. The prior shape (cancel TPs → MKT → cancel SLs)
    let the MKT hit the matching engine while the bracket STP was still
    armed; on the 173ms during which our cancel was in flight, the STP
    triggered and oversold the position by 1 contract.

    A regression that reorders these steps — e.g., moves the cancel
    loop after ``_send_market_exit``, or removes the await — reopens
    that race. Hard to FakeIB-test (synchronous broker), so we pin it
    structurally instead.
    """
    src = (APP_DIR / "services" / "trading" / "bracket_controller.py").read_text()
    tree = ast.parse(src)
    fn = _find_function(tree, "request_close")
    assert fn is not None, "missing request_close"

    first_cancel: int | None = None
    first_await_terminal: int | None = None
    first_send_market_exit: int | None = None
    for node in ast.walk(fn):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute):
            continue
        if func.attr == "cancel_order" and first_cancel is None:
            first_cancel = node.lineno
        elif func.attr == "_await_orders_terminal" and first_await_terminal is None:
            first_await_terminal = node.lineno
        elif func.attr == "_send_market_exit" and first_send_market_exit is None:
            first_send_market_exit = node.lineno

    if first_cancel is None:
        pytest.fail(
            "INV-10 violation: request_close has no `cancel_order` call. "
            "Live bracket children must be cancelled before the MKT exit."
        )
    if first_await_terminal is None:
        pytest.fail(
            "INV-10 violation: request_close has no `_await_orders_terminal` "
            "call. After issuing cancels, the broker must ack them as "
            "terminal before placing the MKT exit; otherwise the still-armed "
            "STP can race the MKT (the 5cfce2cc race shape)."
        )
    assert first_send_market_exit is not None, (
        "request_close must call _send_market_exit on the open-trade path"
    )

    if not (first_cancel < first_await_terminal < first_send_market_exit):
        pytest.fail(
            f"INV-10 violation: request_close call order is "
            f"cancel_order(line {first_cancel}), "
            f"_await_orders_terminal(line {first_await_terminal}), "
            f"_send_market_exit(line {first_send_market_exit}). "
            f"The required order is cancel → await → MKT. See "
            f"plans/ibkr-truth-audit-2026-05-26.md."
        )


# =============================================================================
# INV-11 (AST-level): request_partial_close cancels the target bracket children
# + awaits acks BEFORE placing the partial MKT exit
# =============================================================================


def test_inv11_request_partial_close_cancels_and_awaits_before_market_exit():
    """INV-11 (LOAD-BEARING): ``BracketController.request_partial_close`` must
    cancel the consumed brackets' SL+TP, await them terminal, THEN call
    ``self._send_market_exit`` — the same cancel → await → MKT ordering INV-10
    pins for the full close.

    A partial close that fired the MKT while the target bracket's STP was still
    armed reopens the identical 2026-05-26 ``5cfce2cc`` naked-position race
    (MKT + STP both fill → oversold past the kept contracts). The cancel must
    stay INLINE and auditable in the method body — do NOT hoist it into a
    helper (that hides the ordering from this AST check, the whole point of the
    invariant).
    """
    src = (APP_DIR / "services" / "trading" / "bracket_controller.py").read_text()
    tree = ast.parse(src)
    fn = _find_function(tree, "request_partial_close")
    assert fn is not None, "missing request_partial_close"

    first_cancel: int | None = None
    first_await_terminal: int | None = None
    first_send_market_exit: int | None = None
    for node in ast.walk(fn):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not isinstance(func, ast.Attribute):
            continue
        if func.attr == "cancel_order" and first_cancel is None:
            first_cancel = node.lineno
        elif func.attr == "_await_orders_terminal" and first_await_terminal is None:
            first_await_terminal = node.lineno
        elif func.attr == "_send_market_exit" and first_send_market_exit is None:
            first_send_market_exit = node.lineno

    if first_cancel is None:
        pytest.fail(
            "INV-11 violation: request_partial_close has no `cancel_order` call. "
            "The target bracket's children must be cancelled before the MKT exit."
        )
    if first_await_terminal is None:
        pytest.fail(
            "INV-11 violation: request_partial_close has no `_await_orders_terminal` "
            "call. After issuing cancels, the broker must ack them terminal before "
            "the partial MKT, or the still-armed STP can race it (5cfce2cc shape)."
        )
    assert first_send_market_exit is not None, (
        "request_partial_close must call _send_market_exit to place the partial MKT"
    )

    if not (first_cancel < first_await_terminal < first_send_market_exit):
        pytest.fail(
            f"INV-11 violation: request_partial_close call order is "
            f"cancel_order(line {first_cancel}), "
            f"_await_orders_terminal(line {first_await_terminal}), "
            f"_send_market_exit(line {first_send_market_exit}). "
            f"The required order is cancel → await → MKT."
        )
