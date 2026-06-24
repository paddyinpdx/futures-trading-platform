"""
IBKR Event Service — order-lifecycle and execution event handlers.

Owns the Keryx-side persistence for four of ib_async's five
subscribed event streams. The fifth (`errorEvent`) is owned by
`IBKROrdersReconciliationService` because rejections are tightly
coupled to the pending-modify lifecycle the reconciler manages.

| ib_async event           | Handler here              | Persists to        |
|--------------------------|---------------------------|--------------------|
| `execDetailsEvent`       | `on_fill` → `_store_fill` | `ibkr_executions`  |
| `commissionReportEvent`  | `on_commission`           | `ibkr_executions`  |
| `openOrderEvent`         | `on_order_event`          | `ibkr_orders`      |
| `orderStatusEvent`       | `on_order_event` (shared) | `ibkr_orders`      |

Writes here are downstream of IBKR — the broker-mirror tables
(`ibkr_orders`, `ibkr_executions`) are written here; the Keryx-intent
tables (`keryx_trades`, `keryx_orders`, `keryx_brackets`) are NOT.
See `CLAUDE.md` §"keryx_orders vs ibkr_orders".

All five raw subscriptions live in `IBKRClient.connect()` —
`client.py:130-139` is the single source of truth for which ib_async
events Keryx listens to. This service registers as callbacks on the
client; it does not subscribe to ib_async events directly.
"""

import asyncio
import math
import traceback
from datetime import datetime, timezone
from typing import Awaitable, Callable, Optional
from uuid import UUID

from ib_async import CommissionReport, Fill
from ib_async import Trade as IBTrade

import pytz

from constants.ibkr import (
    DRIFT_TOLERANCE,
    IBKR_TERMINAL_ORDER_STATUSES,
    broker_price_for_role,
)
from domain.types import IbkrExecutionInput
from events import TradeSettingsChangedEvent, get_event_bus
from repositories.base import DbConnection
from repositories.ibkr_executions import IbkrExecutionsRepository
from repositories.ibkr_orders import IbkrOrderInput, IbkrOrdersRepository
from repositories.trades import TradeRepository
from repositories import Repositories
from services.pushover_service import send_push
from services.trading.trade_logger import TradeLogger
from utils.logger import log_debug, log_error, log_info

# orderStatus events where a price-side modify might still be in flight.
# Other statuses (Filled, Cancelled, ApiCancelled, Inactive) can't confirm
# a pending modify, so the pending-clear check is skipped on the hot path.
_MODIFY_CONFIRMABLE_STATUSES = frozenset({"Submitted", "PreSubmitted"})

# finalize_close(trade_id, fill_price) -> Optional[TradeRow]
FinalizeCallback = Callable[[UUID, float], Awaitable[object]]
# TP limit fill: (trade_id, fill_price, order_id, slice_qty) -> None
TpFillCallback = Callable[[UUID, float, str, int], Awaitable[object]]
# SL stop fill (per-bracket): (trade_id, fill_price, order_id, slice_qty) -> None
# CRITICAL: this callback must NEVER send a market order to IBKR. The native
# bracket has already closed its chunk and auto-cancelled the sibling TP. The
# callback only updates Keryx bookkeeping (decrement remaining_quantity, insert
# trade_exits row, CAS bracket→closed, finalize trade if remaining=0). See the
# 2026-05-08 trade 3dc801cd incident.
StopFillCallback = Callable[[UUID, float, str, int], Awaitable[object]]
# Entry parent fill: (trade_id, entry_order_id, fill_qty, fill_price) -> None
EntryFillCallback = Callable[[UUID, int, int, float], Awaitable[object]]
# Manual close fill from IBKR app: (trade_id, fill_price, slice_qty, ibkr_order_id) -> None
ManualCloseFillCallback = Callable[[UUID, float, int, int], Awaitable[object]]
# Keryx-issued partial-close MKT fill (request_partial_close) on an open trade:
# (trade_id, fill_price, slice_qty, ibkr_order_id, exit_reason) -> None
PartialExitFillCallback = Callable[[UUID, float, int, int, str], Awaitable[object]]
# Closure-check on terminal orderStatus event: (trade_id, fallback_price)
# -> Optional[TradeRow]. Without this hook, Path-3's cancel-side terminal
# events would only be picked up by the 5s stuck-closing poll.
TerminalStatusCallback = Callable[[UUID, float], Awaitable[object]]

# Reverse map: IB symbol → Keryx ticker
_IB_TO_KERYX: dict[str, str] = {"MES": "MES", "MNQ": "MNQ"}


