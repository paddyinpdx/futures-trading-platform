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
    # _recover_open_orders triggers reqAllOpenOrdersAsync to refresh ib_async's
    # state and then reads ib.trades() to populate the cache — mock both.
    ib.reqOpenOrdersAsync = AsyncMock(return_value=[])
    ib.reqAllOpenOrdersAsync = AsyncMock(return_value=[])
    ib.trades = MagicMock(return_value=[])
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
        """connect() triggers reqAllOpenOrdersAsync and populates the cache
        from ib.trades()."""
        recovered_trade = make_ib_trade(order_id=100, status="Submitted")
        mock_ib.qualifyContractsAsync.return_value = [MagicMock()]
        mock_ib.reqMktData.return_value = make_ticker(last=6050.0)
        mock_ib.trades.return_value = [recovered_trade]

        await client.connect()

        mock_ib.reqAllOpenOrdersAsync.assert_awaited()
        assert 100 in client._ibkr_trades_cache
        assert client._ibkr_trades_cache[100] is recovered_trade

    @pytest.mark.asyncio
    async def test_no_open_orders(self, client, mock_ib):
        """No open orders at gateway → _ibkr_trades_cache stays empty."""
        mock_ib.qualifyContractsAsync.return_value = [MagicMock()]
        mock_ib.reqMktData.return_value = make_ticker(last=6050.0)
        mock_ib.trades.return_value = []

        await client.connect()

        assert client._ibkr_trades_cache == {}

    @pytest.mark.asyncio
    async def test_skips_already_tracked_orders(self, client, mock_ib):
        """Orders already in _ibkr_trades_cache are not replaced."""
        existing_trade = make_ib_trade(order_id=100, status="Submitted")
        client._ibkr_trades_cache[100] = existing_trade

        recovered_trade = make_ib_trade(order_id=100, status="Filled")
        mock_ib.qualifyContractsAsync.return_value = [MagicMock()]
        mock_ib.reqMktData.return_value = make_ticker(last=6050.0)
        mock_ib.trades.return_value = [recovered_trade]

        await client.connect()

        # Should keep the existing reference, not replace with recovered
        assert client._ibkr_trades_cache[100] is existing_trade

    @pytest.mark.asyncio
    async def test_recovers_multiple_orders(self, client, mock_ib):
        """Multiple open orders recovered."""
        trade1 = make_ib_trade(order_id=101, status="Submitted")
        trade2 = make_ib_trade(order_id=102, status="PreSubmitted")
        mock_ib.qualifyContractsAsync.return_value = [MagicMock()]
        mock_ib.reqMktData.return_value = make_ticker(last=6050.0)
        mock_ib.trades.return_value = [trade1, trade2]

        await client.connect()

        assert 101 in client._ibkr_trades_cache
        assert 102 in client._ibkr_trades_cache

    @pytest.mark.asyncio
    async def test_recovery_failure_is_non_fatal(self, client, mock_ib):
        """reqAllOpenOrdersAsync raises → connect() still succeeds."""
        mock_ib.qualifyContractsAsync.return_value = [MagicMock()]
        mock_ib.reqMktData.return_value = make_ticker(last=6050.0)
        mock_ib.reqAllOpenOrdersAsync.side_effect = Exception("Timeout")

        await client.connect()

        assert client._connected is True
        assert client._ibkr_trades_cache == {}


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
        assert 42 in connected_client._ibkr_trades_cache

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

    @pytest.mark.asyncio
    async def test_uses_gtc_and_outside_rth(self, connected_client, mock_ib):
        """The market-close path must pin tif="GTC" and outsideRth=True.

        ib_async defaults are tif='' (IBKR maps to **Day**) and outsideRth=False
        (RTH-only). The 2026-05-11 prod incident — a Keryx-issued SELL MKT close
        placed during the ON session showed up as Day, 0 Filled in IBKR mobile —
        was caused by MarketOrder() being constructed with neither kwarg set.
        Paired with INV-7 AST invariant in test_bracket_invariants.py; both must
        pass to commit. The trader does NOT use Day orders.
        """
        mock_ib.placeOrder.return_value = make_ib_trade(order_id=99)
        with patch("brokers.ibkr.client.MarketOrder") as mock_market_order:
            mock_market_order.return_value = MagicMock()
            await connected_client.place_market_order("MES", "SELL", 2)

        mock_market_order.assert_called_once()
        kwargs = mock_market_order.call_args.kwargs
        assert kwargs["tif"] == "GTC", (
            f"place_market_order must pin tif='GTC'; got {kwargs.get('tif')!r}. "
            f"Default '' is mapped to Day by IBKR — the trader does not use Day orders."
        )
        assert kwargs["outsideRth"] is True, (
            f"place_market_order must pin outsideRth=True; got {kwargs.get('outsideRth')!r}. "
            f"Default False blocks fills during ON; a market close that doesn't fill is dangerous."
        )

    @pytest.mark.asyncio
    async def test_order_ref_passed_through(self, connected_client, mock_ib):
        """`order_ref` (when supplied) lands on Order.orderRef.

        Pinned because the F12 lost-response retry depends on
        find_orders_by_ref() being able to locate the first attempt at IBKR.
        """
        fake_order = MagicMock()
        fake_order.orderRef = ""
        with patch("brokers.ibkr.client.MarketOrder", return_value=fake_order):
            mock_ib.placeOrder.return_value = make_ib_trade(order_id=100)
            await connected_client.place_market_order("MES", "SELL", 2, order_ref="keryx-close-abc")

        assert fake_order.orderRef == "keryx-close-abc"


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
        assert 43 in connected_client._ibkr_trades_cache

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


