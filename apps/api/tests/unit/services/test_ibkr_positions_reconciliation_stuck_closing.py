"""Unit tests for the stuck-closing reconciler (Finding C).

The recovery service derives VWAP from the executions ledger and delegates
to TradeService.finalize_close — the canonical close path that the live
event handler also uses. These tests pin the service-side orchestration:
when does the reconciler compute and call finalize_close, when does it
skip, how does it handle finalize returning None (race) or raising.

The end-state correctness of the close (pnl_points / TradeClosedEvent /
TradeLogger / peak+drawdown) is covered by the existing TradeService tests
for finalize_close + _execute_close; we just verify the reconciler delegates
properly.
"""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from services.ibkr_positions_reconciliation_service import IBKRPositionsReconciliationService


_DEFAULT_FINALIZE = object()
_UNSET = object()


def _make_repos(trade, fills, *, finalize_result=_DEFAULT_FINALIZE, finalize_raises=None):
    trade_repo = MagicMock()
    trade_repo.get_stuck_closing_trades = AsyncMock(return_value=[trade] if trade else [])

    executions_repo = MagicMock()
    executions_repo.get_exit_fills_for_trade = AsyncMock(return_value=fills)

    trade_service = MagicMock()
    if finalize_raises is not None:
        trade_service.finalize_close = AsyncMock(side_effect=finalize_raises)
    elif finalize_result is _DEFAULT_FINALIZE:
        # Default: finalize returns the closed-trade row.
        trade_service.finalize_close = AsyncMock(
            return_value={"id": trade["id"] if trade else uuid4(), "status": "closed"}
        )
    else:
        trade_service.finalize_close = AsyncMock(return_value=finalize_result)

    return trade_repo, executions_repo, trade_service


def _stuck_trade(
    *,
    trade_id=None,
    remaining_quantity=2,
    exit_order_ids=_UNSET,
    direction="long",
    entry_price=29330.00,
):
    return {
        "id": trade_id or uuid4(),
        "ticker": "MNQ",
        "direction": direction,
        "status": "closing",
        "bracket_state": "closing",
        "quantity": 2,
        "initial_quantity": 2,
        "remaining_quantity": remaining_quantity,
        "entry_price": entry_price,
        "exit_order_ids": [15] if exit_order_ids is _UNSET else exit_order_ids,
        "backtest_run_id": None,
        "opened_at": datetime(2026, 5, 12, 3, 2, tzinfo=timezone.utc),
        "ibkr_closing_initiated_at": datetime(2026, 5, 12, 3, 6, tzinfo=timezone.utc),
    }


def _fill(order_id, qty, price, ts=None):
    return {
        "order_id": order_id,
        "quantity": qty,
        "price": price,
        "executed_at": ts or datetime(2026, 5, 12, 3, 6, 8, tzinfo=timezone.utc),
    }


def _svc(trade_repo, exec_repo, trade_service):
    return IBKRPositionsReconciliationService(
        MagicMock(is_connected=MagicMock(return_value=True)),
        trade_repo,
        executions_repo=exec_repo,
        trade_service=trade_service,
    )


# =============================================================================
# Happy path
# =============================================================================


@pytest.mark.asyncio
async def test_happy_path_delegates_to_finalize_close_with_derived_vwap():
    trade = _stuck_trade()
    fills = [_fill(15, 2, 29328.50)]
    trade_repo, exec_repo, trade_service = _make_repos(trade, fills)

    recovered = await _svc(trade_repo, exec_repo, trade_service)._check_and_recover_stuck_closing(5)
    assert recovered == 1
    trade_service.finalize_close.assert_awaited_once_with(trade["id"], 29328.50)


@pytest.mark.asyncio
async def test_vwap_computed_across_multiple_fills():
    trade = _stuck_trade(remaining_quantity=2)
    # Two fills, different prices: VWAP = (1*29328.50 + 1*29329.50) / 2 = 29329.00.
    fills = [
        _fill(15, 1, 29328.50, ts=datetime(2026, 5, 12, 3, 6, 8, tzinfo=timezone.utc)),
        _fill(15, 1, 29329.50, ts=datetime(2026, 5, 12, 3, 6, 9, tzinfo=timezone.utc)),
    ]
    trade_repo, exec_repo, trade_service = _make_repos(trade, fills)

    assert (
        await _svc(trade_repo, exec_repo, trade_service)._check_and_recover_stuck_closing(5)
    ) == 1
    trade_service.finalize_close.assert_awaited_once_with(trade["id"], 29329.00)


@pytest.mark.asyncio
async def test_short_direction_passes_vwap_unchanged_to_finalize_close():
    """The reconciler doesn't compute pnl_points (finalize_close does, with the
    correct contract multiplier). It only derives the VWAP exit price from fills."""
    trade = _stuck_trade(direction="short", remaining_quantity=1)
    fills = [_fill(15, 1, 29328.50)]
    trade_repo, exec_repo, trade_service = _make_repos(trade, fills)

    assert (
        await _svc(trade_repo, exec_repo, trade_service)._check_and_recover_stuck_closing(5)
    ) == 1
    trade_service.finalize_close.assert_awaited_once_with(trade["id"], 29328.50)


