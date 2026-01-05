"""
Generic broker interface for live order execution.

Provides an abstract base class that any broker implementation must follow.
This allows switching between brokers (Schwab, IBKR, etc.) without changing core trading logic.

NOTE: This module is infrastructure for future live order management.
Currently not wired up - TradeManager uses direct Schwab client calls.
Will be integrated when implementing order status tracking and bracket orders.
See: plans/solid-refactoring-plan.md for integration roadmap.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Optional, List
from enum import Enum


class OrderStatus(Enum):
    """Order status values"""

    PENDING = "pending"
    WORKING = "working"  # Order placed, waiting for fill
    FILLED = "filled"
    PARTIALLY_FILLED = "partially_filled"
    CANCELLED = "cancelled"
    REJECTED = "rejected"
    EXPIRED = "expired"


class OrderType(Enum):
    """Order types"""

    MARKET = "market"
    LIMIT = "limit"
    STOP = "stop"
    STOP_LIMIT = "stop_limit"


class OrderSide(Enum):
    """Buy or Sell"""

    BUY = "buy"
    SELL = "sell"


@dataclass
class OrderResult:
    """Result of placing an order"""

    success: bool
    order_id: Optional[str] = None
    error_message: Optional[str] = None
    status: Optional[OrderStatus] = None


@dataclass
class OrderStatusResult:
    """Current status of an order"""

    order_id: str
    status: OrderStatus
    filled_quantity: int
    remaining_quantity: int
    fill_price: Optional[float] = None
    error_message: Optional[str] = None


@dataclass
class Quote:
    """Current quote for a symbol"""

    symbol: str
    bid: float
    ask: float
    last: float
    bid_size: int
    ask_size: int


class BrokerInterface(ABC):
    """
    Abstract base class for broker implementations.

    Any live trading broker (Schwab, IBKR, etc.) must implement these methods.
    """

    @abstractmethod
    def get_underlying_price(self, ticker: str) -> Optional[float]:
        """
        Get current price for underlying symbol (e.g., $SPX, SPY).

        Args:
            ticker: Symbol to get price for (e.g., "$SPX", "SPY")

        Returns:
            Current price, or None if unavailable
        """
        pass

    @abstractmethod
    def get_option_quote(self, option_symbol: str) -> Optional[Quote]:
        """
        Get current quote for an option.

        Args:
            option_symbol: OCC option symbol (e.g., "SPXW  251231C06000000")

        Returns:
            Quote with bid/ask/last, or None if unavailable
        """
        pass

    @abstractmethod
    def place_market_order(
        self, symbol: str, quantity: int, side: OrderSide, account_hash: str
    ) -> OrderResult:
        """
        Place a market order (fills immediately at current price).

        Args:
            symbol: Option symbol to trade
            quantity: Number of contracts
            side: BUY or SELL
            account_hash: Broker account identifier

        Returns:
            OrderResult with order_id if successful
        """
        pass

    @abstractmethod
    def place_stop_order(
        self, symbol: str, quantity: int, side: OrderSide, stop_price: float, account_hash: str
    ) -> OrderResult:
        """
        Place a stop-loss order (triggers market order at stop_price).

        Args:
            symbol: Option symbol to trade
            quantity: Number of contracts
            side: BUY to close short, SELL to close long
            stop_price: Price that triggers the order
            account_hash: Broker account identifier

        Returns:
            OrderResult with order_id if successful
        """
        pass

    @abstractmethod
    def place_limit_order(
        self, symbol: str, quantity: int, side: OrderSide, limit_price: float, account_hash: str
    ) -> OrderResult:
        """
        Place a limit order (fills only at limit_price or better).

        Args:
            symbol: Option symbol to trade
            quantity: Number of contracts
            side: BUY or SELL
            limit_price: Maximum price to pay (buy) or minimum to receive (sell)
            account_hash: Broker account identifier

        Returns:
            OrderResult with order_id if successful
        """
        pass

    @abstractmethod
    def cancel_order(self, order_id: str, account_hash: str) -> OrderResult:
        """
        Cancel a working order.

        Args:
            order_id: Order to cancel
            account_hash: Broker account identifier

        Returns:
            OrderResult indicating success/failure
        """
        pass

    @abstractmethod
    def replace_order(
        self,
        order_id: str,
        new_stop_price: Optional[float] = None,
        new_limit_price: Optional[float] = None,
        account_hash: str = None,
    ) -> OrderResult:
        """
        Replace/modify an existing order (for breakeven/trailing stops).

        Args:
            order_id: Order to modify
            new_stop_price: New stop price (for stop orders)
            new_limit_price: New limit price (for limit orders)
            account_hash: Broker account identifier

        Returns:
            OrderResult with new order_id if successful
        """
        pass

    @abstractmethod
    def get_order_status(self, order_id: str, account_hash: str) -> OrderStatusResult:
        """
        Get current status of an order.

        Args:
            order_id: Order to check
            account_hash: Broker account identifier

        Returns:
            OrderStatusResult with current status and fill details
        """
        pass

    @abstractmethod
    def get_positions(self, account_hash: str) -> List[dict]:
        """
        Get current positions for account.

        Args:
            account_hash: Broker account identifier

        Returns:
            List of positions with symbol, quantity, cost basis, etc.
        """
        pass


class SimulatedBroker(BrokerInterface):
    """
    Simulated broker implementation for backtesting/paper trading.

    This is a stub that raises NotImplementedError for all live trading methods.
    Simulation uses the separate simulation code path, not this interface.
    """

    def get_underlying_price(self, ticker: str) -> Optional[float]:
        raise NotImplementedError("Simulated broker uses cached prices, not live API")

    def get_option_quote(self, option_symbol: str) -> Optional[Quote]:
        raise NotImplementedError("Simulated broker uses cached quotes, not live API")

    def place_market_order(
        self, symbol: str, quantity: int, side: OrderSide, account_hash: str
    ) -> OrderResult:
        raise NotImplementedError("Simulated broker doesn't place real orders")

    def place_stop_order(
        self, symbol: str, quantity: int, side: OrderSide, stop_price: float, account_hash: str
    ) -> OrderResult:
        raise NotImplementedError("Simulated broker doesn't place real orders")

    def place_limit_order(
        self, symbol: str, quantity: int, side: OrderSide, limit_price: float, account_hash: str
    ) -> OrderResult:
        raise NotImplementedError("Simulated broker doesn't place real orders")

    def cancel_order(self, order_id: str, account_hash: str) -> OrderResult:
        raise NotImplementedError("Simulated broker doesn't have real orders")

    def replace_order(
        self,
        order_id: str,
        new_stop_price: Optional[float] = None,
        new_limit_price: Optional[float] = None,
        account_hash: str = None,
    ) -> OrderResult:
        raise NotImplementedError("Simulated broker doesn't have real orders")

    def get_order_status(self, order_id: str, account_hash: str) -> OrderStatusResult:
        raise NotImplementedError("Simulated broker doesn't have real orders")

    def get_positions(self, account_hash: str) -> List[dict]:
        raise NotImplementedError("Simulated broker doesn't track real positions")