# =============================================================================
# cancel_order() Tests
# =============================================================================


class TestIBKRClientCancelOrder:
    """Tests for IBKRClient.cancel_order()."""

    @pytest.mark.asyncio
    async def test_success(self, connected_client, mock_ib):
        """Cancel existing order → returns True."""
        ib_trade = make_ib_trade(order_id=60)
        connected_client._ibkr_trades_cache[60] = ib_trade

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
        connected_client._ibkr_trades_cache[61] = ib_trade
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
        connected_client._ibkr_trades_cache[70] = ib_trade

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
        connected_client._ibkr_trades_cache = {80: submitted, 81: presubmitted, 82: filled}

        result = await connected_client.cancel_all_open_orders()

        assert result == 2  # Only submitted + presubmitted
        assert mock_ib.cancelOrder.call_count == 2

    @pytest.mark.asyncio
    async def test_no_open_orders(self, connected_client, mock_ib):
        """No open orders → returns 0."""
        filled = make_ib_trade(order_id=83, status="Filled")
        connected_client._ibkr_trades_cache = {83: filled}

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


# =============================================================================
# place_native_bracket() — field-shape + invariant tests
# =============================================================================


class TestIBKRClientPlaceNativeBracketValidation:
    """Input validation runs before any broker call. These are sync raises;
    bad inputs must not reach IBKR or partially place anything."""

    @pytest.mark.asyncio
    async def test_invalid_parent_type_raises(self, connected_client):
        with pytest.raises(ValueError, match="parent_type"):
            await connected_client.place_native_bracket(
                ticker="MES",
                direction="long",
                parent_type="stop",
                quantity=1,
                sl_price=6000.0,
                tp_price=6100.0,
            )

    @pytest.mark.asyncio
    async def test_limit_without_parent_limit_price_raises(self, connected_client):
        with pytest.raises(ValueError, match="parent_limit_price"):
            await connected_client.place_native_bracket(
                ticker="MES",
                direction="long",
                parent_type="limit",
                quantity=1,
                sl_price=6000.0,
                tp_price=6100.0,
            )

    @pytest.mark.asyncio
    async def test_nonpositive_quantity_raises(self, connected_client):
        with pytest.raises(ValueError, match="quantity"):
            await connected_client.place_native_bracket(
                ticker="MES",
                direction="long",
                parent_type="market",
                quantity=0,
                sl_price=6000.0,
                tp_price=6100.0,
            )

    @pytest.mark.asyncio
    async def test_nonpositive_sl_price_raises(self, connected_client):
        with pytest.raises(ValueError, match="sl_price"):
            await connected_client.place_native_bracket(
                ticker="MES",
                direction="long",
                parent_type="market",
                quantity=1,
                sl_price=0.0,
                tp_price=6100.0,
            )

    @pytest.mark.asyncio
    async def test_nonpositive_tp_price_raises(self, connected_client):
        with pytest.raises(ValueError, match="tp_price"):
            await connected_client.place_native_bracket(
                ticker="MES",
                direction="long",
                parent_type="market",
                quantity=1,
                sl_price=6000.0,
                tp_price=-1.0,
            )


