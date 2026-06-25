"""FakeIB — drop-in substitute for ``ib_async.IB`` for integration tests.

Implements the subset of the ib_async public surface that Keryx actually
uses (audited from ``apps/api/brokers/ibkr/client.py``). Real Keryx code
runs above this; the only substitution is ``IBKRClient._ib``.

Event contract (the boundary Keryx depends on):
    - ``openOrderEvent``        (IBTrade,)
    - ``orderStatusEvent``      (IBTrade,)
    - ``execDetailsEvent``      (IBTrade, Fill)
    - ``commissionReportEvent`` (IBTrade, Fill, CommissionReport)
    - ``errorEvent``            (reqId, errorCode, errorString, contract)
    - ``disconnectedEvent``     ()

The events use the same ``eventkit.Event`` type real ib_async uses, so
Keryx's ``ib.openOrderEvent += handler`` / ``-=`` registration code works
unchanged.

Scenario knobs live on ``FakeIB`` itself; tests drive them imperatively:

    fake.fill_order(oid, price=28940.0)
    fake.push_price("MNQ", price=28938.25)
    fake.cancel_bracket_children(trade_id)
    fake.age_out_order(oid)               # drop from narrow feed; broker still holds it
    fake.broker_forget_order(oid)         # broker has no record (zombie placement)
    fake.drop_modify_silently(oid)        # ack the modify, never apply it
    fake.fail_cancel(oid)                 # cancelOrder raises → client returns False

Out-of-scope methods/fields raise ``NotImplementedError`` with a message
naming the gap, so test expansion is explicit.
"""

from __future__ import annotations

import asyncio
import math
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional

from eventkit import Event

from ib_async import (
    CommissionReport,
    Contract,
    Execution,
    ExecutionFilter,
    Fill,
    Order,
    Ticker,
)
from ib_async import Trade as IBTrade
from ib_async.util import UNSET_DOUBLE


# Default fake paper account ID returned by managedAccounts().
DEFAULT_ACCOUNT = "DU0000000"

# Active broker statuses (mirrors ib_async).
_ALIVE_STATUSES = ("Submitted", "PreSubmitted", "PendingSubmit", "ApiPending")
_TERMINAL_STATUSES = ("Cancelled", "ApiCancelled", "Filled", "Inactive")


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H:%M:%S")


def _normalize_unset_prices(order: Order) -> None:
    """Replace ib_async's UNSET_DOUBLE sentinel on price fields with 0.0.

    Real IBKR echoes 0.0 (not the outbound sentinel) for price fields that
    don't apply to an order type — lmtPrice on a MKT/STP order, auxPrice on
    a LMT order. The Keryx-side store coerces 0.0 to NULL; the raw sentinel
    (1.79e308) instead overflows numeric(10,2). Mirror IBKR's behavior so
    the broker-mirror upsert succeeds.
    """
    for field in ("lmtPrice", "auxPrice", "trailStopPrice"):
        if getattr(order, field, None) == UNSET_DOUBLE:
            setattr(order, field, 0.0)


def _contract_key(contract: Contract) -> str:
    """Stable key for a Contract — symbol+exchange.

    secType is intentionally NOT in the key: a ContFuture has secType=
    'CONTFUT', a qualified Future has 'FUT', and we want both to map to
    the same resolution row. Symbol+exchange is unique enough for the
    POC scope.
    """
    sym = contract.symbol or contract.localSymbol or ""
    exch = contract.exchange or ""
    return f"{sym}|{exch}"


@dataclass
class _ResolvedContract:
    """Canonical resolved contract metadata. Mimics what TWS sends back
    from a real qualifyContractsAsync round-trip."""

    symbol: str
    sec_type: str
    exchange: str
    currency: str
    local_symbol: str
    con_id: int
    multiplier: str = "2"  # MNQ default; MES is "5"


# Hardcoded resolutions. Mirrors the qualifyContractsAsync round-trip without
# needing a real broker — enough for IBKRClient.connect() to populate its
# _qualified_contracts and _contract_tickers caches.
# Registered under both the pre-qualification key (e.g. CONTFUT for
# ContFuture) and the post-qualification key (FUT) so either input shape
# resolves cleanly. Keyed by symbol+exchange only (secType drops out)
# to tolerate any secType variant Keryx might use.
def _register(spec: _ResolvedContract) -> tuple[tuple[str, _ResolvedContract], ...]:
    return ((f"{spec.symbol}|{spec.exchange}", spec),)


