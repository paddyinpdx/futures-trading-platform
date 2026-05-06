"""
Unit tests for IBKRClient.

Tests the IBKR Gateway client with mocked ib_async library.
Mocking is correct here — ib_async is an external dependency.
"""

import asyncio
import math
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from brokers.ibkr.client import IBKRClient


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
def mock_ib():
    """Mock ib_async.IB instance."""
    ib = MagicMock()
    ib.isConnected.return_value = True
    ib.connectAsync = AsyncMock()
    ib.qualifyContractsAsync = AsyncMock()
    ib.reqMktData = MagicMock()
    ib.reqOpenOrdersAsync = AsyncMock(return_value=[])
    ib.disconnect = MagicMock()
    ib.disconnectedEvent = MagicMock()
    ib.placeOrder = MagicMock()
    ib.cancelOrder = MagicMock()
    return ib


def make_ticker(*, last=math.nan, close=math.nan):
    """Create a mock ib_async Ticker with given price fields."""
    ticker = MagicMock()
    ticker.last = last
    ticker.close = close
    return ticker


@pytest.fixture
def client(mock_ib):
    """IBKRClient with mocked IB instance."""
    with patch("brokers.ibkr.client.IB", return_value=mock_ib):
        c = IBKRClient(host="localhost", port=4002, client_id=1)
    return c


# =============================================================================
# get_price() Tests
# =============================================================================


class TestIBKRClientGetPrice:
    """Tests for IBKRClient.get_price()."""

    def test_returns_last_price(self, client):
        """Cached Ticker with valid last price → returns that price."""
        client._tickers["MES"] = make_ticker(last=6050.25)

        result = client.get_price("MES")

        assert result == 6050.25

    def test_returns_close_when_last_is_nan(self, client):
        """last=NaN, close=6045.0 → returns close as fallback."""
        client._tickers["MES"] = make_ticker(last=math.nan, close=6045.0)

        result = client.get_price("MES")

        assert result == 6045.0

    def test_returns_none_when_both_nan(self, client):
        """last=NaN, close=NaN → returns None."""
        client._tickers["MES"] = make_ticker(last=math.nan, close=math.nan)

        result = client.get_price("MES")

        assert result is None

    def test_returns_none_for_unknown_ticker(self, client):
        """No Ticker cached for ticker → returns None."""
        client._tickers["MES"] = make_ticker(last=6050.0)

        result = client.get_price("ES1")

        assert result is None

    def test_returns_none_when_no_tickers_subscribed(self, client):
        """Empty _tickers dict → returns None."""
        assert client._tickers == {}

        result = client.get_price("MES")

        assert result is None

    def test_casts_to_float(self, client):
        """Ticker last is int-like → returns float."""
        client._tickers["MES"] = make_ticker(last=6050)

        result = client.get_price("MES")

        assert result == 6050.0
        assert isinstance(result, float)


# =============================================================================
# connect() Tests
# =============================================================================


class TestIBKRClientConnect:
    """Tests for IBKRClient.connect()."""

    @pytest.mark.asyncio
    async def test_connect_sets_connected_flag(self, client, mock_ib):
        """After connect(), is_connected() returns True."""
        mock_ib.qualifyContractsAsync.return_value = [MagicMock()]
        mock_ib.reqMktData.return_value = make_ticker(last=6050.0)

        await client.connect()

        assert client._connected is True

    @pytest.mark.asyncio
    async def test_connect_qualifies_and_subscribes_contracts(self, client, mock_ib):
        """Verifies qualifyContractsAsync and reqMktData called for each contract."""
        qualified_contract = MagicMock()
        mock_ib.qualifyContractsAsync.return_value = [qualified_contract]
        mock_ib.reqMktData.return_value = make_ticker(last=6050.0)

        await client.connect()

        # Should have qualified contracts for MES, MNQ, and SPX
        assert mock_ib.qualifyContractsAsync.call_count == 3
        assert mock_ib.reqMktData.call_count == 3
        assert "MES" in client._tickers
        assert "MNQ" in client._tickers
        assert "SPX" in client._tickers

    @pytest.mark.asyncio
    async def test_connect_handles_qualification_failure(self, client, mock_ib):
        """One contract fails to qualify → logs warning, other ticker still subscribed."""
        call_count = 0

        async def qualify_side_effect(contract):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return []  # First contract fails to qualify
            return [MagicMock()]  # Second succeeds

        mock_ib.qualifyContractsAsync.side_effect = qualify_side_effect
        mock_ib.reqMktData.return_value = make_ticker(last=6050.0)

        await client.connect()

        # Client should still be connected
        assert client._connected is True
        # One contract fails, the rest succeed
        assert len(client._tickers) == 2

    @pytest.mark.asyncio
    async def test_connect_raises_on_gateway_unreachable(self, client, mock_ib):
        """connectAsync raises → _connected stays False, exception re-raised."""
        mock_ib.connectAsync.side_effect = ConnectionRefusedError("Gateway unreachable")

        with pytest.raises(ConnectionRefusedError, match="Gateway unreachable"):
            await client.connect()

        assert client._connected is False


# =============================================================================
# _recover_open_orders() Tests
# =============================================================================


