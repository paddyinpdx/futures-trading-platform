"""
IBKR Gateway Client for Keryx

Thin async wrapper around ib_async.IB for price streaming.
Subscribes to market data for configured tickers and caches
the latest price in-memory via ib_async's background updates.

Usage:
    client = IBKRClient(host="ib-gateway", port=4002)
    await client.connect()
    price = client.get_price("MES1")  # Non-blocking read from cache
    await client.disconnect()
"""

from typing import Optional

from ib_async import ContFuture, Contract, IB, Ticker

from utils.logger import log_error, log_info, log_warning


# Internal ticker → IBKR contract mapping
_CONTRACT_MAP: dict[str, Contract] = {
    "MES1": ContFuture("MES", exchange="CME"),
    "MNQ1": ContFuture("MNQ", exchange="CME"),
}


class IBKRClient:
    """
    Async IBKR client for price streaming via IB Gateway.

    Connects to IB Gateway, subscribes to market data for configured tickers,
    and provides non-blocking price reads from ib_async's cached Ticker objects.
    """

    def __init__(self, host: str = "ib-gateway", port: int = 4002, client_id: int = 1):
        self._host = host
        self._port = port
        self._client_id = client_id
        self._ib = IB()
        self._tickers: dict[str, Ticker] = {}
        self._connected = False

        # Register disconnect handler
        self._ib.disconnectedEvent += self._on_disconnect

    async def connect(self) -> None:
        """Connect to IB Gateway and subscribe to market data."""
        try:
            await self._ib.connectAsync(
                host=self._host,
                port=self._port,
                clientId=self._client_id,
                readonly=True,
            )
            self._connected = True
            log_info(f"Connected to IBKR Gateway at {self._host}:{self._port}")

            # Qualify and subscribe to contracts
            for ticker, contract in _CONTRACT_MAP.items():
                try:
                    qualified = await self._ib.qualifyContractsAsync(contract)
                    if qualified:
                        ib_ticker = self._ib.reqMktData(qualified[0])
                        self._tickers[ticker] = ib_ticker
                        log_info(f"Subscribed to IBKR market data: {ticker} → {qualified[0]}")
                    else:
                        log_warning(f"Failed to qualify IBKR contract for {ticker}")
                except Exception as e:  # noqa: BLE001 - IBKR contract qualification
                    log_error(f"Error subscribing to {ticker}: {e}")

        except Exception as e:  # noqa: BLE001 - IBKR connection failure
            self._connected = False
            log_error(f"Failed to connect to IBKR Gateway: {e}")
            raise

    def get_price(self, ticker: str) -> Optional[float]:
        """
        Get latest price for a ticker (non-blocking read from cache).

        ib_async updates Ticker objects in the background. This just reads
        the cached last price — no network call.

        Args:
            ticker: Internal ticker (e.g., "MES1", "MNQ1")

        Returns:
            Last price as float, or None if not available
        """
        ib_ticker = self._tickers.get(ticker)
        if ib_ticker is None:
            return None

        # ib_async uses nan for unset prices
        import math

        price = ib_ticker.last
        if price is not None and not math.isnan(price):
            return float(price)

        # Fall back to close price if last isn't available yet
        price = ib_ticker.close
        if price is not None and not math.isnan(price):
            return float(price)

        return None

    def is_connected(self) -> bool:
        """Check if connected to IB Gateway."""
        return self._connected and self._ib.isConnected()

    async def disconnect(self) -> None:
        """Disconnect from IB Gateway."""
        if self._ib.isConnected():
            self._ib.disconnect()
        self._connected = False
        self._tickers.clear()
        log_info("Disconnected from IBKR Gateway")

    def _on_disconnect(self) -> None:
        """Handle unexpected disconnection."""
        self._connected = False
        log_warning("IBKR Gateway disconnected unexpectedly")
