"""Tests for _check_ghost_bracket_fills auto-recovery.

When a bracket-child fill lands in trade_executions_ibkr but the owning
bracket never transitions to terminal (missed execDetailsEvent, callback
unwired, reconnect race), the reconciler retroactively invokes
handle_sl_fill / handle_tp_fill. The per-bracket handlers are idempotent
(CAS on bracket_state) so re-invocation is safe.

On successful recovery: no issue is surfaced (silent fix).
On failed recovery: ghost_sl_fill / ghost_tp_fill issue surfaces and pages.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from services.ibkr_positions_reconciliation_service import IBKRPositionsReconciliationService


@pytest.fixture
def ibkr():
    client = MagicMock()
    client.is_connected = MagicMock(return_value=True)
    client.get_positions = AsyncMock(return_value=[])
    client.get_open_orders = AsyncMock(return_value=[])
    return client


@pytest.fixture
def trade_repo():
    repo = MagicMock()
    repo.get_active_trades = AsyncMock(return_value=[])
    repo.get_brackets_for_trade = AsyncMock(return_value=[])
    return repo


@pytest.fixture
def executions_repo():
    repo = MagicMock()
    repo.find_stale_unreflected_bracket_fills = AsyncMock(return_value=[])
    return repo


@pytest.fixture
def trade_service():
    svc = MagicMock()
    svc.handle_sl_fill = AsyncMock()
    svc.handle_tp_fill = AsyncMock()
    return svc


@pytest.fixture
def reconciler(ibkr, trade_repo, executions_repo, trade_service):
    return IBKRPositionsReconciliationService(
        ibkr_client=ibkr,
        trade_repo=trade_repo,
        contracts=("MES", "MNQ"),
        executions_repo=executions_repo,
        trade_service=trade_service,
    )


class TestGhostBracketFills:
    @pytest.mark.asyncio
    async def test_no_stale_fills_no_action(self, reconciler, trade_service):
        """Empty stale-fills query → no recovery, no issues, no calls."""
        result = await reconciler._check_ghost_bracket_fills({})
        assert result == []
        trade_service.handle_sl_fill.assert_not_called()
        trade_service.handle_tp_fill.assert_not_called()

    @pytest.mark.asyncio
    async def test_stale_sl_fill_auto_recovers_silently(
        self, reconciler, executions_repo, trade_service
    ):
        """Stale SL fill → handle_sl_fill invoked, no issue surfaced."""
        trade_id = uuid4()
        bracket_id = uuid4()
        executions_repo.find_stale_unreflected_bracket_fills = AsyncMock(
            return_value=[
                {
                    "id": uuid4(),
                    "trade_id": trade_id,
                    "order_id": 200,
                    "avg_price": 6040.0,
                    "price": 6040.0,
                    "side": "SLD",
                    "quantity": 1,
                }
            ]
        )

        brackets_by_trade = {
            trade_id: [
                {
                    "id": bracket_id,
                    "trade_id": trade_id,
                    "tp_rank": 0,
                    "quantity": 1,
                    "ibkr_stop_order_id": "200",
                    "ibkr_tp_order_id": "201",
                    "bracket_state": "open",
                }
            ]
        }

        result = await reconciler._check_ghost_bracket_fills(brackets_by_trade)

        # Silent recovery — no issue surfaced.
        assert result == []
        trade_service.handle_sl_fill.assert_called_once()
        kwargs = trade_service.handle_sl_fill.call_args.kwargs
        assert kwargs["trade_id"] == trade_id
        assert kwargs["fill_price"] == 6040.0
        assert kwargs["order_id"] == "200"
        assert kwargs["slice_qty"] == 1
        assert kwargs["is_final"] is True

    @pytest.mark.asyncio
    async def test_stale_tp_fill_auto_recovers_silently(
        self, reconciler, executions_repo, trade_service
    ):
        """Stale TP fill → handle_tp_fill invoked, no issue surfaced."""
        trade_id = uuid4()
        executions_repo.find_stale_unreflected_bracket_fills = AsyncMock(
            return_value=[
                {
                    "id": uuid4(),
                    "trade_id": trade_id,
                    "order_id": 201,
                    "avg_price": 6075.0,
                    "price": 6075.0,
                    "side": "SLD",
                    "quantity": 1,
                }
            ]
        )

        brackets_by_trade = {
            trade_id: [
                {
                    "id": uuid4(),
                    "trade_id": trade_id,
                    "tp_rank": 0,
                    "quantity": 1,
                    "ibkr_stop_order_id": "200",
                    "ibkr_tp_order_id": "201",
                    "bracket_state": "open",
                }
            ]
        }

        result = await reconciler._check_ghost_bracket_fills(brackets_by_trade)

        assert result == []
        trade_service.handle_tp_fill.assert_called_once()
        trade_service.handle_sl_fill.assert_not_called()

    @pytest.mark.asyncio
    async def test_failed_auto_recovery_surfaces_issue(
        self, reconciler, executions_repo, trade_service
    ):
        """handle_sl_fill raises → ghost_sl_fill issue surfaced for paging."""
        trade_id = uuid4()
        executions_repo.find_stale_unreflected_bracket_fills = AsyncMock(
            return_value=[
                {
                    "id": uuid4(),
                    "trade_id": trade_id,
                    "order_id": 200,
                    "avg_price": 6040.0,
                    "price": 6040.0,
                    "side": "SLD",
                    "quantity": 1,
                }
            ]
        )
        trade_service.handle_sl_fill = AsyncMock(side_effect=Exception("DB unreachable"))

        brackets_by_trade = {
            trade_id: [
                {
                    "id": uuid4(),
                    "trade_id": trade_id,
                    "tp_rank": 0,
                    "quantity": 1,
                    "ibkr_stop_order_id": "200",
                    "ibkr_tp_order_id": "201",
                    "bracket_state": "open",
                }
            ]
        }

        result = await reconciler._check_ghost_bracket_fills(brackets_by_trade)

        assert len(result) == 1
        assert result[0].kind == "ghost_sl_fill"
        assert "auto-recovery failed" in result[0].summary

    @pytest.mark.asyncio
    async def test_skips_fills_with_no_bracket_match(
        self, reconciler, executions_repo, trade_service
    ):
        """Fill present but bracket not in brackets_by_trade map → skip silently
        (race: trade closed between query and reconcile, or scoping mismatch).
        """
        trade_id = uuid4()
        executions_repo.find_stale_unreflected_bracket_fills = AsyncMock(
            return_value=[
                {
                    "id": uuid4(),
                    "trade_id": trade_id,
                    "order_id": 200,
                    "avg_price": 6040.0,
                    "price": 6040.0,
                    "side": "SLD",
                    "quantity": 1,
                }
            ]
        )

        result = await reconciler._check_ghost_bracket_fills({})  # empty map

        assert result == []
        trade_service.handle_sl_fill.assert_not_called()
