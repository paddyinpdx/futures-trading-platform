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
    ibkr.place_bracket_order = AsyncMock(
        return_value={
            "ok": True,
            "entry_order_id": 100,
            "stop_order_id": 101,
            "tp_order_ids": {
                "201": {"target_index": 0, "level": "rvw_w", "quantity": 1},
                "202": {"target_index": 1, "level": "pdh", "quantity": 1},
            },
            "error": None,
        }
    )
    ibkr.modify_stop_order = AsyncMock(return_value=True)
    ibkr.modify_limit_order = AsyncMock(return_value=True)
    ibkr.cancel_order = AsyncMock(return_value=True)
    ibkr.cancel_all_open_orders = AsyncMock(return_value=0)
    ibkr.get_order_status = AsyncMock(return_value=None)
    # Position-direction guard fails open by default so existing close-path
    # tests don't need to set up positions; guard tests override per-case.
    ibkr.get_positions = AsyncMock(side_effect=RuntimeError("test default: guard fails open"))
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


def _exit_settings_with_two_tps(tp1_price=6060.0, tp2_price=6070.0, qty1=1, qty2=1):
    """Default bracket-compliant exit_settings: 2 qty>0 targets + stop_loss.price."""
    return {
        "stop_loss": {"price": 6040.0},
        "targets": [
            {
                "points": abs(tp1_price - 6050.0),
                "quantity": qty1,
                "level": "poc",
                "level_price": tp1_price,
                "origin": "auto",
                "status": "pending",
            },
            {
                "points": abs(tp2_price - 6050.0),
                "quantity": qty2,
                "level": "vah",
                "level_price": tp2_price,
                "origin": "auto",
                "status": "pending",
            },
        ],
    }


