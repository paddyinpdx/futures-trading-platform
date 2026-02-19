"""
IBKR Gateway Client for Keryx

Async wrapper around ib_async.IB for price streaming and order management.
Subscribes to market data for configured tickers and caches
the latest price in-memory via ib_async's background updates.

Usage:
    client = IBKRClient(host="ib-gateway", port=4002)
    await client.connect()
    price = client.get_price("MES1")  # Non-blocking read from cache
    await client.place_market_order("MES1", "BUY", 1)
    await client.disconnect()
"""

from typing import Optional

from ib_async import ContFuture, Contract, IB, MarketOrder, StopOrder, Ticker
from ib_async import Trade as IBTrade

from domain.types import OrderStatusDict
from utils.logger import log_error, log_info, log_warning


# Internal ticker → IBKR contract mapping
_CONTRACT_MAP: dict[str, Contract] = {
    "MES1": ContFuture("MES", exchange="CME"),
    "MNQ1": ContFuture("MNQ", exchange="CME"),
}


class IBKRClient:
    """
    Async IBKR client for price streaming and order management via IB Gateway.

    Connects to IB Gateway, subscribes to market data for configured tickers,
    and provides non-blocking price reads from ib_async's cached Ticker objects.
    Also provides order placement, modification, and cancellation.
    """

    def __init__(self, host: str = "ib-gateway", port: int = 4002, client_id: int = 1):
        self._host = host
        self._port = port
        self._client_id = client_id
        self._ib = IB()
        self._tickers: dict[str, Ticker] = {}
        self._connected = False
        # Track placed orders for status queries and modifications
        self._orders: dict[int, IBTrade] = {}
        # Cache qualified contracts so order methods don't need to re-qualify
        self._qualified_contracts: dict[str, Contract] = {}

        # Register disconnect handler
        self._ib.disconnectedEvent += self._on_disconnect

    async def connect(self) -> None:
        """Connect to IB Gateway and subscribe to market data."""
        try:
            await self._ib.connectAsync(
                host=self._host,
                port=self._port,
                clientId=self._client_id,
            )
            self._connected = True
            log_info(f"Connected to IBKR Gateway at {self._host}:{self._port}")

            # Qualify and subscribe to contracts
            for ticker, contract in _CONTRACT_MAP.items():
                try:
                    qualified = await self._ib.qualifyContractsAsync(contract)
                    if qualified:
                        self._qualified_contracts[ticker] = qualified[0]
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

    # =========================================================================
    # Order Management
    # =========================================================================

    async def place_market_order(self, ticker: str, action: str, quantity: int) -> Optional[int]:
        """
        Place a market order.

        Args:
            ticker: Internal ticker (e.g., "MES1")
            action: "BUY" or "SELL"
            quantity: Number of contracts

        Returns:
            IBKR order ID, or None on failure
        """
        if not self.is_connected():
            log_warning(f"Cannot place market order: not connected (ticker={ticker})")
            return None

        contract = self._qualified_contracts.get(ticker)
        if not contract:
            log_error(f"No qualified contract for {ticker}")
            return None

        try:
            order = MarketOrder(action, quantity)
            ib_trade = self._ib.placeOrder(contract, order)
            order_id: int = ib_trade.order.orderId  # ib_async types as Any
            self._orders[order_id] = ib_trade
            log_info(f"IBKR market order placed: {action} {quantity} {ticker} (orderId={order_id})")
            return order_id
        except Exception as e:  # noqa: BLE001 - IBKR order placement
            log_error(f"Failed to place market order {action} {quantity} {ticker}: {e}")
            return None

    async def place_stop_order(
        self, ticker: str, action: str, quantity: int, stop_price: float
    ) -> Optional[int]:
        """
        Place a stop order.

        Args:
            ticker: Internal ticker (e.g., "MES1")
            action: "BUY" or "SELL"
            quantity: Number of contracts
            stop_price: Stop trigger price

        Returns:
            IBKR order ID, or None on failure
        """
        if not self.is_connected():
            log_warning(f"Cannot place stop order: not connected (ticker={ticker})")
            return None

        contract = self._qualified_contracts.get(ticker)
        if not contract:
            log_error(f"No qualified contract for {ticker}")
            return None

        try:
            order = StopOrder(action, quantity, stop_price)
            ib_trade = self._ib.placeOrder(contract, order)
            order_id: int = ib_trade.order.orderId  # ib_async types as Any
            self._orders[order_id] = ib_trade
            log_info(
                f"IBKR stop order placed: {action} {quantity} {ticker} "
                f"@ ${stop_price:.2f} (orderId={order_id})"
            )
            return order_id
        except Exception as e:  # noqa: BLE001 - IBKR order placement
            log_error(
                f"Failed to place stop order {action} {quantity} {ticker} @ ${stop_price:.2f}: {e}"
            )
            return None

    async def modify_stop_order(
        self, order_id: int, new_stop_price: float, new_quantity: Optional[int] = None
    ) -> bool:
        """
        Modify an existing stop order's price and/or quantity.

        Args:
            order_id: IBKR order ID of the stop order
            new_stop_price: New stop trigger price
            new_quantity: New quantity (if None, keeps existing)

        Returns:
            True if modification submitted successfully, False on failure
        """
        if not self.is_connected():
            log_warning(f"Cannot modify stop order: not connected (orderId={order_id})")
            return False

        ib_trade = self._orders.get(order_id)
        if not ib_trade:
            log_error(f"Order {order_id} not found in tracked orders")
            return False

        try:
            order = ib_trade.order
            order.auxPrice = new_stop_price
            if new_quantity is not None:
                order.totalQuantity = new_quantity
            self._ib.placeOrder(ib_trade.contract, order)
            log_info(
                f"IBKR stop order modified: orderId={order_id} "
                f"→ stop=${new_stop_price:.2f}"
                f"{f', qty={new_quantity}' if new_quantity is not None else ''}"
            )
            return True
        except Exception as e:  # noqa: BLE001 - IBKR order modification
            log_error(f"Failed to modify stop order {order_id}: {e}")
            return False

    async def cancel_order(self, order_id: int) -> bool:
        """
        Cancel an order.

        Args:
            order_id: IBKR order ID to cancel

        Returns:
            True if cancellation submitted successfully, False on failure
        """
        if not self.is_connected():
            log_warning(f"Cannot cancel order: not connected (orderId={order_id})")
            return False

        ib_trade = self._orders.get(order_id)
        if not ib_trade:
            log_error(f"Order {order_id} not found in tracked orders")
            return False

        try:
            self._ib.cancelOrder(ib_trade.order)
            log_info(f"IBKR order cancelled: orderId={order_id}")
            return True
        except Exception as e:  # noqa: BLE001 - IBKR order cancellation
            log_error(f"Failed to cancel order {order_id}: {e}")
            return False

    async def get_order_status(self, order_id: int) -> Optional[OrderStatusDict]:
        """
        Get current status of an order.

        Args:
            order_id: IBKR order ID

        Returns:
            OrderStatusDict with status, filled, remaining, avgFillPrice.
            None if order not found or not connected.
        """
        if not self.is_connected():
            return None

        ib_trade = self._orders.get(order_id)
        if not ib_trade:
            return None

        order_status = ib_trade.orderStatus
        return OrderStatusDict(
            status=order_status.status,
            filled=order_status.filled,
            remaining=order_status.remaining,
            avgFillPrice=order_status.avgFillPrice,
        )

    async def cancel_all_open_orders(self) -> int:
        """
        Cancel all open orders.

        Returns:
            Count of orders for which cancellation was submitted
        """
        if not self.is_connected():
            log_warning("Cannot cancel orders: not connected")
            return 0

        cancelled = 0
        for order_id, ib_trade in list(self._orders.items()):
            status = ib_trade.orderStatus.status
            if status in ("PreSubmitted", "Submitted", "ApiPending"):
                try:
                    self._ib.cancelOrder(ib_trade.order)
                    cancelled += 1
                except Exception as e:  # noqa: BLE001 - IBKR order cancellation
                    log_error(f"Failed to cancel order {order_id}: {e}")

        if cancelled > 0:
            log_info(f"IBKR: cancelled {cancelled} open orders")
        return cancelled

    # =========================================================================
    # Connection Management
    # =========================================================================

    def is_connected(self) -> bool:
        """Check if connected to IB Gateway."""
        return self._connected and self._ib.isConnected()

    async def disconnect(self) -> None:
        """Disconnect from IB Gateway."""
        if self._ib.isConnected():
            self._ib.disconnect()
        self._connected = False
        self._tickers.clear()
        self._orders.clear()
        self._qualified_contracts.clear()
        log_info("Disconnected from IBKR Gateway")

    def _on_disconnect(self) -> None:
        """Handle unexpected disconnection."""
        self._connected = False
        log_warning("IBKR Gateway disconnected unexpectedly")