class TestIBKRClientRecoverOpenOrders:
    """Tests for IBKRClient._recover_open_orders()."""

    @pytest.mark.asyncio
    async def test_connect_recovers_open_orders(self, client, mock_ib):
        """connect() calls reqOpenOrdersAsync and populates _orders."""
        recovered_trade = make_ib_trade(order_id=100, status="Submitted")
        mock_ib.qualifyContractsAsync.return_value = [MagicMock()]
        mock_ib.reqMktData.return_value = make_ticker(last=6050.0)
        mock_ib.reqOpenOrdersAsync.return_value = [recovered_trade]

        await client.connect()

        assert 100 in client._orders
        assert client._orders[100] is recovered_trade

    @pytest.mark.asyncio
    async def test_no_open_orders(self, client, mock_ib):
        """No open orders at gateway → _orders stays empty."""
        mock_ib.qualifyContractsAsync.return_value = [MagicMock()]
        mock_ib.reqMktData.return_value = make_ticker(last=6050.0)
        mock_ib.reqOpenOrdersAsync.return_value = []

        await client.connect()

        assert client._orders == {}

    @pytest.mark.asyncio
    async def test_skips_already_tracked_orders(self, client, mock_ib):
        """Orders already in _orders are not replaced."""
        existing_trade = make_ib_trade(order_id=100, status="Submitted")
        client._orders[100] = existing_trade

        recovered_trade = make_ib_trade(order_id=100, status="Filled")
        mock_ib.qualifyContractsAsync.return_value = [MagicMock()]
        mock_ib.reqMktData.return_value = make_ticker(last=6050.0)
        mock_ib.reqOpenOrdersAsync.return_value = [recovered_trade]

        await client.connect()

        # Should keep the existing reference, not replace with recovered
        assert client._orders[100] is existing_trade

    @pytest.mark.asyncio
    async def test_recovers_multiple_orders(self, client, mock_ib):
        """Multiple open orders recovered."""
        trade1 = make_ib_trade(order_id=101, status="Submitted")
        trade2 = make_ib_trade(order_id=102, status="PreSubmitted")
        mock_ib.qualifyContractsAsync.return_value = [MagicMock()]
        mock_ib.reqMktData.return_value = make_ticker(last=6050.0)
        mock_ib.reqOpenOrdersAsync.return_value = [trade1, trade2]

        await client.connect()

        assert 101 in client._orders
        assert 102 in client._orders

    @pytest.mark.asyncio
    async def test_recovery_failure_is_non_fatal(self, client, mock_ib):
        """reqOpenOrdersAsync raises → connect() still succeeds."""
        mock_ib.qualifyContractsAsync.return_value = [MagicMock()]
        mock_ib.reqMktData.return_value = make_ticker(last=6050.0)
        mock_ib.reqOpenOrdersAsync.side_effect = Exception("Timeout")

        await client.connect()

        assert client._connected is True
        assert client._orders == {}


# =============================================================================
# disconnect() Tests
# =============================================================================


class TestIBKRClientDisconnect:
    """Tests for IBKRClient.disconnect()."""

    @pytest.mark.asyncio
    async def test_disconnect_clears_state(self, client, mock_ib):
        """After disconnect: is_connected()=False, _tickers empty."""
        # Simulate connected state
        client._connected = True
        client._tickers["MES"] = make_ticker(last=6050.0)

        await client.disconnect()

        assert client._connected is False
        assert client._tickers == {}
        mock_ib.disconnect.assert_called_once()

    @pytest.mark.asyncio
    async def test_disconnect_when_not_connected(self, client, mock_ib):
        """No error when calling disconnect on already-disconnected client."""
        mock_ib.isConnected.return_value = False

        await client.disconnect()

        assert client._connected is False
        mock_ib.disconnect.assert_not_called()


# =============================================================================
# Connection State Tests
# =============================================================================


class TestIBKRClientConnectionState:
    """Tests for IBKRClient connection state management."""

    def test_is_connected_requires_both_flags(self, client, mock_ib):
        """_connected=True but _ib.isConnected()=False → returns False."""
        client._connected = True
        mock_ib.isConnected.return_value = False

        assert client.is_connected() is False

    def test_on_disconnect_handler_sets_flag(self, client):
        """Calling _on_disconnect() sets _connected=False and schedules reconnect."""
        client._connected = True

        client._on_disconnect()

        assert client._connected is False


# =============================================================================
# Auto-Reconnect Tests
# =============================================================================


class TestIBKRClientAutoReconnect:
    """Tests for IBKRClient auto-reconnect on unexpected disconnect."""

    @pytest.mark.asyncio
    async def test_on_disconnect_schedules_reconnect(self, client, mock_ib):
        """Unexpected disconnect → reconnect task is created."""
        client._connected = True

        client._on_disconnect()

        assert client._reconnect_task is not None
        assert not client._reconnect_task.done()
        # Cleanup
        client._reconnect_task.cancel()
        try:
            await client._reconnect_task
        except asyncio.CancelledError:
            pass

    @pytest.mark.asyncio
    async def test_on_disconnect_skips_reconnect_when_shutting_down(self, client):
        """Intentional disconnect (_shutting_down=True) → no reconnect task."""
        client._connected = True
        client._shutting_down = True

        client._on_disconnect()

        assert client._reconnect_task is None

    @pytest.mark.asyncio
    async def test_schedule_reconnect_prevents_duplicate_tasks(self, client):
        """If a reconnect task is already running, don't create another."""
        client._connected = True

        client._schedule_reconnect()
        first_task = client._reconnect_task

        client._schedule_reconnect()
        assert client._reconnect_task is first_task

        # Cleanup
        first_task.cancel()
        try:
            await first_task
        except asyncio.CancelledError:
            pass

    @pytest.mark.asyncio
    async def test_reconnect_loop_calls_connect_after_delay(self, client, mock_ib):
        """Reconnect loop calls connect() after the initial delay."""
        client._connected = False
        mock_ib.isConnected.return_value = False

        # connect() succeeds on first attempt
        async def mock_connect():
            client._connected = True
            mock_ib.isConnected.return_value = True

        client.connect = AsyncMock(side_effect=mock_connect)

        # Patch sleep to avoid real delays
        with patch("brokers.ibkr.client.asyncio.sleep", new_callable=AsyncMock):
            await client._reconnect_loop()

        client.connect.assert_called_once()

    @pytest.mark.asyncio
    async def test_reconnect_loop_stops_when_connected(self, client, mock_ib):
        """Reconnect loop exits once connection succeeds."""
        client._connected = False
        mock_ib.isConnected.return_value = False
        call_count = 0

        async def mock_connect():
            nonlocal call_count
            call_count += 1
            if call_count >= 2:
                client._connected = True
                mock_ib.isConnected.return_value = True
            else:
                raise ConnectionRefusedError("Gateway down")

        client.connect = AsyncMock(side_effect=mock_connect)

        with patch("brokers.ibkr.client.asyncio.sleep", new_callable=AsyncMock):
            await client._reconnect_loop()

        assert call_count == 2
        assert client.is_connected()

    @pytest.mark.asyncio
    async def test_disconnect_cancels_reconnect_task(self, client, mock_ib):
        """disconnect() cancels any running reconnect task."""
        client._connected = True

        # Start a reconnect task
        client._on_disconnect()
        assert client._reconnect_task is not None

        # Now intentionally disconnect
        await client.disconnect()

        assert client._shutting_down is True
        assert client._reconnect_task is None

    @pytest.mark.asyncio
    async def test_connect_resets_shutting_down(self, client, mock_ib):
        """connect() resets _shutting_down so reconnection works after a fresh connect."""
        client._shutting_down = True

        mock_ib.qualifyContractsAsync.return_value = [MagicMock()]
        mock_ib.reqMktData.return_value = make_ticker(last=6050.0)

        await client.connect()

        assert client._shutting_down is False


