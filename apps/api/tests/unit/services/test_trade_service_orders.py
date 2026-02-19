"""
Unit tests for TradeService broker order integration.

Tests the broker order wiring in trade lifecycle methods
(open, close, tighter stop, scale-out, EOD).
IBKRClient is mocked at the boundary.
"""

from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from domain.types import TradeRow
from schemas.system_config import AccountConfig, SystemConfig
from services.trading.trade_service import TradeService

# =============================================================================
# Fixtures
# =============================================================================

_CONFIG = SystemConfig(
    live_trading=True,
    accounts=[AccountConfig(name="Test", type="demo", enabled=True, default_ticker="MES1")],
    active_account="Test",
)

_CONFIG_PAPER = SystemConfig(
    live_trading=False,
    accounts=[AccountConfig(name="Test", type="demo", enabled=True, default_ticker="MES1")],
    active_account="Test",
)


@pytest.fixture
def mock_db_pool():
    return MagicMock()


@pytest.fixture
def mock_repos():
    repos = MagicMock()
    repos.trades = AsyncMock()
    repos.trades.get_trade_by_id = AsyncMock(return_value=None)
    repos.trades.get_open_trades_by_ticker = AsyncMock(return_value=[])
    repos.trades.get_pending_trades_by_ticker = AsyncMock(return_value=[])
    repos.trades.update_broker_order_ids = AsyncMock()
    repos.trades.cancel_trade = AsyncMock()
    repos.prices = AsyncMock()
    repos.prices.get_previous_close = AsyncMock(return_value=None)
    repos.prices.get_ticker_price = AsyncMock(return_value=None)
    return repos


@pytest.fixture
def mock_ibkr():
    """Mock IBKRClient with all order methods."""
    ibkr = MagicMock()
    # is_connected() is sync — must be MagicMock, not AsyncMock
    ibkr.is_connected = MagicMock(return_value=True)
    ibkr.place_market_order = AsyncMock(return_value=100)
    ibkr.place_stop_order = AsyncMock(return_value=101)
    ibkr.modify_stop_order = AsyncMock(return_value=True)
    ibkr.cancel_order = AsyncMock(return_value=True)
    ibkr.cancel_all_open_orders = AsyncMock(return_value=0)
    ibkr.get_order_status = AsyncMock(return_value=None)
    return ibkr


@pytest.fixture
def service(mock_db_pool, mock_repos, mock_ibkr):
    """TradeService wired with mock repos and IBKR client (live_trading=True)."""
    svc = TradeService(mock_db_pool, _CONFIG, ibkr_client=mock_ibkr)
    svc.repos = mock_repos
    svc.trade_repo = mock_repos.trades
    return svc


@pytest.fixture
def paper_service(mock_db_pool, mock_repos, mock_ibkr):
    """TradeService in paper mode (live_trading=False)."""
    svc = TradeService(mock_db_pool, _CONFIG_PAPER, ibkr_client=mock_ibkr)
    svc.repos = mock_repos
    svc.trade_repo = mock_repos.trades
    return svc


def make_trade(
    *,
    trade_id=None,
    ticker: str = "MES1",
    direction="long",
    entry_price=6050.0,
    status="open",
    quantity=1,
    stop_order_id=None,
    entry_order_id=None,
    backtest_run_id=None,
    remaining_quantity=None,
    exit_settings=None,
) -> TradeRow:
    """Create a trade dict for testing."""
    tid = trade_id or uuid4()
    return {
        "id": tid,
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
        "live": bool(entry_order_id),
        "exit_settings": exit_settings,
        "trading_account": "Test",
        "tighter_stop_triggered": False,
        "max_drawdown_pts": Decimal("0"),
        "peak_pnl_pts": Decimal("0"),
        "tags": "",
        "price_source": "live",
        "manual": False,
    }


# =============================================================================
# _place_broker_orders_for_trade() Tests
# =============================================================================