class TestPlaceBrokerOrdersForTrade:
    """Tests for the broker order placement helper — native bracket flow."""

    @pytest.mark.asyncio
    async def test_calls_place_bracket_order_once_for_long(self, service, mock_ibkr):
        """Entry + stop + 2 TPs go as a single bracket submission, not 4 separate calls."""
        trade = make_trade(
            direction="long",
            entry_price=6050.0,
            quantity=2,
            exit_settings=_exit_settings_with_two_tps(),
        )

        entry_oid, stop_oid, tp_oids = await service._place_broker_orders_for_trade(trade, 6040.0)

        assert entry_oid == 100
        assert stop_oid == 101
        assert set(tp_oids.keys()) == {"201", "202"}
        mock_ibkr.place_bracket_order.assert_called_once()
        mock_ibkr.place_market_order.assert_not_called()
        mock_ibkr.place_stop_order.assert_not_called()
        mock_ibkr.place_limit_order.assert_not_called()

    @pytest.mark.asyncio
    async def test_bracket_kwargs_for_long(self, service, mock_ibkr):
        """Long trade → direction=long, entry_type=market, 2 TP slots, stop_price present."""
        trade = make_trade(
            direction="long",
            entry_price=6050.0,
            quantity=2,
            exit_settings=_exit_settings_with_two_tps(),
        )

        await service._place_broker_orders_for_trade(trade, 6040.0)

        kwargs = mock_ibkr.place_bracket_order.call_args.kwargs
        assert kwargs["ticker"] == "MES"
        assert kwargs["direction"] == "long"
        assert kwargs["quantity"] == 2
        assert kwargs["entry_type"] == "market"
        assert kwargs["stop_price"] == 6040.0
        assert kwargs["entry_limit_price"] is None
        assert len(kwargs["tp_slots"]) == 2
        # OCA group is derived from the trade UUID's first 8 chars
        assert kwargs["oca_group"] == f"kx_{str(trade['id'])[:8]}"

    @pytest.mark.asyncio
    async def test_bracket_kwargs_for_short(self, service, mock_ibkr):
        trade = make_trade(
            direction="short",
            entry_price=6050.0,
            quantity=2,
            exit_settings=_exit_settings_with_two_tps(tp1_price=6040.0, tp2_price=6030.0),
        )

        await service._place_broker_orders_for_trade(trade, 6060.0)

        kwargs = mock_ibkr.place_bracket_order.call_args.kwargs
        assert kwargs["direction"] == "short"
        assert kwargs["stop_price"] == 6060.0

    @pytest.mark.asyncio
    async def test_tp_slot_prices_use_level_price_when_set(self, service, mock_ibkr):
        """Each slot's price = level_price (absolute), not points + entry."""
        trade = make_trade(
            direction="long",
            entry_price=6050.0,
            quantity=2,
            exit_settings=_exit_settings_with_two_tps(tp1_price=6060.5, tp2_price=6075.25),
        )

        await service._place_broker_orders_for_trade(trade, 6040.0)

        tp_slots = mock_ibkr.place_bracket_order.call_args.kwargs["tp_slots"]
        prices = sorted(s["price"] for s in tp_slots)
        assert prices == [6060.5, 6075.25]

    @pytest.mark.asyncio
    async def test_tp_slot_prices_resolved_from_points_when_no_level_price(
        self, service, mock_ibkr
    ):
        """Placeholder / fallback targets lack level_price; price = entry +/- points."""
        exit_settings = {
            "stop_loss": {"price": 6040.0},
            "targets": [
                {
                    "points": 30.0,
                    "quantity": 1,
                    "level": "custom",
                    "origin": "manual",
                    "status": "pending",
                },
                {
                    "points": 1500.0,
                    "quantity": 1,
                    "level": "placeholder",
                    "origin": "placeholder",
                    "status": "pending",
                },
            ],
        }
        trade = make_trade(
            direction="long",
            entry_price=6050.0,
            quantity=2,
            exit_settings=exit_settings,
        )

        await service._place_broker_orders_for_trade(trade, 6040.0)

        tp_slots = mock_ibkr.place_bracket_order.call_args.kwargs["tp_slots"]
        prices = sorted(s["price"] for s in tp_slots)
        assert prices == [6080.0, 7550.0]  # 6050+30 and 6050+1500

    @pytest.mark.asyncio
    async def test_short_tp_price_resolution_subtracts_points(self, service, mock_ibkr):
        exit_settings = {
            "stop_loss": {"price": 6060.0},
            "targets": [
                {
                    "points": 30.0,
                    "quantity": 1,
                    "level": "custom",
                    "origin": "manual",
                    "status": "pending",
                },
                {
                    "points": 1500.0,
                    "quantity": 1,
                    "level": "placeholder",
                    "origin": "placeholder",
                    "status": "pending",
                },
            ],
        }
        trade = make_trade(
            direction="short",
            entry_price=6050.0,
            quantity=2,
            exit_settings=exit_settings,
        )

        await service._place_broker_orders_for_trade(trade, 6060.0)

        tp_slots = mock_ibkr.place_bracket_order.call_args.kwargs["tp_slots"]
        prices = sorted(s["price"] for s in tp_slots)
        assert prices == [4550.0, 6020.0]  # 6050-1500 and 6050-30

    @pytest.mark.asyncio
    async def test_tp_slots_carry_level_metadata(self, service, mock_ibkr):
        trade = make_trade(
            direction="long",
            entry_price=6050.0,
            quantity=2,
            exit_settings=_exit_settings_with_two_tps(),
        )

        await service._place_broker_orders_for_trade(trade, 6040.0)

        tp_slots = mock_ibkr.place_bracket_order.call_args.kwargs["tp_slots"]
        levels = sorted(s["level"] for s in tp_slots)
        assert levels == ["poc", "vah"]

    @pytest.mark.asyncio
    async def test_limit_entry_when_entry_limit_price_set(self, service, mock_ibkr):
        trade = make_trade(
            direction="long",
            entry_price=6050.0,
            quantity=2,
            exit_settings=_exit_settings_with_two_tps(),
        )

        await service._place_broker_orders_for_trade(trade, 6040.0, entry_limit_price=6045.0)

        kwargs = mock_ibkr.place_bracket_order.call_args.kwargs
        assert kwargs["entry_type"] == "limit"
        assert kwargs["entry_limit_price"] == 6045.0

    @pytest.mark.asyncio
    async def test_market_entry_when_no_limit_price(self, service, mock_ibkr):
        trade = make_trade(
            direction="long",
            entry_price=6050.0,
            quantity=2,
            exit_settings=_exit_settings_with_two_tps(),
        )

        await service._place_broker_orders_for_trade(trade, 6040.0)

        kwargs = mock_ibkr.place_bracket_order.call_args.kwargs
        assert kwargs["entry_type"] == "market"
        assert kwargs["entry_limit_price"] is None

    @pytest.mark.asyncio
    async def test_bracket_failure_returns_empty(self, mock_db_pool, mock_repos, mock_ibkr):
        """Bracket placement fails → (None, None, {}), trade needs cancellation upstream."""
        mock_ibkr.place_bracket_order = AsyncMock(
            return_value={
                "ok": False,
                "entry_order_id": None,
                "stop_order_id": None,
                "tp_order_ids": {},
                "error": "placement_error:connection dropped",
            }
        )
        svc = TradeService(mock_db_pool, _CONFIG, ibkr_client=mock_ibkr, ibkr_mode="live")
        svc.repos = mock_repos
        svc.trade_repo = mock_repos.trades

        trade = make_trade(
            direction="long",
            entry_price=6050.0,
            quantity=2,
            exit_settings=_exit_settings_with_two_tps(),
        )

        with patch("services.trading.trade_service.notify") as mock_notify:
            entry_oid, stop_oid, tp_oids = await svc._place_broker_orders_for_trade(trade, 6040.0)

        assert entry_oid is None
        assert stop_oid is None
        assert tp_oids == {}
        mock_notify.assert_called_once()
        assert "Bracket placement failed" in mock_notify.call_args[0][0]

    @pytest.mark.asyncio
    async def test_not_connected_returns_none_none(self, mock_db_pool, mock_repos, mock_ibkr):
        """IBKR not connected → returns (None, None, {})."""
        mock_ibkr.is_connected.return_value = False
        svc = TradeService(mock_db_pool, _CONFIG, ibkr_client=mock_ibkr, ibkr_mode="live")
        svc.repos = mock_repos
        svc.trade_repo = mock_repos.trades

        trade = make_trade(
            direction="long",
            entry_price=6050.0,
            quantity=2,
            exit_settings=_exit_settings_with_two_tps(),
        )
        entry_oid, stop_oid, tp_oids = await svc._place_broker_orders_for_trade(trade, 6040.0)

        assert entry_oid is None
        assert stop_oid is None
        assert tp_oids == {}
        mock_ibkr.place_bracket_order.assert_not_called()

    @pytest.mark.asyncio
    async def test_missing_stop_price_raises(self, service):
        """Bracket invariant requires stop_price; None raises."""
        trade = make_trade(
            direction="long",
            entry_price=6050.0,
            quantity=2,
            exit_settings=_exit_settings_with_two_tps(),
        )
        with pytest.raises(ValueError, match="stop_price"):
            await service._place_broker_orders_for_trade(trade, None)

    @pytest.mark.asyncio
    async def test_missing_exit_settings_raises(self, service):
        """Trade without exit_settings cannot be bracketed."""
        trade = make_trade(direction="long", entry_price=6050.0, quantity=2)
        with pytest.raises(ValueError, match="exit_settings"):
            await service._place_broker_orders_for_trade(trade, 6040.0)

    @pytest.mark.asyncio
    async def test_wrong_target_count_raises(self, service):
        """One or three qty>0 targets violate the bracket invariant and raise."""
        exit_settings = {
            "stop_loss": {"price": 6040.0},
            "targets": [
                {
                    "points": 10,
                    "quantity": 2,  # full qty → only 1 real slot
                    "level": "poc",
                    "level_price": 6060.0,
                    "origin": "auto",
                    "status": "pending",
                },
            ],
        }
        trade = make_trade(
            direction="long",
            entry_price=6050.0,
            quantity=2,
            exit_settings=exit_settings,
        )
        with pytest.raises(ValueError, match="Bracket invariant"):
            await service._place_broker_orders_for_trade(trade, 6040.0)

    @pytest.mark.asyncio
    async def test_persists_tp_order_ids_and_target_order_id(self, service, mock_ibkr, mock_repos):
        """After successful bracket, update_trade_targets + update_tp_order_ids called.

        Also verifies each target's order_id is set on the stored target list.
        """
        trade = make_trade(
            direction="long",
            entry_price=6050.0,
            quantity=2,
            exit_settings=_exit_settings_with_two_tps(),
        )

        await service._place_broker_orders_for_trade(trade, 6040.0)

        mock_repos.trades.update_trade_targets.assert_called_once()
        mock_repos.trades.update_tp_order_ids.assert_called_once()

        persisted_targets = mock_repos.trades.update_trade_targets.call_args.args[1]
        order_ids = {t.get("order_id") for t in persisted_targets if "order_id" in t}
        assert order_ids == {"201", "202"}

    @pytest.mark.asyncio
    async def test_entry_action_long_is_buy(self, service, mock_ibkr):
        trade = make_trade(
            direction="long",
            entry_price=6050.0,
            quantity=2,
            exit_settings=_exit_settings_with_two_tps(),
        )
        await service._place_broker_orders_for_trade(trade, 6040.0)

        # Verified indirectly via direction kwarg — the client layer
        # derives action. Assert direction carried through.
        assert mock_ibkr.place_bracket_order.call_args.kwargs["direction"] == "long"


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
# Position-direction guard on the manual close path
# =============================================================================