# =============================================================================
# Event Handler Registration Tests
# =============================================================================


class _FakeEvent:
    """Mimics ib_async's Event: supports += and -= for handler registration."""

    def __init__(self):
        self._handlers: list = []

    def __iadd__(self, handler):
        self._handlers.append(handler)
        return self

    def __isub__(self, handler):
        if handler in self._handlers:
            self._handlers.remove(handler)
        return self

    @property
    def handler_count(self) -> int:
        return len(self._handlers)


class TestEventHandlerRegistration:
    """Tests for fill/commission event handler dedup on reconnect."""

    @pytest.mark.asyncio
    async def test_connect_registers_event_handlers(self, client, mock_ib):
        """connect() registers execDetailsEvent and commissionReportEvent handlers."""
        mock_ib.qualifyContractsAsync.return_value = [MagicMock()]
        mock_ib.reqMktData.return_value = make_ticker(last=6050.0)
        exec_event = _FakeEvent()
        comm_event = _FakeEvent()
        mock_ib.execDetailsEvent = exec_event
        mock_ib.commissionReportEvent = comm_event

        await client.connect()

        assert exec_event.handler_count == 1
        assert comm_event.handler_count == 1

    @pytest.mark.asyncio
    async def test_reconnect_does_not_duplicate_handlers(self, client, mock_ib):
        """Two connect() calls → still only one handler each (dedup via -= before +=)."""
        mock_ib.qualifyContractsAsync.return_value = [MagicMock()]
        mock_ib.reqMktData.return_value = make_ticker(last=6050.0)
        exec_event = _FakeEvent()
        comm_event = _FakeEvent()
        mock_ib.execDetailsEvent = exec_event
        mock_ib.commissionReportEvent = comm_event

        await client.connect()
        await client.connect()

        # Should still be exactly 1 handler each, not 2
        assert exec_event.handler_count == 1
        assert comm_event.handler_count == 1


# =============================================================================
# Fill Callback Tests
# =============================================================================


class TestFillCallbacks:
    """Tests for _on_exec_details and _on_commission_report callback dispatch."""

    def test_on_exec_details_invokes_callback(self, client):
        """_on_exec_details invokes the registered fill callback."""
        callback = MagicMock()
        client.set_fill_callback(callback)

        mock_trade = MagicMock()
        mock_fill = MagicMock()
        mock_fill.execution.side = "BUY"
        mock_fill.execution.shares = 1
        mock_fill.execution.price = 6050.0
        mock_fill.execution.execId = "exec-001"
        mock_fill.execution.orderId = 100

        client._on_exec_details(mock_trade, mock_fill)

        callback.assert_called_once_with(mock_fill)

    def test_on_commission_report_invokes_callback(self, client):
        """_on_commission_report invokes the registered commission callback."""
        callback = MagicMock()
        client.set_commission_callback(callback)

        mock_trade = MagicMock()
        mock_fill = MagicMock()
        mock_report = MagicMock()
        mock_report.execId = "exec-001"
        mock_report.commission = 2.50
        mock_report.realizedPNL = 125.0

        client._on_commission_report(mock_trade, mock_fill, mock_report)

        callback.assert_called_once_with(mock_trade, mock_fill, mock_report)

    def test_on_exec_details_handles_callback_error(self, client):
        """Callback error in _on_exec_details does not propagate."""
        callback = MagicMock(side_effect=Exception("Callback boom"))
        client.set_fill_callback(callback)

        mock_trade = MagicMock()
        mock_fill = MagicMock()
        mock_fill.execution.side = "BUY"
        mock_fill.execution.shares = 1
        mock_fill.execution.price = 6050.0
        mock_fill.execution.execId = "exec-001"
        mock_fill.execution.orderId = 100

        # Should not raise
        client._on_exec_details(mock_trade, mock_fill)


# =============================================================================
# _sync_missed_fills() Tests
# =============================================================================


class TestSyncMissedFills:
    """Tests for _sync_missed_fills() called during reconnect."""

    @pytest.mark.asyncio
    async def test_sync_missed_fills_invokes_callback(self, client):
        """_sync_missed_fills fetches executions and calls fill callback for each."""
        mock_fill_1 = MagicMock()
        mock_fill_2 = MagicMock()
        client.get_executions = AsyncMock(return_value=[mock_fill_1, mock_fill_2])

        callback = MagicMock()
        client.set_fill_callback(callback)

        await client._sync_missed_fills()

        assert callback.call_count == 2
        callback.assert_any_call(mock_fill_1, from_sync=True)
        callback.assert_any_call(mock_fill_2, from_sync=True)

    @pytest.mark.asyncio
    async def test_sync_missed_fills_no_fills(self, client):
        """No fills from IBKR → callback not called."""
        client.get_executions = AsyncMock(return_value=[])

        callback = MagicMock()
        client.set_fill_callback(callback)

        await client._sync_missed_fills()

        callback.assert_not_called()

    @pytest.mark.asyncio
    async def test_sync_missed_fills_handles_callback_error(self, client):
        """Single callback failure doesn't stop processing remaining fills."""
        mock_fill_1 = MagicMock()
        mock_fill_2 = MagicMock()
        client.get_executions = AsyncMock(return_value=[mock_fill_1, mock_fill_2])

        callback = MagicMock(side_effect=[Exception("Fail"), None])
        client.set_fill_callback(callback)

        # Should not raise
        await client._sync_missed_fills()

        # Both fills attempted
        assert callback.call_count == 2

    @pytest.mark.asyncio
    async def test_sync_missed_fills_handles_get_executions_error(self, client):
        """get_executions failure → doesn't crash."""
        client.get_executions = AsyncMock(side_effect=Exception("IBKR down"))

        callback = MagicMock()
        client.set_fill_callback(callback)

        # Should not raise
        await client._sync_missed_fills()

        callback.assert_not_called()

    @pytest.mark.asyncio
    async def test_reconnect_loop_syncs_fills_on_success(self, client, mock_ib):
        """Reconnect loop calls _sync_missed_fills after successful reconnect."""
        client._connected = False
        mock_ib.isConnected.return_value = False

        async def mock_connect():
            client._connected = True
            mock_ib.isConnected.return_value = True

        client.connect = AsyncMock(side_effect=mock_connect)
        client._sync_missed_fills = AsyncMock()

        with patch("brokers.ibkr.client.asyncio.sleep", new_callable=AsyncMock):
            await client._reconnect_loop()

        client._sync_missed_fills.assert_called_once()