class TestPlaceBrokerOrdersForTrade:
    """Tests for the broker order placement helper."""

    @pytest.mark.asyncio
    async def test_places_entry_and_stop_for_long(self, service, mock_ibkr):
        """Long trade → BUY entry + SELL stop."""
        trade = make_trade(direction="long", entry_price=6050.0)
        entry_oid, stop_oid = await service._place_broker_orders_for_trade(trade, 10.0)

        assert entry_oid == 100
        assert stop_oid == 101
        mock_ibkr.place_market_order.assert_called_once_with("MES1", "BUY", 1)
        mock_ibkr.place_stop_order.assert_called_once_with("MES1", "SELL", 1, 6040.0)

    @pytest.mark.asyncio
    async def test_places_entry_and_stop_for_short(self, service, mock_ibkr):
        """Short trade → SELL entry + BUY stop."""
        trade = make_trade(direction="short", entry_price=6050.0)
        entry_oid, stop_oid = await service._place_broker_orders_for_trade(trade, 10.0)

        assert entry_oid == 100
        assert stop_oid == 101
        mock_ibkr.place_market_order.assert_called_once_with("MES1", "SELL", 1)
        mock_ibkr.place_stop_order.assert_called_once_with("MES1", "BUY", 1, 6060.0)

    @pytest.mark.asyncio
    async def test_no_stop_when_no_stop_loss_points(self, service, mock_ibkr):
        """No stop_loss_points → entry only, no stop order."""
        trade = make_trade(direction="long")
        entry_oid, stop_oid = await service._place_broker_orders_for_trade(trade, None)

        assert entry_oid == 100
        assert stop_oid is None
        mock_ibkr.place_stop_order.assert_not_called()

    @pytest.mark.asyncio
    async def test_entry_failure_returns_none_none(self, mock_db_pool, mock_repos, mock_ibkr):
        """Entry order fails → returns (None, None), no stop placed."""
        mock_ibkr.place_market_order = AsyncMock(return_value=None)
        svc = TradeService(mock_db_pool, _CONFIG, ibkr_client=mock_ibkr)
        svc.repos = mock_repos
        svc.trade_repo = mock_repos.trades

        trade = make_trade(direction="long")
        entry_oid, stop_oid = await svc._place_broker_orders_for_trade(trade, 10.0)

        assert entry_oid is None
        assert stop_oid is None
        mock_ibkr.place_stop_order.assert_not_called()

    @pytest.mark.asyncio
    @patch("services.trading.trade_service.asyncio.sleep", new_callable=AsyncMock)
    @patch("services.trading.trade_service.notify")
    async def test_stop_failure_retries_and_notifies(
        self, mock_notify, mock_sleep, mock_db_pool, mock_repos, mock_ibkr
    ):
        """Stop order fails twice → retries once, notifies, returns entry + None."""
        mock_ibkr.place_stop_order = AsyncMock(return_value=None)
        svc = TradeService(mock_db_pool, _CONFIG, ibkr_client=mock_ibkr)
        svc.repos = mock_repos
        svc.trade_repo = mock_repos.trades

        trade = make_trade(direction="long")
        entry_oid, stop_oid = await svc._place_broker_orders_for_trade(trade, 10.0)

        assert entry_oid == 100
        assert stop_oid is None
        # Retried once (2 calls total)
        assert mock_ibkr.place_stop_order.call_count == 2
        mock_sleep.assert_called_once_with(1)
        mock_notify.assert_called_once()
        assert "no stop protection" in mock_notify.call_args[0][0]

    @pytest.mark.asyncio
    @patch("services.trading.trade_service.asyncio.sleep", new_callable=AsyncMock)
    @patch("services.trading.trade_service.notify")
    async def test_stop_retry_succeeds(
        self, mock_notify, mock_sleep, mock_db_pool, mock_repos, mock_ibkr
    ):
        """Stop order fails first time, succeeds on retry."""
        mock_ibkr.place_stop_order = AsyncMock(side_effect=[None, 201])
        svc = TradeService(mock_db_pool, _CONFIG, ibkr_client=mock_ibkr)
        svc.repos = mock_repos
        svc.trade_repo = mock_repos.trades

        trade = make_trade(direction="long")
        entry_oid, stop_oid = await svc._place_broker_orders_for_trade(trade, 10.0)

        assert entry_oid == 100
        assert stop_oid == 201
        assert mock_ibkr.place_stop_order.call_count == 2
        mock_sleep.assert_called_once_with(1)
        mock_notify.assert_not_called()

    @pytest.mark.asyncio
    async def test_not_connected_returns_none_none(self, mock_db_pool, mock_repos, mock_ibkr):
        """IBKR not connected → returns (None, None)."""
        mock_ibkr.is_connected.return_value = False
        svc = TradeService(mock_db_pool, _CONFIG, ibkr_client=mock_ibkr)
        svc.repos = mock_repos
        svc.trade_repo = mock_repos.trades

        trade = make_trade(direction="long")
        entry_oid, stop_oid = await svc._place_broker_orders_for_trade(trade, 10.0)

        assert entry_oid is None
        assert stop_oid is None