# =============================================================================
# Non-recovery paths — finalize_close must NOT be invoked
# =============================================================================


@pytest.mark.asyncio
async def test_no_fills_means_no_recovery():
    trade = _stuck_trade()
    trade_repo, exec_repo, trade_service = _make_repos(trade, fills=[])

    recovered = await _svc(trade_repo, exec_repo, trade_service)._check_and_recover_stuck_closing(5)
    assert recovered == 0
    trade_service.finalize_close.assert_not_called()


@pytest.mark.asyncio
async def test_partial_fills_wait_dont_finalize():
    trade = _stuck_trade(remaining_quantity=2)
    # Only 1 of 2 contracts filled at IBKR — wait, don't write.
    fills = [_fill(15, 1, 29328.50)]
    trade_repo, exec_repo, trade_service = _make_repos(trade, fills)

    recovered = await _svc(trade_repo, exec_repo, trade_service)._check_and_recover_stuck_closing(5)
    assert recovered == 0
    trade_service.finalize_close.assert_not_called()


@pytest.mark.asyncio
async def test_empty_exit_order_ids_skipped():
    trade = _stuck_trade(exit_order_ids=[])
    trade_repo, exec_repo, trade_service = _make_repos(trade, fills=[_fill(15, 2, 29328.50)])

    recovered = await _svc(trade_repo, exec_repo, trade_service)._check_and_recover_stuck_closing(5)
    assert recovered == 0
    exec_repo.get_exit_fills_for_trade.assert_not_called()
    trade_service.finalize_close.assert_not_called()


@pytest.mark.asyncio
async def test_bad_exit_order_ids_skipped():
    """Non-numeric exit_order_ids should log_error and skip (different bug class)."""
    trade = _stuck_trade(exit_order_ids=["not-a-number"])
    trade_repo, exec_repo, trade_service = _make_repos(trade, fills=[_fill(15, 2, 29328.50)])

    recovered = await _svc(trade_repo, exec_repo, trade_service)._check_and_recover_stuck_closing(5)
    assert recovered == 0
    exec_repo.get_exit_fills_for_trade.assert_not_called()
    trade_service.finalize_close.assert_not_called()


# =============================================================================
# Race / finalize-declines path
# =============================================================================


@pytest.mark.asyncio
async def test_finalize_returns_none_means_race_not_recovery():
    """finalize_close returns None when the trade left 'closing' / 'open' state
    between our SELECT and the call (parallel recovery, or live finalize finally
    fired). Service counts this as 0 recovered, no error."""
    trade = _stuck_trade()
    fills = [_fill(15, 2, 29328.50)]
    trade_repo, exec_repo, trade_service = _make_repos(trade, fills, finalize_result=None)

    recovered = await _svc(trade_repo, exec_repo, trade_service)._check_and_recover_stuck_closing(5)
    assert recovered == 0
    # The repo WAS invoked (we tried) — but finalize declined.
    trade_service.finalize_close.assert_awaited_once()


@pytest.mark.asyncio
async def test_finalize_raises_caught_at_per_trade_boundary():
    """If finalize_close raises (e.g., DB outage during the retry, same root
    cause as Finding B), the per-trade try/except in the loop catches it.
    No exception propagates to the loop level. Recovery count stays at 0.
    """
    trade = _stuck_trade()
    fills = [_fill(15, 2, 29328.50)]
    trade_repo, exec_repo, trade_service = _make_repos(
        trade, fills, finalize_raises=RuntimeError("transient DB error during retry")
    )

    recovered = await _svc(trade_repo, exec_repo, trade_service)._check_and_recover_stuck_closing(5)
    assert recovered == 0
    trade_service.finalize_close.assert_awaited_once()


# =============================================================================
# Dependency wiring guards
# =============================================================================


@pytest.mark.asyncio
async def test_skips_when_executions_repo_not_wired():
    trade_repo = MagicMock()
    trade_repo.get_stuck_closing_trades = AsyncMock(return_value=[_stuck_trade()])

    svc = IBKRPositionsReconciliationService(
        MagicMock(is_connected=MagicMock(return_value=True)),
        trade_repo,
        executions_repo=None,
        trade_service=MagicMock(),
    )
    assert (await svc._check_and_recover_stuck_closing(5)) == 0
    trade_repo.get_stuck_closing_trades.assert_not_called()


@pytest.mark.asyncio
async def test_skips_when_trade_service_not_wired():
    trade_repo = MagicMock()
    trade_repo.get_stuck_closing_trades = AsyncMock(return_value=[_stuck_trade()])

    svc = IBKRPositionsReconciliationService(
        MagicMock(is_connected=MagicMock(return_value=True)),
        trade_repo,
        executions_repo=MagicMock(),
        trade_service=None,
    )
    assert (await svc._check_and_recover_stuck_closing(5)) == 0
    trade_repo.get_stuck_closing_trades.assert_not_called()
