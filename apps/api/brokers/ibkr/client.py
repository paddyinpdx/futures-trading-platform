"""
IBKR Gateway Client for Keryx

Async wrapper around ib_async.IB for price streaming and order management.
Subscribes to market data for configured tickers and caches
the latest price in-memory via ib_async's background updates.

Usage:
    client = IBKRClient(host="ib-gateway", port=4002)
    await client.connect()
    price = client.get_price("MES")  # Non-blocking read from cache
    await client.place_market_order("MES", "BUY", 1)
    await client.disconnect()
"""

import asyncio
from collections.abc import Callable
from typing import Optional, Protocol

from ib_async import (
    CommissionReport,
    ContFuture,
    Contract,
    ExecutionFilter,
    Fill,
    IB,
    Index,
    LimitOrder,
    MarketOrder,
    Order,
    StopOrder,
    Ticker,
)
from ib_async import Trade as IBTrade

from domain.types import (
    BracketTPSlot,
    BrokerOpenOrderDict,
    BrokerPositionDict,
    OcaExitsResult,
    OrderStatusDict,
    ParentOrderResult,
)
from utils.logger import log_debug, log_error, log_info, log_warning


class FillCallback(Protocol):
    """Callback for IBKR fill events. from_sync=True when replaying fills on reconnect."""

    def __call__(self, fill: Fill, *, from_sync: bool = False) -> None: ...