class TestIBKRClientPlaceNativeBracketBoundary:
    """Pre-broker boundary checks."""

    @pytest.mark.asyncio
    async def test_not_connected_returns_error(self, client):
        client._connected = False

        result = await client.place_native_bracket(
            ticker="MES",
            direction="long",
            parent_type="market",
            quantity=1,
            sl_price=6000.0,
            tp_price=6100.0,
        )

        assert result["ok"] is False
        assert result["error"] == "not_connected"

    @pytest.mark.asyncio
    async def test_no_qualified_contract_returns_error(self, client):
        client._connected = True
        # No qualified contract for SPX in the fixture.

        result = await client.place_native_bracket(
            ticker="SPX",
            direction="long",
            parent_type="market",
            quantity=1,
            sl_price=6000.0,
            tp_price=6100.0,
        )

        assert result["ok"] is False
        assert result["error"] == "no_contract"


class TestIBKRClientPlaceNativeBracketFieldShape:
    """The native-bracket primitive imposes a strict field shape:
      - parent: transmit=False, no parentId — entry order.
      - SL:     transmit=False, parentId=parent_oid — protective stop.
      - TP:     transmit=True,  parentId=parent_oid — last child flushes.

    Get any of these wrong and IBKR either rejects the batch or
    transmits it partially (the bug class behind 2026-05-08 incidents).
    Each test pins one invariant.
    """

    @pytest.mark.asyncio
    async def test_long_market_entry_constructs_buy_parent_and_sell_children(
        self, connected_client, mock_ib, patched_orders
    ):
        # getReqId returns parent=10, sl=11, tp=12 in order.
        mock_ib.client.getReqId = MagicMock(side_effect=[10, 11, 12])
        mock_ib.placeOrder.side_effect = [
            make_ib_trade(order_id=10),
            make_ib_trade(order_id=11),
            make_ib_trade(order_id=12),
        ]

        result = await connected_client.place_native_bracket(
            ticker="MES",
            direction="long",
            parent_type="market",
            quantity=1,
            sl_price=6000.0,
            tp_price=6100.0,
        )

        assert result["ok"] is True
        assert result["ibkr_entry_order_id"] == 10
        assert result["ibkr_stop_order_id"] == 11
        assert result["ibkr_tp_order_id"] == 12

        # Inspect the 3 Order objects passed to placeOrder.
        calls = mock_ib.placeOrder.call_args_list
        parent_order = calls[0].args[1]
        sl_order = calls[1].args[1]
        tp_order = calls[2].args[1]

        assert parent_order.action == "BUY"  # long
        assert sl_order.action == "SELL"  # exit side opposite
        assert tp_order.action == "SELL"

    @pytest.mark.asyncio
    async def test_short_market_entry_flips_actions(
        self, connected_client, mock_ib, patched_orders
    ):
        mock_ib.client.getReqId = MagicMock(side_effect=[20, 21, 22])
        mock_ib.placeOrder.side_effect = [
            make_ib_trade(order_id=20),
            make_ib_trade(order_id=21),
            make_ib_trade(order_id=22),
        ]

        await connected_client.place_native_bracket(
            ticker="MES",
            direction="short",
            parent_type="market",
            quantity=1,
            sl_price=6100.0,
            tp_price=6000.0,
        )

        calls = mock_ib.placeOrder.call_args_list
        parent_order = calls[0].args[1]
        sl_order = calls[1].args[1]
        tp_order = calls[2].args[1]

        assert parent_order.action == "SELL"  # short
        assert sl_order.action == "BUY"
        assert tp_order.action == "BUY"

    @pytest.mark.asyncio
    async def test_transmit_flag_chain_is_false_false_true(
        self, connected_client, mock_ib, patched_orders
    ):
        """parent + SL transmit=False, TP transmit=True. IBKR holds the
        batch and only transmits when the last child (TP) carries
        transmit=True. Any other shape transmits partially or not at all."""
        mock_ib.client.getReqId = MagicMock(side_effect=[30, 31, 32])
        mock_ib.placeOrder.side_effect = [
            make_ib_trade(order_id=30),
            make_ib_trade(order_id=31),
            make_ib_trade(order_id=32),
        ]

        await connected_client.place_native_bracket(
            ticker="MES",
            direction="long",
            parent_type="market",
            quantity=1,
            sl_price=6000.0,
            tp_price=6100.0,
        )

        calls = mock_ib.placeOrder.call_args_list
        assert calls[0].args[1].transmit is False
        assert calls[1].args[1].transmit is False
        assert calls[2].args[1].transmit is True

    @pytest.mark.asyncio
    async def test_children_share_parent_id_chain(self, connected_client, mock_ib, patched_orders):
        """SL.parentId and TP.parentId both equal the parent's orderId.
        Drop the chain and IBKR treats them as standalone orders that
        won't auto-cancel on each other's fill."""
        mock_ib.client.getReqId = MagicMock(side_effect=[40, 41, 42])
        mock_ib.placeOrder.side_effect = [
            make_ib_trade(order_id=40),
            make_ib_trade(order_id=41),
            make_ib_trade(order_id=42),
        ]

        await connected_client.place_native_bracket(
            ticker="MES",
            direction="long",
            parent_type="market",
            quantity=1,
            sl_price=6000.0,
            tp_price=6100.0,
        )

        calls = mock_ib.placeOrder.call_args_list
        parent_oid = calls[0].args[1].orderId
        sl_parent_id = calls[1].args[1].parentId
        tp_parent_id = calls[2].args[1].parentId

        assert sl_parent_id == parent_oid
        assert tp_parent_id == parent_oid

    @pytest.mark.asyncio
    async def test_all_legs_pin_gtc_and_outside_rth(
        self, connected_client, mock_ib, patched_orders
    ):
        """``tif='GTC'`` and ``outsideRth=True`` are mandatory IBKR
        invariants for protective orders (DAY orders auto-cancel at
        session close, leaving naked positions overnight)."""
        mock_ib.client.getReqId = MagicMock(side_effect=[50, 51, 52])
        mock_ib.placeOrder.side_effect = [
            make_ib_trade(order_id=50),
            make_ib_trade(order_id=51),
            make_ib_trade(order_id=52),
        ]

        await connected_client.place_native_bracket(
            ticker="MES",
            direction="long",
            parent_type="market",
            quantity=1,
            sl_price=6000.0,
            tp_price=6100.0,
        )

        for call in mock_ib.placeOrder.call_args_list:
            order = call.args[1]
            assert order.tif == "GTC"
            assert order.outsideRth is True

    @pytest.mark.asyncio
    async def test_limit_parent_uses_limit_order_class(
        self, connected_client, mock_ib, patched_orders
    ):
        """LMT entry → parent is a LimitOrder with rounded lmtPrice;
        children remain STP + LMT regardless of parent type."""
        mock_ib.client.getReqId = MagicMock(side_effect=[60, 61, 62])
        mock_ib.placeOrder.side_effect = [
            make_ib_trade(order_id=60),
            make_ib_trade(order_id=61),
            make_ib_trade(order_id=62),
        ]

        await connected_client.place_native_bracket(
            ticker="MES",
            direction="long",
            parent_type="limit",
            quantity=1,
            sl_price=6000.0,
            tp_price=6100.0,
            parent_limit_price=6050.0,
        )

        calls = mock_ib.placeOrder.call_args_list
        assert calls[0].args[1].orderType == "LMT"
        assert calls[0].args[1].lmtPrice == 6050.0
        assert calls[1].args[1].orderType == "STP"
        assert calls[2].args[1].orderType == "LMT"

    @pytest.mark.asyncio
    async def test_placement_failure_cleans_up_already_placed(
        self, connected_client, mock_ib, patched_orders
    ):
        """If any leg fails, every already-placed leg must be cancelled —
        partial brackets are the structural risk path."""
        mock_ib.client.getReqId = MagicMock(side_effect=[70, 71, 72])
        # Parent + SL succeed; TP raises.
        parent_trade = make_ib_trade(order_id=70)
        sl_trade = make_ib_trade(order_id=71)
        mock_ib.placeOrder.side_effect = [parent_trade, sl_trade, Exception("TP rejected")]

        result = await connected_client.place_native_bracket(
            ticker="MES",
            direction="long",
            parent_type="market",
            quantity=1,
            sl_price=6000.0,
            tp_price=6100.0,
        )

        assert result["ok"] is False
        assert "placement_error" in (result["error"] or "")

        # Both placed legs should have been cancelled.
        cancelled_orders = [c.args[0] for c in mock_ib.cancelOrder.call_args_list]
        cancelled_ids = {o.orderId for o in cancelled_orders}
        assert 70 in cancelled_ids
        assert 71 in cancelled_ids