# =============================================================================
# Helper: Connected client with qualified contracts
# =============================================================================


def make_ib_trade(order_id=1, status="Submitted"):
    """Create a mock ib_async Trade (order tracking) object."""
    mock_trade = MagicMock()
    mock_trade.order.orderId = order_id
    mock_trade.order.auxPrice = 6000.0
    mock_trade.order.totalQuantity = 1
    mock_trade.orderStatus.status = status
    mock_trade.orderStatus.filled = 0
    mock_trade.orderStatus.remaining = 1
    mock_trade.orderStatus.avgFillPrice = 0.0
    mock_trade.contract = MagicMock()
    return mock_trade


@pytest.fixture
def connected_client(client, mock_ib):
    """IBKRClient in connected state with qualified MES contract."""
    client._connected = True
    qualified = MagicMock()
    client._qualified_contracts["MES"] = qualified
    return client


# =============================================================================
# place_market_order() Tests
# =============================================================================


class TestIBKRClientPlaceMarketOrder:
    """Tests for IBKRClient.place_market_order()."""

    @pytest.mark.asyncio
    async def test_success(self, connected_client, mock_ib):
        """Place market order → returns order ID."""
        ib_trade = make_ib_trade(order_id=42)
        mock_ib.placeOrder.return_value = ib_trade

        result = await connected_client.place_market_order("MES", "BUY", 1)

        assert result == 42
        mock_ib.placeOrder.assert_called_once()
        assert 42 in connected_client._orders

    @pytest.mark.asyncio
    async def test_failure_returns_none(self, connected_client, mock_ib):
        """placeOrder raises → returns None."""
        mock_ib.placeOrder.side_effect = Exception("Order rejected")

        result = await connected_client.place_market_order("MES", "BUY", 1)

        assert result is None

    @pytest.mark.asyncio
    async def test_not_connected_returns_none(self, client):
        """Not connected → returns None without calling placeOrder."""
        client._connected = False

        result = await client.place_market_order("MES", "BUY", 1)

        assert result is None

    @pytest.mark.asyncio
    async def test_no_qualified_contract(self, connected_client, mock_ib):
        """No qualified contract for ticker → returns None."""
        result = await connected_client.place_market_order("ES1", "BUY", 1)

        assert result is None
        mock_ib.placeOrder.assert_not_called()


# =============================================================================
# place_stop_order() Tests
# =============================================================================


class TestIBKRClientPlaceStopOrder:
    """Tests for IBKRClient.place_stop_order()."""

    @pytest.mark.asyncio
    async def test_success(self, connected_client, mock_ib):
        """Place stop order → returns order ID."""
        ib_trade = make_ib_trade(order_id=43)
        mock_ib.placeOrder.return_value = ib_trade

        result = await connected_client.place_stop_order("MES", "SELL", 1, 6000.0)

        assert result == 43
        assert 43 in connected_client._orders

    @pytest.mark.asyncio
    async def test_failure_returns_none(self, connected_client, mock_ib):
        """placeOrder raises → returns None."""
        mock_ib.placeOrder.side_effect = Exception("Invalid order")

        result = await connected_client.place_stop_order("MES", "SELL", 1, 6000.0)

        assert result is None

    @pytest.mark.asyncio
    async def test_not_connected_returns_none(self, client):
        """Not connected → returns None."""
        client._connected = False

        result = await client.place_stop_order("MES", "SELL", 1, 6000.0)

        assert result is None

    @pytest.mark.asyncio
    async def test_oca_disabled_on_standalone_stop(self, connected_client, mock_ib):
        """Standalone stop (no bracket) → ocaGroup="", ocaType=0 (no group)."""
        mock_ib.placeOrder.return_value = make_ib_trade(order_id=50)

        with patch("brokers.ibkr.client.StopOrder") as mock_stop_order:
            mock_stop_order.return_value = MagicMock()
            await connected_client.place_stop_order("MES", "SELL", 1, 6000.0)

        mock_stop_order.assert_called_once()
        kwargs = mock_stop_order.call_args.kwargs
        assert kwargs["ocaGroup"] == ""
        assert kwargs["ocaType"] == 0
        assert kwargs["outsideRth"] is True
        assert kwargs["tif"] == "GTC"


# =============================================================================
# modify_stop_order() Tests
# =============================================================================


def _make_order_factory(order_type: str):
    """Mock-Order factory that exposes constructor kwargs as attributes."""

    def factory(*args, **kwargs):
        m = MagicMock()
        m.orderId = kwargs.get("orderId", 0)
        m.parentId = kwargs.get("parentId", 0)
        m.transmit = kwargs.get("transmit")
        m.outsideRth = kwargs.get("outsideRth")
        m.tif = kwargs.get("tif")
        m.ocaGroup = kwargs.get("ocaGroup")
        m.ocaType = kwargs.get("ocaType")
        m.action = args[0] if args else None
        m.totalQuantity = args[1] if len(args) > 1 else None
        m.orderType = order_type
        if order_type == "LMT":
            m.lmtPrice = args[2] if len(args) > 2 else None
        elif order_type == "STP":
            m.auxPrice = args[2] if len(args) > 2 else None
        return m

    return factory


@pytest.fixture
def patched_orders():
    """Patch MarketOrder/LimitOrder/StopOrder so kwargs become attributes."""
    with (
        patch(
            "brokers.ibkr.client.MarketOrder",
            MagicMock(side_effect=_make_order_factory("MKT")),
        ),
        patch(
            "brokers.ibkr.client.LimitOrder",
            MagicMock(side_effect=_make_order_factory("LMT")),
        ),
        patch(
            "brokers.ibkr.client.StopOrder",
            MagicMock(side_effect=_make_order_factory("STP")),
        ),
    ):
        yield


