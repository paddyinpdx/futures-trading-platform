"""
Unit tests for TradeService broker order integration.

Tests the broker order wiring in trade lifecycle methods
(open, close, tighter stop, partial close, EOD).
IBKRClient is mocked at the boundary.
"""

from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from domain.types import TradeRow
from schemas.system_config import SystemConfig
from services.trading.trade_service import TradeService

# =============================================================================
# Fixtures
# =============================================================================

_CONFIG = SystemConfig()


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
    ibkr.place_limit_order = AsyncMock(return_value=102)
    ibkr.modify_stop_order = AsyncMock(return_value=True)
    ibkr.modify_limit_order = AsyncMock(return_value=True)
    ibkr.cancel_order = AsyncMock(return_value=True)
    ibkr.cancel_all_open_orders = AsyncMock(return_value=0)
    ibkr.get_order_status = AsyncMock(return_value=None)
    return ibkr


@pytest.fixture
def service(mock_db_pool, mock_repos, mock_ibkr):
    """TradeService wired with mock repos and IBKR client."""
    svc = TradeService(mock_db_pool, _CONFIG, ibkr_client=mock_ibkr, ibkr_mode="live")
    svc.repos = mock_repos
    svc.trade_repo = mock_repos.trades
    return svc


@pytest.fixture
def paper_service(mock_db_pool, mock_repos, mock_ibkr):
    """TradeService without IBKR client (no broker interaction)."""
    svc = TradeService(mock_db_pool, _CONFIG, ibkr_client=None)
    svc.repos = mock_repos
    svc.trade_repo = mock_repos.trades
    return svc