_RESOLVED: dict[str, _ResolvedContract] = dict(
    _register(
        _ResolvedContract(
            symbol="MNQ",
            sec_type="FUT",
            exchange="CME",
            currency="USD",
            local_symbol="MNQM6",
            con_id=730283085,
            multiplier="2",
        )
    )
    + _register(
        _ResolvedContract(
            symbol="MES",
            sec_type="FUT",
            exchange="CME",
            currency="USD",
            local_symbol="MESM6",
            con_id=495512563,
            multiplier="5",
        )
    )
    + _register(
        _ResolvedContract(
            symbol="SPX",
            sec_type="IND",
            exchange="CBOE",
            currency="USD",
            local_symbol="SPX",
            con_id=416904,
            multiplier="",
        )
    )
)


class _FakeClient:
    """Sub-namespace mimicking ``ib_async.IB.client``.

    Real ib_async exposes a few methods through ``ib.client.*`` — Keryx
    uses ``getReqId`` and ``reqAccountUpdates``. Both are no-ops here
    apart from the orderId counter.
    """

    def __init__(self, fake_ib: "FakeIB"):
        self._fake = fake_ib

    def getReqId(self) -> int:
        return self._fake._allocate_oid()

    def reqAccountUpdates(self, subscribe: bool, account: str) -> None:
        # No-op. Real ib_async would start an account-data subscription
        # which populates portfolio/positions caches. FakeIB drives the
        # portfolio cache directly via scenario knobs.
        _ = (subscribe, account)


