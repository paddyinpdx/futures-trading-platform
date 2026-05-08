"""
Unit tests for IBKROrderDriftService.

Drift detection is mocked-IBKR + real-DB (the same pattern as
test_broker_wiring), but at the unit level we mock everything for
fast feedback. The DB-level write (update_trade_stop_price) is tested
in test_trade_executions_ibkr / test_trade_repository.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest

from services.ibkr_order_drift_service import (
    DRIFT_TOLERANCE,
    IBKROrderDriftService,
    SYNCABLE_BRACKET_STATES,
)


def _trade(
    *,
    trade_id: UUID | None = None,
    stop_price: float = 6000.0,
    backtest_run_id=None,
):
    return {
        "id": trade_id or uuid4(),
        "ticker": "MES",
        "status": "open",
        "backtest_run_id": backtest_run_id,
        "exit_settings": json.dumps({"stop_loss": {"price": stop_price}}),
    }


def _bracket(
    *,
    trade_id: UUID,
    target_index: int = 0,
    stop_order_id: str | None = "100",
    state: str = "open",
):
    return {
        "id": uuid4(),
        "trade_id": trade_id,
        "target_index": target_index,
        "quantity": 1,
        "entry_order_id": "99",
        "stop_order_id": stop_order_id,
        "tp_order_id": "101",
        "bracket_state": state,
    }


def _stop_order(*, order_id: int, aux_price: float):
    return {
        "order_id": order_id,
        "client_id": 1,
        "status": "Submitted",
        "action": "SELL",
        "quantity": 1.0,
        "ticker": "MES",
        "contract_ticker": "MESM6",
        "order_type": "STP",
        "limit_price": None,
        "aux_price": aux_price,
    }


@pytest.fixture
def mock_ibkr():
    ibkr = MagicMock()
    ibkr.is_connected = MagicMock(return_value=True)
    ibkr.get_open_orders = AsyncMock(return_value=[])
    return ibkr


@pytest.fixture
def mock_repo():
    repo = MagicMock()
    repo.get_active_trades = AsyncMock(return_value=[])
    repo.get_brackets_for_trade = AsyncMock(return_value=[])
    repo.update_trade_stop_price = AsyncMock(return_value=None)
    return repo


@pytest.fixture
def service(mock_ibkr, mock_repo):
    return IBKROrderDriftService(mock_ibkr, mock_repo)


class TestSyncOnce:
    """``sync_once`` does no writes when state is in sync, applies the IBKR
    truth when it isn't, and skips trades / brackets that aren't safe to
    write to right now."""

    @pytest.mark.asyncio
    async def test_no_writes_when_no_open_orders(self, service, mock_ibkr, mock_repo):
        mock_ibkr.get_open_orders.return_value = []
        n = await service.sync_once()
        assert n == 0
        mock_repo.update_trade_stop_price.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_writes_when_prices_match(self, service, mock_ibkr, mock_repo):
        tid = uuid4()
        mock_repo.get_active_trades.return_value = [_trade(trade_id=tid, stop_price=6000.0)]
        mock_repo.get_brackets_for_trade.return_value = [
            _bracket(trade_id=tid, stop_order_id="100"),
        ]
        mock_ibkr.get_open_orders.return_value = [
            _stop_order(order_id=100, aux_price=6000.0),
        ]

        n = await service.sync_once()
        assert n == 0
        mock_repo.update_trade_stop_price.assert_not_called()

    @pytest.mark.asyncio
    async def test_writes_ibkr_value_back_when_drift_detected(self, service, mock_ibkr, mock_repo):
        """REGRESSION: the prod incident on 2026-05-08 — Keryx had stop=29268
        in DB, IBKR had stop=29208.25. Without this poller the divergence
        triggered a phantom stop_loss exit. Drift correction overwrites the
        DB with IBKR's truth.
        """
        tid = uuid4()
        mock_repo.get_active_trades.return_value = [_trade(trade_id=tid, stop_price=29268.0)]
        mock_repo.get_brackets_for_trade.return_value = [
            _bracket(trade_id=tid, stop_order_id="100"),
        ]
        mock_ibkr.get_open_orders.return_value = [
            _stop_order(order_id=100, aux_price=29208.25),
        ]

        n = await service.sync_once()
        assert n == 1
        mock_repo.update_trade_stop_price.assert_awaited_once_with(tid, 29208.25)

    @pytest.mark.asyncio
    async def test_drift_within_tolerance_is_ignored(self, service, mock_ibkr, mock_repo):
        """Sub-tick float-encoding jitter must not generate write churn."""
        tid = uuid4()
        mock_repo.get_active_trades.return_value = [_trade(trade_id=tid, stop_price=6000.0)]
        mock_repo.get_brackets_for_trade.return_value = [
            _bracket(trade_id=tid, stop_order_id="100"),
        ]
        mock_ibkr.get_open_orders.return_value = [
            _stop_order(order_id=100, aux_price=6000.0 + DRIFT_TOLERANCE / 2),
        ]

        n = await service.sync_once()
        assert n == 0
        mock_repo.update_trade_stop_price.assert_not_called()

    @pytest.mark.asyncio
    async def test_skips_modifying_bracket(self, service, mock_ibkr, mock_repo):
        """``modifying`` state means a request_modify is in flight — IBKR
        will transiently disagree with what Keryx is about to write. Skip.
        """
        tid = uuid4()
        mock_repo.get_active_trades.return_value = [_trade(trade_id=tid, stop_price=6000.0)]
        mock_repo.get_brackets_for_trade.return_value = [
            _bracket(trade_id=tid, stop_order_id="100", state="modifying"),
        ]
        mock_ibkr.get_open_orders.return_value = [
            _stop_order(order_id=100, aux_price=5980.0),  # would drift
        ]

        n = await service.sync_once()
        assert n == 0
        mock_repo.update_trade_stop_price.assert_not_called()

    @pytest.mark.asyncio
    async def test_syncable_states_cover_open_awaiting_entry_degraded(self):
        """Locks down the state set used by sync_once so a future restructure
        of the bracket FSM doesn't silently widen or narrow the sync surface.
        """
        assert SYNCABLE_BRACKET_STATES == {"open", "awaiting_entry", "degraded"}

    @pytest.mark.asyncio
    async def test_skips_backtest_trades(self, service, mock_ibkr, mock_repo):
        tid = uuid4()
        mock_repo.get_active_trades.return_value = [
            _trade(trade_id=tid, stop_price=6000.0, backtest_run_id=str(uuid4())),
        ]
        mock_repo.get_brackets_for_trade.return_value = [_bracket(trade_id=tid)]
        mock_ibkr.get_open_orders.return_value = [
            _stop_order(order_id=100, aux_price=5980.0),
        ]

        n = await service.sync_once()
        assert n == 0

    @pytest.mark.asyncio
    async def test_skips_brackets_with_null_stop_order_id(self, service, mock_ibkr, mock_repo):
        """A bracket whose stop_order_id was never persisted has nothing to
        diff against — skip without raising.
        """
        tid = uuid4()
        mock_repo.get_active_trades.return_value = [_trade(trade_id=tid, stop_price=6000.0)]
        mock_repo.get_brackets_for_trade.return_value = [
            _bracket(trade_id=tid, stop_order_id=None),
        ]
        mock_ibkr.get_open_orders.return_value = [
            _stop_order(order_id=100, aux_price=5980.0),
        ]

        n = await service.sync_once()
        assert n == 0

    @pytest.mark.asyncio
    async def test_ignores_non_stop_orders(self, service, mock_ibkr, mock_repo):
        """LMT (TP) orders are out of scope for the first cut — don't
        accidentally treat them as stop drifts.
        """
        tid = uuid4()
        mock_repo.get_active_trades.return_value = [_trade(trade_id=tid, stop_price=6000.0)]
        mock_repo.get_brackets_for_trade.return_value = [
            _bracket(trade_id=tid, stop_order_id="100"),
        ]
        # IBKR returns a LMT (TP) order with a price that would otherwise look
        # like a stop drift — must be filtered out.
        mock_ibkr.get_open_orders.return_value = [
            {
                "order_id": 100,  # same id as the bracket's stop, which would be a bug, but the
                # filter is on order_type
                "client_id": 1,
                "status": "Submitted",
                "action": "SELL",
                "quantity": 1.0,
                "ticker": "MES",
                "contract_ticker": "MESM6",
                "order_type": "LMT",
                "limit_price": 6010.0,
                "aux_price": None,
            },
        ]

        n = await service.sync_once()
        assert n == 0
        mock_repo.update_trade_stop_price.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_writes_when_disconnected(self, service, mock_ibkr, mock_repo):
        mock_ibkr.is_connected.return_value = False
        n = await service.sync_once()
        assert n == 0
        mock_ibkr.get_open_orders.assert_not_called()
        mock_repo.update_trade_stop_price.assert_not_called()

    @pytest.mark.asyncio
    async def test_correction_continues_on_repo_write_error(self, service, mock_ibkr, mock_repo):
        """A failing write on one bracket must not block corrections on the
        next one. The poll loop is best-effort.
        """
        tid_a = uuid4()
        tid_b = uuid4()
        mock_repo.get_active_trades.return_value = [
            _trade(trade_id=tid_a, stop_price=6000.0),
            _trade(trade_id=tid_b, stop_price=7000.0),
        ]

        async def _brackets(trade_id):
            if trade_id == tid_a:
                return [_bracket(trade_id=tid_a, stop_order_id="100")]
            return [_bracket(trade_id=tid_b, stop_order_id="200")]

        mock_repo.get_brackets_for_trade.side_effect = _brackets
        mock_ibkr.get_open_orders.return_value = [
            _stop_order(order_id=100, aux_price=5990.0),
            _stop_order(order_id=200, aux_price=6990.0),
        ]
        # First write raises; second must still be attempted.
        mock_repo.update_trade_stop_price.side_effect = [RuntimeError("boom"), None]

        n = await service.sync_once()
        assert n == 1, f"second correction must still apply; got n={n}"
        assert mock_repo.update_trade_stop_price.await_count == 2