_CONTRACT_MAP: dict[str, Contract] = {
    "MES": ContFuture("MES", exchange="CME"),
    "MNQ": ContFuture("MNQ", exchange="CME"),
    "SPX": Index("SPX", exchange="CBOE"),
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
        self._orders: dict[int, IBTrade] = {}
        # Cache qualified contracts so order methods don't need to re-qualify
        self._qualified_contracts: dict[str, Contract] = {}
        # Resolved contract tickers (e.g., "MNQM6") from IBKR qualification
        self._contract_tickers: dict[str, str] = {}
        self._reconnect_task: Optional[asyncio.Task[None]] = None
        self._shutting_down: bool = False
        self._on_fill_callback: Optional[FillCallback] = None
        self._on_commission_callback: Optional[
            Callable[[IBTrade, Fill, CommissionReport], None]
        ] = None
        # Order lifecycle callback: fired on openOrderEvent + orderStatusEvent.
        # Receives the full IBTrade so consumers can capture order params and
        # status without separate event subscriptions.
        self._on_order_event_callback: Optional[Callable[[IBTrade], None]] = None
        # Rollover detection callback: (ticker, old_contract, new_contract) -> None
        self._on_rollover_callback: Optional[Callable[[str, str, str], None]] = None

        self._ib.disconnectedEvent += self._on_disconnect

    async def connect(self) -> None:
        """Connect to IB Gateway and subscribe to market data."""
        self._shutting_down = False
        try:
            await self._ib.connectAsync(
                host=self._host,
                port=self._port,
                clientId=self._client_id,
            )
            self._connected = True
            log_info(f"Connected to IBKR Gateway at {self._host}:{self._port}")

            # Cancel any existing subscriptions before (re-)subscribing
            for old_ticker in self._tickers.values():
                if old_ticker.contract is not None:
                    self._ib.cancelMktData(old_ticker.contract)
            self._tickers.clear()

            for ticker, contract in _CONTRACT_MAP.items():
                try:
                    qualified = await self._ib.qualifyContractsAsync(contract)
                    first = qualified[0] if qualified else None
                    if isinstance(first, Contract):
                        self._qualify_and_subscribe(ticker, first)
                    else:
                        log_warning(f"Failed to qualify IBKR contract for {ticker}")
                except Exception as e:  # noqa: BLE001 - IBKR contract qualification
                    log_error(f"Error subscribing to {ticker}: {e}")

            # Recover open orders from previous session (survives restarts)
            await self._recover_open_orders()

            # Register fill/commission event handlers (remove first to prevent duplicates on reconnect)
            self._ib.execDetailsEvent -= self._on_exec_details
            self._ib.commissionReportEvent -= self._on_commission_report
            self._ib.openOrderEvent -= self._on_order_event
            self._ib.orderStatusEvent -= self._on_order_event
            self._ib.execDetailsEvent += self._on_exec_details
            self._ib.commissionReportEvent += self._on_commission_report
            self._ib.openOrderEvent += self._on_order_event
            self._ib.orderStatusEvent += self._on_order_event
            log_info("IBKR fill/commission/order event handlers registered")

        except Exception as e:  # noqa: BLE001 - IBKR connection failure
            self._connected = False
            log_debug(f"Failed to connect to IBKR Gateway: {e}")
            raise

    def get_contract_ticker(self, ticker: str) -> Optional[str]:
        """Get resolved IBKR contract ticker (e.g., 'MNQM6')."""
        return self._contract_tickers.get(ticker) or None

    def _qualify_and_subscribe(self, ticker: str, contract: Contract) -> bool:
        """Qualify a contract, subscribe to market data, and detect rollovers.

        Returns True if subscription succeeded, False otherwise.
        """
        self._qualified_contracts[ticker] = contract
        local_sym = contract.localSymbol or ""
        prev_sym = self._contract_tickers.get(ticker)
        self._contract_tickers[ticker] = local_sym
        ib_ticker = self._ib.reqMktData(contract)
        self._tickers[ticker] = ib_ticker
        log_info(f"Subscribed to IBKR market data: {ticker} → {local_sym}")
        if prev_sym and prev_sym != local_sym:
            log_info(f"CONTRACT ROLLOVER: {ticker} changed from {prev_sym} → {local_sym}")
            # Schedule async rollover handling (we're in a sync callback context)
            if self._on_rollover_callback:
                try:
                    self._on_rollover_callback(ticker, prev_sym, local_sym)
                except Exception as e:  # noqa: BLE001 - callback failure must not crash
                    log_error(f"Rollover callback error: {e}")
        return True

    def get_price(self, ticker: str) -> Optional[float]:
        """
        Get latest price for a ticker (non-blocking read from cache).

        ib_async updates Ticker objects in the background. This just reads
        the cached last price — no network call.

        Args:
            ticker: Internal ticker (e.g., "MES", "MNQ")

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

    def get_volume(self, ticker: str) -> Optional[int]:
        """
        Get cumulative session volume for a ticker (non-blocking read from cache).

        ib_async updates Ticker objects in the background. This just reads
        the cached volume — no network call.

        Args:
            ticker: Internal ticker (e.g., "MES", "MNQ")

        Returns:
            Cumulative session volume as int, or None if not available
        """
        ib_ticker = self._tickers.get(ticker)
        if ib_ticker is None:
            return None

        import math

        vol = ib_ticker.volume
        if vol is not None and not math.isnan(vol) and vol > 0:
            return int(vol)
        return None

    # =========================================================================
    # Order Management
    # =========================================================================

    async def place_market_order(self, ticker: str, action: str, quantity: int) -> Optional[int]:
        """
        Place a market order. EXIT USE ONLY — never call this to open a position.

        Opening orders go through `place_parent_order`, which atomically attaches a
        guard stop. A standalone market order has no stop, which violates the
        never-naked invariant. Callers in production are partial-close-exit and
        the bracket controller's market-exit path; both reduce existing positions.

        Args:
            ticker: Internal ticker (e.g., "MES")
            action: "BUY" or "SELL" — must be the position-reducing direction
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
        self,
        ticker: str,
        action: str,
        quantity: int,
        stop_price: float,
    ) -> Optional[int]:
        """
        Place a standalone stop order.

        Standard production path is `place_bracket_order` — the stop is a
        bracket child there. This standalone method exists only for tests and
        any future ad-hoc stop placement that doesn't go through a bracket.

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

        from utils.instruments import round_price_for_ticker

        stop_price = round_price_for_ticker(stop_price, ticker)
        try:
            order = StopOrder(
                action,
                quantity,
                stop_price,
                outsideRth=True,
                tif="GTC",
                ocaGroup="",
                ocaType=0,
            )
            ib_trade = self._ib.placeOrder(contract, order)
            order_id: int = ib_trade.order.orderId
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

    async def place_parent_order(
        self,
        ticker: str,
        direction: str,
        quantity: int,
        entry_type: str,
        stop_price: float,
        entry_limit_price: Optional[float] = None,
    ) -> ParentOrderResult:
        """Place the parent (entry) + attached guard stop atomically.

        Both orders go to IBKR in one transmit chain:
          - parent: transmit=False, no parentId — entry order
          - stop: transmit=True, parentId=parent_oid — protective stop, qty=parent qty

        IBKR holds the stop server-side until the parent fills, then activates
        it the same instant. The position is never naked at the broker, even if
        Keryx is restarted, the fill callback is delayed, or the network blips
        between the parent's fill and Keryx's awareness of it.

        Why parentId is used here when bracket-redesign.md says don't use it:
        the qty-equality constraint that disqualifies parentId for multi-TP
        scale-out (TP1 qty=1, TP2 qty=1, parent qty=2) does not apply to the
        stop, whose qty always equals position qty. parentId for the stop is
        safe; for the TPs it isn't. The TPs are still placed in phase 2 as a
        no-parentId OCA group with REDUCE_WITH_BLOCK so scale-out qtys work.

        After the OCA TPs (and their replacement OCA stop) land in phase 2,
        BracketController cancels this guard stop — the OCA stop becomes the
        protective leg from then on, retaining the OCA cascade semantics.

        Args:
            ticker: Internal ticker (e.g., "MNQ")
            direction: "long"/"bullish" or "short"/"bearish"
            quantity: Number of contracts (parent and stop both at this qty)
            entry_type: "market" or "limit"
            stop_price: Absolute stop trigger price. Required: every trade has a stop.
            entry_limit_price: Required when entry_type="limit".

        Returns:
            ParentOrderResult. On success, ok=True with both order_ids populated.
            On stop placement failure after parent placement, the parent is cancelled
            and ok=False is returned — never leave the parent live without a guard.
        """
        if entry_type == "limit" and entry_limit_price is None:
            raise ValueError("entry_type='limit' requires entry_limit_price")
        if stop_price is None or stop_price <= 0:
            raise ValueError(f"place_parent_order requires positive stop_price (got {stop_price})")

        empty: ParentOrderResult = {
            "ok": False,
            "entry_order_id": None,
            "stop_order_id": None,
            "error": None,
        }

        if not self.is_connected():
            log_warning(f"Cannot place parent: not connected (ticker={ticker})")
            empty["error"] = "not_connected"
            return empty

        contract = self._qualified_contracts.get(ticker)
        if not contract:
            log_error(f"No qualified contract for {ticker}")
            empty["error"] = "no_contract"
            return empty

        from utils.instruments import round_price_for_ticker

        entry_action = "BUY" if direction in ("long", "bullish") else "SELL"
        stop_action = "SELL" if entry_action == "BUY" else "BUY"
        rounded_entry_limit = (
            round_price_for_ticker(float(entry_limit_price), ticker)
            if entry_limit_price is not None
            else None
        )
        rounded_stop = round_price_for_ticker(float(stop_price), ticker)
        parent_oid = self._ib.client.getReqId()
        stop_oid = self._ib.client.getReqId()

        parent_order: Order
        if entry_type == "limit":
            assert rounded_entry_limit is not None
            parent_order = LimitOrder(
                entry_action,
                quantity,
                rounded_entry_limit,
                orderId=parent_oid,
                transmit=False,
                outsideRth=True,
                tif="GTC",
            )
        else:
            parent_order = MarketOrder(
                entry_action,
                quantity,
                orderId=parent_oid,
                transmit=False,
                tif="GTC",
            )

        stop_order = StopOrder(
            stop_action,
            quantity,
            rounded_stop,
            orderId=stop_oid,
            parentId=parent_oid,
            transmit=True,
            outsideRth=True,
            tif="GTC",
        )

        parent_placed = False
        try:
            parent_trade = self._ib.placeOrder(contract, parent_order)
            self._orders[int(parent_oid)] = parent_trade
            parent_placed = True
            stop_trade = self._ib.placeOrder(contract, stop_order)
            self._orders[int(stop_oid)] = stop_trade
        except Exception as e:  # noqa: BLE001 — IBKR placement failure
            log_error(f"Parent+stop placement failed for {ticker}: {e}")
            if parent_placed:
                # Parent went through but stop didn't. The parent is held with
                # transmit=False and won't activate at IBKR, but it still occupies
                # an orderId — cancel it so it doesn't surface as an orphan.
                try:
                    self._ib.cancelOrder(parent_order)
                except Exception as ce:  # noqa: BLE001
                    log_warning(f"Failed to cancel orphan parent {parent_oid}: {ce}")
            empty["error"] = f"placement_error:{e}"
            return empty

        entry_desc = f"LMT @ ${rounded_entry_limit:.2f}" if entry_type == "limit" else "MKT"
        log_info(
            f"IBKR parent+stop placed: {entry_action} {quantity} {ticker} {entry_desc} "
            f"(parent={parent_oid}, guard_stop={stop_oid} @ ${rounded_stop:.2f})"
        )
        return {
            "ok": True,
            "entry_order_id": parent_oid,
            "stop_order_id": stop_oid,
            "error": None,
        }

    async def place_oca_exits(
        self,
        ticker: str,
        direction: str,
        stop_price: float,
        stop_quantity: int,
        tp_slots: list[BracketTPSlot],
        oca_group: str,
    ) -> OcaExitsResult:
        """Place stop + N TPs as a single OCA group. Phase 2 of bracket flow.

        Called after the parent has filled. No parentId — children activate
        immediately on submission, OCA group provides the cancel-on-fill cascade
        for scale-out semantics.

        ocaType=2 (REDUCE_WITH_BLOCK): when any leg fills its quantity, all
        siblings have their quantity reduced by the filled amount. A sibling
        whose qty hits zero is auto-cancelled. This is what gives us multi-TP
        scale-out: stop=2, TP1=1, TP2=1 → after TP1 fills, stop reduces 2→1
        and TP2 reduces 1→0 (cancelled). See plans/bracket-redesign.md.

        Caller is responsible for the marketability check before invoking this:
        every TP price must be on the non-marketable side of current market for
        the position direction. A marketable exit will fill before its siblings
        finish submission and cause an "OCA group is already filled" rejection.

        Args:
            ticker: Internal ticker (e.g., "MNQ")
            direction: "long"/"bullish" or "short"/"bearish" of the trade
            stop_price: Absolute stop trigger price
            stop_quantity: Stop qty (typically equals position qty)
            tp_slots: List of TP slots. Each has absolute price + qty + metadata.
            oca_group: Unique OCA group label (e.g., "kx_<uuid8>")

        Returns:
            OcaExitsResult. On any placement failure, already-placed legs are
            cancelled in cleanup before returning ok=False.
        """
        if not tp_slots:
            raise ValueError("place_oca_exits requires at least one TP slot")
        if stop_price is None or stop_price <= 0:
            raise ValueError(f"Invalid stop_price: {stop_price}")
        if stop_quantity <= 0:
            raise ValueError(f"Invalid stop_quantity: {stop_quantity}")
        if not oca_group:
            raise ValueError("oca_group required")

        empty: OcaExitsResult = {
            "ok": False,
            "stop_order_id": None,
            "tp_order_ids": {},
            "error": None,
        }

        if not self.is_connected():
            log_warning(f"Cannot place OCA exits: not connected (ticker={ticker})")
            empty["error"] = "not_connected"
            return empty

        contract = self._qualified_contracts.get(ticker)
        if not contract:
            log_error(f"No qualified contract for {ticker}")
            empty["error"] = "no_contract"
            return empty

        from utils.instruments import round_price_for_ticker

        exit_action = "SELL" if direction in ("long", "bullish") else "BUY"
        rounded_stop = round_price_for_ticker(stop_price, ticker)

        stop_oid = self._ib.client.getReqId()
        stop_order = StopOrder(
            exit_action,
            stop_quantity,
            rounded_stop,
            orderId=stop_oid,
            transmit=True,
            outsideRth=True,
            tif="GTC",
            ocaGroup=oca_group,
            ocaType=2,
        )

        tp_orders: list[tuple[Order, BracketTPSlot, float]] = []
        for slot in tp_slots:
            tp_oid = self._ib.client.getReqId()
            rounded_tp = round_price_for_ticker(float(slot["price"]), ticker)
            tp_order = LimitOrder(
                exit_action,
                int(slot["quantity"]),
                rounded_tp,
                orderId=tp_oid,
                transmit=True,
                outsideRth=True,
                tif="GTC",
                ocaGroup=oca_group,
                ocaType=2,
            )
            tp_orders.append((tp_order, slot, rounded_tp))

        placed: list[IBTrade] = []
        try:
            for order in (stop_order, *(o for o, _, _ in tp_orders)):
                ib_trade = self._ib.placeOrder(contract, order)
                placed.append(ib_trade)
                self._orders[int(order.orderId)] = ib_trade
        except Exception as e:  # noqa: BLE001 — IBKR placement failure
            log_error(f"OCA exits placement failed for {ticker}: {e}")
            for ib_trade in placed:
                try:
                    self._ib.cancelOrder(ib_trade.order)
                except Exception as ce:  # noqa: BLE001
                    log_warning(f"Cleanup cancel failed for orderId={ib_trade.order.orderId}: {ce}")
            empty["error"] = f"placement_error:{e}"
            return empty

        tp_order_ids: dict[str, dict[str, object]] = {}
        for order, slot, _rounded_tp in tp_orders:
            tp_order_ids[str(order.orderId)] = {
                "target_index": int(slot["target_index"]),
                "level": slot["level"],
                "quantity": int(slot["quantity"]),
            }

        tp_summary = ", ".join(
            f"tp{i + 1}={o.orderId} qty={s['quantity']} @ ${rt:.2f}"
            for i, (o, s, rt) in enumerate(tp_orders)
        )
        log_info(
            f"IBKR OCA exits placed: {exit_action} {ticker} "
            f"(stop={stop_oid} qty={stop_quantity} @ ${rounded_stop:.2f}, "
            f"{tp_summary}, oca={oca_group})"
        )

        return {
            "ok": True,
            "stop_order_id": stop_oid,
            "tp_order_ids": tp_order_ids,
            "error": None,
        }

    async def place_emergency_stop(
        self,
        ticker: str,
        direction: str,
        quantity: int,
        stop_price: float,
    ) -> Optional[int]:
        """Place a single STOP order with no OCA group. Used as a fallback when
        OCA exit placement fails twice — at minimum the position has stop
        protection. No TPs. Caller is responsible for alerting and state
        management.

        Returns IBKR order ID, or None on failure.
        """
        if not self.is_connected():
            log_warning(f"Cannot place emergency stop: not connected (ticker={ticker})")
            return None

        contract = self._qualified_contracts.get(ticker)
        if not contract:
            log_error(f"No qualified contract for {ticker}")
            return None

        from utils.instruments import round_price_for_ticker

        exit_action = "SELL" if direction in ("long", "bullish") else "BUY"
        rounded_stop = round_price_for_ticker(stop_price, ticker)

        try:
            order = StopOrder(
                exit_action,
                quantity,
                rounded_stop,
                outsideRth=True,
                tif="GTC",
            )
            ib_trade = self._ib.placeOrder(contract, order)
            order_id: int = ib_trade.order.orderId
            self._orders[order_id] = ib_trade
            log_warning(
                f"IBKR EMERGENCY STOP placed: {exit_action} {quantity} {ticker} "
                f"@ ${rounded_stop:.2f} (orderId={order_id}) — TPs missing"
            )
            return order_id
        except Exception as e:  # noqa: BLE001 — IBKR placement failure
            log_error(f"Emergency stop placement failed for {ticker}: {e}")
            return None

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
    # Execution / Fill Events
    # =========================================================================

    def set_rollover_callback(self, callback: Callable[[str, str, str], None]) -> None:
        """Register a callback for contract rollover events."""
        self._on_rollover_callback = callback

    def set_fill_callback(self, callback: FillCallback) -> None:
        """Register a callback for execution fill events."""
        self._on_fill_callback = callback

    def set_commission_callback(
        self, callback: Callable[[IBTrade, Fill, CommissionReport], None]
    ) -> None:
        """Register a callback for commission report events."""
        self._on_commission_callback = callback

    def set_order_event_callback(self, callback: Callable[[IBTrade], None]) -> None:
        """Register a callback fired on openOrderEvent + orderStatusEvent.

        ib_async fires both whenever an order is placed, modified, or
        transitions status. The callback is invoked with the full IBTrade so
        the consumer can pull order params + status in one go.
        """
        self._on_order_event_callback = callback

    def _on_exec_details(self, trade: IBTrade, fill: Fill) -> None:
        """Handle execDetailsEvent from ib_async."""
        log_info(
            f"IBKR fill: {fill.execution.side} {fill.execution.shares} "
            f"@ {fill.execution.price} (execId={fill.execution.execId}, "
            f"orderId={fill.execution.orderId})"
        )
        if self._on_fill_callback:
            try:
                self._on_fill_callback(fill)
            except Exception as e:  # noqa: BLE001 - callback failure must not crash event loop
                log_error(f"Fill callback error: {e}")

    def _on_commission_report(self, trade: IBTrade, fill: Fill, report: CommissionReport) -> None:
        """Handle commissionReportEvent from ib_async."""
        log_debug(
            f"IBKR commission: execId={report.execId} "
            f"commission={report.commission} pnl={report.realizedPNL}"
        )
        if self._on_commission_callback:
            try:
                self._on_commission_callback(trade, fill, report)
            except Exception as e:  # noqa: BLE001 - callback failure must not crash event loop
                log_error(f"Commission callback error: {e}")

    def _on_order_event(self, trade: IBTrade) -> None:
        """Bound to both openOrderEvent and orderStatusEvent.

        ib_async fires both — sometimes redundantly — for a single transition;
        the consumer is responsible for debouncing.
        """
        if self._on_order_event_callback:
            try:
                self._on_order_event_callback(trade)
            except Exception as e:  # noqa: BLE001 - callback failure must not crash event loop
                log_error(f"Order event callback error: {e}")

    async def _sync_missed_fills(self) -> None:
        """Sync fills missed during disconnection by requesting all session executions."""
        try:
            fills = await self.get_executions()
            if not fills:
                return
            log_info(f"IBKR reconnect: syncing {len(fills)} fills from current session")
            for fill in fills:
                if self._on_fill_callback:
                    try:
                        self._on_fill_callback(fill, from_sync=True)
                    except Exception as e:  # noqa: BLE001 - callback failure must not crash reconnect
                        log_error(f"Fill sync callback error: {e}")
        except Exception as e:  # noqa: BLE001 - sync failure is non-fatal
            log_warning(f"Failed to sync missed fills after reconnect: {e}")

    async def get_executions(self, ticker: str = "") -> list[Fill]:
        """
        Request all executions from IBKR for the current session.

        Args:
            ticker: Optional ticker filter (empty = all)

        Returns:
            List of Fill objects
        """
        if not self.is_connected():
            return []

        try:
            exec_filter = ExecutionFilter()
            if ticker:
                exec_filter.symbol = ticker
            fills: list[Fill] = await self._ib.reqExecutionsAsync(exec_filter)
            return fills
        except Exception as e:  # noqa: BLE001 - execution query failure
            log_error(f"Failed to request IBKR executions: {e}")
            return []

    async def get_all_trades(self) -> list[IBTrade]:
        """Return every IBTrade ib_async knows about for the session.

        Used by IBKRExecutionService.sync_orders to reconcile the persisted
        order log against the broker's view on connect. Includes open AND
        completed orders. reqCompletedOrders retains ~24h on IBKR's side, so
        live event capture still has to do the heavy lifting for multi-day
        history — sync only fills gaps from a missed-event window.
        """
        if not self.is_connected():
            return []
        try:
            await self._ib.reqAllOpenOrdersAsync()
            await self._ib.reqCompletedOrdersAsync(apiOnly=False)
            return list(self._ib.trades())
        except Exception as e:  # noqa: BLE001 - broker query failure
            log_error(f"Failed to fetch IBKR trades: {e}")
            return []

    # =========================================================================
    # Market Data Recovery
    # =========================================================================

    async def resubscribe_market_data(self, ticker: str) -> bool:
        """Cancel existing market data subscription and re-subscribe.

        Used for recovery when the connection is active but no price ticks
        are flowing (e.g., after IBKR's iserver restarts or "Book is absent" errors).
        """
        if not self.is_connected():
            return False

        contract = _CONTRACT_MAP.get(ticker)
        if not contract:
            log_warning(f"Cannot resubscribe: unknown ticker {ticker}")
            return False

        try:
            # Cancel old subscription if it exists
            old_ticker = self._tickers.pop(ticker, None)
            if old_ticker is not None and old_ticker.contract is not None:
                self._ib.cancelMktData(old_ticker.contract)
                await asyncio.sleep(0.1)  # Allow cancellation to process before re-subscribing

            # Re-qualify and re-subscribe
            qualified = await self._ib.qualifyContractsAsync(contract)
            first = qualified[0] if qualified else None
            if isinstance(first, Contract):
                self._qualify_and_subscribe(ticker, first)
                return True
            else:
                log_warning(f"Failed to qualify IBKR contract for {ticker} during resubscribe")
                return False
        except Exception as e:  # noqa: BLE001 - resubscription failure
            log_error(f"Failed to resubscribe to {ticker}: {e}")
            return False

    # =========================================================================
    # Position Queries
    # =========================================================================

    async def get_positions(self) -> list[BrokerPositionDict]:
        """
        Get current positions from IBKR portfolio.

        Uses IB.portfolio() instead of IB.positions() to get unrealized P&L
        and market price in addition to quantity and average cost.

        Returns positions as Keryx-ticker-mapped dicts. Only returns positions
        for tickers in _CONTRACT_MAP (MES, MNQ).

        Returns:
            List of BrokerPositionDict with ticker, quantity, avg_cost, unrealized_pnl
        """
        if not self.is_connected():
            return []

        # Reverse map: IB symbol → Keryx ticker
        # After normalization, Keryx tickers match IB symbols (MES, MNQ)
        ib_to_keryx: dict[str, str] = {k: k for k in _CONTRACT_MAP}

        try:
            portfolio_items = self._ib.portfolio()
            result: list[BrokerPositionDict] = []
            for item in portfolio_items:
                ib_symbol = item.contract.symbol
                keryx_ticker = ib_to_keryx.get(ib_symbol)
                if keryx_ticker and item.position != 0:
                    result.append(
                        BrokerPositionDict(
                            ticker=keryx_ticker,
                            quantity=int(item.position),
                            avg_cost=float(item.averageCost),
                            unrealized_pnl=float(item.unrealizedPNL),
                        )
                    )
            return result
        except Exception as e:  # noqa: BLE001 - position query failure
            log_warning(f"Failed to query IBKR positions: {e}")
            return []

    async def get_open_orders(self) -> list["BrokerOpenOrderDict"]:
        """
        Get currently-live IBKR orders (Submitted/PreSubmitted/PendingSubmit).

        Used by the reconciliation poller to detect orphan orders that aren't
        tracked by any Keryx open trade. Queries the gateway directly rather
        than relying on the local _orders cache, since that cache can hold
        stale entries for orders already filled or cancelled.
        """
        if not self.is_connected():
            return []

        live_statuses = {"Submitted", "PreSubmitted", "PendingSubmit"}
        try:
            open_trades = await self._ib.reqOpenOrdersAsync()
            result: list[BrokerOpenOrderDict] = []
            for ib_trade in open_trades:
                status = ib_trade.orderStatus.status
                if status not in live_statuses:
                    continue
                contract = ib_trade.contract
                ib_symbol = contract.symbol if contract else ""
                keryx_ticker = ib_symbol if ib_symbol in _CONTRACT_MAP else ib_symbol
                order = ib_trade.order
                order_type = getattr(order, "orderType", "") or ""
                lmt = getattr(order, "lmtPrice", None)
                aux = getattr(order, "auxPrice", None)
                client_id_raw = getattr(order, "clientId", None)
                result.append(
                    BrokerOpenOrderDict(
                        order_id=int(order.orderId),
                        client_id=int(client_id_raw) if client_id_raw is not None else None,
                        status=status,
                        action=str(order.action),
                        quantity=float(order.totalQuantity),
                        ticker=keryx_ticker,
                        contract_ticker=str(getattr(contract, "localSymbol", "") or ""),
                        order_type=str(order_type),
                        limit_price=float(lmt) if lmt else None,
                        aux_price=float(aux) if aux else None,
                    )
                )
            return result
        except Exception as e:  # noqa: BLE001 - order query failure
            log_warning(f"Failed to query IBKR open orders: {e}")
            return []

    # =========================================================================
    # Connection Management
    # =========================================================================

    async def _recover_open_orders(self) -> None:
        """
        Re-populate _orders dict from IBKR's open orders.

        Called on connect/reconnect to recover orders placed before a restart.
        Uses reqOpenOrdersAsync() to explicitly query the gateway rather than
        relying on ib_async's internal cache which may not be synced yet.
        """
        try:
            open_trades = await self._ib.reqOpenOrdersAsync()
            if not open_trades:
                return

            recovered = 0
            for ib_trade in open_trades:
                order_id: int = ib_trade.order.orderId
                if order_id not in self._orders:
                    self._orders[order_id] = ib_trade
                    recovered += 1

            if recovered > 0:
                order_ids = [t.order.orderId for t in open_trades]
                log_info(f"IBKR: recovered {recovered} open orders: {order_ids}")
        except Exception as e:  # noqa: BLE001 - order recovery is non-fatal
            log_warning(f"Failed to recover open orders from IBKR: {e}")

    def is_connected(self) -> bool:
        """Check if connected to IB Gateway."""
        return self._connected and self._ib.isConnected()

    def get_market_data_status(self) -> dict[str, Optional[float]]:
        """Get current price for each subscribed ticker.

        Returns a dict of ticker → price (None if no data available).
        Non-blocking reads from ib_async's cached Ticker objects.
        """
        import math

        result: dict[str, Optional[float]] = {}
        for ticker in _CONTRACT_MAP:
            ib_ticker = self._tickers.get(ticker)
            if ib_ticker is None:
                result[ticker] = None
                continue

            price = ib_ticker.last
            if price is not None and not math.isnan(price):
                result[ticker] = float(price)
                continue

            price = ib_ticker.close
            if price is not None and not math.isnan(price):
                result[ticker] = float(price)
                continue

            result[ticker] = None
        return result

    async def disconnect(self) -> None:
        """Disconnect from IB Gateway."""
        self._shutting_down = True
        if self._reconnect_task and not self._reconnect_task.done():
            self._reconnect_task.cancel()
            self._reconnect_task = None
        # Unregister fill/commission event handlers
        self._ib.execDetailsEvent -= self._on_exec_details
        self._ib.commissionReportEvent -= self._on_commission_report
        if self._ib.isConnected():
            self._ib.disconnect()
        self._connected = False
        self._tickers.clear()
        self._orders.clear()
        self._qualified_contracts.clear()
        log_info("Disconnected from IBKR Gateway")

    def _on_disconnect(self) -> None:
        """Handle unexpected disconnection — schedules auto-reconnect."""
        self._connected = False
        if self._shutting_down:
            log_info("IBKR Gateway disconnected (intentional)")
            return
        log_warning("IBKR Gateway disconnected unexpectedly")
        self._schedule_reconnect()

    def _schedule_reconnect(self) -> None:
        """Launch background reconnect task if not already running."""
        if self._reconnect_task and not self._reconnect_task.done():
            return
        try:
            loop = asyncio.get_running_loop()
            self._reconnect_task = loop.create_task(self._reconnect_loop())
        except RuntimeError:
            log_warning("No event loop available for IBKR auto-reconnect")

    async def _reconnect_loop(self) -> None:
        """Exponential backoff reconnect: 5s → 10s → 20s → 40s → 60s cap."""
        delay = 5
        max_delay = 60
        first_attempt = True
        try:
            while not self._shutting_down and not self.is_connected():
                if first_attempt:
                    log_info(f"IBKR auto-reconnect starting (initial delay {delay}s)")
                    first_attempt = False
                await asyncio.sleep(delay)
                if self._shutting_down or self.is_connected():
                    break
                try:
                    await self.connect()
                    if self.is_connected():
                        log_info("IBKR auto-reconnect succeeded")
                        # Sync any fills missed during disconnection
                        await self._sync_missed_fills()
                        return
                except Exception:  # noqa: BLE001 - reconnect attempt
                    delay = min(delay * 2, max_delay)
        except asyncio.CancelledError:
            pass
