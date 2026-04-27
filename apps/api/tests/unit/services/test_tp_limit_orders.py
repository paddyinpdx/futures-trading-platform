"""
Unit tests for IBKR limit order support for TP targets.

Tests the end-to-end flow: placement at trade creation, software check skip,
fill handling, cancellation on close, and edge cases.
IBKRClient is mocked at the boundary (external system).
"""

import json
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from schemas.system_config import SystemConfig
from services.ibkr_execution_service import IBKRExecutionService
from services.trading._exit_orchestration import evaluate_trade
from services.trading._take_profit_targets import collect_targets
from services.trading.trade_service import TradeService

PT_TZ = __import__("pytz").timezone("US/Pacific")
NOW = __import__("datetime").datetime(2026, 1, 23, 10, 30, tzinfo=PT_TZ)

_CONFIG = SystemConfig()


# =============================================================================
# Helpers
# =============================================================================


def make_trade(
    *,
    trade_id=None,
    ticker="MES",
    direction="short",
    entry_price=6050.0,
    status="open",
    quantity=3,
    remaining_quantity=None,
    stop_order_id="101",
    entry_order_id="100",
    exit_settings=None,
    tp_order_ids=None,
    backtest_run_id=None,
):
    """Create a trade dict with TP-relevant fields."""
    return {
        "id": trade_id or uuid4(),
        "ticker": ticker,
        "direction": direction,
        "entry_price": Decimal(str(entry_price)),
        "status": status,
        "quantity": quantity,
        "initial_quantity": quantity,
        "remaining_quantity": remaining_quantity if remaining_quantity is not None else quantity,
        "stop_order_id": stop_order_id,
        "entry_order_id": entry_order_id,
        "backtest_run_id": backtest_run_id,
        "exit_settings": json.dumps(exit_settings)
        if isinstance(exit_settings, dict)
        else exit_settings,
        "trading_account": "Test",
        "tighter_stop_triggered": False,
        "max_drawdown_pts": Decimal("0"),
        "peak_pnl_pts": Decimal("0"),
        "tags": "",
        "price_source": "live",
        "manual": False,
        "exit_order_ids": [],
        "tp_order_ids": tp_order_ids or {},
        "contract_ticker": None,
    }


def _eval_trade(*, direction="long", entry_price=6000.0, exit_settings=None, remaining_quantity=2):
    """Build a minimal trade dict for evaluate_trade() tests."""
    return {
        "id": uuid4(),
        "ticker": "MES",
        "direction": direction,
        "entry_price": Decimal(str(entry_price)),
        "exit_settings": json.dumps(exit_settings)
        if isinstance(exit_settings, dict)
        else exit_settings,
        "peak_pnl_pts": Decimal("0"),
        "max_drawdown_pts": Decimal("0"),
        "tighter_stop_triggered": False,
        "remaining_quantity": remaining_quantity,
        "initial_quantity": remaining_quantity,
        "quantity": remaining_quantity,
    }


EXIT_SETTINGS_WITH_TARGETS = {
    "targets": [
        {
            "points": 95.25,
            "quantity": 2,
            "level": "prior_rth_low",
            "origin": "auto",
            "status": "pending",
            "level_price": 23970.75,
        },
        {
            "points": 206.75,
            "quantity": 1,
            "level": "fvg_demand_top",
            "origin": "auto",
            "status": "pending",
            "level_price": 23859.25,
        },
        {
            "points": 308.0,
            "quantity": 0,
            "level": "remainder",
            "origin": "auto",
            "status": "pending",
        },
    ],
    "stop_loss": {"price": 24126.0},
}