# =============================================================================
# modify_order() — including the 884fc701 transmit=True fix
# =============================================================================


class TestIBKRClientModifyOrderValidation:
    @pytest.mark.asyncio
    async def test_no_changes_raises(self, connected_client):
        with pytest.raises(ValueError, match="must provide at least one"):
            await connected_client.modify_order(order_id=1)

    @pytest.mark.asyncio
    async def test_nonpositive_new_quantity_raises(self, connected_client):
        with pytest.raises(ValueError, match="new_quantity"):
            await connected_client.modify_order(order_id=1, new_quantity=0)

    @pytest.mark.asyncio
    async def test_nonpositive_new_aux_raises(self, connected_client):
        with pytest.raises(ValueError, match="new_aux_price"):
            await connected_client.modify_order(order_id=1, new_aux_price=0.0)

    @pytest.mark.asyncio
    async def test_nonpositive_new_limit_raises(self, connected_client):
        with pytest.raises(ValueError, match="new_limit_price"):
            await connected_client.modify_order(order_id=1, new_limit_price=-1.0)


class TestIBKRClientModifyOrderBoundary:
    @pytest.mark.asyncio
    async def test_not_connected_returns_false(self, client):
        client._connected = False

        result = await client.modify_order(order_id=1, new_aux_price=6000.0)

        assert result is False

    @pytest.mark.asyncio
    async def test_unknown_order_returns_false(self, connected_client):
        # _ibkr_trades_cache dict is empty.
        result = await connected_client.modify_order(order_id=999, new_aux_price=6000.0)

        assert result is False