# =============================================================================
# _cancel_broker_orders_for_trade() Tests
# =============================================================================


class TestCancelBrokerOrdersForTrade:
    """Tests for broker order cancellation on trade close."""

    @pytest.mark.asyncio
    async def test_cancels_stop_and_places_exit(self, service, mock_ibkr):
        """Close long trade → cancel stop + SELL exit → returns True."""
        trade = make_trade(direction="long", stop_order_id="101")
        result = await service._cancel_broker_orders_for_trade(trade)

        assert result is True
        mock_ibkr.cancel_order.assert_called_once_with(101)
        mock_ibkr.place_market_order.assert_called_once_with("MES1", "SELL", 1)

    @pytest.mark.asyncio
    async def test_cancels_stop_and_places_exit_short(self, service, mock_ibkr):
        """Close short trade → cancel stop + BUY exit → returns True."""
        trade = make_trade(direction="short", stop_order_id="102")
        result = await service._cancel_broker_orders_for_trade(trade)

        assert result is True
        mock_ibkr.cancel_order.assert_called_once_with(102)
        mock_ibkr.place_market_order.assert_called_once_with("MES1", "BUY", 1)

    @pytest.mark.asyncio
    async def test_no_stop_order_only_places_exit(self, service, mock_ibkr):
        """No stop_order_id → skip cancel, still places exit."""
        trade = make_trade(direction="long", stop_order_id=None)
        result = await service._cancel_broker_orders_for_trade(trade)

        assert result is True
        mock_ibkr.cancel_order.assert_not_called()
        mock_ibkr.place_market_order.assert_called_once()

    @pytest.mark.asyncio
    async def test_not_connected_returns_true(self, mock_db_pool, mock_repos, mock_ibkr):
        """IBKR not connected → returns True (nothing to cancel, proceed with DB close)."""
        mock_ibkr.is_connected.return_value = False
        svc = TradeService(mock_db_pool, _CONFIG, ibkr_client=mock_ibkr)
        svc.repos = mock_repos
        svc.trade_repo = mock_repos.trades

        trade = make_trade(direction="long", stop_order_id="101")
        result = await svc._cancel_broker_orders_for_trade(trade)

        assert result is True
        mock_ibkr.cancel_order.assert_not_called()
        mock_ibkr.place_market_order.assert_not_called()

    @pytest.mark.asyncio
    @patch("services.trading.trade_service.asyncio.sleep", new_callable=AsyncMock)
    @patch("services.trading.trade_service.notify")
    async def test_exit_failure_retries_and_notifies(
        self, mock_notify, mock_sleep, mock_db_pool, mock_repos, mock_ibkr
    ):
        """Exit order fails twice → retries once, notifies, returns False."""
        mock_ibkr.place_market_order = AsyncMock(return_value=None)
        svc = TradeService(mock_db_pool, _CONFIG, ibkr_client=mock_ibkr)
        svc.repos = mock_repos
        svc.trade_repo = mock_repos.trades

        trade = make_trade(direction="long", stop_order_id="101")
        result = await svc._cancel_broker_orders_for_trade(trade)

        assert result is False
        assert mock_ibkr.place_market_order.call_count == 2
        mock_sleep.assert_called_once_with(1)
        mock_notify.assert_called_once()
        assert "Exit order failed" in mock_notify.call_args[0][0]

    @pytest.mark.asyncio
    @patch("services.trading.trade_service.asyncio.sleep", new_callable=AsyncMock)
    @patch("services.trading.trade_service.notify")
    async def test_exit_retry_succeeds(
        self, mock_notify, mock_sleep, mock_db_pool, mock_repos, mock_ibkr
    ):
        """Exit order fails first time, succeeds on retry → returns True."""
        mock_ibkr.place_market_order = AsyncMock(side_effect=[None, 300])
        svc = TradeService(mock_db_pool, _CONFIG, ibkr_client=mock_ibkr)
        svc.repos = mock_repos
        svc.trade_repo = mock_repos.trades

        trade = make_trade(direction="long", stop_order_id="101")
        result = await svc._cancel_broker_orders_for_trade(trade)

        assert result is True
        assert mock_ibkr.place_market_order.call_count == 2
        mock_sleep.assert_called_once_with(1)
        mock_notify.assert_not_called()