class TestIBKRClientPlaceParentOrder:
    """Tests for IBKRClient.place_parent_order() — parent + attached guard stop."""

    @pytest.mark.asyncio
    async def test_market_entry_success(self, connected_client, mock_ib, patched_orders):
        """Market entry: parent (transmit=False) + attached stop (parentId, transmit=True)."""
        mock_ib.placeOrder.side_effect = lambda contract, order: make_ib_trade(order.orderId)
        mock_ib.client.getReqId = MagicMock(side_effect=[42, 43])

        result = await connected_client.place_parent_order(
            ticker="MES", direction="long", quantity=2, entry_type="market", stop_price=5950.0
        )

        assert result == {
            "ok": True,
            "entry_order_id": 42,
            "stop_order_id": 43,
            "error": None,
        }
        # Two placeOrder calls: parent first (held), then stop (transmits the chain).
        assert mock_ib.placeOrder.call_count == 2

        parent_arg = mock_ib.placeOrder.call_args_list[0].args[1]
        assert parent_arg.ocaGroup is None
        assert parent_arg.parentId in (0, None)
        # Parent must be held (transmit=False) so the stop transmits the chain atomically.
        assert parent_arg.transmit is False
        assert parent_arg.action == "BUY"
        assert parent_arg.totalQuantity == 2

        stop_arg = mock_ib.placeOrder.call_args_list[1].args[1]
        assert stop_arg.parentId == 42
        assert stop_arg.transmit is True
        # Stop reverses parent direction; qty equals parent qty (always safe).
        assert stop_arg.action == "SELL"
        assert stop_arg.totalQuantity == 2
        assert stop_arg.auxPrice == 5950.0
        assert stop_arg.tif == "GTC"
        assert stop_arg.outsideRth is True
        # Stop is NOT in an OCA group — it's protected by parentId attachment until
        # phase 2 adds the OCA group with its own stop.
        assert stop_arg.ocaGroup is None

        assert 42 in connected_client._orders
        assert 43 in connected_client._orders

    @pytest.mark.asyncio
    async def test_limit_entry_uses_limit_price(self, connected_client, mock_ib, patched_orders):
        """Limit entry: passes the limit price to ib_async LimitOrder construction."""
        mock_ib.placeOrder.side_effect = lambda contract, order: make_ib_trade(order.orderId)
        mock_ib.client.getReqId = MagicMock(side_effect=[43, 44])

        result = await connected_client.place_parent_order(
            ticker="MES",
            direction="long",
            quantity=1,
            entry_type="limit",
            stop_price=5950.0,
            entry_limit_price=6050.0,
        )

        assert result["ok"] is True
        parent_arg = mock_ib.placeOrder.call_args_list[0].args[1]
        assert parent_arg.lmtPrice == 6050.0
        assert parent_arg.tif == "GTC"
        assert parent_arg.outsideRth is True
        assert parent_arg.orderType == "LMT"
        assert parent_arg.transmit is False

    @pytest.mark.asyncio
    async def test_short_direction_sells_entry_buys_stop(
        self, connected_client, mock_ib, patched_orders
    ):
        """Short trade → entry action = SELL, stop action = BUY (reverses to flatten)."""
        mock_ib.placeOrder.side_effect = lambda contract, order: make_ib_trade(order.orderId)
        mock_ib.client.getReqId = MagicMock(side_effect=[44, 45])

        await connected_client.place_parent_order(
            ticker="MES", direction="short", quantity=1, entry_type="market", stop_price=6100.0
        )

        assert mock_ib.placeOrder.call_args_list[0].args[1].action == "SELL"
        assert mock_ib.placeOrder.call_args_list[1].args[1].action == "BUY"

    @pytest.mark.asyncio
    async def test_limit_without_price_raises(self, connected_client):
        """entry_type='limit' without entry_limit_price → ValueError."""
        with pytest.raises(ValueError, match="requires entry_limit_price"):
            await connected_client.place_parent_order(
                ticker="MES",
                direction="long",
                quantity=1,
                entry_type="limit",
                stop_price=5950.0,
            )

    @pytest.mark.asyncio
    async def test_missing_stop_raises(self, connected_client):
        """stop_price is required — every trade must have a stop."""
        with pytest.raises(ValueError, match="positive stop_price"):
            await connected_client.place_parent_order(
                ticker="MES",
                direction="long",
                quantity=1,
                entry_type="market",
                stop_price=0.0,
            )

    @pytest.mark.asyncio
    async def test_not_connected_returns_failure(self, client):
        """Not connected → ok=False with error='not_connected'."""
        client._connected = False
        result = await client.place_parent_order(
            ticker="MES", direction="long", quantity=1, entry_type="market", stop_price=5950.0
        )
        assert result["ok"] is False
        assert result["entry_order_id"] is None
        assert result["stop_order_id"] is None
        assert result["error"] == "not_connected"

    @pytest.mark.asyncio
    async def test_no_qualified_contract_returns_failure(self, connected_client):
        """Ticker not in _qualified_contracts → ok=False with error='no_contract'."""
        result = await connected_client.place_parent_order(
            ticker="UNKNOWN",
            direction="long",
            quantity=1,
            entry_type="market",
            stop_price=5950.0,
        )
        assert result["ok"] is False
        assert result["error"] == "no_contract"

    @pytest.mark.asyncio
    async def test_parent_placement_exception_returns_error(
        self, connected_client, mock_ib, patched_orders
    ):
        """First placeOrder (parent) raises → ok=False, no orphan parent left behind."""
        mock_ib.placeOrder.side_effect = Exception("rejected")
        mock_ib.client.getReqId = MagicMock(side_effect=[45, 46])

        result = await connected_client.place_parent_order(
            ticker="MES", direction="long", quantity=1, entry_type="market", stop_price=5950.0
        )
        assert result["ok"] is False
        assert result["entry_order_id"] is None
        assert "placement_error" in result["error"]
        # No parent reached the broker, so no cancellation needed.
        mock_ib.cancelOrder.assert_not_called()

    @pytest.mark.asyncio
    async def test_stop_placement_exception_cancels_parent(
        self, connected_client, mock_ib, patched_orders
    ):
        """Parent placed but stop placement fails → parent must be cancelled.

        Otherwise the parent sits at IBKR with transmit=False and would surface as
        an orphan; worse, if anything later promotes it to transmit=True the user
        could get a naked entry. Cancel-on-orphan is the never-naked invariant.
        """
        mock_ib.placeOrder.side_effect = [
            make_ib_trade(46),  # parent succeeds
            Exception("stop rejected"),  # stop fails
        ]
        mock_ib.client.getReqId = MagicMock(side_effect=[46, 47])

        result = await connected_client.place_parent_order(
            ticker="MES", direction="long", quantity=1, entry_type="market", stop_price=5950.0
        )
        assert result["ok"] is False
        assert "placement_error" in result["error"]
        # Parent was placed but stop failed → parent must be cancelled.
        mock_ib.cancelOrder.assert_called_once()