class FakeIB:
    """In-process substitute for ``ib_async.IB``.

    Drop-in replacement at the ``IBKRClient._ib`` seam. Mimics the public
    surface Keryx exercises; bypasses ib_async's Decoder/Wrapper/Connection
    layers entirely (treated as black box — Keryx contracts on the event
    surface, not on ib_async's internal pipelines).
    """

    # ------------------------------------------------------------------
    # Lifecycle / construction
    # ------------------------------------------------------------------

    def __init__(self) -> None:
        # State
        self._connected: bool = False
        self._next_oid: int = 1000  # IBKR starts orderIds at >= 1 typically
        self._accounts: list[str] = [DEFAULT_ACCOUNT]
        self._trades: dict[int, IBTrade] = {}
        # Map orderId -> contract for fill simulation lookups
        self._tickers: dict[str, Ticker] = {}
        # Last-known last price per contract key (the only price field
        # IBKRClient.get_price() reads).
        self._last_prices: dict[str, float] = {}
        # Per-orderId knobs
        # _aged_out: dropped from the NARROW current-client reqOpenOrders feed
        #   but the broker still holds it — so reqAllOpenOrders (broker truth)
        #   STILL returns it. Models the post-reconnect d6c0cad1 / dea8ba67 shape.
        # _broker_forgotten: the broker has NO record of the order (zombie
        #   socket — placeOrder consumed an id, nothing reached IBKR). Absent
        #   from BOTH feeds, but still in the local trades() cache. Models
        #   e7798dc5.
        self._aged_out: set[int] = set()
        self._broker_forgotten: set[int] = set()
        self._drop_modify_silently_set: set[int] = set()
        self._fail_cancel_set: set[int] = set()
        # Artificial latency on reqOpenOrders, simulating a slow/unresponsive
        # IBKR open-orders query. 0.0 = instant (default).
        self._open_orders_delay_s: float = 0.0
        # Concurrency probe: how many reqOpenOrders are in flight right now, and
        # the high-water mark. IBKRClient serializes these behind a lock, so a
        # correctly-locked client keeps the max at 1.
        self._open_orders_inflight: int = 0
        self.open_orders_max_inflight: int = 0

        # Broker-side price truth, decoupled from the client-mutated Order
        # object. IBKRClient.modify_order mutates the SAME Order instance
        # FakeIB holds in ``_trades`` (ib_async identity semantics), so the
        # cached order always reflects what Keryx *asked for*, not what the
        # broker accepted. These dicts are the broker's actual order book:
        # updated on a real (accepted) modify, left stale on a silent drop.
        # reqOpenOrdersAsync projects from here — that's what makes it
        # authoritative, mirroring real ib_async refreshing local Order
        # fields from IBKR's openOrder wire response on a re-request.
        self._broker_aux: dict[int, float] = {}
        self._broker_lmt: dict[int, float] = {}

        # Bracket relationships: parentId -> set of child orderIds.
        # IBKR's native bracket primitive auto-cancels the sibling on fill;
        # FakeIB models this in _on_fill.
        self._bracket_children: dict[int, set[int]] = {}
        # Trade id -> set of all orderIds (parents + children). Populated
        # opportunistically when scenarios reference trade ids; not used
        # by the wire path.
        self._trade_oids: dict[str, set[int]] = {}

        # Net position per IB symbol, accumulated from fills (BUY adds, SELL
        # subtracts). Mirrors what IB.portfolio() reports — the position-
        # direction guard in TradeService._cancel_broker_orders_for_trade
        # reads this before any operator-initiated close, so without it every
        # Path-3 close aborts ("IBKR holds 0"). Each value:
        #   {"qty": float, "avg_cost": float, "contract": Contract}
        self._positions: dict[str, dict[str, Any]] = {}

        # Call spy — lets sad-path tests assert that a rejected request never
        # reached the broker (the "should never hit IBKR" invariant). Counts
        # broker-bound operations: new placements, in-place modifies, cancels.
        self.calls: dict[str, int] = {"place": 0, "modify": 0, "cancel": 0}

        # Events (eventkit) — same type ib_async uses.
        self.openOrderEvent = Event("openOrderEvent")
        self.orderStatusEvent = Event("orderStatusEvent")
        self.execDetailsEvent = Event("execDetailsEvent")
        self.commissionReportEvent = Event("commissionReportEvent")
        self.errorEvent = Event("errorEvent")
        self.disconnectedEvent = Event("disconnectedEvent")

        self.client = _FakeClient(self)

    # ------------------------------------------------------------------
    # Connection
    # ------------------------------------------------------------------

    async def connectAsync(
        self,
        host: str = "127.0.0.1",
        port: int = 4002,
        clientId: int = 1,
        timeout: float = 2.0,
        readonly: bool = False,
        account: str = "",
    ) -> None:
        # Real ib_async does a TCP handshake here. FakeIB just flips state.
        _ = (host, port, clientId, timeout, readonly, account)
        self._connected = True

    def disconnect(self) -> None:
        if not self._connected:
            return
        self._connected = False
        # Real ib_async fires disconnectedEvent on socket close; mirror that.
        try:
            self.disconnectedEvent.emit()
        except Exception:
            pass

    def isConnected(self) -> bool:
        return self._connected

    def managedAccounts(self) -> list[str]:
        return list(self._accounts)

    # ------------------------------------------------------------------
    # Contracts / market data
    # ------------------------------------------------------------------

    async def qualifyContractsAsync(self, *contracts: Contract) -> list[Contract]:
        """Resolve each contract against the hardcoded _RESOLVED map.

        Real ib_async sends reqContractDetails and merges the response back
        into the input contracts. We do the same in-process: mutate the
        passed contracts to fill localSymbol/conId/etc., then return them.
        """
        resolved: list[Contract] = []
        for c in contracts:
            key = _contract_key(c)
            spec = _RESOLVED.get(key)
            if spec is None:
                # Unknown contract — return the input unchanged so callers
                # can detect the resolution gap.
                resolved.append(c)
                continue
            c.symbol = spec.symbol
            c.secType = spec.sec_type
            c.exchange = spec.exchange
            c.currency = spec.currency
            c.localSymbol = spec.local_symbol
            c.conId = spec.con_id
            c.multiplier = spec.multiplier
            resolved.append(c)
        return resolved

    def reqMktData(
        self,
        contract: Contract,
        genericTickList: str = "",
        snapshot: bool = False,
        regulatorySnapshot: bool = False,
        mktDataOptions: Optional[list[Any]] = None,
    ) -> Ticker:
        """Return a Ticker for the given contract, registered for price updates."""
        _ = (genericTickList, snapshot, regulatorySnapshot, mktDataOptions)
        key = _contract_key(contract)
        existing = self._tickers.get(key)
        if existing is not None:
            return existing
        ticker = Ticker(contract=contract, last=math.nan, close=math.nan, volume=math.nan)
        last = self._last_prices.get(key)
        if last is not None:
            ticker.last = last
        self._tickers[key] = ticker
        return ticker

    def cancelMktData(self, contract: Contract) -> None:
        key = _contract_key(contract)
        self._tickers.pop(key, None)

    # ------------------------------------------------------------------
    # Orders
    # ------------------------------------------------------------------

    def placeOrder(self, contract: Contract, order: Order) -> IBTrade:
        """Place a new order OR modify an existing one (same orderId).

        Mirrors ib_async semantics: if the orderId is already tracked,
        this is treated as a modify-in-place (price/qty changes) on the
        existing IBTrade.

        Honors the ``drop_modify_silently`` scenario knob — when set for
        an orderId, modifies are acked at the openOrder event level but
        the cached Order is reset to its pre-modify values (mimicking
        IBKR's ``transmit=False`` silent-drop bug behind trade 884fc701).
        """
        oid = int(order.orderId) if order.orderId else self._allocate_oid()
        order.orderId = oid

        # Normalize ib_async's UNSET_DOUBLE (1.79e308) sentinel on price
        # fields to 0.0 — that's what real IBKR echoes back in openOrder for
        # a field that doesn't apply to the order type (e.g. lmtPrice on a
        # MKT/STP order). Leaving the sentinel in place overflows the
        # numeric(10,2) ibkr_orders columns when _store_order_event upserts,
        # which silently drops every mirror row and hangs trade closure.
        _normalize_unset_prices(order)

        existing = self._trades.get(oid)
        self.calls["place" if existing is None else "modify"] += 1
        if existing is None:
            # New order. Assign a perm_id — IBKR stamps this in the openOrder
            # ack, and it's the only broker-stable identifier across reconnects.
            # IBKREventService._store_order_event SKIPS orders with perm_id==0,
            # so without this the ibkr_orders mirror never populates and
            # closure_ready() can never see the bracket legs go terminal
            # (trade hangs at status='open', remaining=0). Mirror the
            # orderId*100 convention used by the fill path.
            perm_id = oid * 100
            order.permId = perm_id
            # Build a fresh IBTrade with PreSubmitted status.
            order_status_obj = self._order_status(
                oid=oid,
                status="PreSubmitted",
                filled=0.0,
                remaining=float(order.totalQuantity),
                avg_fill_price=0.0,
            )
            ib_trade = IBTrade(
                contract=contract,
                order=order,
                orderStatus=order_status_obj,
                fills=[],
                log=[],
            )
            self._trades[oid] = ib_trade
            self._record_broker_price(oid, order)
            # Track bracket relationships for auto-sibling-cancel.
            parent_id = int(getattr(order, "parentId", 0) or 0)
            if parent_id > 0:
                self._bracket_children.setdefault(parent_id, set()).add(oid)

            # ib_async fires both events on a new placement.
            self.openOrderEvent.emit(ib_trade)
            self.orderStatusEvent.emit(ib_trade)
            return ib_trade

        # Modify path. The caller passes the SAME Order object (already
        # mutated). Compare against drop_modify_silently knob.
        if oid in self._drop_modify_silently_set:
            # Real IBKR (transmit=False carryover, trade 884fc701) silently
            # drops the modify: the order never moves at the broker, and IBKR
            # emits no status event for the no-op. We model that exactly —
            # broker truth (_broker_aux/_broker_lmt) is left STALE and no
            # event fires, so the ibkr_orders mirror keeps the old price.
            # The cached IBTrade.order still carries the caller's mutation
            # (we can't and shouldn't undo it — ib_async holds the same
            # instance), which is precisely the read-your-own-write trap: a
            # local-cache read echoes the new price even though the broker
            # never accepted it (trade b45775ca, 2026-06-01).
            return existing

        # Real modify accepted. Broker truth advances; emit both events.
        self._record_broker_price(oid, order)
        self.openOrderEvent.emit(existing)
        self.orderStatusEvent.emit(existing)
        return existing

    def cancelOrder(self, order: Order, manualCancelOrderTime: str = "") -> None:
        _ = manualCancelOrderTime
        self.calls["cancel"] += 1
        oid = int(order.orderId)
        if oid in self._fail_cancel_set:
            raise RuntimeError(f"FakeIB: simulated cancel failure for orderId={oid}")
        ib_trade = self._trades.get(oid)
        if ib_trade is None:
            return
        if ib_trade.orderStatus.status in _TERMINAL_STATUSES:
            return
        ib_trade.orderStatus.status = "Cancelled"
        self.orderStatusEvent.emit(ib_trade)

        # Native bracket cascade: cancelling a parent before it fills
        # auto-cancels its bracket children at IBKR. The pending-trade
        # cancel-and-recreate edit flow relies on this — without the
        # cascade, reset_pending_for_resubmit can't DELETE keryx_brackets
        # (its DELETE skips brackets whose children are still alive), and
        # the next submit_bracket collides on UNIQUE(trade_id, tp_rank).
        # Mirrors real IBKR's native-bracket primitive.
        children = self._bracket_children.get(oid, set())
        for child_oid in children:
            child = self._trades.get(child_oid)
            if child is None or child.orderStatus.status in _TERMINAL_STATUSES:
                continue
            child.orderStatus.status = "Cancelled"
            self.orderStatusEvent.emit(child)

    async def _open_orders_snapshot(self, *, narrow: bool) -> list[IBTrade]:
        """Shared open-orders query. ``narrow`` selects the feed:

        - narrow=True  → current-client reqOpenOrders: also drops _aged_out.
        - narrow=False → all-clients reqAllOpenOrders (broker truth): keeps
          aged-out orders the broker still holds.

        Both feeds omit _broker_forgotten (the broker has no record) and apply
        the same inflight/delay tracking and broker-truth price overlay."""
        self._open_orders_inflight += 1
        self.open_orders_max_inflight = max(
            self.open_orders_max_inflight, self._open_orders_inflight
        )
        try:
            if self._open_orders_delay_s:
                await asyncio.sleep(self._open_orders_delay_s)
        finally:
            self._open_orders_inflight -= 1
        out: list[IBTrade] = []
        for oid, t in self._trades.items():
            if oid in self._broker_forgotten or t.orderStatus.status not in _ALIVE_STATUSES:
                continue
            if narrow and oid in self._aged_out:
                continue
            # Real ib_async refreshes the local Order's fields from IBKR's
            # openOrder wire response on a re-request. Mirror that: overlay
            # broker truth onto the returned order so callers see what the
            # broker actually holds, not a stale client-side mutation. No-op
            # for accepted modifies (truth == cache); corrects a silently
            # dropped modify back to the broker's real price.
            if oid in self._broker_aux:
                t.order.auxPrice = self._broker_aux[oid]
            if oid in self._broker_lmt:
                t.order.lmtPrice = self._broker_lmt[oid]
            out.append(t)
        return out

    async def reqOpenOrdersAsync(self) -> list[IBTrade]:
        return await self._open_orders_snapshot(narrow=True)

    async def reqAllOpenOrdersAsync(self) -> list[IBTrade]:
        return await self._open_orders_snapshot(narrow=False)

    async def reqCompletedOrdersAsync(self, apiOnly: bool = False) -> list[IBTrade]:
        _ = apiOnly
        return [
            t
            for oid, t in self._trades.items()
            if oid not in self._aged_out and t.orderStatus.status in _TERMINAL_STATUSES
        ]

    async def reqExecutionsAsync(self, execFilter: Optional[ExecutionFilter] = None) -> list[Fill]:
        _ = execFilter
        out: list[Fill] = []
        for trade in self._trades.values():
            out.extend(trade.fills)
        return out

    def trades(self) -> list[IBTrade]:
        return list(self._trades.values())

    def portfolio(self) -> list[Any]:
        """Net open positions as ib_async PortfolioItem objects, accumulated
        from fills. IBKRClient.get_positions() reads this; the close-side
        position-direction guard depends on it reflecting broker truth."""
        from ib_async import PortfolioItem

        items: list[Any] = []
        for pos in self._positions.values():
            qty = float(pos["qty"])
            if qty == 0:
                continue
            contract = pos["contract"]
            last = self._last_prices.get(_contract_key(contract))
            avg_cost = float(pos["avg_cost"])
            market_price = float(last) if last is not None else avg_cost
            items.append(
                PortfolioItem(
                    contract=contract,
                    position=qty,
                    marketPrice=market_price,
                    marketValue=market_price * qty,
                    averageCost=avg_cost,
                    unrealizedPNL=0.0,
                    realizedPNL=0.0,
                    account=DEFAULT_ACCOUNT,
                )
            )
        return items

    def _apply_fill_to_position(
        self, contract: Contract, action: str, qty: float, price: float
    ) -> None:
        """Fold a fill into the running net position for its symbol. BUY adds,
        SELL subtracts; average cost is volume-weighted while the position
        grows and held flat while it shrinks (a flatten clears the row)."""
        sym = getattr(contract, "symbol", "") or ""
        if not sym:
            return
        existing = self._positions.get(sym)
        cur_qty = float(existing["qty"]) if existing else 0.0
        cur_cost = float(existing["avg_cost"]) if existing else 0.0
        signed = qty if (action or "").upper() == "BUY" else -qty
        new_qty = cur_qty + signed

        growing = cur_qty == 0.0 or (cur_qty > 0) == (signed > 0)
        if growing:
            denom = abs(cur_qty) + abs(signed)
            new_cost = (
                ((abs(cur_qty) * cur_cost) + (abs(signed) * price)) / denom if denom else price
            )
        else:
            new_cost = cur_cost

        if abs(new_qty) < 1e-9:
            self._positions.pop(sym, None)
        else:
            self._positions[sym] = {"qty": new_qty, "avg_cost": new_cost, "contract": contract}

    # ------------------------------------------------------------------
    # Scenario knobs (the test-facing API)
    # ------------------------------------------------------------------

    def fill_order(
        self,
        order_id: int,
        *,
        price: float,
        qty: Optional[float] = None,
        commission: float = 0.85,
        realized_pnl: float = 0.0,
        emit_commission: bool = True,
        emit_order_status: bool = True,
    ) -> None:
        """Simulate IBKR filling an order at ``price``.

        Emits orderStatus (Filled) + execDetails + commissionReport, and
        auto-cancels any bracket sibling (IBKR's native bracket primitive).

        ``commission`` / ``realized_pnl`` set the values carried on the
        CommissionReport (real closing fills carry a non-zero realizedPNL;
        the default 0.0 keeps legacy callers unchanged). ``emit_commission=
        False`` models IBKR *dropping* the commissionReportEvent for a fill —
        execDetails fires with ib_async's empty default report (commission and
        realizedPNL both 0.0, as on a real fill whose report never arrives) and
        no commission event follows, so the execution row keeps 0 commission/
        realized_pnl (cf. prod trade cc593d7c's exec 1027).

        ``emit_order_status=False`` models IBKR dropping the terminal
        orderStatus event for a fill: execDetails still fires (so the execution
        lands in ibkr_executions), but the order's status is left at its
        pre-fill (alive) value, so the ibkr_orders mirror never advances past
        PreSubmitted (cf. prod trades 33120060 / beee1aa5, where a stuck mirror
        wedged closure_ready). The position is still flattened — the broker
        truly filled; only the status event was lost.
        """
        ib_trade = self._trades.get(int(order_id))
        if ib_trade is None:
            raise KeyError(f"FakeIB.fill_order: unknown orderId {order_id}")
        if ib_trade.orderStatus.status in _TERMINAL_STATUSES:
            return  # idempotent — already terminal

        fill_qty = float(qty) if qty is not None else float(ib_trade.order.totalQuantity)
        if emit_order_status:
            ib_trade.orderStatus.status = "Filled"
            ib_trade.orderStatus.filled = fill_qty
            ib_trade.orderStatus.remaining = max(
                0.0, float(ib_trade.order.totalQuantity) - fill_qty
            )
            ib_trade.orderStatus.avgFillPrice = price

        execution = Execution(
            execId=f"fake.{order_id}.{int(time.time() * 1000)}",
            orderId=int(order_id),
            time=datetime.now(timezone.utc),
            acctNumber=DEFAULT_ACCOUNT,
            side="BOT" if ib_trade.order.action == "BUY" else "SLD",
            shares=fill_qty,
            price=price,
            avgPrice=price,
            cumQty=fill_qty,
            permId=int(order_id) * 100,
        )
        report = (
            CommissionReport(
                execId=execution.execId,
                commission=commission,
                currency="USD",
                realizedPNL=realized_pnl,
            )
            if emit_commission
            else CommissionReport()
        )
        fill = Fill(
            contract=ib_trade.contract,
            execution=execution,
            time=execution.time,
            commissionReport=report,
        )
        ib_trade.fills.append(fill)

        self._apply_fill_to_position(ib_trade.contract, ib_trade.order.action, fill_qty, price)

        # Emit in the order ib_async does: orderStatus, then exec, then commission.
        if emit_order_status:
            self.orderStatusEvent.emit(ib_trade)
        self.execDetailsEvent.emit(ib_trade, fill)
        if emit_commission:
            self.commissionReportEvent.emit(ib_trade, fill, report)

        # Bracket sibling cancellation: if this order was a child of a
        # parent that had multiple children (the SL+TP pair), cancel the
        # sibling. IBKR's native bracket primitive does this server-side.
        parent_id = int(getattr(ib_trade.order, "parentId", 0) or 0)
        if parent_id > 0:
            siblings = self._bracket_children.get(parent_id, set()) - {int(order_id)}
            for sib_oid in siblings:
                sib = self._trades.get(sib_oid)
                if sib is None or sib.orderStatus.status in _TERMINAL_STATUSES:
                    continue
                sib.orderStatus.status = "Cancelled"
                self.orderStatusEvent.emit(sib)

        # Parent fill: arm the children (PreSubmitted -> Submitted).
        children = self._bracket_children.get(int(order_id), set())
        for child_oid in children:
            child = self._trades.get(child_oid)
            if child is None:
                continue
            if child.orderStatus.status == "PreSubmitted":
                child.orderStatus.status = "Submitted"
                self.orderStatusEvent.emit(child)

    def push_price(self, ticker: str, price: float) -> None:
        """Update the last price for a ticker and check resting orders.

        Auto-fills any LMT order whose limit was crossed and any STP order
        whose trigger was crossed. Sibling cancellation cascades through
        ``fill_order``.

        ``ticker`` is the IB symbol (MNQ/MES/SPX), not the internal Keryx
        ticker.
        """
        for key, t in self._tickers.items():
            if key.startswith(f"{ticker}|"):
                t.last = price
        # Also store under the canonical contract key so reqMktData on
        # a contract created post-tick sees the latest price.
        # Seed the canonical key for this ticker so a later reqMktData
        # picks up the latest price even if its Ticker wasn't yet created.
        for key in list(_RESOLVED.keys()):
            if key.startswith(f"{ticker}|"):
                self._last_prices[key] = price
                break

        # Walk live orders, auto-fill if price crossed limit/stop.
        for oid, ib_trade in list(self._trades.items()):
            if ib_trade.orderStatus.status not in _ALIVE_STATUSES:
                continue
            # Match by symbol; ContFuture and FUT both have symbol="MNQ".
            if (ib_trade.contract.symbol or "") != ticker:
                continue
            order = ib_trade.order
            otype = (order.orderType or "").upper()
            action = (order.action or "").upper()
            if otype == "LMT":
                lmt = float(getattr(order, "lmtPrice", 0.0) or 0.0)
                if lmt <= 0:
                    continue
                if action == "SELL" and price >= lmt:
                    self.fill_order(oid, price=lmt)
                elif action == "BUY" and price <= lmt:
                    self.fill_order(oid, price=lmt)
            elif otype == "STP":
                stp = float(getattr(order, "auxPrice", 0.0) or 0.0)
                if stp <= 0:
                    continue
                if action == "SELL" and price <= stp:
                    self.fill_order(oid, price=price)
                elif action == "BUY" and price >= stp:
                    self.fill_order(oid, price=price)
            elif otype == "MKT":
                self.fill_order(oid, price=price)

    def reset_call_counts(self) -> None:
        """Zero the call spy. Call between tests so each can assert the
        broker-call count attributable to its own request."""
        self.calls = {"place": 0, "modify": 0, "cancel": 0}

    def reset_for_test(self) -> None:
        """Clear per-trade broker state between tests sharing one FakeIB.

        Wipes tracked orders, bracket relationships, scenario knobs, and the
        call spy. Deliberately does NOT reset ``_next_oid`` — orderIds (and
        thus perm_ids) must keep advancing across tests so IBKREventService's
        perm_id-keyed _order_event_cache never sees a stale collision.
        """
        self._trades.clear()
        self._bracket_children.clear()
        self._trade_oids.clear()
        self._positions.clear()
        self._aged_out.clear()
        self._broker_forgotten.clear()
        self._drop_modify_silently_set.clear()
        self._fail_cancel_set.clear()
        self._open_orders_delay_s = 0.0
        self._open_orders_inflight = 0
        self.open_orders_max_inflight = 0
        self._broker_aux.clear()
        self._broker_lmt.clear()
        # Clear price state so each test starts price-less — the "no price
        # available" sad path needs a clean slate, and price-needing tests
        # re-seed via push_price/set_price.
        self._last_prices.clear()
        for t in self._tickers.values():
            t.last = math.nan
            t.close = math.nan
        self.reset_call_counts()

    @property
    def total_broker_calls(self) -> int:
        """Sum of all broker-bound operations since the last reset. A
        sad-path test asserts this is 0 — the request was rejected before
        reaching IBKR."""
        return sum(self.calls.values())

    def set_price(self, ticker: str, price: float) -> None:
        """Seed the last price for a ticker WITHOUT triggering fill checks.

        Use this before placing orders to set the starting market price.
        Use ``push_price`` to drive intraday ticks that may fill orders.
        """
        # Seed the canonical key for this ticker so a later reqMktData
        # picks up the latest price even if its Ticker wasn't yet created.
        for key in list(_RESOLVED.keys()):
            if key.startswith(f"{ticker}|"):
                self._last_prices[key] = price
                break
        for key, t in self._tickers.items():
            if key.startswith(f"{ticker}|"):
                t.last = price

    def cancel_bracket_children(self, parent_order_id: int) -> None:
        """Cancel all bracket children for a parent. Used by scenario
        "no live brackets to modify" (today's incident #1)."""
        for child_oid in self._bracket_children.get(int(parent_order_id), set()):
            child = self._trades.get(child_oid)
            if child is None or child.orderStatus.status in _TERMINAL_STATUSES:
                continue
            child.orderStatus.status = "Cancelled"
            self.orderStatusEvent.emit(child)

    def age_out_order(self, order_id: int) -> None:
        """Drop an order from the NARROW current-client reqOpenOrders feed
        WITHOUT changing its status — the broker still holds it, so
        reqAllOpenOrders (broker truth) and trades() still return it. Mimics
        the post-reconnect d6c0cad1 / dea8ba67 shape where the narrow feed goes
        partial while the order is genuinely live at IBKR."""
        self._aged_out.add(int(order_id))

    def broker_forget_order(self, order_id: int) -> None:
        """Model a zombie placement: the broker has NO record of the order
        (placeOrder consumed an id but nothing reached IBKR — e7798dc5). It
        vanishes from BOTH reqOpenOrders and reqAllOpenOrders, but the local
        ib.trades() cache still holds it at its last client-side status. This
        is the case the phantom-pending reconciler must still catch."""
        self._broker_forgotten.add(int(order_id))

    def drop_modify_silently(self, order_id: int) -> None:
        """Make modifyOrder ack but never apply the change (transmit=False
        carryover bug behind trade 884fc701)."""
        self._drop_modify_silently_set.add(int(order_id))

    def set_open_orders_delay(self, seconds: float) -> None:
        """Make ``reqOpenOrdersAsync`` sleep ``seconds`` before returning,
        simulating a slow/unresponsive IBKR open-orders query. Models the prod
        failure where the broker-truth modify confirm (which round-trips
        reqOpenOrders) hangs the request past its budget (trade 9726d926)."""
        self._open_orders_delay_s = float(seconds)

    def fail_cancel(self, order_id: int) -> None:
        """Make ``cancelOrder`` raise for this orderId, simulating broker
        rejection. ``IBKRClient.cancel_order`` catches and returns ``False``."""
        self._fail_cancel_set.add(int(order_id))

    def clear_fail_cancel(self, order_id: int) -> None:
        """Undo ``fail_cancel`` for a single orderId — for retry-after-failure tests."""
        self._fail_cancel_set.discard(int(order_id))

    def fire_error(
        self,
        req_id: int,
        error_code: int,
        error_string: str,
        contract: Optional[Contract] = None,
    ) -> None:
        """Emit an errorEvent. Mirrors ib_async forwarding TWS errors."""
        self.errorEvent.emit(req_id, error_code, error_string, contract)

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _allocate_oid(self) -> int:
        oid = self._next_oid
        self._next_oid += 1
        return oid

    def _record_broker_price(self, oid: int, order: Order) -> None:
        """Snapshot the broker's accepted aux/limit price for an order.

        Called on placement and on an accepted modify. NOT called on a
        silently-dropped modify — that's what leaves broker truth stale
        while the cached Order carries the caller's mutation.
        """
        self._broker_aux[oid] = float(getattr(order, "auxPrice", 0.0) or 0.0)
        self._broker_lmt[oid] = float(getattr(order, "lmtPrice", 0.0) or 0.0)

    @staticmethod
    def _order_status(
        *,
        oid: int,
        status: str,
        filled: float,
        remaining: float,
        avg_fill_price: float,
    ):
        from ib_async import OrderStatus

        return OrderStatus(
            orderId=oid,
            status=status,
            filled=filled,
            remaining=remaining,
            avgFillPrice=avg_fill_price,
            permId=oid * 100,
            parentId=0,
            lastFillPrice=avg_fill_price,
            clientId=0,
            whyHeld="",
            mktCapPrice=0.0,
        )