# =============================================================================
# close_trade() — Broker Exit Failure Keeps Trade Open
# =============================================================================


class TestCloseTradeExitFailure:
    """Tests for close_trade() when broker exit order fails."""

    @pytest.mark.asyncio
    @patch("services.trading.trade_service.asyncio.sleep", new_callable=AsyncMock)
    @patch("services.trading.trade_service.notify")
    async def test_close_trade_returns_none_on_exit_failure(
        self, mock_notify, mock_sleep, mock_db_pool, mock_repos, mock_ibkr
    ):
        """Broker exit fails → close_trade returns None, DB trade stays open."""
        mock_ibkr.place_market_order = AsyncMock(return_value=None)
        svc = TradeService(mock_db_pool, _CONFIG, ibkr_client=mock_ibkr)
        svc.repos = mock_repos
        svc.trade_repo = mock_repos.trades

        trade = make_trade(
            direction="long",
            entry_order_id="100",
            stop_order_id="101",
        )
        mock_repos.trades.get_trade_by_id = AsyncMock(return_value=trade)
        mock_repos.trades.close_trade = AsyncMock()

        result = await svc.close_trade(trade["id"], 6060.0, "stop_loss")

        assert result is None
        # DB close should NOT have been called
        mock_repos.trades.close_trade.assert_not_called()

    @pytest.mark.asyncio
    async def test_close_trade_proceeds_when_exit_succeeds(self, service, mock_repos, mock_ibkr):
        """Broker exit succeeds → close_trade closes DB trade with correct P&L."""
        trade = make_trade(
            direction="long",
            entry_order_id="100",
            stop_order_id="101",
            entry_price=6050.0,
        )
        closed_trade = {**trade, "status": "closed"}
        mock_repos.trades.get_trade_by_id = AsyncMock(return_value=trade)
        mock_repos.trades.close_trade = AsyncMock(return_value=closed_trade)
        mock_repos.trades.get_partial_exits_pnl = AsyncMock(return_value=0.0)
        mock_repos.trades.get_next_exit_sequence = AsyncMock(return_value=1)
        mock_repos.trades.create_partial_exit = AsyncMock()

        result = await service.close_trade(trade["id"], 6060.0, "take_profit")

        assert result is not None

        # Verify repo received correct P&L values
        # Long: 6060 - 6050 = 10 pts, MES1 multiplier=5, qty=1 → $50
        mock_repos.trades.close_trade.assert_called_once()
        close_args = mock_repos.trades.close_trade.call_args[0]
        assert close_args[0] == trade["id"]
        close_data = close_args[1]
        assert float(close_data["exit_price"]) == 6060.0
        assert float(close_data["pnl_points"]) == 10.0
        assert float(close_data["peak_pnl_pts"]) == 10.0
        assert float(close_data["max_drawdown_pts"]) == 0.0

        # Verify final exit record was created
        mock_repos.trades.create_partial_exit.assert_called_once()
        exit_input = mock_repos.trades.create_partial_exit.call_args[0][0]
        assert exit_input.quantity == 1
        assert exit_input.exit_price == 6060.0
        assert exit_input.exit_reason == "take_profit"
        assert exit_input.pnl_points == 10.0

    @pytest.mark.asyncio
    async def test_close_trade_skips_broker_in_paper_mode(
        self, paper_service, mock_repos, mock_ibkr
    ):
        """Paper mode → no broker interaction, proceeds to DB close."""
        trade = make_trade(direction="long", entry_price=6050.0)
        closed_trade = {**trade, "status": "closed"}
        mock_repos.trades.get_trade_by_id = AsyncMock(return_value=trade)
        mock_repos.trades.close_trade = AsyncMock(return_value=closed_trade)
        mock_repos.trades.get_partial_exits_pnl = AsyncMock(return_value=0.0)
        mock_repos.trades.get_next_exit_sequence = AsyncMock(return_value=1)
        mock_repos.trades.create_partial_exit = AsyncMock()

        result = await paper_service.close_trade(trade["id"], 6060.0, "stop_loss")

        assert result is not None
        mock_ibkr.place_market_order.assert_not_called()
        mock_repos.trades.close_trade.assert_called_once()