class TestIBKRClientPlaceOcaExits:
    """Tests for IBKRClient.place_oca_exits() — phase 2 of bracket flow."""

    def _slot(self, *, target_index=0, level="tp1", quantity=1, price=6060.0):
        return {
            "target_index": target_index,
            "level": level,
            "quantity": quantity,
            "price": price,
        }

    @pytest.mark.asyncio
    async def test_places_stop_plus_n_tps_with_oca_type_2(
        self, connected_client, mock_ib, patched_orders
    ):
        """All exit legs share the same OCA group with ocaType=2 (REDUCE_WITH_BLOCK)."""
        order_ids = iter([100, 101, 102])
        mock_ib.client.getReqId = MagicMock(side_effect=lambda: next(order_ids))
        mock_ib.placeOrder.side_effect = lambda contract, order: make_ib_trade(order.orderId)

        result = await connected_client.place_oca_exits(
            ticker="MES",
            direction="long",
            stop_price=5990.0,
            stop_quantity=2,
            tp_slots=[
                self._slot(target_index=0, level="tp1", quantity=1, price=6060.0),
                self._slot(target_index=1, level="tp2", quantity=1, price=6080.0),
            ],
            oca_group="kx_test01",
        )

        assert result["ok"] is True
        assert result["stop_order_id"] == 100
        assert set(result["tp_order_ids"].keys()) == {"101", "102"}

        # All 3 placeOrder calls share the same OCA group + ocaType=2.
        calls = mock_ib.placeOrder.call_args_list
        assert len(calls) == 3
        for call in calls:
            order = call.args[1]
            assert order.ocaGroup == "kx_test01"
            assert order.ocaType == 2
            # No parentId — empirically confirmed to break multi-TP scale-out.
            assert order.parentId in (0, None)

    @pytest.mark.asyncio
    async def test_long_exit_action_is_sell(self, connected_client, mock_ib, patched_orders):
        """Long position → SELL exits."""
        mock_ib.client.getReqId = MagicMock(side_effect=[200, 201])
        mock_ib.placeOrder.side_effect = lambda c, o: make_ib_trade(o.orderId)

        await connected_client.place_oca_exits(
            ticker="MES",
            direction="long",
            stop_price=5990.0,
            stop_quantity=1,
            tp_slots=[self._slot()],
            oca_group="kx_test02",
        )

        for call in mock_ib.placeOrder.call_args_list:
            assert call.args[1].action == "SELL"

    @pytest.mark.asyncio
    async def test_short_exit_action_is_buy(self, connected_client, mock_ib, patched_orders):
        """Short position → BUY exits."""
        mock_ib.client.getReqId = MagicMock(side_effect=[300, 301])
        mock_ib.placeOrder.side_effect = lambda c, o: make_ib_trade(o.orderId)

        await connected_client.place_oca_exits(
            ticker="MES",
            direction="short",
            stop_price=6010.0,
            stop_quantity=1,
            tp_slots=[self._slot(price=5990.0)],
            oca_group="kx_test03",
        )

        for call in mock_ib.placeOrder.call_args_list:
            assert call.args[1].action == "BUY"

    @pytest.mark.asyncio
    async def test_outside_rth_and_gtc_set(self, connected_client, mock_ib, patched_orders):
        """Stop and TPs both have outsideRth=True and tif='GTC' (ETH triggering)."""
        mock_ib.client.getReqId = MagicMock(side_effect=[400, 401])
        mock_ib.placeOrder.side_effect = lambda c, o: make_ib_trade(o.orderId)

        await connected_client.place_oca_exits(
            ticker="MES",
            direction="long",
            stop_price=5990.0,
            stop_quantity=1,
            tp_slots=[self._slot()],
            oca_group="kx_test04",
        )

        for call in mock_ib.placeOrder.call_args_list:
            order = call.args[1]
            assert order.outsideRth is True
            assert order.tif == "GTC"

    @pytest.mark.asyncio
    async def test_tp_slot_metadata_persisted_in_order_ids_map(
        self, connected_client, mock_ib, patched_orders
    ):
        """tp_order_ids preserves target_index, level, quantity for downstream use."""
        order_ids = iter([500, 501, 502])
        mock_ib.client.getReqId = MagicMock(side_effect=lambda: next(order_ids))
        mock_ib.placeOrder.side_effect = lambda c, o: make_ib_trade(o.orderId)

        result = await connected_client.place_oca_exits(
            ticker="MES",
            direction="long",
            stop_price=5990.0,
            stop_quantity=2,
            tp_slots=[
                self._slot(target_index=0, level="prior_rth_high", quantity=1, price=6060.0),
                self._slot(target_index=1, level="vah", quantity=1, price=6075.0),
            ],
            oca_group="kx_test_meta",
        )

        assert result["ok"] is True
        meta_501 = result["tp_order_ids"]["501"]
        assert meta_501["target_index"] == 0
        assert meta_501["level"] == "prior_rth_high"
        assert meta_501["quantity"] == 1
        meta_502 = result["tp_order_ids"]["502"]
        assert meta_502["level"] == "vah"

    @pytest.mark.asyncio
    async def test_no_tp_slots_raises(self, connected_client):
        with pytest.raises(ValueError, match="at least one TP slot"):
            await connected_client.place_oca_exits(
                ticker="MES",
                direction="long",
                stop_price=5990.0,
                stop_quantity=1,
                tp_slots=[],
                oca_group="kx_test05",
            )

    @pytest.mark.asyncio
    async def test_invalid_stop_price_raises(self, connected_client):
        with pytest.raises(ValueError, match="Invalid stop_price"):
            await connected_client.place_oca_exits(
                ticker="MES",
                direction="long",
                stop_price=0.0,
                stop_quantity=1,
                tp_slots=[self._slot()],
                oca_group="kx_test06",
            )

    @pytest.mark.asyncio
    async def test_empty_oca_group_raises(self, connected_client):
        with pytest.raises(ValueError, match="oca_group required"):
            await connected_client.place_oca_exits(
                ticker="MES",
                direction="long",
                stop_price=5990.0,
                stop_quantity=1,
                tp_slots=[self._slot()],
                oca_group="",
            )

    @pytest.mark.asyncio
    async def test_partial_failure_cancels_already_placed(
        self, connected_client, mock_ib, patched_orders
    ):
        """If a TP fails mid-submission, already-placed legs are cancelled in cleanup.

        This protects against orphaned legs that would create a stranded OCA group.
        """
        mock_ib.client.getReqId = MagicMock(side_effect=[700, 701, 702])
        call_count = 0

        def place_side_effect(contract, order):
            nonlocal call_count
            call_count += 1
            if call_count == 3:
                raise Exception("TP2 rejected by exchange")
            return make_ib_trade(order.orderId)

        mock_ib.placeOrder.side_effect = place_side_effect

        result = await connected_client.place_oca_exits(
            ticker="MES",
            direction="long",
            stop_price=5990.0,
            stop_quantity=2,
            tp_slots=[
                self._slot(target_index=0, quantity=1, price=6060.0),
                self._slot(target_index=1, quantity=1, price=6080.0),
            ],
            oca_group="kx_test07",
        )

        assert result["ok"] is False
        assert "placement_error" in result["error"]
        # The two successfully-placed orders should have been cancelled.
        assert mock_ib.cancelOrder.call_count == 2

    @pytest.mark.asyncio
    async def test_not_connected_returns_failure(self, client):
        """Not connected → ok=False with error='not_connected'."""
        client._connected = False
        result = await client.place_oca_exits(
            ticker="MES",
            direction="long",
            stop_price=5990.0,
            stop_quantity=1,
            tp_slots=[self._slot()],
            oca_group="kx_test08",
        )
        assert result["ok"] is False
        assert result["error"] == "not_connected"