@pytest.fixture
def mock_ibkr():
    ibkr = MagicMock()
    ibkr.is_connected = MagicMock(return_value=True)
    ibkr.place_market_order = AsyncMock(return_value=100)
    ibkr.place_stop_order = AsyncMock(return_value=101)
    ibkr.place_limit_order = AsyncMock(side_effect=[200, 201])
    ibkr.place_bracket_order = AsyncMock(
        return_value={
            "ok": True,
            "entry_order_id": 100,
            "stop_order_id": 101,
            "tp_order_ids": {
                "200": {"target_index": 0, "level": "tp1", "quantity": 1},
                "201": {"target_index": 1, "level": "tp2", "quantity": 1},
            },
            "error": None,
        }
    )
    ibkr.modify_limit_order = AsyncMock(return_value=True)
    ibkr.modify_stop_order = AsyncMock(return_value=True)
    ibkr.cancel_order = AsyncMock(return_value=True)
    ibkr.cancel_all_open_orders = AsyncMock(return_value=0)
    ibkr.get_order_status = AsyncMock(return_value=None)
    # Default the position-direction guard to fail-open (query error → proceed).
    # Tests that exercise the guard explicitly override get_positions per-test.
    ibkr.get_positions = AsyncMock(side_effect=RuntimeError("test default: guard fails open"))
    return ibkr


@pytest.fixture
def mock_repos():
    repos = MagicMock()
    repos.trades = AsyncMock()
    repos.trades.get_trade_by_id = AsyncMock(return_value=None)
    repos.trades.get_open_trades_by_ticker = AsyncMock(return_value=[])
    repos.trades.get_pending_trades_by_ticker = AsyncMock(return_value=[])
    repos.trades.update_broker_order_ids = AsyncMock()
    repos.trades.update_trade_targets = AsyncMock()
    repos.trades.update_tp_order_ids = AsyncMock()
    repos.trades.remove_tp_order_id = AsyncMock()
    repos.trades.cancel_trade = AsyncMock()
    repos.prices = AsyncMock()
    repos.prices.get_previous_close = AsyncMock(return_value=None)
    repos.prices.get_ticker_price = AsyncMock(return_value=None)
    return repos


@pytest.fixture
def mock_db_pool():
    return MagicMock()


@pytest.fixture
def service(mock_db_pool, mock_repos, mock_ibkr):
    svc = TradeService(mock_db_pool, _CONFIG, ibkr_client=mock_ibkr, ibkr_mode="live")
    svc.repos = mock_repos
    svc.trade_repo = mock_repos.trades
    return svc


# =============================================================================
# Place TP limit orders at trade creation — covered in test_trade_service_orders.py
# under the bracket model (TestPlaceBrokerOrdersForTrade). The legacy class that
# tested per-leg place_limit_order calls is obsolete; bracket placement is
# atomic and cannot have "soft TP failure" semantics.
# =============================================================================


# =============================================================================
# Software TP check skips limit-managed targets
# =============================================================================


class TestSoftwareCheckSkipsLimitTargets:
    """evaluate_trade() skips targets with order_id."""

    def test_collect_targets_passes_order_id(self):
        """order_id from target dict flows through to NormalizedTarget."""
        exit_settings = {
            "targets": [
                {
                    "points": 50.0,
                    "quantity": 2,
                    "level": "POC",
                    "status": "pending",
                    "order_id": "200",
                },
                {"points": 100.0, "quantity": 0, "level": "remainder", "status": "pending"},
            ]
        }
        targets = collect_targets(exit_settings, remaining_qty=3)
        assert targets[0].order_id == "200"
        assert targets[1].order_id is None

    def test_skips_limit_managed_target_in_evaluation(self):
        """Target with order_id is skipped even when price crosses it."""
        exit_settings = {
            "targets": [
                {
                    "points": 50.0,
                    "quantity": 2,
                    "level": "POC",
                    "origin": "auto",
                    "status": "pending",
                    "order_id": "200",
                },
            ],
            "stop_loss": {"price": 5900.0},
        }
        trade = _eval_trade(direction="long", entry_price=6000.0, exit_settings=exit_settings)
        ev = evaluate_trade(trade, 6060.0, NOW, False, None)

        # Long @ 6000, target at 6050 (50 pts), price 6060 → would trigger
        # But order_id is set → software check skips it
        assert len(ev.partial_closes) == 0

    def test_evaluates_target_without_order_id(self):
        """Target without order_id IS evaluated by software check."""
        exit_settings = {
            "targets": [
                {
                    "points": 50.0,
                    "quantity": 2,
                    "level": "POC",
                    "origin": "auto",
                    "status": "pending",
                },
            ],
            "stop_loss": {"price": 5900.0},
        }
        trade = _eval_trade(direction="long", entry_price=6000.0, exit_settings=exit_settings)
        ev = evaluate_trade(trade, 6060.0, NOW, False, None)

        assert len(ev.partial_closes) == 1
        assert ev.partial_closes[0].quantity == 2
        assert ev.partial_closes[0].exit_reason == "tp:POC"

    def test_mixed_limit_and_software_targets(self):
        """First target has order_id (skipped), remainder (no order_id) evaluated."""
        exit_settings = {
            "targets": [
                {
                    "points": 50.0,
                    "quantity": 2,
                    "level": "POC",
                    "origin": "auto",
                    "status": "pending",
                    "order_id": "200",
                },
                {
                    "points": 100.0,
                    "quantity": 0,
                    "level": "remainder",
                    "origin": "auto",
                    "status": "pending",
                },
            ],
            "stop_loss": {"price": 5800.0},
        }
        trade = _eval_trade(
            direction="long", entry_price=6000.0, exit_settings=exit_settings, remaining_quantity=3
        )
        ev = evaluate_trade(trade, 6110.0, NOW, False, None)

        # Only remainder fires (POC skipped due to order_id)
        assert len(ev.partial_closes) == 1
        assert ev.partial_closes[0].exit_reason == "tp:remainder"
        assert ev.partial_closes[0].quantity == 3