# =============================================================================
# check_and_apply_exits() — Tighter Stop Broker Modification
# =============================================================================


class TestCheckAndApplyExitsBrokerIntegration:
    """Tests for broker order handling in check_and_apply_exits."""

    @pytest.fixture
    def sample_exit_result(self):
        result = MagicMock()
        result.exits = []
        result.peak_pnl_updates = []
        result.max_drawdown_updates = []
        result.tighter_stop_triggers = []
        result.scale_out_exits = []
        result.circuit_breaker_triggered = False
        result.is_eod = False
        return result

    @pytest.mark.asyncio
    async def test_tighter_stop_modifies_broker_order(
        self, service, mock_repos, mock_ibkr, sample_exit_result
    ):
        """Tighter stop trigger → modifies broker stop order price."""
        trade_id = uuid4()
        trade = make_trade(
            trade_id=trade_id,
            direction="long",
            entry_price=6050.0,
            stop_order_id="200",
        )
        mock_repos.trades.get_trade_by_id = AsyncMock(return_value=trade)

        # Trigger tighter stop at 5 points from entry
        sample_exit_result.tighter_stop_triggers = [(trade_id, 5.0)]
        service.check_exits = AsyncMock(return_value=sample_exit_result)

        await service.check_and_apply_exits(ticker="MES1", current_price=6055.0)

        # Should modify stop to entry - 5 = 6045.0
        mock_ibkr.modify_stop_order.assert_called_once_with(200, 6045.0)

    @pytest.mark.asyncio
    async def test_tighter_stop_short_direction(
        self, service, mock_repos, mock_ibkr, sample_exit_result
    ):
        """Tighter stop on short trade → stop above entry."""
        trade_id = uuid4()
        trade = make_trade(
            trade_id=trade_id,
            direction="short",
            entry_price=6050.0,
            stop_order_id="201",
        )
        mock_repos.trades.get_trade_by_id = AsyncMock(return_value=trade)

        sample_exit_result.tighter_stop_triggers = [(trade_id, 3.0)]
        service.check_exits = AsyncMock(return_value=sample_exit_result)

        await service.check_and_apply_exits(ticker="MES1", current_price=6045.0)

        # Short: stop = entry + stop_points = 6053.0
        mock_ibkr.modify_stop_order.assert_called_once_with(201, 6053.0)

    @pytest.mark.asyncio
    async def test_tighter_stop_skipped_when_paper(
        self, paper_service, mock_ibkr, sample_exit_result
    ):
        """Paper mode → no broker modification."""
        trade_id = uuid4()
        sample_exit_result.tighter_stop_triggers = [(trade_id, 5.0)]
        paper_service.check_exits = AsyncMock(return_value=sample_exit_result)

        await paper_service.check_and_apply_exits(ticker="MES1", current_price=6055.0)

        mock_ibkr.modify_stop_order.assert_not_called()


# =============================================================================
# check_live_orders() Tests
# =============================================================================