class TestIBKRClientPlaceEmergencyStop:
    """Tests for IBKRClient.place_emergency_stop() — fallback when OCA fails."""

    @pytest.mark.asyncio
    async def test_places_single_stop_no_oca(self, connected_client, mock_ib, patched_orders):
        """Emergency stop: standalone STOP order, no OCA group.

        IBKR assigns the orderId on placement (the StopOrder is constructed
        without orderId; placeOrder returns a Trade whose order.orderId is
        broker-assigned).
        """
        mock_ib.placeOrder.return_value = make_ib_trade(order_id=600)

        result = await connected_client.place_emergency_stop(
            ticker="MES", direction="long", quantity=1, stop_price=5990.0
        )

        assert result == 600
        order_arg = mock_ib.placeOrder.call_args.args[1]
        assert order_arg.action == "SELL"
        assert order_arg.ocaGroup is None
        # Standalone fallback — outsideRth and GTC so it triggers ETH.
        assert order_arg.outsideRth is True
        assert order_arg.tif == "GTC"
        assert order_arg.orderType == "STP"

    @pytest.mark.asyncio
    async def test_short_emergency_stop_buys(self, connected_client, mock_ib, patched_orders):
        """Short trade → emergency stop is BUY."""
        mock_ib.placeOrder.return_value = make_ib_trade(order_id=601)

        await connected_client.place_emergency_stop(
            ticker="MES", direction="short", quantity=1, stop_price=6010.0
        )

        assert mock_ib.placeOrder.call_args.args[1].action == "BUY"

    @pytest.mark.asyncio
    async def test_not_connected_returns_none(self, client):
        client._connected = False
        result = await client.place_emergency_stop(
            ticker="MES", direction="long", quantity=1, stop_price=5990.0
        )
        assert result is None

    @pytest.mark.asyncio
    async def test_placement_exception_returns_none(
        self, connected_client, mock_ib, patched_orders
    ):
        mock_ib.placeOrder.side_effect = Exception("rejected")
        mock_ib.client.getReqId = MagicMock(return_value=602)

        result = await connected_client.place_emergency_stop(
            ticker="MES", direction="long", quantity=1, stop_price=5990.0
        )
        assert result is None


# =============================================================================
# cancel_order() Tests
# =============================================================================


class TestIBKRClientCancelOrder:
    """Tests for IBKRClient.cancel_order()."""

    @pytest.mark.asyncio
    async def test_success(self, connected_client, mock_ib):
        """Cancel existing order → returns True."""
        ib_trade = make_ib_trade(order_id=60)
        connected_client._orders[60] = ib_trade

        result = await connected_client.cancel_order(60)

        assert result is True
        mock_ib.cancelOrder.assert_called_once_with(ib_trade.order)

    @pytest.mark.asyncio
    async def test_order_not_found(self, connected_client):
        """Order not tracked → returns False."""
        result = await connected_client.cancel_order(999)

        assert result is False

    @pytest.mark.asyncio
    async def test_failure(self, connected_client, mock_ib):
        """cancelOrder raises → returns False."""
        ib_trade = make_ib_trade(order_id=61)
        connected_client._orders[61] = ib_trade
        mock_ib.cancelOrder.side_effect = Exception("Cancel failed")

        result = await connected_client.cancel_order(61)

        assert result is False

    @pytest.mark.asyncio
    async def test_not_connected(self, client):
        """Not connected → returns False."""
        client._connected = False

        result = await client.cancel_order(60)

        assert result is False


# =============================================================================
# get_order_status() Tests
# =============================================================================


class TestIBKRClientGetOrderStatus:
    """Tests for IBKRClient.get_order_status()."""

    @pytest.mark.asyncio
    async def test_success(self, connected_client):
        """Tracked order → returns status dict."""
        ib_trade = make_ib_trade(order_id=70, status="Filled")
        ib_trade.orderStatus.filled = 1
        ib_trade.orderStatus.remaining = 0
        ib_trade.orderStatus.avgFillPrice = 6050.25
        connected_client._orders[70] = ib_trade

        result = await connected_client.get_order_status(70)

        assert result is not None
        assert result["status"] == "Filled"
        assert result["filled"] == 1
        assert result["remaining"] == 0
        assert result["avgFillPrice"] == 6050.25

    @pytest.mark.asyncio
    async def test_order_not_found(self, connected_client):
        """Untracked order → returns None."""
        result = await connected_client.get_order_status(999)

        assert result is None

    @pytest.mark.asyncio
    async def test_not_connected(self, client):
        """Not connected → returns None."""
        client._connected = False

        result = await client.get_order_status(70)

        assert result is None


# =============================================================================
# cancel_all_open_orders() Tests
# =============================================================================