# =============================================================================
# TP fill handling via IBKRExecutionService
# =============================================================================


def _make_exec_service_trade(
    *, trade_id=None, tp_order_ids=None, status="open", remaining_quantity=3
):
    """Build a trade dict for IBKRExecutionService tests."""
    return make_trade(
        trade_id=trade_id or uuid4(),
        status=status,
        remaining_quantity=remaining_quantity,
        tp_order_ids=tp_order_ids or {},
    )


class TestTpFillHandling:
    """IBKRExecutionService detects and routes TP limit fills."""

    @pytest.mark.asyncio
    async def test_tp_fill_invokes_callback(self):
        """TP limit fill → tp_fill_callback called with the IBKR slice qty."""
        db = MagicMock()
        service = IBKRExecutionService(db)

        trade_id = uuid4()
        tp_meta = {"200": {"target_index": 0, "level": "prior_rth_low", "quantity": 2}}
        trade = _make_exec_service_trade(trade_id=trade_id, tp_order_ids=tp_meta)

        service._trade_repo = AsyncMock()
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._exec_repo = AsyncMock()
        service._exec_repo.get_order_vwap = AsyncMock(return_value={"vwap": 23970.75})
        # Force is_final=True via the heuristic path (no IBKR client to query)
        service._is_order_done = AsyncMock(return_value=True)

        callback = AsyncMock()
        service.set_tp_fill_callback(callback)
        service.set_finalize_callback(AsyncMock())

        await service._reconcile_exit_fill(
            trade_id, 200, 23970.75, cum_qty=2.0, avg_price=23970.75, slice_qty=2.0
        )

        callback.assert_called_once_with(trade_id, 23970.75, "200", 2, True)

    @pytest.mark.asyncio
    async def test_multi_slice_fills_each_invoke_callback(self):
        """
        Two 1-lot slices of the same TP order → callback fires for each, with
        is_final flipping True only on the slice that drains the order. This
        is the regression test for the Apr 26 multi-slice bug.
        """
        db = MagicMock()
        service = IBKRExecutionService(db)

        trade_id = uuid4()
        tp_meta = {"200": {"target_index": 0, "level": "vah", "quantity": 1}}
        # IBKR resized the order to qty=2 (over-fill). Trade still tracks the
        # planned qty=1. Both slices arrive while tp_order_ids still contains 200.
        trade = _make_exec_service_trade(
            trade_id=trade_id, tp_order_ids=tp_meta, remaining_quantity=2
        )

        service._trade_repo = AsyncMock()
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._exec_repo = AsyncMock()
        service._exec_repo.get_order_vwap = AsyncMock(return_value={"vwap": 27454.25})

        # First slice: order still has qty remaining; second slice: done.
        is_done_responses = iter([False, True])
        service._is_order_done = AsyncMock(side_effect=lambda _oid: next(is_done_responses))

        callback = AsyncMock()
        service.set_tp_fill_callback(callback)
        service.set_finalize_callback(AsyncMock())

        await service._reconcile_exit_fill(
            trade_id, 200, 27454.25, cum_qty=1.0, avg_price=27454.25, slice_qty=1.0
        )
        await service._reconcile_exit_fill(
            trade_id, 200, 27454.25, cum_qty=2.0, avg_price=27454.25, slice_qty=1.0
        )

        assert callback.await_count == 2
        callback.assert_any_call(trade_id, 27454.25, "200", 1, False)
        callback.assert_any_call(trade_id, 27454.25, "200", 1, True)

    @pytest.mark.asyncio
    async def test_partial_tp_fill_does_not_set_final(self):
        """A slice that doesn't drain the order → callback fires with is_final=False."""
        db = MagicMock()
        service = IBKRExecutionService(db)

        trade_id = uuid4()
        tp_meta = {"200": {"target_index": 0, "level": "prior_rth_low", "quantity": 2}}
        trade = _make_exec_service_trade(trade_id=trade_id, tp_order_ids=tp_meta)

        service._trade_repo = AsyncMock()
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._exec_repo = AsyncMock()
        service._exec_repo.get_order_vwap = AsyncMock(return_value={"vwap": 23970.75})
        service._is_order_done = AsyncMock(return_value=False)

        callback = AsyncMock()
        service.set_tp_fill_callback(callback)
        service.set_finalize_callback(AsyncMock())

        # cum_qty=1 < planned 2 — slice fires but is_final stays False
        await service._reconcile_exit_fill(
            trade_id, 200, 23970.75, cum_qty=1.0, avg_price=23970.75, slice_qty=1.0
        )

        callback.assert_called_once_with(trade_id, 23970.75, "200", 1, False)

    @pytest.mark.asyncio
    async def test_non_tp_order_not_routed_to_tp_callback(self):
        """Exit order fill on closing trade → finalize callback, NOT tp_fill_callback."""
        db = MagicMock()
        service = IBKRExecutionService(db)

        trade_id = uuid4()
        trade = _make_exec_service_trade(trade_id=trade_id, status="closing", remaining_quantity=1)
        trade["exit_order_ids"] = ["300"]

        service._trade_repo = AsyncMock()
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._exec_repo = AsyncMock()
        service._exec_repo.get_order_vwap = AsyncMock(return_value={"vwap": 6035.0})

        tp_callback = AsyncMock()
        finalize_callback = AsyncMock()
        service.set_tp_fill_callback(tp_callback)
        service.set_finalize_callback(finalize_callback)

        await service._reconcile_exit_fill(trade_id, 300, 6035.0, cum_qty=1.0, avg_price=6035.0)

        tp_callback.assert_not_called()
        finalize_callback.assert_called_once()

    @pytest.mark.asyncio
    async def test_tp_order_ids_as_json_string_in_reconcile(self):
        """tp_order_ids stored as JSON string (asyncpg) → parsed and matched."""
        db = MagicMock()
        service = IBKRExecutionService(db)

        trade_id = uuid4()
        tp_meta = {"200": {"target_index": 0, "level": "POC", "quantity": 1}}
        trade = _make_exec_service_trade(trade_id=trade_id, remaining_quantity=1)
        trade["tp_order_ids"] = json.dumps(tp_meta)  # String, not dict

        service._trade_repo = AsyncMock()
        service._trade_repo.get_trade_by_id = AsyncMock(return_value=trade)
        service._exec_repo = AsyncMock()
        service._exec_repo.get_order_vwap = AsyncMock(return_value={"vwap": 6000.0})
        service._is_order_done = AsyncMock(return_value=True)

        callback = AsyncMock()
        service.set_tp_fill_callback(callback)
        service.set_finalize_callback(AsyncMock())

        await service._reconcile_exit_fill(
            trade_id, 200, 6000.0, cum_qty=1.0, avg_price=6000.0, slice_qty=1.0
        )

        callback.assert_called_once_with(trade_id, 6000.0, "200", 1, True)