class TestCheckLiveOrders:
    """Tests for check_live_orders()."""

    @pytest.mark.asyncio
    async def test_returns_empty_when_paper(self, paper_service, mock_ibkr):
        """Paper mode → returns empty list."""
        result = await paper_service.check_live_orders("MES1")

        assert result == []
        mock_ibkr.get_order_status.assert_not_called()

    @pytest.mark.asyncio
    async def test_returns_empty_when_no_ibkr(self, mock_db_pool, mock_repos):
        """No IBKR client → returns empty list."""
        svc = TradeService(mock_db_pool, _CONFIG, ibkr_client=None)
        svc.repos = mock_repos
        svc.trade_repo = mock_repos.trades

        result = await svc.check_live_orders("MES1")

        assert result == []

    @pytest.mark.asyncio
    async def test_corrects_fill_price_in_db(self, service, mock_repos, mock_ibkr):
        """Fill price differs from entry → updates DB entry_price."""
        trade = make_trade(entry_order_id="500", entry_price=6050.0)
        updated_trade = make_trade(entry_order_id="500", entry_price=6050.25)
        mock_repos.trades.get_open_trades_by_ticker = AsyncMock(return_value=[trade])
        mock_repos.trades.update_entry_price = AsyncMock(return_value=updated_trade)
        mock_ibkr.get_order_status = AsyncMock(
            return_value={"status": "Filled", "avgFillPrice": 6050.25, "filled": 1, "remaining": 0}
        )

        result = await service.check_live_orders("MES1")

        mock_ibkr.get_order_status.assert_called_once_with(500)
        mock_repos.trades.update_entry_price.assert_called_once_with(trade["id"], 6050.25)
        assert len(result) == 1

    @pytest.mark.asyncio
    async def test_fill_correction_modifies_stop(self, service, mock_repos, mock_ibkr):
        """Fill price correction → recalculates and modifies broker stop."""
        trade = make_trade(
            entry_order_id="500",
            stop_order_id="501",
            entry_price=6050.0,
            exit_settings={"stop_loss_points": 10.0},
        )
        updated_trade = make_trade(
            entry_order_id="500",
            stop_order_id="501",
            entry_price=6050.50,
            exit_settings={"stop_loss_points": 10.0},
        )
        mock_repos.trades.get_open_trades_by_ticker = AsyncMock(return_value=[trade])
        mock_repos.trades.update_entry_price = AsyncMock(return_value=updated_trade)
        mock_ibkr.get_order_status = AsyncMock(
            return_value={"status": "Filled", "avgFillPrice": 6050.50, "filled": 1, "remaining": 0}
        )

        await service.check_live_orders("MES1")

        # Stop should be recalculated: 6050.50 - 10 = 6040.50
        mock_ibkr.modify_stop_order.assert_called_once_with(501, 6040.50)

    @pytest.mark.asyncio
    async def test_no_update_when_fill_matches_entry(self, service, mock_repos, mock_ibkr):
        """Fill price equals entry → no DB update."""
        trade = make_trade(entry_order_id="500", entry_price=6050.0)
        mock_repos.trades.get_open_trades_by_ticker = AsyncMock(return_value=[trade])
        mock_repos.trades.update_entry_price = AsyncMock()
        mock_ibkr.get_order_status = AsyncMock(
            return_value={"status": "Filled", "avgFillPrice": 6050.0, "filled": 1, "remaining": 0}
        )

        result = await service.check_live_orders("MES1")

        mock_repos.trades.update_entry_price.assert_not_called()
        assert result == []

    @pytest.mark.asyncio
    async def test_skips_trades_without_order_id(self, service, mock_repos, mock_ibkr):
        """Trades without entry_order_id → skipped."""
        trade = make_trade(entry_order_id=None)
        mock_repos.trades.get_open_trades_by_ticker = AsyncMock(return_value=[trade])

        result = await service.check_live_orders("MES1")

        assert result == []
        mock_ibkr.get_order_status.assert_not_called()

    @pytest.mark.asyncio
    async def test_stop_filled_closes_trade(self, service, mock_repos, mock_ibkr):
        """IBKR stop order filled → close_trade executes and closes DB trade."""
        trade = make_trade(entry_order_id="500", stop_order_id="501", entry_price=6050.0)
        closed_trade = {**trade, "status": "closed"}
        mock_repos.trades.get_open_trades_by_ticker = AsyncMock(return_value=[trade])
        # Mock repos needed by close_trade (let it run for real — no self-mock)
        mock_repos.trades.get_trade_by_id = AsyncMock(return_value=trade)
        mock_repos.trades.close_trade = AsyncMock(return_value=closed_trade)
        mock_repos.trades.get_partial_exits_pnl = AsyncMock(return_value=0.0)
        mock_repos.trades.get_next_exit_sequence = AsyncMock(return_value=1)
        mock_repos.trades.create_partial_exit = AsyncMock()

        # Entry order is Filled (no price difference), stop is also Filled
        def status_side_effect(order_id):
            if order_id == 500:
                return {"status": "Filled", "avgFillPrice": 6050.0, "filled": 1, "remaining": 0}
            if order_id == 501:
                return {"status": "Filled", "avgFillPrice": 6040.0, "filled": 1, "remaining": 0}
            return None

        mock_ibkr.get_order_status = AsyncMock(side_effect=status_side_effect)

        result = await service.check_live_orders("MES1")

        # close_trade ran for real — verify repo received correct exit price
        mock_repos.trades.close_trade.assert_called_once()
        repo_call_args = mock_repos.trades.close_trade.call_args[0]
        assert repo_call_args[0] == trade["id"]  # trade_id
        assert float(repo_call_args[1]["exit_price"]) == 6040.0  # stop fill price
        assert len(result) == 1

    @pytest.mark.asyncio
    async def test_stop_not_filled_does_nothing(self, service, mock_repos, mock_ibkr):
        """IBKR stop order still active → no DB close."""
        trade = make_trade(entry_order_id="500", stop_order_id="501", entry_price=6050.0)
        mock_repos.trades.get_open_trades_by_ticker = AsyncMock(return_value=[trade])
        mock_repos.trades.close_trade = AsyncMock()

        def status_side_effect(order_id):
            if order_id == 500:
                return {"status": "Filled", "avgFillPrice": 6050.0, "filled": 1, "remaining": 0}
            if order_id == 501:
                return {"status": "Submitted", "avgFillPrice": 0.0, "filled": 0, "remaining": 1}
            return None

        mock_ibkr.get_order_status = AsyncMock(side_effect=status_side_effect)

        result = await service.check_live_orders("MES1")

        mock_repos.trades.close_trade.assert_not_called()
        assert result == []