class TestPositionDirectionGuard:
    """
    _cancel_broker_orders_for_trade aborts when closing would flip the IBKR
    net position past zero (regression for the Apr 26 leftover-short bug).
    """

    @pytest.mark.asyncio
    @patch("services.trading.trade_service.notify")
    async def test_aborts_when_ibkr_flat_for_long_close(self, mock_notify, service, mock_ibkr):
        """Long trade close, but IBKR position is flat → abort, no cancels, no exit."""
        mock_ibkr.get_positions = AsyncMock(return_value=[])

        trade = make_trade(direction="long", stop_order_id="101", entry_order_id="100")
        result = await service._cancel_broker_orders_for_trade(trade)

        assert result is False
        # Critical: protective orders are NOT cancelled when guard aborts
        mock_ibkr.cancel_order.assert_not_called()
        mock_ibkr.place_market_order.assert_not_called()
        mock_notify.assert_called_once()
        assert "blocked" in mock_notify.call_args[0][0]

    @pytest.mark.asyncio
    @patch("services.trading.trade_service.notify")
    async def test_aborts_when_ibkr_short_for_long_close(self, mock_notify, service, mock_ibkr):
        """Long close but IBKR is already short → abort (would extend short)."""
        mock_ibkr.get_positions = AsyncMock(
            return_value=[{"ticker": "MES", "quantity": -1, "avg_cost": 0.0, "unrealized_pnl": 0.0}]
        )

        trade = make_trade(direction="long", stop_order_id="101", entry_order_id="100")
        result = await service._cancel_broker_orders_for_trade(trade)

        assert result is False
        mock_ibkr.place_market_order.assert_not_called()

    @pytest.mark.asyncio
    @patch("services.trading.trade_service.notify")
    async def test_aborts_when_ibkr_flat_for_short_close(self, mock_notify, service, mock_ibkr):
        """Short trade close, but IBKR is flat → abort (BUY would open a long)."""
        mock_ibkr.get_positions = AsyncMock(return_value=[])

        trade = make_trade(direction="short", stop_order_id="102", entry_order_id="100")
        result = await service._cancel_broker_orders_for_trade(trade)

        assert result is False
        mock_ibkr.place_market_order.assert_not_called()

    @pytest.mark.asyncio
    async def test_proceeds_when_ibkr_position_matches_long(self, service, mock_ibkr):
        """Long close, IBKR holds matching long → guard passes, exit placed."""
        mock_ibkr.get_positions = AsyncMock(
            return_value=[{"ticker": "MES", "quantity": 1, "avg_cost": 0.0, "unrealized_pnl": 0.0}]
        )

        trade = make_trade(direction="long", stop_order_id="101", entry_order_id="100")
        result = await service._cancel_broker_orders_for_trade(trade)

        assert result is True
        mock_ibkr.place_market_order.assert_called_once_with("MES", "SELL", 1)

    @pytest.mark.asyncio
    async def test_proceeds_when_ibkr_position_matches_short(self, service, mock_ibkr):
        """Short close, IBKR holds matching short → guard passes, BUY exit placed."""
        mock_ibkr.get_positions = AsyncMock(
            return_value=[{"ticker": "MES", "quantity": -1, "avg_cost": 0.0, "unrealized_pnl": 0.0}]
        )

        trade = make_trade(direction="short", stop_order_id="102", entry_order_id="100")
        result = await service._cancel_broker_orders_for_trade(trade)

        assert result is True
        mock_ibkr.place_market_order.assert_called_once_with("MES", "BUY", 1)

    @pytest.mark.asyncio
    async def test_query_failure_proceeds_fail_open(self, service, mock_ibkr):
        """get_positions raising → fail open (proceed). Reconciler is the safety net."""
        mock_ibkr.get_positions = AsyncMock(side_effect=RuntimeError("network down"))

        trade = make_trade(direction="long", stop_order_id="101", entry_order_id="100")
        result = await service._cancel_broker_orders_for_trade(trade)

        assert result is True
        mock_ibkr.place_market_order.assert_called_once()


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
        sample_exit_result.tighter_stop_triggers = [(trade_id, 6045.0, "auto_tightened")]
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
        sample_exit_result.tighter_stop_triggers = [(trade_id, 6053.0, "auto_tightened")]
        service.check_exits = AsyncMock(return_value=sample_exit_result)

        await service.check_and_apply_exits(ticker="MES", current_price=6045.0)

        mock_ibkr.modify_stop_order.assert_called_once_with(201, 6053.0, new_quantity=None)

    @pytest.mark.asyncio
    async def test_tighter_stop_skipped_when_paper(
        self, paper_service, mock_ibkr, sample_exit_result
    ):
        """Paper mode → no broker modification."""
        trade_id = uuid4()
        sample_exit_result.tighter_stop_triggers = [(trade_id, 6045.0, "auto_tightened")]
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

    @pytest.mark.asyncio
    async def test_fill_correction_drops_target_below_min_distance(
        self, service, mock_repos, mock_ibkr
    ):
        """Fill price correction pushes KL TP below min_level_distance_points → target dropped."""
        exit_settings = {
            "stop_loss": {"price": 5990.0, "level": "Profile"},
            "take_profit": {
                "key_level": {"enabled": True, "max_targets": 2, "distribution": [70, 30]},
                "min_level_distance_points": 50.0,
            },
            "targets": [
                {
                    "level": "fvg_supply_top",
                    "level_price": 6100.0,
                    "points": 55.0,
                    "quantity": 2,
                    "origin": "auto",
                    "status": "pending",
                },
                {
                    "level": "rvw_y",
                    "level_price": 6160.0,
                    "points": 115.0,
                    "quantity": 1,
                    "origin": "auto",
                    "status": "pending",
                },
                {
                    "level": "remainder",
                    "points": 200.0,
                    "quantity": 0,
                    "origin": "auto",
                    "status": "pending",
                },
            ],
        }
        trade = make_trade(
            entry_order_id="500",
            entry_price=6045.0,
            quantity=3,
            exit_settings=exit_settings,
        )
        # Fill at 6070 → fvg_supply_top now only 30 pts away (< 50 min)
        updated_trade = make_trade(
            entry_order_id="500",
            entry_price=6070.0,
            quantity=3,
            exit_settings=exit_settings,
        )
        mock_repos.trades.get_open_trades_by_ticker = AsyncMock(return_value=[trade])
        mock_repos.trades.update_entry_price = AsyncMock(return_value=updated_trade)
        mock_repos.trades.update_trade_stop_price = AsyncMock()
        mock_repos.trades.update_trade_targets = AsyncMock()
        mock_ibkr.get_order_status = AsyncMock(
            return_value={"status": "Filled", "avgFillPrice": 6070.0}
        )

        await service.check_live_orders("MES")

        # Targets should have been updated
        mock_repos.trades.update_trade_targets.assert_called_once()
        saved_targets = mock_repos.trades.update_trade_targets.call_args[0][1]

        # fvg_supply_top should be dropped (30 pts < 50 min)
        level_names = [t["level"] for t in saved_targets]
        assert "fvg_supply_top" not in level_names

        # rvw_y should remain with recalculated points (6160 - 6070 = 90)
        rvw = next(t for t in saved_targets if t["level"] == "rvw_y")
        assert rvw["points"] == 90.0

        # remainder should survive (no level_price, not affected)
        assert "remainder" in level_names

    @pytest.mark.asyncio
    async def test_fill_correction_redistributes_contracts_after_drop(
        self, service, mock_repos, mock_ibkr
    ):
        """When a target is dropped, remaining KL targets get redistributed contracts."""
        exit_settings = {
            "stop_loss": {"price": 5990.0},
            "take_profit": {
                "key_level": {"enabled": True, "max_targets": 2, "distribution": [70, 30]},
                "min_level_distance_points": 50.0,
            },
            "targets": [
                {
                    "level": "fvg_supply_top",
                    "level_price": 6100.0,
                    "points": 55.0,
                    "quantity": 2,
                    "origin": "auto",
                    "status": "pending",
                },
                {
                    "level": "rvw_y",
                    "level_price": 6200.0,
                    "points": 155.0,
                    "quantity": 1,
                    "origin": "auto",
                    "status": "pending",
                },
                {
                    "level": "remainder",
                    "points": 250.0,
                    "quantity": 0,
                    "origin": "auto",
                    "status": "pending",
                },
            ],
        }
        trade = make_trade(
            entry_order_id="500",
            entry_price=6045.0,
            quantity=3,
            exit_settings=exit_settings,
        )
        updated_trade = make_trade(
            entry_order_id="500",
            entry_price=6070.0,
            quantity=3,
            exit_settings=exit_settings,
        )
        mock_repos.trades.get_open_trades_by_ticker = AsyncMock(return_value=[trade])
        mock_repos.trades.update_entry_price = AsyncMock(return_value=updated_trade)
        mock_repos.trades.update_trade_stop_price = AsyncMock()
        mock_repos.trades.update_trade_targets = AsyncMock()
        mock_ibkr.get_order_status = AsyncMock(
            return_value={"status": "Filled", "avgFillPrice": 6070.0}
        )

        await service.check_live_orders("MES")

        saved_targets = mock_repos.trades.update_trade_targets.call_args[0][1]
        kl_targets = [t for t in saved_targets if t["level"] not in ("remainder",)]

        # Only rvw_y remains — should get all 3 contracts (distribution [70] of 3 = ceil(2.1) = 3)
        assert len(kl_targets) == 1
        assert kl_targets[0]["level"] == "rvw_y"
        assert kl_targets[0]["quantity"] == 3

    @pytest.mark.asyncio
    async def test_fill_correction_keeps_targets_above_min_distance(
        self, service, mock_repos, mock_ibkr
    ):
        """Fill correction where all targets still above min distance → points updated, none dropped."""
        exit_settings = {
            "stop_loss": {"price": 5990.0},
            "take_profit": {
                "key_level": {"enabled": True, "max_targets": 1, "distribution": [100]},
                "min_level_distance_points": 50.0,
            },
            "targets": [
                {
                    "level": "settlement",
                    "level_price": 6120.0,
                    "points": 70.0,
                    "quantity": 1,
                    "origin": "auto",
                    "status": "pending",
                },
                {
                    "level": "remainder",
                    "points": 170.0,
                    "quantity": 0,
                    "origin": "auto",
                    "status": "pending",
                },
            ],
        }
        trade = make_trade(
            entry_order_id="500",
            entry_price=6050.0,
            exit_settings=exit_settings,
        )
        # Fill at 6055 → settlement still 65 pts away (> 50 min)
        updated_trade = make_trade(
            entry_order_id="500",
            entry_price=6055.0,
            exit_settings=exit_settings,
        )
        mock_repos.trades.get_open_trades_by_ticker = AsyncMock(return_value=[trade])
        mock_repos.trades.update_entry_price = AsyncMock(return_value=updated_trade)
        mock_repos.trades.update_trade_stop_price = AsyncMock()
        mock_repos.trades.update_trade_targets = AsyncMock()
        mock_ibkr.get_order_status = AsyncMock(
            return_value={"status": "Filled", "avgFillPrice": 6055.0}
        )

        await service.check_live_orders("MES")

        saved_targets = mock_repos.trades.update_trade_targets.call_args[0][1]
        settlement = next(t for t in saved_targets if t["level"] == "settlement")
        assert settlement["points"] == 65.0
        assert settlement["quantity"] == 1  # Unchanged

    @pytest.mark.asyncio
    async def test_fill_correction_no_min_distance_config(self, service, mock_repos, mock_ibkr):
        """No min_level_distance_points in config → targets recalculated but never dropped."""
        exit_settings = {
            "stop_loss": {"price": 5990.0},
            "take_profit": {"key_level": {"enabled": True}},
            "targets": [
                {
                    "level": "fvg_supply_top",
                    "level_price": 6060.0,
                    "points": 15.0,
                    "quantity": 1,
                    "origin": "auto",
                    "status": "pending",
                },
            ],
        }
        trade = make_trade(
            entry_order_id="500",
            entry_price=6045.0,
            exit_settings=exit_settings,
        )
        # Fill at 6055 → target only 5 pts away, but no min_dist configured
        updated_trade = make_trade(
            entry_order_id="500",
            entry_price=6055.0,
            exit_settings=exit_settings,
        )
        mock_repos.trades.get_open_trades_by_ticker = AsyncMock(return_value=[trade])
        mock_repos.trades.update_entry_price = AsyncMock(return_value=updated_trade)
        mock_repos.trades.update_trade_targets = AsyncMock()
        mock_ibkr.get_order_status = AsyncMock(
            return_value={"status": "Filled", "avgFillPrice": 6055.0}
        )

        await service.check_live_orders("MES")

        saved_targets = mock_repos.trades.update_trade_targets.call_args[0][1]
        assert len(saved_targets) == 1
        assert saved_targets[0]["points"] == 5.0  # Recalculated but kept