class TestIBKRClientCancelAllOpenOrders:
    """Tests for IBKRClient.cancel_all_open_orders()."""

    @pytest.mark.asyncio
    async def test_cancels_open_orders(self, connected_client, mock_ib):
        """Cancels all orders with open status."""
        submitted = make_ib_trade(order_id=80, status="Submitted")
        presubmitted = make_ib_trade(order_id=81, status="PreSubmitted")
        filled = make_ib_trade(order_id=82, status="Filled")
        connected_client._orders = {80: submitted, 81: presubmitted, 82: filled}

        result = await connected_client.cancel_all_open_orders()

        assert result == 2  # Only submitted + presubmitted
        assert mock_ib.cancelOrder.call_count == 2

    @pytest.mark.asyncio
    async def test_no_open_orders(self, connected_client, mock_ib):
        """No open orders → returns 0."""
        filled = make_ib_trade(order_id=83, status="Filled")
        connected_client._orders = {83: filled}

        result = await connected_client.cancel_all_open_orders()

        assert result == 0
        mock_ib.cancelOrder.assert_not_called()

    @pytest.mark.asyncio
    async def test_not_connected(self, client):
        """Not connected → returns 0."""
        client._connected = False

        result = await client.cancel_all_open_orders()

        assert result == 0


# =============================================================================
# get_positions() Tests
# =============================================================================


class TestIBKRClientGetPositions:
    """Tests for IBKRClient.get_positions() using IB.portfolio()."""

    @pytest.mark.asyncio
    async def test_returns_mapped_positions(self, connected_client, mock_ib):
        """Portfolio items with known tickers → mapped to Keryx tickers with unrealized P&L."""
        item = MagicMock()
        item.contract.symbol = "MES"
        item.position = 2
        item.averageCost = 6050.0
        item.unrealizedPNL = 192.50
        mock_ib.portfolio.return_value = [item]

        result = await connected_client.get_positions()

        assert len(result) == 1
        assert result[0]["ticker"] == "MES"
        assert result[0]["quantity"] == 2
        assert result[0]["avg_cost"] == 6050.0
        assert result[0]["unrealized_pnl"] == 192.50

    @pytest.mark.asyncio
    async def test_ignores_unknown_symbols(self, connected_client, mock_ib):
        """Portfolio items for unknown symbols → filtered out."""
        item = MagicMock()
        item.contract.symbol = "AAPL"
        item.position = 100
        item.averageCost = 150.0
        item.unrealizedPNL = 50.0
        mock_ib.portfolio.return_value = [item]

        result = await connected_client.get_positions()

        assert result == []

    @pytest.mark.asyncio
    async def test_ignores_zero_positions(self, connected_client, mock_ib):
        """Zero-quantity portfolio items → filtered out."""
        item = MagicMock()
        item.contract.symbol = "MES"
        item.position = 0
        item.averageCost = 6050.0
        item.unrealizedPNL = 0.0
        mock_ib.portfolio.return_value = [item]

        result = await connected_client.get_positions()

        assert result == []

    @pytest.mark.asyncio
    async def test_not_connected(self, client):
        """Not connected → returns empty list."""
        client._connected = False

        result = await client.get_positions()

        assert result == []

    @pytest.mark.asyncio
    async def test_negative_position_short(self, connected_client, mock_ib):
        """Negative position (short) → quantity is negative."""
        item = MagicMock()
        item.contract.symbol = "MES"
        item.position = -1
        item.averageCost = 6100.0
        item.unrealizedPNL = -75.0
        mock_ib.portfolio.return_value = [item]

        result = await connected_client.get_positions()

        assert len(result) == 1
        assert result[0]["quantity"] == -1
        assert result[0]["unrealized_pnl"] == -75.0


# =============================================================================
# GET /broker/positions Endpoint Tests
# =============================================================================


class TestBrokerPositionsEndpoint:
    """Tests for GET /broker/positions endpoint (routers/broker.py)."""

    @pytest.mark.asyncio
    async def test_returns_positions_when_connected(self):
        """Connected IBKR with positions → returns positions list + connected=True."""
        from routers.broker import get_broker_positions

        mock_client = AsyncMock()
        mock_client.is_connected.return_value = True
        mock_client.get_positions.return_value = [
            {
                "ticker": "MES",
                "quantity": 2,
                "avg_cost": 30250.0,  # IBKR averageCost is notional: 6050 * $5
                "unrealized_pnl": 192.50,
            }
        ]

        # The endpoint does `from main import _get_ibkr_client` inside the function body,
        # so we patch it on `main`.
        with patch("main._get_ibkr_client", return_value=mock_client):
            result = await get_broker_positions()

        assert result.connected is True
        assert len(result.positions) == 1
        assert result.positions[0].ticker == "MES"
        assert result.positions[0].quantity == 2
        assert result.positions[0].avg_cost == 6050.0  # Divided by multiplier (5)
        assert result.positions[0].unrealized_pnl == 192.50

    @pytest.mark.asyncio
    async def test_returns_disconnected_when_client_none(self):
        """No IBKR client → connected=False, empty positions."""
        from routers.broker import get_broker_positions

        with patch("main._get_ibkr_client", return_value=None):
            result = await get_broker_positions()

        assert result.connected is False
        assert result.positions == []

    @pytest.mark.asyncio
    async def test_returns_disconnected_when_not_connected(self):
        """IBKR client exists but not connected → connected=False, empty positions."""
        from routers.broker import get_broker_positions

        mock_client = MagicMock()
        mock_client.is_connected.return_value = False

        with patch("main._get_ibkr_client", return_value=mock_client):
            result = await get_broker_positions()

        assert result.connected is False
        assert result.positions == []

    @pytest.mark.asyncio
    async def test_returns_empty_when_flat(self):
        """Connected but no positions (flat) → connected=True, empty list."""
        from routers.broker import get_broker_positions

        mock_client = AsyncMock()
        mock_client.is_connected.return_value = True
        mock_client.get_positions.return_value = []

        with patch("main._get_ibkr_client", return_value=mock_client):
            result = await get_broker_positions()

        assert result.connected is True
        assert result.positions == []

    @pytest.mark.asyncio
    async def test_multiple_positions(self):
        """Multiple portfolio items → all returned."""
        from routers.broker import get_broker_positions

        mock_client = AsyncMock()
        mock_client.is_connected.return_value = True
        mock_client.get_positions.return_value = [
            {"ticker": "MES", "quantity": 2, "avg_cost": 30250.0, "unrealized_pnl": 100.0},
            {"ticker": "MNQ", "quantity": -1, "avg_cost": 42000.0, "unrealized_pnl": -50.0},
        ]

        with patch("main._get_ibkr_client", return_value=mock_client):
            result = await get_broker_positions()

        assert result.connected is True
        assert len(result.positions) == 2
        assert result.positions[0].ticker == "MES"
        assert result.positions[1].ticker == "MNQ"
        assert result.positions[1].quantity == -1
        assert result.positions[1].unrealized_pnl == -50.0