# =============================================================================
# reconcile_positions() Tests
# =============================================================================


class TestReconcilePositions:
    """Tests for TradeService.reconcile_positions()."""

    @pytest.mark.asyncio
    async def test_returns_none_when_no_ibkr(self, mock_db_pool, mock_repos):
        """No IBKR client → returns None."""
        svc = TradeService(mock_db_pool, _CONFIG, ibkr_client=None)
        svc.repos = mock_repos
        svc.trade_repo = mock_repos.trades

        result = await svc.reconcile_positions("MES1")

        assert result is None

    @pytest.mark.asyncio
    @patch("services.trading.trade_service.notify")
    async def test_no_discrepancy(self, mock_notify, service, mock_repos, mock_ibkr):
        """IBKR=2 long, DB=2 long → discrepancy=0, no notification."""
        mock_ibkr.get_positions = AsyncMock(
            return_value=[{"ticker": "MES1", "quantity": 2, "avg_cost": 6050.0}]
        )
        mock_repos.trades.get_open_trades_by_ticker = AsyncMock(
            return_value=[
                make_trade(entry_order_id="100", direction="long", quantity=1),
                make_trade(entry_order_id="101", direction="long", quantity=1),
            ]
        )

        result = await service.reconcile_positions("MES1")

        assert result == 0
        mock_notify.assert_not_called()

    @pytest.mark.asyncio
    @patch("services.trading.trade_service.notify")
    async def test_discrepancy_notifies(self, mock_notify, service, mock_repos, mock_ibkr):
        """IBKR=2, DB=1 → discrepancy=1, notify."""
        mock_ibkr.get_positions = AsyncMock(
            return_value=[{"ticker": "MES1", "quantity": 2, "avg_cost": 6050.0}]
        )
        mock_repos.trades.get_open_trades_by_ticker = AsyncMock(
            return_value=[make_trade(entry_order_id="100", direction="long", quantity=1)]
        )

        result = await service.reconcile_positions("MES1")

        assert result == 1
        mock_notify.assert_called_once()

    @pytest.mark.asyncio
    @patch("services.trading.trade_service.notify")
    async def test_skips_non_broker_trades(self, mock_notify, service, mock_repos, mock_ibkr):
        """Trades without entry_order_id are not counted in DB position."""
        mock_ibkr.get_positions = AsyncMock(return_value=[])
        mock_repos.trades.get_open_trades_by_ticker = AsyncMock(
            return_value=[
                make_trade(entry_order_id=None, direction="long", quantity=3),
            ]
        )

        result = await service.reconcile_positions("MES1")

        # IBKR=0, DB=0 (non-broker trade skipped) → no discrepancy
        assert result == 0
        mock_notify.assert_not_called()

    @pytest.mark.asyncio
    @patch("services.trading.trade_service.notify")
    async def test_short_positions(self, mock_notify, service, mock_repos, mock_ibkr):
        """Short positions → negative quantity on both sides."""
        mock_ibkr.get_positions = AsyncMock(
            return_value=[{"ticker": "MES1", "quantity": -1, "avg_cost": 6050.0}]
        )
        mock_repos.trades.get_open_trades_by_ticker = AsyncMock(
            return_value=[make_trade(entry_order_id="100", direction="short", quantity=1)]
        )

        result = await service.reconcile_positions("MES1")

        # IBKR=-1, DB=-1 → no discrepancy
        assert result == 0
        mock_notify.assert_not_called()
