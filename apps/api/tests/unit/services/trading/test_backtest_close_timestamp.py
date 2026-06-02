"""Regression: backtest trade close must use SIMULATION time, not wall-clock.

Bug (2026-06-02): a backtest trade that closes via full TP exhaustion stamped
``keryx_trades.closed_at`` with wall-clock ``now()`` instead of the simulation
time. The partial-close finalize chain
(``partial_close_trade -> _finalize_if_ready -> finalize_close -> _execute_close``)
dropped the ``TimeContext``. ``finalize_close`` is the LIVE IBKR fill handler,
where ``now()`` is correct — routing the backtest close through it (the B2 /
closure-machinery refactor) brought wall-clock time into the simulation.

Symptom: every TP-winner showed ``closed_at`` months after ``opened_at`` (it
held until run wall-clock time), which (1) tripped the ">1 day = data gap"
analysis filter and the duration anomaly, and (2) misattributed the realized
P&L to the wrong session for the daily-loss circuit breaker and daily reports.

The trade EXIT rows (``trade_exits.closed_at``) were always correct — only the
trade-level ``closed_at`` was wrong. This test pins both.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

import pytest

from context import TimeContext
from schemas.system_config import SystemConfig
from services.trading.trade_logger import disable_skip_mode, enable_skip_mode
from services.trading.trade_service import TradeService
from tests.unit.conftest import PT, insert_test_trade

_CONFIG = SystemConfig()


@pytest.fixture(autouse=True)
def _skip_trade_logs():
    enable_skip_mode()
    yield
    disable_skip_mode()


@pytest.mark.asyncio
async def test_backtest_close_uses_simulation_time(db):
    """Closing a backtest trade to remaining=0 stamps closed_at with sim time."""
    sim_open = PT.localize(datetime(2026, 2, 18, 23, 56))
    sim_close = PT.localize(datetime(2026, 2, 19, 1, 33))

    # No IBKR client + no backtest_run_id FK setup needed: the finalize gate
    # keys on broker presence (is_live_ibkr), and with no IBKR the close runs
    # the same simulation path a backtest worker uses. The TimeContext is what
    # must drive closed_at.
    trade_id = await insert_test_trade(
        db,
        ticker="MNQ",
        direction="short",
        entry_price=25242.25,
        quantity=2,
        opened_at=sim_open,
        exit_settings='{"stop_loss": {"initial": 130.0}}',
    )

    service = TradeService(db, _CONFIG)  # no IBKR client -> backtest/sim path
    tc = TimeContext(ticker="MNQ", current_time=sim_close)

    # Both contracts exit at the TP price, at the simulation close time.
    result = await service.partial_close_trade(
        trade_id=UUID(trade_id),
        quantity=2,
        exit_price=25140.75,  # +101.5 pts short profit
        exit_reason="tp:fixed_tp1",
        time_context=tc,
    )

    assert result["trade_closed"] is True

    row = await db.fetchrow(
        "SELECT status, closed_at FROM keryx_trades WHERE id = $1", UUID(trade_id)
    )
    assert row["status"] == "closed"

    # closed_at must equal the simulation close time — NOT wall-clock now().
    # The bug stamped now() (months later), so this delta would be enormous.
    delta_sec = abs((row["closed_at"] - sim_close).total_seconds())
    assert delta_sec < 60, (
        f"closed_at {row['closed_at']} should be simulation time {sim_close}, "
        f"not wall-clock now() (delta {delta_sec:.0f}s)"
    )

    # The exit rows were always correctly sim-stamped; assert it stays that way.
    exit_rows = await db.fetch(
        "SELECT closed_at FROM trade_exits WHERE trade_id = $1", UUID(trade_id)
    )
    assert exit_rows, "expected a trade_exits row for the close"
    for ex in exit_rows:
        assert abs((ex["closed_at"] - sim_close).total_seconds()) < 60
