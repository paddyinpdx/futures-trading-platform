"""
Unit tests for IBKRClient.

Tests the IBKR Gateway client with mocked ib_async library.
Mocking is correct here — ib_async is an external dependency.
"""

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
    ib.disconnect = MagicMock()
    ib.disconnectedEvent = MagicMock()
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
        client._tickers["MES1"] = make_ticker(last=6050.25)

        result = client.get_price("MES1")

        assert result == 6050.25

    def test_returns_close_when_last_is_nan(self, client):
        """last=NaN, close=6045.0 → returns close as fallback."""
        client._tickers["MES1"] = make_ticker(last=math.nan, close=6045.0)

        result = client.get_price("MES1")

        assert result == 6045.0

    def test_returns_none_when_both_nan(self, client):
        """last=NaN, close=NaN → returns None."""
        client._tickers["MES1"] = make_ticker(last=math.nan, close=math.nan)

        result = client.get_price("MES1")

        assert result is None

    def test_returns_none_for_unknown_ticker(self, client):
        """No Ticker cached for ticker → returns None."""
        client._tickers["MES1"] = make_ticker(last=6050.0)

        result = client.get_price("ES1")

        assert result is None

    def test_returns_none_when_no_tickers_subscribed(self, client):
        """Empty _tickers dict → returns None."""
        assert client._tickers == {}

        result = client.get_price("MES1")

        assert result is None

    def test_casts_to_float(self, client):
        """Ticker last is int-like → returns float."""
        client._tickers["MES1"] = make_ticker(last=6050)

        result = client.get_price("MES1")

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

        # Should have qualified contracts for MES1 and MNQ1
        assert mock_ib.qualifyContractsAsync.call_count == 2
        assert mock_ib.reqMktData.call_count == 2
        # Both tickers should be subscribed
        assert "MES1" in client._tickers
        assert "MNQ1" in client._tickers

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
        # Only one ticker should be subscribed (the one that qualified)
        assert len(client._tickers) == 1

    @pytest.mark.asyncio
    async def test_connect_raises_on_gateway_unreachable(self, client, mock_ib):
        """connectAsync raises → _connected stays False, exception re-raised."""
        mock_ib.connectAsync.side_effect = ConnectionRefusedError("Gateway unreachable")

        with pytest.raises(ConnectionRefusedError, match="Gateway unreachable"):
            await client.connect()

        assert client._connected is False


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
        client._tickers["MES1"] = make_ticker(last=6050.0)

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
        """Calling _on_disconnect() sets _connected=False."""
        client._connected = True

        client._on_disconnect()

        assert client._connected is False
