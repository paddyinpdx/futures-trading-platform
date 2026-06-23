"""IBKR Orders Reconciliation Service.

Mirrors IBKR's Orders tab: refreshes ``ibkr_orders`` (broker mirror)
against live ``get_open_orders`` (broker truth) on a 30s cadence.

Does three things:
  1. Broker-mirror refresh — non-terminal mirror rows get their price
     fields overwritten from ``ib.get_open_orders()`` (operator edits at
     IBKR mobile, or events we missed during a reconnect window). Intent
     in ``keryx_orders`` is never touched here — intent flows
     unidirectionally Keryx→IBKR.
  2. Stuck-pending surfacing — modifies that never confirmed within
     ``PENDING_TIMEOUT_SECONDS`` page priority-2.
  3. ``ib.errorEvent`` subscription — order-scoped rejections clear
     pending, write to ``ibkr_errors``, and page priority-2.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Optional
from uuid import UUID

from brokers.ibkr.client import IBKRClient
from repositories.ibkr_errors import IbkrErrorRepository
from repositories.ibkr_orders import IbkrOrdersRepository
from repositories.keryx_orders import KeryxOrderRow, KeryxOrdersRepository
from repositories.trades import TradeRepository
from services.ibkr_events import IbkrEventClass, classify
from services.pushover_service import send_push
from utils.logger import log_error, log_info, log_warning
from utils.time import now_pt, to_pt

if TYPE_CHECKING:
    from ib_async import Contract


DEFAULT_POLL_SECONDS = 30
# Pending modifies normally confirm within 1-2s; this is the limbo threshold.
PENDING_TIMEOUT_SECONDS = 30
# A live LMT resting at IBKR this long without filling is almost certainly an
# entry the operator forgot — page once so they can cancel it.
STALE_PENDING_ORDER_SECONDS = 8 * 3600
# IBKR codes >=2000 are informational (farm status, heartbeats); <2000 are
# real errors/rejections worth logging and paging.
INFORMATIONAL_CODE_FLOOR = 2000


class IBKROrdersReconciliationService:
    """Reconcile ``keryx_orders`` intent against IBKR broker truth.

    Owns the IBKR ``errorEvent`` subscription — the client allows only one
    callback at a time and this service is the canonical consumer.
    """

    def __init__(
        self,
        ibkr_client: IBKRClient,
        keryx_orders_repo: KeryxOrdersRepository,
        ibkr_orders_repo: IbkrOrdersRepository,
        ibkr_errors_repo: IbkrErrorRepository,
        trade_repo: TradeRepository,
    ) -> None:
        self._ibkr = ibkr_client
        self._keryx_orders = keryx_orders_repo
        self._ibkr_orders = ibkr_orders_repo
        self._ibkr_errors = ibkr_errors_repo
        self._trade_repo = trade_repo
        self._stop_event = asyncio.Event()
        self._task: Optional[asyncio.Task[None]] = None
        # Dedup stuck-pending pushes across polls; pruned to active set each tick.
        self._stuck_pending_pushed: set[UUID] = set()
        # Same, for the >8h forgotten-LMT watchdog (one page per trade).
        self._stale_pending_pushed: set[UUID] = set()
        # Strong refs to in-flight errorEvent tasks. Without these, the
        # fire-and-forget create_task() result is only weakly held by the loop
        # and the task can be GC'd mid-execution (cpython docs warn).
        self._error_tasks: set[asyncio.Task[None]] = set()
        ibkr_client.set_error_event_callback(self._on_ib_error_event)

    def start(self, *, poll_seconds: int = DEFAULT_POLL_SECONDS) -> None:
        """Start the background poll loop. Idempotent."""
        if self._task and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(
            self._run_loop(poll_seconds), name="ibkr-orders-reconciliation-loop"
        )
        log_info(f"IBKROrdersReconciliationService started (poll={poll_seconds}s)")

    async def stop(self) -> None:
        self._stop_event.set()
        try:
            self._ibkr.set_error_event_callback(None)
        except Exception as e:  # noqa: BLE001 — shutdown must not raise
            log_error(f"IBKROrdersReconciliationService: detach callback failed: {e}")
        if not self._task:
            return
        try:
            await asyncio.wait_for(self._task, timeout=5)
        except asyncio.TimeoutError:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass

    async def _run_loop(self, poll_seconds: int) -> None:
        while not self._stop_event.is_set():
            try:
                await self.sync_once()
            except Exception as e:  # noqa: BLE001 — loop must not die
                log_error(f"IBKROrdersReconciliationService.sync_once failed: {e}")
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=poll_seconds)
            except asyncio.TimeoutError:
                pass

    async def sync_once(self) -> int:
        """Run one reconciliation pass; returns count of actions taken."""
        if not self._ibkr or not self._ibkr.is_connected():
            return 0

        actions = 0
        actions += await self._surface_stuck_pending()
        actions += await self._surface_stale_pending_orders()
        actions += await self._refresh_broker_mirror()
        return actions

    async def _refresh_broker_mirror(self) -> int:
        """Overwrite broker-mirror price fields with ``ib.get_open_orders()``.

        This is the safety net for the event-handler path: if an
        ``openOrder`` event was missed (operator edit via IBKR mobile
        during a reconnect window, network blip), the 30s poll catches it
        here. Intent in ``keryx_orders`` is never touched — it
        flows unidirectionally Keryx→IBKR; broker drift updates only the
        mirror.

        Returns the number of mirror rows updated. A no-op (broker price
        already equals the cached mirror price) still counts as 0.
        """
        candidates = await self._ibkr_orders.get_mirror_refresh_candidates()
        if not candidates:
            return 0

        broker_orders = await self._ibkr.get_open_orders()
        if not broker_orders:
            return 0
        broker_by_oid = {int(o["order_id"]): o for o in broker_orders}

        refreshed = 0
        for row in candidates:
            ibkr_oid = row.get("ibkr_order_id")
            if ibkr_oid is None:
                continue
            broker = broker_by_oid.get(int(ibkr_oid))
            if broker is None:
                continue
            broker_aux = broker.get("aux_price")
            broker_lmt = broker.get("limit_price")
            cached_aux = row.get("aux_price")
            cached_lmt = row.get("limit_price")
            cached_aux_f = float(cached_aux) if cached_aux is not None else None
            cached_lmt_f = float(cached_lmt) if cached_lmt is not None else None
            if cached_aux_f == broker_aux and cached_lmt_f == broker_lmt:
                continue
            try:
                updated = await self._ibkr_orders.refresh_broker_prices(
                    int(ibkr_oid),
                    aux_price=broker_aux,
                    limit_price=broker_lmt,
                )
            except Exception as e:  # noqa: BLE001 — per-row isolation
                log_error(
                    f"IBKROrdersReconciliation: mirror refresh failed for "
                    f"ibkr_order_id={ibkr_oid}: {e}"
                )
                continue
            if updated:
                log_warning(
                    f"IBKR mirror refreshed ibkr_order_id={ibkr_oid} "
                    f"aux ${cached_aux_f if cached_aux_f is not None else 'n/a'} → "
                    f"${broker_aux if broker_aux is not None else 'n/a'} "
                    f"lmt ${cached_lmt_f if cached_lmt_f is not None else 'n/a'} → "
                    f"${broker_lmt if broker_lmt is not None else 'n/a'}"
                )
                refreshed += 1
        return refreshed

    async def _surface_stuck_pending(self) -> int:
        """Page priority-2 for legs whose pending modify never confirmed.

        Dedup by leg_id; entries are pruned when the leg clears pending
        (confirm or errorEvent rejection).
        """
        stuck = await self._keryx_orders.get_pending_legs(max_age_seconds=PENDING_TIMEOUT_SECONDS)
        self._stuck_pending_pushed &= {
            leg["id"] for leg in stuck if isinstance(leg.get("id"), UUID)
        }

        pushed = 0
        for leg in stuck:
            leg_id = leg.get("id")
            if not isinstance(leg_id, UUID):
                continue
            if leg_id in self._stuck_pending_pushed:
                continue
            ibkr_oid = leg.get("ibkr_order_id")
            role = leg.get("order_role") or "?"
            since = leg.get("pending_since")
            try:
                await send_push(
                    title="⚠️ Keryx: order modify stuck",
                    message=(
                        f"Leg {str(leg_id)[:8]} ({role}) — modify in flight to IBKR has "
                        f"not confirmed in >{PENDING_TIMEOUT_SECONDS}s. "
                        f"ibkr_order_id={ibkr_oid}, pending_since={since}. "
                        f"Check TWS / IBKR Mobile and the ibkr_errors table."
                    ),
                    channel="trades",
                    priority=2,
                    retry=60,
                    expire=1800,
                    sound="siren",
                )
            except Exception as e:  # noqa: BLE001 — push must not break loop
                log_error(f"IBKROrdersReconciliation: stuck-pending push failed: {e}")
                continue
            self._stuck_pending_pushed.add(leg_id)
            pushed += 1
        return pushed

    async def _surface_stale_pending_orders(self) -> int:
        """Page priority-2 once for a live LMT that has rested at IBKR for
        >8h without filling — an entry the operator likely forgot.

        Scope is status='pending' with a bound entry order id (a real working
        LMT at IBKR). pending_approval is excluded upstream by the query — those
        have no broker order, so there is nothing resting to forget. Dedup by
        trade_id, pruned each poll to the still-stale set so a trade that fills
        or is cancelled drops out (and could re-page if it ever returns).
        """
        stale = await self._trade_repo.get_pending_trades_older_than(STALE_PENDING_ORDER_SECONDS)
        self._stale_pending_pushed &= {t["id"] for t in stale if isinstance(t.get("id"), UUID)}

        pushed = 0
        for trade in stale:
            trade_id = trade.get("id")
            entry_oid = trade.get("entry_ibkr_order_id")
            # No bound entry order → not actually resting at IBKR, nothing to forget.
            if not isinstance(trade_id, UUID) or entry_oid is None:
                continue
            if trade_id in self._stale_pending_pushed:
                continue
            ticker = trade.get("ticker") or "?"
            direction = trade.get("direction") or ""
            qty = trade.get("initial_quantity") or 0
            price = trade.get("entry_price")
            opened_at = trade.get("opened_at")
            price_str = f"${float(price):.2f}" if price is not None else "?"
            age_h = (now_pt() - to_pt(opened_at)).total_seconds() / 3600 if opened_at else 0.0
            opened_str = to_pt(opened_at).strftime("%b %-d %-I:%M%p PT") if opened_at else "?"
            try:
                await send_push(
                    title="⚠️ Keryx: forgotten pending LMT",
                    message=(
                        f"{direction} {qty}x {ticker} LMT @ {price_str} has rested at IBKR "
                        f"for {age_h:.0f}h (since {opened_str}) without filling. "
                        f"ibkr_order_id={entry_oid}, trade={str(trade_id)[:8]}. "
                        f"Cancel it if unintended."
                    ),
                    channel="trades",
                    priority=2,
                    retry=60,
                    expire=1800,
                    sound="siren",
                )
            except Exception as e:  # noqa: BLE001 — push must not break loop
                log_error(f"IBKROrdersReconciliation: stale-pending push failed: {e}")
                continue
            self._stale_pending_pushed.add(trade_id)
            pushed += 1
        return pushed

    def _on_ib_error_event(
        self,
        req_id: int,
        error_code: int,
        error_string: str,
        contract: Optional["Contract"] = None,
    ) -> None:
        """Dispatch errorEvent to async handler. ib_async fires on the
        asyncio loop, so create_task here is safe; track the task to keep
        a strong ref until it completes."""
        task = asyncio.create_task(
            self._process_error_event(req_id, error_code, error_string),
            name=f"ibkr-error-{error_code}",
        )
        self._error_tasks.add(task)
        task.add_done_callback(self._error_tasks.discard)

    async def _process_error_event(self, req_id: int, error_code: int, error_string: str) -> None:
        """Persist the error and react to order-scoped rejections.

        Informational codes (>=2000) and session-scoped events (req_id<=0)
        return early without DB work — IBKR farm-status heartbeats can
        burst at multiple/sec and shouldn't burn the DB pool.

        Real order-scoped rejections look up the bound leg, clear its
        pending state, append to ``ibkr_errors``, and fire priority-2.
        """
        is_session_scoped = req_id is None or int(req_id) <= 0
        if is_session_scoped or int(error_code) >= INFORMATIONAL_CODE_FLOOR:
            return

        keryx_leg_id: Optional[UUID] = None
        cleared_pending = False
        try:
            row = await self._keryx_orders.get_by_ibkr_order_id(int(req_id))
        except Exception as e:  # noqa: BLE001 — lookup failure must not lose the event
            log_error(f"errorEvent: leg lookup failed for reqId={req_id}: {e}")
            row = None
        if row is not None:
            candidate_id = row.get("id")
            if isinstance(candidate_id, UUID):
                keryx_leg_id = candidate_id
                if row.get("pending_since") is not None:
                    try:
                        cleared_pending = await self._keryx_orders.clear_pending(candidate_id)
                    except Exception as e:  # noqa: BLE001
                        log_error(f"errorEvent: clear_pending failed leg={candidate_id}: {e}")
                    self._stuck_pending_pushed.discard(candidate_id)
            await self._maybe_abandon_rejected_entry(row, int(error_code), error_string)

        try:
            await self._ibkr_errors.append(
                {
                    "ibkr_error_code": int(error_code),
                    "ibkr_error_message": error_string,
                    "ibkr_order_id": int(req_id),
                    "keryx_orders_id": keryx_leg_id,
                }
            )
        except Exception as e:  # noqa: BLE001 — log but continue to push path
            log_error(f"errorEvent: append to ibkr_errors failed: {e}")

        # Defer the push decision to the shared classifier so this path and
        # ibkr_events.record_ibkr_event stay in lockstep. classify() suppresses
        # the priority-2 push (push_priority is None) for benign lifecycle codes
        # (202 "Order Canceled" on every bracket-cascade/operator cancel), any
        # "Warning:" advisory (e.g. code 399), and the spurious 321 "Group name
        # cannot be null" that IB Gateway emits on its daily re-auth. The audit
        # row was already written above; only the phone alarm is suppressed.
        # (This path is pre-migration to record_ibkr_event; sharing classify()
        # is the interim fix that stops the two benign-filters from drifting —
        # the drift that re-paged 321 after 058e217d only patched the classifier.)
        if classify(int(error_code), error_string).push_priority is None:
            log_info(
                f"errorEvent (benign): code={error_code} reqId={req_id} "
                f"msg={error_string!r} — logged to ibkr_errors, push suppressed"
            )
            return

        leg_tag = f"leg={str(keryx_leg_id)[:8]} " if keryx_leg_id else ""
        cleared_tag = " (pending cleared)" if cleared_pending else ""
        try:
            await send_push(
                title=f"⚠️ IBKR rejected order {req_id}",
                message=(
                    f"Code {error_code}: {error_string}\n"
                    f"{leg_tag}orderId={req_id}{cleared_tag}\n\n"
                    f"Operator action: investigate in TWS; check ibkr_errors history."
                ),
                channel="trades",
                priority=2,
                retry=60,
                expire=1800,
                sound="siren",
            )
        except Exception as e:  # noqa: BLE001 — push failure must not lose the log row
            log_error(f"errorEvent: push send failed for reqId={req_id}: {e}")

    async def _maybe_abandon_rejected_entry(
        self, leg: KeryxOrderRow, error_code: int, error_string: str
    ) -> None:
        """Drop a rejected ENTRY bracket's quantity from its trade.

        When IBKR rejects a bracket's entry (an order-rejection code, e.g. 201
        insufficient margin), that contract never opened — but Keryx booked
        ``initial_quantity`` from brackets *placed*. Left alone it becomes a
        phantom long once the trade promotes to 'open' (incident a2ecf700).
        Decrement via the idempotent ``abandon_bracket_entry`` CAS; if that
        empties the trade (every entry died), cancel it rather than leaving a
        zero-quantity 'pending' shell.

        Idempotent and race-safe with the LMT first-fill-wins cancel path —
        both route through the same per-bracket marker.
        """
        if classify(error_code, error_string).event_class != IbkrEventClass.ORDER_REJECTION:
            return
        if leg.get("order_role") != "entry":
            return
        trade_id = leg.get("trade_id")
        bracket_id = leg.get("bracket_id")
        if not isinstance(trade_id, UUID) or not isinstance(bracket_id, UUID):
            return
        try:
            new_initial = await self._trade_repo.abandon_bracket_entry(trade_id, bracket_id)
        except Exception as e:  # noqa: BLE001 — must not lose the rejection log/push
            log_error(
                f"errorEvent: abandon_bracket_entry failed trade={trade_id} "
                f"bracket={bracket_id}: {e}"
            )
            return
        if new_initial is None:
            return
        log_info(
            f"Dropped rejected entry bracket {str(bracket_id)[:8]} from trade "
            f"{str(trade_id)[:8]} (code {error_code}); initial_quantity → {new_initial}"
        )
        if new_initial == 0:
            try:
                await self._trade_repo.cancel_trade(trade_id, status="cancelled")
            except Exception as e:  # noqa: BLE001
                log_error(f"errorEvent: cancel empty trade {trade_id} failed: {e}")