class TestIBKRClientModifyOrderFieldShape:
    """The transmit=True invariant here is the production-side fix for
    trade 884fc701 (2026-05-15): the cached Order from a native-bracket
    placement retains ``transmit=False`` on the parent and SL. Reusing
    those Order objects for a modify must FORCE ``transmit=True``,
    otherwise IBKR receives a 'stage but do not transmit' request and
    the modify silently never lands. The handler does this unconditionally;
    these tests pin that invariant.
    """

    def _seed_tracked_order(self, client, mock_ib, order_id: int, *, transmit: bool = False):
        """Insert a tracked IBTrade whose Order matches the cached state
        we observe in production after a native-bracket placement."""
        ib_trade = make_ib_trade(order_id=order_id)
        ib_trade.order.transmit = transmit
        ib_trade.order.auxPrice = 6000.0
        ib_trade.order.lmtPrice = 6100.0
        ib_trade.order.totalQuantity = 1
        client._ibkr_trades_cache[order_id] = ib_trade
        return ib_trade

    @pytest.mark.asyncio
    async def test_aux_modify_mutates_aux_and_forces_transmit_true(self, connected_client, mock_ib):
        ib_trade = self._seed_tracked_order(connected_client, mock_ib, 100)

        result = await connected_client.modify_order(order_id=100, new_aux_price=5990.0)

        assert result is True
        assert ib_trade.order.auxPrice == 5990.0
        assert ib_trade.order.transmit is True, (
            "884fc701 root cause: modify must force transmit=True on the "
            "cached Order — without it IBKR treats the modify as 'stage "
            "but do not transmit' and never applies the change."
        )
        mock_ib.placeOrder.assert_called_once()

    @pytest.mark.asyncio
    async def test_limit_modify_mutates_lmt_and_forces_transmit_true(
        self, connected_client, mock_ib
    ):
        ib_trade = self._seed_tracked_order(connected_client, mock_ib, 101)

        result = await connected_client.modify_order(order_id=101, new_limit_price=6120.0)

        assert result is True
        assert ib_trade.order.lmtPrice == 6120.0
        assert ib_trade.order.transmit is True

    @pytest.mark.asyncio
    async def test_quantity_modify_mutates_qty_and_forces_transmit_true(
        self, connected_client, mock_ib
    ):
        ib_trade = self._seed_tracked_order(connected_client, mock_ib, 102)

        result = await connected_client.modify_order(order_id=102, new_quantity=2)

        assert result is True
        assert ib_trade.order.totalQuantity == 2
        assert ib_trade.order.transmit is True

    @pytest.mark.asyncio
    async def test_combined_modify_applies_all_fields(self, connected_client, mock_ib):
        ib_trade = self._seed_tracked_order(connected_client, mock_ib, 103)

        result = await connected_client.modify_order(
            order_id=103, new_aux_price=5985.0, new_limit_price=6130.0, new_quantity=3
        )

        assert result is True
        assert ib_trade.order.auxPrice == 5985.0
        assert ib_trade.order.lmtPrice == 6130.0
        assert ib_trade.order.totalQuantity == 3
        assert ib_trade.order.transmit is True
        # Single resubmit — IBKR sees the whole change atomically, not 3 passes.
        mock_ib.placeOrder.assert_called_once()

    @pytest.mark.asyncio
    async def test_place_order_raises_returns_false(self, connected_client, mock_ib):
        self._seed_tracked_order(connected_client, mock_ib, 104)
        mock_ib.placeOrder.side_effect = Exception("IBKR rejected modify")

        result = await connected_client.modify_order(order_id=104, new_aux_price=5990.0)

        assert result is False

    @pytest.mark.asyncio
    async def test_modify_reuses_same_order_id(self, connected_client, mock_ib):
        """A true modify must reuse the same orderId — different orderIds
        would cancel + replace, which is a different broker semantic
        (the cancel-and-replace direction was abandoned per
        plans/ibkr-architecture-status-2026-05-15.md)."""
        ib_trade = self._seed_tracked_order(connected_client, mock_ib, 105)
        original_oid = ib_trade.order.orderId

        await connected_client.modify_order(order_id=105, new_aux_price=5990.0)

        # placeOrder was called with the SAME Order object (same orderId).
        placed_order = mock_ib.placeOrder.call_args.args[1]
        assert placed_order.orderId == original_oid