# =============================================================================
# handle_tp_fill on TradeService
# =============================================================================


class TestHandleTpFill:
    """TradeService.handle_tp_fill() partial-closes and adjusts stop."""

    @pytest.mark.asyncio
    @patch("services.trading.trade_service.get_event_bus")
    async def test_partial_close_and_stop_adjustment(
        self, mock_event_bus, service, mock_repos, mock_ibkr
    ):
        """TP fill → partial close with correct exit_reason + stop qty reduced + tp_order_id removed."""
        trade_id = uuid4()
        trade = make_trade(
            trade_id=trade_id,
            direction="short",
            entry_price=24066.0,
            quantity=3,
            remaining_quantity=3,
            exit_settings=EXIT_SETTINGS_WITH_TARGETS,
            tp_order_ids={"200": {"target_index": 0, "level": "prior_rth_low", "quantity": 2}},
        )

        mock_repos.trades.get_trade_by_id = AsyncMock(return_value=trade)
        mock_repos.trades.create_partial_exit = AsyncMock(return_value={"id": uuid4()})
        mock_repos.trades.update_remaining_quantity = AsyncMock()
        mock_repos.trades.get_next_exit_sequence = AsyncMock(return_value=1)
        mock_repos.trades.mark_target_filled = AsyncMock()
        mock_event_bus.return_value = MagicMock(publish=AsyncMock())

        await service.handle_tp_fill(trade_id, 23970.75, "200", 2)

        # Partial close created with correct values
        exit_call = mock_repos.trades.create_partial_exit.call_args.args[0]
        assert exit_call.quantity == 2
        assert exit_call.exit_price == 23970.75
        assert exit_call.exit_reason == "tp:prior_rth_low"

        # Remaining: 3 - 2 = 1
        mock_repos.trades.update_remaining_quantity.assert_called_once_with(trade_id, 1)

        # TP order removed from tracking
        mock_repos.trades.remove_tp_order_id.assert_called_once_with(trade_id, "200")

        # Stop order quantity modified to remaining=1 at stop price=24126.0
        stop_call = mock_ibkr.modify_stop_order.call_args
        assert stop_call.args[0] == 101  # stop order ID
        assert stop_call.args[1] == 24126.0  # stop price
        assert stop_call.kwargs.get("new_quantity") == 1

    @pytest.mark.asyncio
    async def test_ignores_non_open_trade(self, service, mock_repos):
        """TP fill for a closed trade → no-op."""
        trade_id = uuid4()
        trade = make_trade(trade_id=trade_id, status="closed")
        mock_repos.trades.get_trade_by_id = AsyncMock(return_value=trade)

        await service.handle_tp_fill(trade_id, 23970.75, "200", 2)

        mock_repos.trades.create_partial_exit.assert_not_called()
        mock_repos.trades.remove_tp_order_id.assert_not_called()

    @pytest.mark.asyncio
    @patch("services.trading.trade_service.get_event_bus")
    async def test_tp_fill_closing_last_contracts_triggers_full_close(
        self, mock_event_bus, service, mock_repos, mock_ibkr
    ):
        """TP fill that closes all remaining contracts → full trade close."""
        trade_id = uuid4()
        exit_settings = {
            "targets": [
                {
                    "points": 50.0,
                    "quantity": 1,
                    "level": "D21EMA",
                    "origin": "auto",
                    "status": "pending",
                    "level_price": 6000.0,
                },
            ],
            "stop_loss": {"price": 6100.0},
        }
        trade = make_trade(
            trade_id=trade_id,
            direction="short",
            entry_price=6050.0,
            quantity=1,
            remaining_quantity=1,
            exit_settings=exit_settings,
            tp_order_ids={"200": {"target_index": 0, "level": "D21EMA", "quantity": 1}},
        )

        # get_trade_by_id is called 3 times:
        # 1. handle_tp_fill reads trade (remaining=1)
        # 2. partial_close_trade reads trade (remaining=1)
        # 3. _execute_close re-reads after partial (remaining=0)
        trade_after_partial = {**trade, "remaining_quantity": 0}
        mock_repos.trades.get_trade_by_id = AsyncMock(
            side_effect=[trade, trade, trade_after_partial]
        )
        mock_repos.trades.create_partial_exit = AsyncMock(return_value={"id": uuid4()})
        mock_repos.trades.update_remaining_quantity = AsyncMock()
        mock_repos.trades.get_next_exit_sequence = AsyncMock(return_value=1)
        mock_repos.trades.mark_target_filled = AsyncMock()
        # _execute_close mocks (called directly when remaining=0, bypassing close_trade)
        mock_repos.trades.get_partial_exits_pnl = AsyncMock(return_value=250.0)
        mock_repos.trades.close_trade = AsyncMock(return_value=trade)
        mock_repos.trades.set_closing = AsyncMock()
        mock_repos.trades.append_exit_order_id = AsyncMock()
        mock_event_bus.return_value = MagicMock(publish=AsyncMock())

        await service.handle_tp_fill(trade_id, 6000.0, "200", 1)

        # Partial close created
        mock_repos.trades.create_partial_exit.assert_called_once()

        # Remaining: 1 - 1 = 0 → _execute_close called (not close_trade)
        mock_repos.trades.update_remaining_quantity.assert_called_once_with(trade_id, 0)

    @pytest.mark.asyncio
    @patch("services.trading.trade_service.get_event_bus")
    async def test_tp_fill_with_json_string_tp_order_ids(
        self, mock_event_bus, service, mock_repos, mock_ibkr
    ):
        """handle_tp_fill works when tp_order_ids is a JSON string (asyncpg)."""
        trade_id = uuid4()
        trade = make_trade(
            trade_id=trade_id,
            direction="short",
            entry_price=6050.0,
            quantity=2,
            remaining_quantity=2,
            exit_settings={
                "targets": [
                    {
                        "points": 50.0,
                        "quantity": 1,
                        "level": "POC",
                        "origin": "auto",
                        "status": "pending",
                        "level_price": 6000.0,
                    }
                ],
                "stop_loss": {"price": 6100.0},
            },
            tp_order_ids=json.dumps({"200": {"target_index": 0, "level": "POC", "quantity": 1}}),
        )

        mock_repos.trades.get_trade_by_id = AsyncMock(return_value=trade)
        mock_repos.trades.create_partial_exit = AsyncMock(return_value={"id": uuid4()})
        mock_repos.trades.update_remaining_quantity = AsyncMock()
        mock_repos.trades.get_next_exit_sequence = AsyncMock(return_value=1)
        mock_repos.trades.mark_target_filled = AsyncMock()
        mock_event_bus.return_value = MagicMock(publish=AsyncMock())

        await service.handle_tp_fill(trade_id, 6000.0, "200", 1)

        # Should work despite tp_order_ids being a string
        exit_call = mock_repos.trades.create_partial_exit.call_args.args[0]
        assert exit_call.exit_reason == "tp:POC"
        mock_repos.trades.remove_tp_order_id.assert_called_once_with(trade_id, "200")

    @pytest.mark.asyncio
    @patch("services.trading.trade_service.get_event_bus")
    async def test_tp_fill_resyncs_stop_order_quantity_to_remaining(
        self, mock_event_bus, service, mock_repos, mock_ibkr
    ):
        """Regression for R2: handle_tp_fill must call modify_broker_stop with new_quantity=remaining.

        Under IBKR native brackets, the broker reduces the stop child's totalQuantity
        server-side when a sibling TP fills. Our IBKRClient._orders cache still holds
        the pre-reduction Order object — without a follow-up modify_stop_order call
        with new_quantity=remaining, the cache stays out of sync. A subsequent
        modify_stop_order(new_price) call (tighter-stop, manual stop edit) would
        re-submit the cached order with stale (inflated) totalQuantity, expanding
        the stop past the remaining position size.

        If someone removes the modify_broker_stop call from handle_tp_fill thinking
        IBKR's auto-reduce makes it redundant, this test fails.
        """
        trade_id = uuid4()
        exit_settings_pre = {
            "targets": [
                {
                    "points": 30.0,
                    "quantity": 1,
                    "level": "TP1",
                    "origin": "auto",
                    "status": "pending",
                    "level_price": 6080.0,
                },
                {
                    "points": 60.0,
                    "quantity": 1,
                    "level": "TP2",
                    "origin": "auto",
                    "status": "pending",
                    "level_price": 6110.0,
                },
            ],
            "stop_loss": {"price": 6020.0},
        }
        trade = make_trade(
            trade_id=trade_id,
            direction="long",
            entry_price=6050.0,
            quantity=2,
            remaining_quantity=2,
            stop_order_id=101,
            exit_settings=exit_settings_pre,
            tp_order_ids={"200": {"target_index": 0, "level": "TP1", "quantity": 1}},
        )

        # First get_trade_by_id returns trade with remaining=2 (pre-fill).
        # The fresh re-read in handle_tp_fill returns the same exit_settings.
        mock_repos.trades.get_trade_by_id = AsyncMock(return_value=trade)
        mock_repos.trades.create_partial_exit = AsyncMock(return_value={"id": uuid4()})
        mock_repos.trades.update_remaining_quantity = AsyncMock()
        mock_repos.trades.get_next_exit_sequence = AsyncMock(return_value=1)
        mock_repos.trades.mark_target_filled = AsyncMock()
        mock_event_bus.return_value = MagicMock(publish=AsyncMock())

        await service.handle_tp_fill(trade_id, 6080.0, "200", 1)

        # The critical assertion: modify_stop_order must be called with new_quantity=1
        # (remaining after TP fill of 1 of 2 contracts).
        mock_ibkr.modify_stop_order.assert_called_once()
        call = mock_ibkr.modify_stop_order.call_args
        assert call.kwargs.get("new_quantity") == 1, (
            "handle_tp_fill must resync stop qty to remaining after a TP fill — "
            "if this assertion fails, the IBKRClient _orders cache will be stale "
            "and a later modify_stop_order(new_price) will re-inflate qty"
        )
        # And the price preserved
        assert call.args[1] == 6020.0