class IBKREventService:
    """Persists IBKR order-lifecycle and execution events to the broker mirror.

    See the module docstring for the four ib_async events this service
    handles and the routing table. The class is wired to `IBKRClient`'s
    callback slots in `main.py`; it is never instantiated by routers or
    by Keryx action paths.
    """

    def __init__(self, db: DbConnection) -> None:
        self._db = db
        self._exec_repo = IbkrExecutionsRepository(db)
        self._orders_repo = IbkrOrdersRepository(db)
        self._trade_repo = TradeRepository(db)
        # The reconciler consults keryx_orders (order_role='exit')
        # to decide whether an unattached fill is an exit vs a manual close
        # from the IBKR app.
        from repositories.keryx_orders import KeryxOrdersRepository

        self._keryx_orders_repo = KeryxOrdersRepository(db)
        # Debounce cache for order events. Both openOrderEvent and orderStatusEvent
        # fire frequently (often duplicated for the same transition). aux_price
        # and limit_price participate in the key — a price-only modification
        # leaves status/filled/remaining unchanged, and without the price fields
        # the cache short-circuits and the mirror never observes the modify.
        self._order_event_cache: dict[
            int,
            tuple[str, float, float, Optional[float], Optional[float], Optional[UUID]],
        ] = {}
        self._finalize_callback: Optional[FinalizeCallback] = None
        self._tp_fill_callback: Optional[TpFillCallback] = None
        self._sl_fill_callback: Optional[StopFillCallback] = None
        self._entry_fill_callback: Optional[EntryFillCallback] = None
        self._manual_close_fill_callback: Optional[ManualCloseFillCallback] = None
        self._partial_exit_fill_callback: Optional[PartialExitFillCallback] = None
        self._terminal_status_callback: Optional[TerminalStatusCallback] = None

    def set_finalize_callback(self, callback: FinalizeCallback) -> None:
        """Set callback for finalizing trades after IBKR fill confirmation."""
        self._finalize_callback = callback

    def set_tp_fill_callback(self, callback: TpFillCallback) -> None:
        """Set callback for handling TP limit order fills (partial closes)."""
        self._tp_fill_callback = callback

    def set_sl_fill_callback(self, callback: StopFillCallback) -> None:
        """Set callback for handling per-bracket SL fills.

        Mirror of set_tp_fill_callback for the SL leg. The callback updates
        Keryx state to match IBKR's already-completed bracket cleanup. It
        MUST NOT send any orders.
        """
        self._sl_fill_callback = callback

    def set_entry_fill_callback(self, callback: EntryFillCallback) -> None:
        """Set callback for handling entry (parent) order fills.

        Drives BracketController.on_entry_fill so the bracket transitions
        from awaiting_entry to open as soon as the parent fills.
        """
        self._entry_fill_callback = callback

    def set_terminal_status_callback(self, callback: TerminalStatusCallback) -> None:
        """Set the callback that re-checks closure_ready after a bracket leg
        flips to a terminal status. See TerminalStatusCallback for rationale.
        """
        self._terminal_status_callback = callback

    def set_manual_close_fill_callback(self, callback: ManualCloseFillCallback) -> None:
        """Set callback for handling manual close fills from the IBKR app.

        A manual fill is one with no Keryx orderRef — eager attribution maps
        it to a trade by ticker+side+qty. The callback drives Keryx-side
        accounting (decrement remaining_qty, insert exit row, close FIFO
        brackets, cancel orphan SL/TP at IBKR).
        """
        self._manual_close_fill_callback = callback

    def set_partial_exit_fill_callback(self, callback: PartialExitFillCallback) -> None:
        """Set callback for a Keryx-issued partial-close MKT fill on an open trade.

        Distinct from the manual-close callback: the target brackets were
        already cancelled before the MKT (request_partial_close), so the
        callback does bookkeeping ONLY and must NOT re-cancel brackets.
        """
        self._partial_exit_fill_callback = callback

    def on_fill(self, fill: Fill, *, from_sync: bool = False) -> None:
        """
        Callback for IBKRClient execDetailsEvent.

        Schedules async upsert on the running event loop.
        When from_sync=True (reconnect sync), skips fills that already exist.
        """
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self._store_fill(fill, skip_existing=from_sync))
        except RuntimeError:
            log_error("No event loop for storing IBKR fill")

    def on_commission(self, ib_trade: IBTrade, fill: Fill, report: CommissionReport) -> None:
        """
        Callback for IBKRClient commissionReportEvent.

        Updates commission/realized_pnl on the matching execution.
        """
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self._store_commission(report))
        except RuntimeError:
            log_error("No event loop for storing IBKR commission")

    def on_order_event(self, ib_trade: IBTrade) -> None:
        """Callback for openOrderEvent + orderStatusEvent.

        Schedules an async upsert into ibkr_orders so the operator's
        dashboard reflects every placement, modification, status transition,
        cancellation, and fill — not just the fills subset.
        """
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self._store_order_event(ib_trade))
        except RuntimeError:
            log_error("No event loop for storing IBKR order event")

    async def _store_fill(self, fill: Fill, *, skip_existing: bool = False) -> None:
        """Persist a fill to the database. When skip_existing=True, skip if already stored."""
        execution = fill.execution

        if skip_existing and await self._exec_repo.exists(execution.execId):
            return

        symbol = fill.contract.symbol if fill.contract else ""
        keryx_ticker = _IB_TO_KERYX.get(symbol, symbol)
        contract_ticker = fill.contract.localSymbol if fill.contract else None

        # Resolve trade_id from order_id; for unattributed fills, fall back to
        # ticker+side+qty matching against open Keryx trades. Catches manual
        # TWS exits that the live listener can't link by orderId.
        # ``eager_attributed`` distinguishes "fill came from a Keryx-placed
        # order" (False) from "fill came from a manual IBKR-app order
        # matched by heuristic" (True). The reconciler routes those to
        # different paths.
        eager_attributed = False
        trade_id = await self._resolve_trade_id(execution.orderId)
        if trade_id is None:
            trade_id = await self._resolve_trade_id_from_fill(
                ticker=keryx_ticker,
                side=str(execution.side or ""),
                quantity=float(execution.shares or 0),
            )
            if trade_id is not None:
                eager_attributed = True

        client_id_raw = getattr(execution, "clientId", None)
        data: IbkrExecutionInput = {
            "keryx_trade_id": trade_id,
            "ibkr_exec_id": execution.execId,
            "ibkr_order_id": int(execution.orderId),
            "ibkr_perm_id": int(execution.permId),
            "acct_number": execution.acctNumber,
            "ticker": keryx_ticker,
            "side": execution.side,
            "quantity": execution.shares,
            "price": execution.price,
            "avg_price": execution.avgPrice,
            "cum_qty": execution.cumQty,
            "exchange": execution.exchange,
            "order_ref": execution.orderRef or None,
            "client_id": int(client_id_raw) if client_id_raw is not None else None,
            "executed_at": execution.time or datetime.now(timezone.utc),
            "contract_ticker": contract_ticker,
        }

        # Extract commission from fill's commissionReport if available
        cr = fill.commissionReport
        if cr:
            if cr.commission is not None and not math.isnan(cr.commission):
                data["commission"] = cr.commission
                data["commission_currency"] = cr.currency or "USD"
            if cr.realizedPNL is not None and not math.isnan(cr.realizedPNL):
                data["realized_pnl"] = cr.realizedPNL

        try:
            row_id = await self._exec_repo.upsert(data)
            if row_id:
                display_ticker = contract_ticker or keryx_ticker
                log_info(
                    f"Stored IBKR fill: {execution.side} {execution.shares} "
                    f"{display_ticker} @ {execution.price} "
                    f"(execId={execution.execId}, trade_id={trade_id})"
                )
                # Reconcile exit price if this fill is for an exit order
                if trade_id:
                    await self._reconcile_exit_fill(
                        trade_id,
                        execution.orderId,
                        execution.price,
                        cum_qty=execution.cumQty,
                        avg_price=execution.avgPrice,
                        slice_qty=execution.shares,
                        eager_attributed=eager_attributed,
                    )
        except Exception as e:  # noqa: BLE001 - must not crash event loop
            log_error(f"Failed to store IBKR fill {execution.execId}: {e}")

    async def _store_commission(self, report: CommissionReport) -> None:
        """Update commission fields on an existing execution."""
        try:
            realized_pnl: Optional[float] = None
            if report.realizedPNL is not None:
                if not math.isnan(report.realizedPNL):
                    realized_pnl = report.realizedPNL

            commission: Optional[float] = report.commission
            if commission is not None:
                if math.isnan(commission):
                    commission = None

            if commission is None:
                return

            updated = await self._exec_repo.update_commission(
                ibkr_exec_id=report.execId,
                commission=commission,
                commission_currency=report.currency or "USD",
                realized_pnl=realized_pnl,
            )
            if updated:
                log_debug(
                    f"Updated IBKR commission: execId={report.execId} "
                    f"commission={commission} pnl={realized_pnl}"
                )
        except Exception as e:  # noqa: BLE001 - must not crash event loop
            log_error(f"Failed to update IBKR commission {report.execId}: {e}")

    async def _resolve_trade_id(self, order_id: int) -> Optional[UUID]:
        """Resolve Keryx trade_id from IBKR order_id."""
        try:
            keryx_trade = await self._trade_repo.find_by_order_id(int(order_id))
            if keryx_trade:
                return keryx_trade["id"]
        except Exception as e:  # noqa: BLE001 - resolution failure is non-fatal
            log_debug(f"Could not resolve trade_id for orderId={order_id}: {e}")
        return None

    async def _resolve_trade_id_from_fill(
        self,
        *,
        ticker: str,
        side: str,
        quantity: float,
    ) -> Optional[UUID]:
        """Fallback resolver for fills the orderId-based path can't link.

        Manual exits placed at TWS arrive without a Keryx orderRef, so
        ``find_by_order_id`` returns None and the fill lands with
        ``trade_id=NULL``. This shortcuts the 15s+ wait for the
        auto-close-on-flat reconciler to attribute the fill: when the
        side is the closing side of exactly one open Keryx trade on this
        ticker, with quantity that fits, attribute eagerly.

        Returns None for ambiguous (>1 candidate) and unsafe (qty doesn't
        fit) cases — those still flow through the reconciler.
        """
        if quantity <= 0 or not ticker or not side:
            return None
        closing_dirs_for: dict[str, tuple[str, ...]] = {
            "SLD": ("long", "bullish"),
            "BOT": ("short", "bearish"),
        }
        target_dirs = closing_dirs_for.get(side)
        if target_dirs is None:
            return None

        try:
            open_trades = await self._trade_repo.get_open_trades_by_ticker(ticker)
        except Exception as e:  # noqa: BLE001 - resolution failure is non-fatal
            log_debug(f"Eager fill resolver: open-trades lookup failed for {ticker}: {e}")
            return None

        candidates = [t for t in open_trades if t.get("direction") in target_dirs]
        if len(candidates) != 1:
            return None
        keryx_trade = candidates[0]
        remaining = int(
            keryx_trade.get("remaining_quantity") or keryx_trade.get("initial_quantity") or 0
        )
        if remaining <= 0 or quantity > remaining:
            return None

        log_info(
            f"Eager fill attribution: linking unattributed {side} {quantity:g} {ticker} "
            f"fill to trade {str(keryx_trade['id'])[:8]} (remaining={remaining})"
        )
        return keryx_trade["id"]

    async def _reconcile_exit_fill(
        self,
        trade_id: UUID,
        order_id: int,
        fill_price: float,
        cum_qty: float = 0,
        avg_price: float = 0,
        slice_qty: float = 0,
        eager_attributed: bool = False,
    ) -> None:
        """
        Handle exit fill for a trade: finalize closing trades or reconcile slippage.

        For trades in 'closing' state: checks if order is fully filled using
        IBKR cumQty, then calls finalize_close with the VWAP exit price.
        For open/closed trades: computes VWAP from all stored fills for this
        order and reconciles the matching trade_exits row.

        Entry price reconciliation is handled by check_live_orders().
        """
        try:
            keryx_trade = await self._trade_repo.get_trade_by_id(trade_id)
            if not keryx_trade:
                return

            order_id_str = str(order_id)

            # Per-bracket lookup. The new design routes fills via keryx_brackets:
            # any orderId belongs to at most one bracket, in one of three roles
            # (parent/stop/tp). Each role triggers a different downstream path.
            bracket = await self._trade_repo.find_bracket_by_order_id(int(order_id))

            order_id_int = int(order_id)
            is_bracket_entry = (
                bracket is not None and bracket.get("ibkr_entry_order_id") == order_id_int
            )
            is_bracket_tp = bracket is not None and bracket.get("ibkr_tp_order_id") == order_id_int
            is_bracket_stop = (
                bracket is not None and bracket.get("ibkr_stop_order_id") == order_id_int
            )

            # Bracket parent fill: each bracket activates when its OWN parent
            # fills (qty=1 in the typical 2-bracket case). The on_entry_fill
            # callback then transitions the bracket to 'open'.
            if is_bracket_entry:
                if self._entry_fill_callback is None:
                    return
                assert bracket is not None
                bracket_qty = int(bracket.get("quantity") or 0)
                if bracket_qty <= 0:
                    return
                if cum_qty < bracket_qty:
                    return  # Partial fill on this bracket — wait for full.
                fill_avg = avg_price if avg_price > 0 else fill_price
                await self._entry_fill_callback(
                    trade_id, int(order_id_str), bracket_qty, float(fill_avg)
                )
                return

            if is_bracket_tp and self._tp_fill_callback:
                assert bracket is not None
                planned_qty = int(bracket.get("quantity") or 0)
                effective_slice = int(round(slice_qty)) if slice_qty > 0 else planned_qty
                if effective_slice <= 0:
                    log_info(
                        f"TP fill with non-positive slice for trade {trade_id}: "
                        f"orderId={order_id}, slice_qty={slice_qty}, planned={planned_qty}"
                    )
                    return

                tp_vwap_computed = await self._compute_order_vwap(order_id, trade_id=trade_id)
                tp_vwap = tp_vwap_computed or (avg_price if avg_price > 0 else fill_price)
                log_info(
                    f"TP fill slice for trade {trade_id}: orderId={order_id}, "
                    f"tp_rank={bracket.get('tp_rank')}, "
                    f"slice_qty={effective_slice}, cum_qty={cum_qty}, "
                    f"price=${tp_vwap:.2f}"
                )
                await self._tp_fill_callback(trade_id, tp_vwap, order_id_str, effective_slice)
                return

            # Per-bracket SL fill — symmetric to the TP path. CRITICAL fix for
            # the 2026-05-08 trade 3dc801cd naked-short incident: previously
            # this branch lived inside `if status == "open"` below and gated on
            # `cum_qty >= remaining` — which is FALSE for any single-bracket
            # SL fill on a multi-bracket trade (cum_qty=1 vs remaining=2).
            # That made the event-driven SL handling silently no-op. The
            # poll-based check_live_orders then fired a trade-level close that
            # sent a market order on top of IBKR's already-completed native
            # bracket cleanup, opening a fresh opposing position.
            #
            # The callback MUST NOT send any orders to IBKR. IBKR has already
            # done the broker-side close via native bracket cleanup. Keryx's
            # job is bookkeeping only.
            if is_bracket_stop and self._sl_fill_callback:
                assert bracket is not None
                planned_qty = int(bracket.get("quantity") or 0)
                effective_slice = int(round(slice_qty)) if slice_qty > 0 else planned_qty
                if effective_slice <= 0:
                    log_info(
                        f"SL fill with non-positive slice for trade {trade_id}: "
                        f"orderId={order_id}, slice_qty={slice_qty}, planned={planned_qty}"
                    )
                    return

                sl_vwap_computed = await self._compute_order_vwap(order_id, trade_id=trade_id)
                sl_vwap = sl_vwap_computed or (avg_price if avg_price > 0 else fill_price)
                log_info(
                    f"SL fill slice for trade {trade_id}: orderId={order_id}, "
                    f"tp_rank={bracket.get('tp_rank')}, "
                    f"slice_qty={effective_slice}, cum_qty={cum_qty}, "
                    f"price=${sl_vwap:.2f}"
                )
                await self._sl_fill_callback(trade_id, sl_vwap, order_id_str, effective_slice)
                return

            # Manual close fill from the IBKR app: eagerly-attributed (no
            # orderRef), not part of any Keryx-tracked order, but the side +
            # qty match the trade. Drive Keryx-side accounting through the
            # dedicated callback so the trade card reflects the manual
            # action and orphan SL/TP children get cancelled.
            try:
                _oid_int = int(order_id_str)
            except (TypeError, ValueError):
                _oid_int = None
            is_exit = False
            exit_leg_reason: Optional[str] = None
            if _oid_int is not None:
                keryx_order = await self._keryx_orders_repo.get_by_ibkr_order_id(_oid_int)
                if keryx_order is not None and keryx_order.get("order_role") == "exit":
                    is_exit = True
                    exit_leg_reason = keryx_order.get("exit_reason")
            if (
                eager_attributed
                and not is_bracket_entry
                and not is_bracket_tp
                and not is_bracket_stop
                and not is_exit
                and keryx_trade.get("status") == "open"
                and not keryx_trade.get("backtest_run_id")
                and self._manual_close_fill_callback is not None
                and _oid_int is not None
            ):
                effective_qty = int(round(slice_qty)) if slice_qty > 0 else 0
                if effective_qty > 0:
                    log_info(
                        f"Manual close fill detected: trade {trade_id} "
                        f"orderId={order_id} qty={effective_qty} @ ${fill_price:.2f}"
                    )
                    await self._manual_close_fill_callback(
                        trade_id, float(fill_price), effective_qty, _oid_int
                    )
                return

            # Bracket SL fills are handled by the per-bracket dispatch above.
            # If we reach here and is_bracket_stop is True, the SL callback
            # wasn't wired — that's a misconfiguration; do NOT fall through
            # to the legacy trade-level close path (the bug that caused the
            # 2026-05-08 incident). Log loudly and return.
            if is_bracket_stop:
                log_error(
                    f"Bracket SL fill for trade {trade_id} orderId={order_id} reached "
                    f"the fallback branch — _sl_fill_callback is not wired. Refusing "
                    f"to fall back to the legacy close-trade path (would risk oversell)."
                )
                return

            if not is_exit:
                return

            # Keryx-issued market exit fill (keryx_orders order_role='exit')
            # — finalize the closing trade or reconcile a partial-close exit row.
            vwap = await self._compute_order_vwap(order_id, trade_id=trade_id)
            if vwap is None:
                vwap = avg_price if avg_price > 0 else fill_price

            status = keryx_trade.get("status")

            if status == "closing":
                # Trade awaiting fill confirmation. Two ways to know we're
                # done: (a) IBKR reports the order terminal (authoritative),
                # (b) cum_qty heuristic. The heuristic alone is unsafe — for
                # multi-contract MKT exits IBKR can deliver one execDetails
                # per contract; if the second event is dropped or arrives
                # with a stale cumQty, the trade stays stuck in 'closing'
                # forever with the fill row present but no finalize call.
                raw_remaining = keryx_trade.get("remaining_quantity")
                remaining = (
                    raw_remaining
                    if raw_remaining is not None
                    else keryx_trade.get("initial_quantity", 1)
                )
                # A full cumulative fill from execDetails is authoritative: a
                # definite-but-stale "not done" must never veto it. The
                # 2026-06-18 beee1aa5 orphan filled cum_qty=2/2 but its Filled
                # orderStatus never arrived (mirror stuck PreSubmitted), so
                # _is_order_done returned False and finalize was skipped — the
                # trade stuck in 'closing', then got cancelled with no exit row.
                # Falling back on False (not just None) keeps multi-contract
                # safety: an early per-contract execDetails has cum_qty<remaining
                # so it still won't finalize early.
                is_final = await self._is_order_done(order_id)
                if not is_final:
                    is_final = cum_qty >= remaining
                if is_final and self._finalize_callback:
                    log_info(
                        f"Exit fill complete for closing trade {trade_id}: "
                        f"cumQty={cum_qty}/{remaining}, vwap={vwap:.2f}"
                    )
                    await self._finalize_callback(trade_id, vwap)
                else:
                    log_info(
                        f"Partial exit fill for closing trade {trade_id}: "
                        f"cumQty={cum_qty}/{remaining} (orderId={order_id})"
                    )

            elif status == "open":
                # Keryx-issued partial close (request_partial_close): exit-leg
                # fill on a still-open trade. The target brackets were already
                # cancelled before the MKT, so the consume path does
                # bookkeeping only (decrement + trade_exits row + event) — it
                # must NOT re-cancel brackets. Falls back to the price-only
                # reconcile if the partial-exit callback isn't wired.
                effective_slice = int(round(slice_qty)) if slice_qty > 0 else 0
                if (
                    effective_slice > 0
                    and self._partial_exit_fill_callback is not None
                    and _oid_int is not None
                    and not keryx_trade.get("backtest_run_id")
                ):
                    leg_reason = exit_leg_reason or "operator_partial"
                    await self._partial_exit_fill_callback(
                        trade_id, float(vwap), effective_slice, _oid_int, leg_reason
                    )
                else:
                    await self._reconcile_exit_order(trade_id, order_id_str, vwap, "partial-close")

            elif status == "closed":
                # Already closed — reconcile specific exit row using order VWAP.
                await self._reconcile_exit_order(trade_id, order_id_str, vwap, "exit")

        except Exception as e:  # noqa: BLE001 - reconciliation failure is non-fatal
            # The previous bare `log_error(f"...: {e}")` silently dropped finalize
            # failures — any exception inside _finalize_callback /
            # TradeService.finalize_close / _execute_close (FK error, assertion,
            # JSON parse, TradeLogger pool issue) collapsed to a single log line.
            # The trade stayed in 'closing' for hours with no Pushover and no
            # traceback. Witnessed on 2026-05-12 for trades a6004633 and 18dc93c6.
            #
            # Surface the class + traceback so the operator can identify the root
            # cause from logs alone, and fire a priority-2 Pushover so they know
            # the live finalize path failed. The stuck-closing reconciler in
            # IBKRPositionsReconciliationService is the auto-recovery backstop;
            # this branch is the observability fix.
            exc_class = type(e).__name__
            tb = traceback.format_exc()
            log_error(
                f"Failed to reconcile exit fill for trade {trade_id} "
                f"(orderId={order_id}, exception={exc_class}): {e}\n{tb}"
            )
            try:
                await send_push(
                    title=f"FINALIZE FAILED: {exc_class}",
                    message=(
                        f"Trade {str(trade_id)[:8]} exit-fill finalize raised "
                        f"{exc_class} (orderId={order_id}). Reconciler will "
                        f"auto-recover; check API logs for traceback."
                    ),
                    channel="trades",
                    priority=2,
                    sound="siren",
                )
            except Exception as push_err:  # noqa: BLE001 — push must never mask original
                log_error(f"Pushover send failed during finalize-error alert: {push_err}")

    async def _compute_order_vwap(self, order_id: int, trade_id: UUID) -> Optional[float]:
        """Compute VWAP from stored fills for an IBKR order, scoped by trade."""
        result = await self._exec_repo.get_order_vwap(order_id, trade_id)
        if result:
            return result["vwap"]
        return None

    async def _is_order_done(self, order_id: int) -> Optional[bool]:
        """
        Whether the IBKR order has no remaining qty. Returns None when IBKR
        can't be queried — callers fall back to a cum_qty heuristic.
        """
        try:
            from main import ibkr_client
        except Exception:  # noqa: BLE001 - import-time circularity at startup
            return None
        if ibkr_client is None or not ibkr_client.is_connected():
            return None
        try:
            status = await ibkr_client.get_order_status(order_id)
        except Exception as e:  # noqa: BLE001 - non-fatal: fall back to heuristic
            log_debug(f"get_order_status({order_id}) failed: {e}")
            return None
        if not status:
            return None
        if status.get("status", "") in IBKR_TERMINAL_ORDER_STATUSES:
            return True
        remaining_on_order = status.get("remaining")
        return remaining_on_order is not None and float(remaining_on_order) <= 0

    async def _reconcile_exit_order(
        self, trade_id: UUID, order_id: str, vwap: float, fill_type: str
    ) -> None:
        """
        Reconcile a trade_exits row with the VWAP from its IBKR order fills.

        Matches the exit row by exit_order_id (or falls back to latest row
        for pre-migration exits). Then recalculates aggregate trade P&L.
        """
        try:
            old_price = await self._trade_repo.reconcile_exit_by_order_id(
                trade_id, int(order_id), vwap
            )
            # Recalculate aggregate trade pnl from all exit rows
            updated = await self._trade_repo.recalculate_trade_pnl(trade_id)

            if old_price is not None and float(old_price) != vwap:
                slippage = vwap - float(old_price)
                new_pnl = updated.get("pnl_points") if updated else "?"
                logger = TradeLogger(Repositories(self._db))
                await logger.log(
                    trade_id,
                    f"EXIT RECONCILED: {fill_type} fill ${vwap:.2f} "
                    f"vs expected ${float(old_price):.2f} "
                    f"({slippage:+.2f} pts slippage, orderId={order_id}), "
                    f"P&L → {new_pnl} pts",
                )
                log_info(
                    f"Reconciled {fill_type} for trade {trade_id}: "
                    f"price {old_price} → {vwap}, pnl → {new_pnl} (orderId={order_id})"
                )
        except Exception as e:  # noqa: BLE001 - reconciliation failure is non-fatal
            log_error(f"Failed to reconcile {fill_type} fill for trade {trade_id}: {e}")

    async def _store_order_event(self, ib_trade: IBTrade) -> None:
        """Persist an IBTrade's current state to ibkr_orders.

        Idempotent — repeated events for the same order roll forward into the
        same row keyed on perm_id. Skips orders that haven't been transmitted
        yet (perm_id == 0) since perm_id is the only IBKR-stable identifier
        across reconnects.
        """
        order = ib_trade.order
        contract = ib_trade.contract
        status = ib_trade.orderStatus

        perm_id = int(getattr(order, "permId", 0) or 0)
        if perm_id == 0:
            return

        status_str = str(getattr(status, "status", "") or "Unknown")
        filled_qty = float(getattr(status, "filled", 0) or 0)
        remaining_qty = float(getattr(status, "remaining", 0) or 0)

        def _coerce_price(val: object) -> Optional[float]:
            try:
                f = float(val)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                return None
            if math.isnan(f) or f == 0.0:
                return None
            return f

        # IBKR's reqCompletedOrders / reqAllOpenOrders returns sync-pulled
        # orders with empty orderStatus.filled/avgFillPrice and (sometimes)
        # totalQuantity=0; the actual execution detail lives on ib_trade.fills[].
        # Derive these BEFORE the cache check so the (status, filled, remaining)
        # tuple matches what was stored — otherwise sync-pulled rows would
        # re-derive + re-upsert on every poll.
        fills = list(getattr(ib_trade, "fills", None) or [])
        quantity = float(getattr(order, "totalQuantity", 0) or 0)
        avg_fill_price = _coerce_price(getattr(status, "avgFillPrice", None))
        derived_submitted_at: Optional[datetime] = None
        if fills and status_str == "Filled" and filled_qty == 0:
            shares_total = sum(float(getattr(f.execution, "shares", 0) or 0) for f in fills)
            notional = sum(
                float(getattr(f.execution, "shares", 0) or 0)
                * float(getattr(f.execution, "price", 0) or 0)
                for f in fills
            )
            if shares_total > 0:
                filled_qty = shares_total
                if quantity == 0:
                    quantity = shares_total
                if avg_fill_price is None:
                    avg_fill_price = notional / shares_total
                exec_times = [f.execution.time for f in fills if getattr(f.execution, "time", None)]
                if exec_times:
                    derived_submitted_at = min(exec_times)

        current_limit_price = _coerce_price(getattr(order, "lmtPrice", None))
        current_aux_price = _coerce_price(getattr(order, "auxPrice", None))

        cached = self._order_event_cache.get(perm_id)
        cached_trade_id = cached[5] if cached else None
        state_unchanged = bool(
            cached
            and cached[:5]
            == (
                status_str,
                filled_qty,
                remaining_qty,
                current_aux_price,
                current_limit_price,
            )
        )
        # Fast-path debounce: same state AND we already resolved the
        # trade link last time. ib_async fires open+status events for
        # the same transition; the second one short-circuits here.
        if state_unchanged and cached_trade_id is not None:
            return

        symbol = contract.symbol if contract else ""
        keryx_ticker = _IB_TO_KERYX.get(symbol, symbol)
        contract_ticker = contract.localSymbol if contract else None

        order_id = int(getattr(order, "orderId", 0) or 0)
        client_id_raw = getattr(order, "clientId", None)
        client_id_int = int(client_id_raw) if client_id_raw is not None else None

        # Sync-pulled completed orders return orderId=0 / clientId=0 for orders that
        # finished in a prior session. Each Fill carries its own execution.orderId /
        # clientId though — fall back to those so per-order joins to executions still
        # resolve and the row attributes the order to the right client.
        if (order_id == 0 or client_id_int in (None, 0)) and fills:
            for f in fills:
                ex = getattr(f, "execution", None)
                if ex is None:
                    continue
                if order_id == 0:
                    fill_oid = int(getattr(ex, "orderId", 0) or 0)
                    if fill_oid:
                        order_id = fill_oid
                if client_id_int in (None, 0):
                    fill_cid_raw = getattr(ex, "clientId", None)
                    if fill_cid_raw is not None:
                        fill_cid = int(fill_cid_raw)
                        if fill_cid:
                            client_id_int = fill_cid
                if order_id and client_id_int:
                    break

        # Reuse a cached trade_id if we've already resolved it — avoids a
        # find_by_order_id round-trip on every status event for linked orders.
        if cached_trade_id is not None:
            trade_id: Optional[UUID] = cached_trade_id
        elif order_id:
            trade_id = await self._resolve_trade_id(order_id)
        else:
            trade_id = None

        # Race-window backfill: when ``cached_trade_id`` was None we let
        # the function fall through here so a fresh resolution attempt
        # could pick up the bind that landed in the meantime (the
        # 2026-05-26 orphan-trade incident — ``ibkr_orders.keryx_trade_id``
        # was stuck at NULL because `submit_bracket`'s bind ran AFTER the
        # racy first-sight openOrder event). If resolution STILL returns
        # None and nothing else changed, there's no progress to write —
        # short-circuit to keep the per-event debounce contract that
        # ib_async's duplicate-emit pattern depends on.
        if state_unchanged and trade_id is None:
            return

        log_entries = ib_trade.log or []
        now = datetime.now(timezone.utc)
        submitted_at = log_entries[0].time if log_entries else (derived_submitted_at or now)
        last_status_at = log_entries[-1].time if log_entries else now
        data: IbkrOrderInput = {
            "ibkr_perm_id": perm_id,
            "ibkr_order_id": order_id,
            "keryx_trade_id": trade_id,
            "ticker": keryx_ticker,
            "contract_ticker": contract_ticker,
            "action": str(getattr(order, "action", "") or ""),
            "order_type": str(getattr(order, "orderType", "") or ""),
            "quantity": quantity,
            "limit_price": _coerce_price(getattr(order, "lmtPrice", None)),
            "aux_price": _coerce_price(getattr(order, "auxPrice", None)),
            "tif": str(getattr(order, "tif", "") or "") or None,
            "ibkr_parent_order_id": int(getattr(order, "parentId", 0) or 0) or None,
            "transmit": bool(getattr(order, "transmit", True)),
            "outside_rth": bool(getattr(order, "outsideRth", False)),
            "client_id": client_id_int,
            "status": status_str,
            "filled_qty": filled_qty,
            "remaining_qty": remaining_qty,
            "avg_fill_price": avg_fill_price,
            "submitted_at": submitted_at,
            "last_status_at": last_status_at,
        }

        try:
            await self._orders_repo.upsert(data)
            # Detect operator price edit (mobile app, TWS, etc.) so the
            # dashboard can update without a manual refresh. cached is the
            # *previous* state; if either price differs, fire a settings
            # event. First-sight orders skip the broadcast — they're Keryx-
            # placed and the UI already shows that intent.
            price_changed = cached is not None and (
                cached[3] != current_aux_price or cached[4] != current_limit_price
            )
            self._order_event_cache[perm_id] = (
                status_str,
                filled_qty,
                remaining_qty,
                current_aux_price,
                current_limit_price,
                trade_id,
            )
            log_debug(
                f"Stored IBKR order: perm_id={perm_id} order_id={order_id} "
                f"{data['action']} {data['quantity']} {data['order_type']} "
                f"status={status_str} (trade_id={trade_id})"
            )
            if price_changed and trade_id is not None:
                await self._broadcast_trade_settings_changed(trade_id)
        except Exception as e:  # noqa: BLE001 - persistence failure must not crash callback
            log_error(f"Failed to upsert IBKR order (perm_id={perm_id}): {e}")
            return

        # Only Submitted / PreSubmitted statuses can confirm an in-flight
        # price modify — Filled/Cancelled events can't move a pending leg
        # forward, so skip the lookup on the hot path.
        if status_str in _MODIFY_CONFIRMABLE_STATUSES:
            try:
                await self._maybe_clear_pending_on_confirmation(
                    order_id=order_id,
                    aux_price=current_aux_price,
                    limit_price=current_limit_price,
                )
            except Exception as e:  # noqa: BLE001 — pending-clear must not break the upsert path
                log_error(
                    f"_store_order_event: pending-clear check failed for order_id={order_id}: {e}"
                )

        # See TerminalStatusCallback. The `cached` short-circuit upstream
        # only catches identical re-emits — a fresh terminal event whose
        # *prior* cached status was already terminal would still slip through
        # and trigger a redundant finalize cycle (Path 3: partial_close_trade
        # has already called _finalize_if_ready inline for the same fill).
        # Gate on "this is the transition INTO terminal," not "this is a
        # terminal-state event."
        prior_status = cached[0] if cached else None
        if (
            status_str in IBKR_TERMINAL_ORDER_STATUSES
            and prior_status not in IBKR_TERMINAL_ORDER_STATUSES
            and trade_id is not None
            and self._terminal_status_callback is not None
        ):
            try:
                fallback_price = avg_fill_price if avg_fill_price is not None else 0.0
                await self._terminal_status_callback(trade_id, float(fallback_price))
            except Exception as e:  # noqa: BLE001 — finalize hook must not break the upsert path
                log_error(
                    f"_store_order_event: terminal-status callback failed "
                    f"for order_id={order_id} trade_id={trade_id}: {e}"
                )

    async def _broadcast_trade_settings_changed(self, trade_id: UUID) -> None:
        """Push a TradeSettingsChangedEvent so the dashboard reflects the
        new SL/TP/limit price without a manual refresh.

        Uses _TRADE_SELECT (via get_trade_by_id_with_context) so the published
        trade carries the SL/TP broker-overlay LATERALs — otherwise the live
        push delivers at-creation intent and clobbers the broker mirror's
        values, defeating the whole point of pushing the event.

        Failures here must not crash the IBKR event handler — broadcast is
        best-effort.
        """
        try:
            trade = await self._trade_repo.get_trade_by_id_with_context(trade_id)
            if trade is None:
                return
            await get_event_bus().publish(
                "TradeSettingsChangedEvent",
                TradeSettingsChangedEvent(trade=trade, timestamp=datetime.now(pytz.UTC)),
            )
        except Exception as e:  # noqa: BLE001 — broadcast must not crash the callback
            log_error(f"_broadcast_trade_settings_changed failed (trade_id={trade_id}): {e}")

    async def _maybe_clear_pending_on_confirmation(
        self,
        *,
        order_id: int,
        aux_price: Optional[float],
        limit_price: Optional[float],
    ) -> None:
        """Clear pending_since when broker price matches intended_price.

        Looks up the keryx_orders leg bound to ``order_id``. If the
        leg has ``pending_since`` set and the broker price (aux for STP,
        limit for LMT/MKT) is within DRIFT_TOLERANCE of ``intended_price``,
        clear the pending flag — IBKR has observed and applied the modify.
        """
        if not order_id:
            return
        leg = await self._keryx_orders_repo.get_by_ibkr_order_id(int(order_id))
        if leg is None or leg.get("pending_since") is None:
            return
        intended_raw = leg.get("intended_price")
        if intended_raw is None:
            return
        try:
            intended = float(intended_raw)
        except (TypeError, ValueError):
            return

        role = leg.get("order_role") or ""
        broker_price = broker_price_for_role(role, aux=aux_price, limit=limit_price)
        if broker_price is None:
            return

        leg_id = leg.get("id")
        if leg_id is None:
            return
        cleared = await self._keryx_orders_repo.confirm_pending_if_matches(
            leg_id, broker_price, DRIFT_TOLERANCE
        )
        if cleared:
            log_debug(
                f"Cleared pending_since on leg={str(leg_id)[:8]} "
                f"role={role} (broker confirmed price ${broker_price:.2f} "
                f"matches intent ${intended:.2f})"
            )

    # Empty ticker means "sync all" — intentional for IBKR session-level sync
    async def sync_executions(self, ticker: str = "") -> int:
        """
        Manually sync all executions from IBKR (for refresh/backfill).

        This is called from the API endpoint, not from event callbacks.
        The IBKRClient is passed in since the service doesn't hold a reference.

        Returns:
            Number of executions synced.
        """
        # Import here to avoid circular dependency — called via API route
        from main import ibkr_client

        if ibkr_client is None or not ibkr_client.is_connected():
            return 0

        fills = await ibkr_client.get_executions(ticker)
        count = 0
        skipped = 0
        for fill in fills:
            exec_id = fill.execution.execId
            if await self._exec_repo.exists(exec_id):
                skipped += 1
                continue
            await self._store_fill(fill)
            count += 1

        if count > 0 or skipped > 0:
            log_info(
                f"Synced {count} new IBKR executions, skipped {skipped} existing "
                f"(ticker={ticker or 'all'})"
            )
        return count

    async def sync_orders(self) -> int:
        """Sync orders from IBKR for the current session.

        Pulls everything ib_async knows about (open + completed) and upserts
        each into ibkr_orders. Used at startup to fill in orders the
        live event listener may have missed (e.g., during a Keryx restart).

        IBKR's reqCompletedOrders retains ~24h, so multi-day order history
        relies on the live event capture — this only patches missed-event
        gaps within the current session window.
        """
        from main import ibkr_client

        if ibkr_client is None or not ibkr_client.is_connected():
            return 0

        ib_trades = await ibkr_client.get_all_trades()
        count = 0
        for ib_trade in ib_trades:
            try:
                await self._store_order_event(ib_trade)
                count += 1
            except Exception as e:  # noqa: BLE001 - sync failure on one row must not stop others
                order_id = getattr(getattr(ib_trade, "order", None), "orderId", "?")
                log_error(f"sync_orders: failed for orderId={order_id}: {e}")

        if count > 0:
            log_info(f"Synced {count} IBKR orders")
        return count