def make_trade(
    *,
    trade_id=None,
    ticker: str = "MES",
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
        "tp_order_ids": {},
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
        entry_oid, stop_oid, _tp_oids = await service._place_broker_orders_for_trade(trade, 6040.0)

        assert entry_oid == 100
        assert stop_oid == 101
        mock_ibkr.place_market_order.assert_called_once_with("MES", "BUY", 1)
        mock_ibkr.place_stop_order.assert_called_once_with("MES", "SELL", 1, 6040.0)

    @pytest.mark.asyncio
    async def test_places_entry_and_stop_for_short(self, service, mock_ibkr):
        """Short trade → SELL entry + BUY stop."""
        trade = make_trade(direction="short", entry_price=6050.0)
        entry_oid, stop_oid, _tp_oids = await service._place_broker_orders_for_trade(trade, 6060.0)

        assert entry_oid == 100
        assert stop_oid == 101
        mock_ibkr.place_market_order.assert_called_once_with("MES", "SELL", 1)
        mock_ibkr.place_stop_order.assert_called_once_with("MES", "BUY", 1, 6060.0)

    @pytest.mark.asyncio
    async def test_no_stop_when_no_stop_price(self, service, mock_ibkr):
        """No stop_price → entry only, no stop order."""
        trade = make_trade(direction="long")
        entry_oid, stop_oid, _tp_oids = await service._place_broker_orders_for_trade(trade, None)

        assert entry_oid == 100
        assert stop_oid is None
        mock_ibkr.place_stop_order.assert_not_called()

    @pytest.mark.asyncio
    async def test_entry_failure_returns_none_none(self, mock_db_pool, mock_repos, mock_ibkr):
        """Entry order fails → returns (None, None), no stop placed."""
        mock_ibkr.place_market_order = AsyncMock(return_value=None)
        svc = TradeService(mock_db_pool, _CONFIG, ibkr_client=mock_ibkr, ibkr_mode="live")
        svc.repos = mock_repos
        svc.trade_repo = mock_repos.trades

        trade = make_trade(direction="long")
        entry_oid, stop_oid, _tp_oids = await svc._place_broker_orders_for_trade(trade, 6040.0)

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
        svc = TradeService(mock_db_pool, _CONFIG, ibkr_client=mock_ibkr, ibkr_mode="live")
        svc.repos = mock_repos
        svc.trade_repo = mock_repos.trades

        trade = make_trade(direction="long")
        entry_oid, stop_oid, _tp_oids = await svc._place_broker_orders_for_trade(trade, 6040.0)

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
        svc = TradeService(mock_db_pool, _CONFIG, ibkr_client=mock_ibkr, ibkr_mode="live")
        svc.repos = mock_repos
        svc.trade_repo = mock_repos.trades

        trade = make_trade(direction="long")
        entry_oid, stop_oid, _tp_oids = await svc._place_broker_orders_for_trade(trade, 6040.0)

        assert entry_oid == 100
        assert stop_oid == 201
        assert mock_ibkr.place_stop_order.call_count == 2
        mock_sleep.assert_called_once_with(1)
        mock_notify.assert_not_called()

    @pytest.mark.asyncio
    async def test_not_connected_returns_none_none(self, mock_db_pool, mock_repos, mock_ibkr):
        """IBKR not connected → returns (None, None)."""
        mock_ibkr.is_connected.return_value = False
        svc = TradeService(mock_db_pool, _CONFIG, ibkr_client=mock_ibkr, ibkr_mode="live")
        svc.repos = mock_repos
        svc.trade_repo = mock_repos.trades

        trade = make_trade(direction="long")
        entry_oid, stop_oid, _tp_oids = await svc._place_broker_orders_for_trade(trade, 6040.0)

        assert entry_oid is None
        assert stop_oid is None

    @pytest.mark.asyncio
    async def test_limit_entry_when_entry_limit_price_set(self, service, mock_ibkr):
        """entry_limit_price set → places limit order instead of market."""
        trade = make_trade(direction="long", entry_price=6050.0)
        entry_oid, stop_oid, _tp_oids = await service._place_broker_orders_for_trade(
            trade, 6040.0, entry_limit_price=6045.0
        )

        assert entry_oid == 102
        assert stop_oid == 101
        mock_ibkr.place_market_order.assert_not_called()
        mock_ibkr.place_limit_order.assert_any_call("MES", "BUY", 1, 6045.0)

    @pytest.mark.asyncio
    async def test_market_entry_when_no_limit_price(self, service, mock_ibkr):
        """No entry_limit_price → places market order (default behavior)."""
        trade = make_trade(direction="long", entry_price=6050.0)
        entry_oid, _stop_oid, _tp_oids = await service._place_broker_orders_for_trade(trade, 6040.0)

        assert entry_oid == 100
        mock_ibkr.place_market_order.assert_called_once_with("MES", "BUY", 1)

    @pytest.mark.asyncio
    async def test_limit_entry_failure_returns_none(self, mock_db_pool, mock_repos, mock_ibkr):
        """Limit entry order fails → returns (None, None), no stop placed."""
        mock_ibkr.place_limit_order = AsyncMock(return_value=None)
        svc = TradeService(mock_db_pool, _CONFIG, ibkr_client=mock_ibkr, ibkr_mode="live")
        svc.repos = mock_repos
        svc.trade_repo = mock_repos.trades

        trade = make_trade(direction="long")
        entry_oid, stop_oid, _tp_oids = await svc._place_broker_orders_for_trade(
            trade, 6040.0, entry_limit_price=6045.0
        )

        assert entry_oid is None
        assert stop_oid is None
        mock_ibkr.place_market_order.assert_not_called()
        mock_ibkr.place_stop_order.assert_not_called()


# =============================================================================
# _cancel_broker_orders_for_trade() Tests
# =============================================================================


class TestCancelBrokerOrdersForTrade:
    """Tests for broker order cancellation on trade close."""

    @pytest.mark.asyncio
    async def test_cancels_stop_and_places_exit(self, service, mock_ibkr):
        """Close long trade → cancel stop + SELL exit → returns True."""
        trade = make_trade(direction="long", stop_order_id="101", entry_order_id="100")
        result = await service._cancel_broker_orders_for_trade(trade)

        assert result is True
        mock_ibkr.cancel_order.assert_called_once_with(101)
        mock_ibkr.place_market_order.assert_called_once_with("MES", "SELL", 1)

    @pytest.mark.asyncio
    async def test_cancels_stop_and_places_exit_short(self, service, mock_ibkr):
        """Close short trade → cancel stop + BUY exit → returns True."""
        trade = make_trade(direction="short", stop_order_id="102", entry_order_id="100")
        result = await service._cancel_broker_orders_for_trade(trade)

        assert result is True
        mock_ibkr.cancel_order.assert_called_once_with(102)
        mock_ibkr.place_market_order.assert_called_once_with("MES", "BUY", 1)

    @pytest.mark.asyncio
    async def test_no_stop_order_only_places_exit(self, service, mock_ibkr):
        """No stop_order_id → skip cancel, still places exit."""
        trade = make_trade(direction="long", stop_order_id=None, entry_order_id="100")
        result = await service._cancel_broker_orders_for_trade(trade)

        assert result is True
        mock_ibkr.cancel_order.assert_not_called()
        mock_ibkr.place_market_order.assert_called_once()

    @pytest.mark.asyncio
    async def test_not_connected_returns_true(self, mock_db_pool, mock_repos, mock_ibkr):
        """IBKR not connected → returns True (nothing to cancel, proceed with DB close)."""
        mock_ibkr.is_connected.return_value = False
        svc = TradeService(mock_db_pool, _CONFIG, ibkr_client=mock_ibkr, ibkr_mode="live")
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
        svc = TradeService(mock_db_pool, _CONFIG, ibkr_client=mock_ibkr, ibkr_mode="live")
        svc.repos = mock_repos
        svc.trade_repo = mock_repos.trades

        trade = make_trade(direction="long", stop_order_id="101", entry_order_id="100")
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
        svc = TradeService(mock_db_pool, _CONFIG, ibkr_client=mock_ibkr, ibkr_mode="live")
        svc.repos = mock_repos
        svc.trade_repo = mock_repos.trades

        trade = make_trade(direction="long", stop_order_id="101", entry_order_id="100")
        result = await svc._cancel_broker_orders_for_trade(trade)

        assert result is True
        assert mock_ibkr.place_market_order.call_count == 2
        mock_sleep.assert_called_once_with(1)
        mock_notify.assert_not_called()

    @pytest.mark.asyncio
    async def test_persists_exit_order_id(self, service, mock_repos, mock_ibkr):
        """Successful exit order → appends order ID to trade's exit_order_ids."""
        mock_ibkr.place_market_order = AsyncMock(return_value=500)
        mock_repos.trades.append_exit_order_id = AsyncMock()

        trade = make_trade(direction="long", stop_order_id="101", entry_order_id="100")
        result = await service._cancel_broker_orders_for_trade(trade)

        assert result is True
        mock_repos.trades.append_exit_order_id.assert_called_once_with(trade["id"], "500")

    @pytest.mark.asyncio
    @patch("services.trading.trade_service.asyncio.sleep", new_callable=AsyncMock)
    @patch("services.trading.trade_service.notify")
    async def test_does_not_persist_exit_order_id_on_failure(
        self, mock_notify, mock_sleep, mock_db_pool, mock_repos, mock_ibkr
    ):
        """Exit order fails → does NOT persist exit order ID."""
        mock_ibkr.place_market_order = AsyncMock(return_value=None)
        mock_repos.trades.append_exit_order_id = AsyncMock()
        svc = TradeService(mock_db_pool, _CONFIG, ibkr_client=mock_ibkr, ibkr_mode="live")
        svc.repos = mock_repos
        svc.trade_repo = mock_repos.trades

        trade = make_trade(direction="long", stop_order_id="101", entry_order_id="100")
        await svc._cancel_broker_orders_for_trade(trade)

        mock_repos.trades.append_exit_order_id.assert_not_called()

    @pytest.mark.asyncio
    async def test_skips_broker_for_paper_trade(self, service, mock_ibkr):
        """Trade without entry_order_id → no IBKR orders, returns True."""
        trade = make_trade(direction="long", stop_order_id="101", entry_order_id=None)
        result = await service._cancel_broker_orders_for_trade(trade)

        assert result is True
        mock_ibkr.cancel_order.assert_not_called()
        mock_ibkr.place_market_order.assert_not_called()

    @pytest.mark.asyncio
    async def test_skips_broker_for_empty_entry_order_id(self, service, mock_ibkr):
        """Trade with empty string entry_order_id → no IBKR orders."""
        trade = make_trade(direction="short", stop_order_id="102", entry_order_id="")
        result = await service._cancel_broker_orders_for_trade(trade)

        assert result is True
        mock_ibkr.cancel_order.assert_not_called()
        mock_ibkr.place_market_order.assert_not_called()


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
        svc = TradeService(mock_db_pool, _CONFIG, ibkr_client=mock_ibkr, ibkr_mode="live")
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
        """Broker exit succeeds → close_trade enters closing state (defers to fill confirmation)."""
        trade = make_trade(
            direction="long",
            entry_order_id="100",
            stop_order_id="101",
            entry_price=6050.0,
        )
        closing_trade = {**trade, "status": "closing"}
        mock_repos.trades.get_trade_by_id = AsyncMock(return_value=trade)
        mock_repos.trades.set_closing = AsyncMock()
        # After set_closing, get_trade_by_id returns closing state
        mock_repos.trades.get_trade_by_id = AsyncMock(side_effect=[trade, closing_trade])

        result = await service.close_trade(trade["id"], 6060.0, "take_profit")

        assert result is not None
        assert result["status"] == "closing"

        # Verify set_closing was called (NOT close_trade — that's deferred to finalize_close)
        mock_repos.trades.set_closing.assert_called_once()
        call_args = mock_repos.trades.set_closing.call_args[0]
        assert call_args[0] == trade["id"]  # trade_id
        assert call_args[2] == "take_profit"  # exit reason

        # close_trade should NOT have been called (deferred to fill confirmation)
        mock_repos.trades.close_trade.assert_not_called()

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
        result.partial_close_exits = []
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

        # Trigger tighter stop — absolute stop price (entry 6050 - 5 pts = 6045)
        sample_exit_result.tighter_stop_triggers = [(trade_id, 6045.0)]
        service.check_exits = AsyncMock(return_value=sample_exit_result)

        await service.check_and_apply_exits(ticker="MES", current_price=6055.0)

        mock_ibkr.modify_stop_order.assert_called_once_with(200, 6045.0, new_quantity=None)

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

        # Short: stop = entry + 3 pts = 6053.0
        sample_exit_result.tighter_stop_triggers = [(trade_id, 6053.0)]
        service.check_exits = AsyncMock(return_value=sample_exit_result)

        await service.check_and_apply_exits(ticker="MES", current_price=6045.0)

        mock_ibkr.modify_stop_order.assert_called_once_with(201, 6053.0, new_quantity=None)

    @pytest.mark.asyncio
    async def test_tighter_stop_skipped_when_paper(
        self, paper_service, mock_ibkr, sample_exit_result
    ):
        """Paper mode → no broker modification."""
        trade_id = uuid4()
        sample_exit_result.tighter_stop_triggers = [(trade_id, 6045.0)]
        paper_service.check_exits = AsyncMock(return_value=sample_exit_result)

        await paper_service.check_and_apply_exits(ticker="MES", current_price=6055.0)

        mock_ibkr.modify_stop_order.assert_not_called()


# =============================================================================
# check_live_orders() Tests
# =============================================================================


class TestCheckLiveOrders:
    """Tests for check_live_orders()."""

    @pytest.mark.asyncio
    async def test_returns_empty_when_paper(self, paper_service, mock_ibkr):
        """Paper mode → returns empty list."""
        result = await paper_service.check_live_orders("MES")

        assert result == []
        mock_ibkr.get_order_status.assert_not_called()

    @pytest.mark.asyncio
    async def test_returns_empty_when_no_ibkr(self, mock_db_pool, mock_repos):
        """No IBKR client → returns empty list."""
        svc = TradeService(mock_db_pool, _CONFIG, ibkr_client=None)
        svc.repos = mock_repos
        svc.trade_repo = mock_repos.trades

        result = await svc.check_live_orders("MES")

        assert result == []

    @pytest.mark.asyncio
    async def test_corrects_fill_price_in_db(self, service, mock_repos, mock_ibkr):
        """Fill price differs from entry → updates DB but does NOT return trade as closed."""
        trade = make_trade(entry_order_id="500", entry_price=6050.0)
        updated_trade = make_trade(entry_order_id="500", entry_price=6050.25)
        mock_repos.trades.get_open_trades_by_ticker = AsyncMock(return_value=[trade])
        mock_repos.trades.update_entry_price = AsyncMock(return_value=updated_trade)
        mock_ibkr.get_order_status = AsyncMock(
            return_value={"status": "Filled", "avgFillPrice": 6050.25, "filled": 1, "remaining": 0}
        )

        result = await service.check_live_orders("MES")

        mock_ibkr.get_order_status.assert_called_once_with(500)
        mock_repos.trades.update_entry_price.assert_called_once_with(trade["id"], 6050.25)
        # Entry price correction should NOT appear in return list — trade is still open.
        # Callers treat returned trades as closed (TTS announcement, WebSocket).
        assert result == []

    @pytest.mark.asyncio
    async def test_fill_correction_modifies_stop(self, service, mock_repos, mock_ibkr):
        """Fill price correction → shifts stop by same delta as entry correction."""
        trade = make_trade(
            entry_order_id="500",
            stop_order_id="501",
            entry_price=6050.0,
            exit_settings={"stop_loss": {"price": 6040.0}},
        )
        updated_trade = make_trade(
            entry_order_id="500",
            stop_order_id="501",
            entry_price=6050.50,
            exit_settings={"stop_loss": {"price": 6040.0}},
        )
        mock_repos.trades.get_open_trades_by_ticker = AsyncMock(return_value=[trade])
        mock_repos.trades.update_entry_price = AsyncMock(return_value=updated_trade)
        mock_repos.trades.update_trade_stop_price = AsyncMock(return_value=None)
        mock_ibkr.get_order_status = AsyncMock(
            return_value={"status": "Filled", "avgFillPrice": 6050.50, "filled": 1, "remaining": 0}
        )

        await service.check_live_orders("MES")

        # Stop shifted by +0.50 (same delta as entry): 6040.0 + 0.50 = 6040.50
        mock_ibkr.modify_stop_order.assert_called_once_with(501, 6040.50, new_quantity=None)

    @pytest.mark.asyncio
    async def test_no_update_when_fill_matches_entry(self, service, mock_repos, mock_ibkr):
        """Fill price equals entry → no DB update."""
        trade = make_trade(entry_order_id="500", entry_price=6050.0)
        mock_repos.trades.get_open_trades_by_ticker = AsyncMock(return_value=[trade])
        mock_repos.trades.update_entry_price = AsyncMock()
        mock_ibkr.get_order_status = AsyncMock(
            return_value={"status": "Filled", "avgFillPrice": 6050.0, "filled": 1, "remaining": 0}
        )

        result = await service.check_live_orders("MES")

        mock_repos.trades.update_entry_price.assert_not_called()
        assert result == []

    @pytest.mark.asyncio
    async def test_skips_trades_without_order_id(self, service, mock_repos, mock_ibkr):
        """Trades without entry_order_id → skipped."""
        trade = make_trade(entry_order_id=None)
        mock_repos.trades.get_open_trades_by_ticker = AsyncMock(return_value=[trade])

        result = await service.check_live_orders("MES")

        assert result == []
        mock_ibkr.get_order_status.assert_not_called()

    @pytest.mark.asyncio
    async def test_stop_filled_enters_closing_state(self, service, mock_repos, mock_ibkr):
        """IBKR stop order filled → close_trade enters closing state (defers to fill confirmation)."""
        trade = make_trade(entry_order_id="500", stop_order_id="501", entry_price=6050.0)
        closing_trade = {**trade, "status": "closing"}
        mock_repos.trades.get_open_trades_by_ticker = AsyncMock(return_value=[trade])
        mock_repos.trades.get_trade_by_id = AsyncMock(side_effect=[trade, closing_trade])
        mock_repos.trades.set_closing = AsyncMock()

        # Entry order is Filled (no price difference), stop is also Filled
        def status_side_effect(order_id):
            if order_id == 500:
                return {"status": "Filled", "avgFillPrice": 6050.0, "filled": 1, "remaining": 0}
            if order_id == 501:
                return {"status": "Filled", "avgFillPrice": 6040.0, "filled": 1, "remaining": 0}
            return None

        mock_ibkr.get_order_status = AsyncMock(side_effect=status_side_effect)

        result = await service.check_live_orders("MES")

        # close_trade enters closing state — set_closing called with stop_loss reason
        mock_repos.trades.set_closing.assert_called_once()
        call_args = mock_repos.trades.set_closing.call_args[0]
        assert call_args[0] == trade["id"]
        assert call_args[2] == "stop_loss"

        # close_trade should NOT have been called directly (deferred to fill confirmation)
        mock_repos.trades.close_trade.assert_not_called()

        # check_live_orders returns closing trades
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

        result = await service.check_live_orders("MES")

        mock_repos.trades.close_trade.assert_not_called()
        assert result == []