# =============================================================================
# Cancel TP orders on trade close
# =============================================================================


class TestCancelTpOrdersOnClose:
    """_cancel_broker_orders_for_trade() cancels TP limit orders."""

    @pytest.mark.asyncio
    async def test_cancels_stop_and_tp_orders(self, service, mock_ibkr):
        """Close trade with TP orders → cancel stop + all TP orders + place exit."""
        trade = make_trade(
            direction="short",
            stop_order_id="101",
            entry_order_id="100",
            tp_order_ids={"200": {"level": "POC"}, "201": {"level": "D21EMA"}},
        )
        result = await service._cancel_broker_orders_for_trade(trade)

        assert result is True
        # Stop + 2 TP orders cancelled = 3 cancel calls
        assert mock_ibkr.cancel_order.call_count == 3
        cancel_ids = {call.args[0] for call in mock_ibkr.cancel_order.call_args_list}
        assert cancel_ids == {101, 200, 201}

    @pytest.mark.asyncio
    async def test_no_tp_orders_only_cancels_stop(self, service, mock_ibkr):
        """Trade with empty tp_order_ids → only stop cancelled."""
        trade = make_trade(stop_order_id="101", entry_order_id="100", tp_order_ids={})
        result = await service._cancel_broker_orders_for_trade(trade)

        assert result is True
        mock_ibkr.cancel_order.assert_called_once_with(101)

    @pytest.mark.asyncio
    async def test_tp_order_ids_as_json_string(self, service, mock_ibkr):
        """tp_order_ids stored as JSON string (asyncpg) → parsed and cancelled."""
        trade = make_trade(
            stop_order_id="101",
            entry_order_id="100",
            tp_order_ids=json.dumps({"200": {"level": "POC"}}),
        )
        result = await service._cancel_broker_orders_for_trade(trade)

        assert result is True
        cancel_ids = {call.args[0] for call in mock_ibkr.cancel_order.call_args_list}
        assert cancel_ids == {101, 200}
