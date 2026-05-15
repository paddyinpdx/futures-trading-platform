"""IBKR Orders Reconciliation Service.

Mirrors IBKR's Orders tab: joins ``trade_orders_keryx`` (Keryx intent)
against live ``get_open_orders`` (broker truth) on a 30s cadence.

Does three things:
  1. Drift correction — non-pending legs whose broker price disagrees
     get Keryx-side intent rewritten to broker truth.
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
from constants.ibkr import DRIFT_TOLERANCE
from domain.types import BrokerOpenOrderDict
from repositories.ibkr_errors import IbkrErrorRepository
from repositories.trade_orders_keryx import TradeOrderKeryxRepository
from services.pushover_service import send_push
from utils.logger import log_error, log_info, log_warning

if TYPE_CHECKING:
    from ib_async import Contract


DEFAULT_POLL_SECONDS = 30
# Pending modifies normally confirm within 1-2s; this is the limbo threshold.
PENDING_TIMEOUT_SECONDS = 30
# IBKR codes >=2000 are informational (farm status, heartbeats); <2000 are
# real errors/rejections worth logging and paging.
INFORMATIONAL_CODE_FLOOR = 2000
# Order-scoped codes that are NORMAL lifecycle events, not rejections.
# IBKR fires these on every bracket-cascade cancel, every operator cancel
# via TWS/UI, every session-end cleanup, every Keryx-issued close.
# They get persisted to ibkr_errors for audit but DO NOT page — they were
# generating priority-2 pushes for routine trade-close cleanups.
#   202: "Order Canceled - reason: ..."
BENIGN_ORDER_EVENT_CODES: frozenset[int] = frozenset({202})


class IBKROrdersReconciliationService:
    """Reconcile ``trade_orders_keryx`` intent against IBKR broker truth.

    Owns the IBKR ``errorEvent`` subscription — the client allows only one
    callback at a time and this service is the canonical consumer.
    """

    def __init__(
        self,
        ibkr_client: IBKRClient,
        keryx_orders_repo: TradeOrderKeryxRepository,
        ibkr_errors_repo: IbkrErrorRepository,
    ) -> None:
        self._ibkr = ibkr_client
        self._keryx_orders = keryx_orders_repo
        self._ibkr_errors = ibkr_errors_repo
        self._stop_event = asyncio.Event()
        self._task: Optional[asyncio.Task[None]] = None
        # Dedup stuck-pending pushes across polls; pruned to active set each tick.
        self._stuck_pending_pushed: set[UUID] = set()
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
        actions += await self._apply_drift_corrections()
        return actions

    async def _apply_drift_corrections(self) -> int:
        """Write IBKR broker prices back to Keryx-intent rows.

        Non-pending legs only — pending_since != NULL means a modify is in
        flight and Keryx-side intent is the authority until it confirms.
        """
        legs = await self._keryx_orders.get_drift_candidates()
        if not legs:
            return 0

        ibkr_orders = await self._ibkr.get_open_orders()
        if not ibkr_orders:
            return 0
        ibkr_by_oid: dict[int, BrokerOpenOrderDict] = {int(o["order_id"]): o for o in ibkr_orders}

        corrections = 0
        for leg in legs:
            ibkr_oid = leg.get("ibkr_order_id")
            if ibkr_oid is None:
                continue
            ibkr_order = ibkr_by_oid.get(int(ibkr_oid))
            if ibkr_order is None:
                continue
            broker_price = _broker_price_for_role(leg.get("order_role"), ibkr_order)
            if broker_price is None:
                continue
            intended_raw = leg.get("intended_price")
            if intended_raw is None:
                continue
            try:
                intended = float(intended_raw)
            except (TypeError, ValueError):
                continue
            if abs(broker_price - intended) <= DRIFT_TOLERANCE:
                continue
            leg_id = leg.get("id")
            if leg_id is None:
                continue
            try:
                await self._keryx_orders.update_intent(leg_id, intended_price=broker_price)
            except Exception as e:  # noqa: BLE001 — per-leg isolation
                log_error(f"IBKROrdersReconciliation: failed drift write leg={leg_id}: {e}")
                continue
            log_warning(
                f"IBKR drift corrected leg={str(leg_id)[:8]} "
                f"role={leg.get('order_role')} "
                f"intended ${intended:.2f} → ${broker_price:.2f} "
                f"(IBKR is source of truth)"
            )
            corrections += 1
        return corrections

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

        try:
            await self._ibkr_errors.append(
                {
                    "ibkr_error_code": int(error_code),
                    "ibkr_error_message": error_string,
                    "ibkr_order_id": int(req_id),
                    "trade_orders_keryx_id": keryx_leg_id,
                }
            )
        except Exception as e:  # noqa: BLE001 — log but continue to push path
            log_error(f"errorEvent: append to ibkr_errors failed: {e}")

        # Skip the priority-2 push for benign lifecycle codes (e.g., 202
        # "Order Canceled" fires on every bracket-cascade cancel after a SL
        # or TP fill, every operator cancel via TWS/UI, every session-end
        # cleanup — none of which are rejections) and for any message
        # IBKR explicitly prefixes with "Warning:" (e.g., code 399 advisory
        # notices about routing / venue / order-attribute adjustments). The
        # audit row was already written above; only the phone alarm is
        # suppressed.
        if int(error_code) in BENIGN_ORDER_EVENT_CODES or "Warning:" in error_string:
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
                priority=2,
                retry=60,
                expire=1800,
                sound="siren",
            )
        except Exception as e:  # noqa: BLE001 — push failure must not lose the log row
            log_error(f"errorEvent: push send failed for reqId={req_id}: {e}")


def _broker_price_for_role(
    order_role: Optional[str], ibkr_order: BrokerOpenOrderDict
) -> Optional[float]:
    """Live broker price for this leg's role.

    entry/take_profit → ``limit_price``; stop_loss → ``aux_price``;
    MKT entries/exits have no comparable price.
    """
    if not order_role:
        return None
    if order_role in ("entry", "take_profit"):
        price = ibkr_order.get("limit_price")
    elif order_role == "stop_loss":
        price = ibkr_order.get("aux_price")
    else:
        return None
    if price is None:
        return None
    try:
        return float(price)
    except (TypeError, ValueError):
        return None
