"""BracketController — owns the lifecycle of IBKR bracket orders.

Implements the state machine described in plans/bracket-redesign.md.

Bracket lifecycle stages, mapped to trades.bracket_state:
    pending          — trade row created, parent not yet placed at broker
    awaiting_entry   — parent live at broker, no children, position not yet opened
    placing_exits    — parent filled, exits being placed (transient, ~ms)
    open             — exits live, bracket fully active
    modifying        — cancel-and-replace in flight (transient, ~hundreds of ms)
    degraded         — emergency stop only, no TPs (operator intervention required)
    closing          — cancel-and-flatten in flight (transient)
    closed           — position flat, all orders terminal
    closed_emergency — closed from a degraded state
    cancelled        — parent never filled; trade cancelled before any position existed

Public API used by trade_service / routers / subscribers:
    submit_bracket(trade) — phase 1 of submit (places parent only)
    on_entry_fill(trade_id, fill_qty, fill_price) — phase 2 trigger from fill listener
    request_modify(trade_id, new_stop_price=None, new_tp_prices=None) — modify a leg
    request_close(trade) — initiate close (cancel + flatten)
    recover_on_startup() — scan transient states and reconcile against the broker
    is_halted() — kill switch query (used by trade_service before opening new trades)
    clear_halt() — operator ack
"""

from __future__ import annotations

import asyncio
from collections import deque
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Optional, cast
from uuid import UUID

import pytz

from domain.types import BracketTPSlot, OcaExitsResult, OrderStatusDict, TargetDict, TradeRow
from services.pushover_service import send_push
from utils.instruments import get_tick_size
from utils.logger import log_error, log_info, log_warning
from utils.transformers import safe_jsonb

if TYPE_CHECKING:
    from brokers.ibkr.client import IBKRClient
    from repositories.trades import TradeRepository
    from services.trading.trade_logger import TradeLogger


# State sets used at multiple call sites.
TRANSIENT_STATES = {"pending", "awaiting_entry", "placing_exits", "modifying"}
LIVE_BRACKET_STATES = {"open", "modifying"}
TERMINAL_STATES = {"closed", "closed_emergency", "cancelled"}
RECOVERY_SCAN_STATES = ["pending", "awaiting_entry", "placing_exits", "modifying", "degraded"]

# Tunables. See plans/bracket-redesign.md latency budget table.
CANCEL_TIMEOUT_MS = 1500
REPLACE_TIMEOUT_MS = 3000
MODIFY_TOTAL_TIMEOUT_MS = 5000
PLACING_EXITS_ALERT_MS = 2000
VERIFY_PROTECTIVE_TIMEOUT_MS = 1000
KILL_SWITCH_THRESHOLD = 3
KILL_SWITCH_WINDOW = timedelta(minutes=5)

# IBKR statuses that indicate an order is alive and working at the broker.
_ALIVE_STATUSES = ("Submitted", "PreSubmitted", "PendingSubmit", "ApiPending")


class _ModifyRequest:
    """A queued modify operation. Resolved when the worker completes it."""

    def __init__(
        self,
        new_stop_price: Optional[float],
        new_tp_prices: Optional[list[float]],
    ) -> None:
        self.new_stop_price = new_stop_price
        self.new_tp_prices = new_tp_prices
        self.done: asyncio.Event = asyncio.Event()
        self.success: bool = False
        self.error: Optional[str] = None


class BracketController:
    """State machine and lifecycle owner for IBKR brackets.

    One instance per trading account / IBKRClient. Concurrent modify
    requests for the same trade serialize through a per-trade queue.
    """

    def __init__(
        self,
        ibkr: IBKRClient,
        trade_repo: TradeRepository,
        trade_logger: TradeLogger,
    ) -> None:
        self._ibkr = ibkr
        self._trade_repo = trade_repo
        self._trade_logger = trade_logger

        self._modify_queues: dict[UUID, asyncio.Queue[_ModifyRequest]] = {}
        self._modify_workers: dict[UUID, asyncio.Task[None]] = {}

        self._failure_window: deque[datetime] = deque(maxlen=20)
        self._halted: bool = False
        self._halted_reason: Optional[str] = None

        self._recovery_task: Optional[asyncio.Task[None]] = None

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def is_halted(self) -> bool:
        return self._halted

    def halt_reason(self) -> Optional[str]:
        return self._halted_reason

    async def clear_halt(self) -> None:
        log_warning("BracketController: kill switch cleared by operator")
        self._halted = False
        self._halted_reason = None
        self._failure_window.clear()

    async def submit_bracket(
        self,
        trade: TradeRow,
        stop_price: float,
        entry_limit_price: Optional[float] = None,
    ) -> Optional[int]:
        """Phase 1 of bracket submit: place parent + attached guard stop atomically.

        IBKR holds the stop server-side until the parent fills, then activates
        it the same instant — no Keryx-side window where the position is naked.

        After the parent fills, the fill listener calls on_entry_fill which runs
        phase 2 (place_oca_exits) for the OCA stop+TPs. Once those land and
        verify protective, the guard stop is cancelled — the OCA stop is the
        protective leg from then on, preserving the existing scale-out semantics.

        Returns the entry orderId on success, None on failure.
        On failure, the trade's bracket_state is set to 'cancelled' and the
        kill-switch failure counter is incremented.
        """
        trade_id = trade["id"]
        ticker = trade["ticker"]
        direction = trade["direction"]
        quantity = trade.get("quantity", 0)
        if quantity <= 0:
            raise ValueError(f"submit_bracket: trade {trade_id} has invalid quantity {quantity}")
        if stop_price <= 0:
            raise ValueError(
                f"submit_bracket: trade {trade_id} requires positive stop_price (got {stop_price})"
            )

        entry_type = "limit" if entry_limit_price is not None else "market"

        # Trade rows default to bracket_state='closed' (migration 137 column
        # default) but the lifecycle actually starts at 'pending'. Accept either
        # as a valid starting point. Refuse to place a parent if state is
        # anything else — that means another flow already touched this trade.
        current_state = str(trade.get("bracket_state") or "")
        if current_state not in ("pending", "closed"):
            log_error(
                f"submit_bracket: trade {trade_id} bracket_state={current_state!r}, "
                f"refusing to place parent (expected pending or closed)"
            )
            await self._trade_logger.log_broker_error(
                trade_id,
                "submit_bracket",
                f"unexpected bracket_state={current_state}",
            )
            return None

        transitioned = await self._trade_repo.update_bracket_state(
            trade_id, "awaiting_entry", expected_state=current_state
        )
        if transitioned is None:
            log_error(
                f"submit_bracket: trade {trade_id} CAS to awaiting_entry failed "
                f"(expected {current_state!r}); refusing to place parent"
            )
            return None

        result = await self._ibkr.place_parent_order(
            ticker=ticker,
            direction=direction,
            quantity=quantity,
            entry_type=entry_type,
            stop_price=stop_price,
            entry_limit_price=entry_limit_price,
        )

        if not result["ok"] or result["entry_order_id"] is None:
            log_error(
                f"BracketController.submit_bracket: parent+stop placement failed for {trade_id} — "
                f"{result.get('error')}"
            )
            await self._trade_logger.log_broker_error(
                trade_id, "place_parent_order", str(result.get("error"))
            )
            await self._trade_repo.update_bracket_state(trade_id, "cancelled")
            await self._trade_repo.cancel_trade(trade_id, status="cancelled")
            self._record_failure(f"parent placement failed for {trade_id}")
            return None

        entry_oid = int(result["entry_order_id"])
        guard_stop_oid_raw = result.get("stop_order_id")
        guard_stop_oid = int(guard_stop_oid_raw) if guard_stop_oid_raw is not None else None

        # Persist both IDs immediately. The guard stop is the trade's protective
        # leg until phase-2 OCA exits land — stop_order_id must reflect it so the
        # reconciler and close-path see a live stop reference.
        await self._trade_repo.update_broker_order_ids(
            trade_id,
            entry_order_id=str(entry_oid),
            stop_order_id=str(guard_stop_oid) if guard_stop_oid is not None else None,
        )
        await self._trade_logger.log_broker_entry_order(
            trade_id,
            "BUY" if direction in ("long", "bullish") else "SELL",
            quantity,
            entry_oid,
            entry_limit_price,
        )
        if guard_stop_oid is not None:
            await self._trade_logger.log(
                trade_id,
                f"GUARD STOP ATTACHED: orderId={guard_stop_oid} @ ${stop_price:.2f} "
                f"(held until parent fills)",
            )
        return entry_oid

    async def on_entry_fill(self, trade_id: UUID, fill_qty: int, fill_price: float) -> None:
        """Called by the fill listener when an entry order fills.

        Triggers phase 2: marketability check, then place_oca_exits with
        the 3-tier defense (try → retry → emergency stop). The CAS guards
        against duplicate fills and out-of-order callbacks; if it fails we
        must surface that loudly because the position is now open at the
        broker but Keryx will not place exits — leaving a naked position.
        """
        transitioned = await self._trade_repo.activate_pending_to_open(trade_id)
        if transitioned is None:
            current = await self._trade_repo.get_trade_by_id(trade_id)
            actual = current.get("bracket_state") if current else "<missing>"
            log_error(
                f"on_entry_fill: trade {trade_id} CAS to placing_exits failed "
                f"(actual bracket_state={actual!r}); position may be naked"
            )
            await self._trade_logger.log_broker_error(
                trade_id,
                "on_entry_fill",
                f"CAS failed; bracket_state={actual}",
            )
            await send_push(
                title="Keryx: NAKED POSITION RISK",
                message=(
                    f"Trade {str(trade_id)[:8]} entry filled but exits not placed "
                    f"(bracket_state={actual}). Operator review required."
                ),
                priority=2,
                sound="siren",
            )
            self._record_failure(f"on_entry_fill CAS failed for {trade_id}")
            return

        await self._trade_logger.log(
            trade_id, f"ENTRY FILLED: {fill_qty} @ ${fill_price:.2f} — placing exits"
        )

        await self._place_exits_with_defense(transitioned, fill_qty, fill_price)

    async def request_modify(
        self,
        trade_id: UUID,
        new_stop_price: Optional[float] = None,
        new_tp_prices: Optional[list[float]] = None,
    ) -> bool:
        """Queue a modify operation. Returns True on success, False on failure.

        Modifications serialize per-trade via a queue + worker. Concurrent
        callers see their requests run one after another; this prevents
        interleaved cancel-and-replace flows from corrupting bracket state.
        """
        if new_stop_price is None and new_tp_prices is None:
            raise ValueError("request_modify: must provide new_stop_price or new_tp_prices")

        request = _ModifyRequest(new_stop_price, new_tp_prices)

        queue = self._modify_queues.setdefault(trade_id, asyncio.Queue())
        await queue.put(request)
        self._ensure_modify_worker(trade_id)

        try:
            await asyncio.wait_for(request.done.wait(), timeout=MODIFY_TOTAL_TIMEOUT_MS / 1000.0)
        except TimeoutError:
            log_error(
                f"BracketController.request_modify: timeout waiting for modify on trade {trade_id}"
            )
            return False

        if not request.success and request.error:
            log_warning(
                f"BracketController.request_modify: trade {trade_id} failed: {request.error}"
            )
        return request.success

    async def request_close(self, trade: TradeRow) -> bool:
        """Initiate close: cancel OCA group (one cancel cascades all legs) and
        send a market exit for the remaining position quantity.

        Returns True on success, False if cancel or market exit failed after
        retry. The position-direction guard protects against IBKR/Keryx
        position mismatches before any cancel.
        """
        trade_id = trade["id"]
        bracket_state = str(trade.get("bracket_state") or "open")

        # If parent never filled, just cancel the parent. No children exist.
        if bracket_state == "awaiting_entry":
            return await self._cancel_parent_only(trade)

        if bracket_state in TERMINAL_STATES:
            log_info(f"request_close: trade {trade_id} already in terminal state {bracket_state}")
            return True

        # Transition to closing; reject if already closing.
        transitioned = await self._trade_repo.update_bracket_state(
            trade_id, "closing", expected_state=bracket_state
        )
        if transitioned is None:
            log_warning(
                f"request_close: trade {trade_id} could not enter closing from {bracket_state}"
            )
            return False
        trade = transitioned

        cancelled = await self._cancel_oca_group(trade)
        if not cancelled:
            log_error(f"request_close: OCA cancel failed for trade {trade_id}")
            # Leave in closing state; reconciler will follow up.
            return False

        return await self._send_market_exit(trade)

    async def recover_on_startup(self) -> None:
        """Scan trades in transient bracket_states and reconcile against IBKR.

        Idempotent. Called from app lifespan after IBKR connects.
        """
        trades = await self._trade_repo.get_trades_by_bracket_state(RECOVERY_SCAN_STATES)
        if not trades:
            log_info("BracketController.recover_on_startup: no trades to reconcile")
            return

        log_info(
            f"BracketController.recover_on_startup: reconciling {len(trades)} trade(s) "
            f"in transient bracket_states"
        )
        for trade in trades:
            try:
                await self._reconcile_trade(trade)
            except Exception as e:  # noqa: BLE001 — recovery must not raise
                log_error(f"recover_on_startup: failed to reconcile trade {trade.get('id')}: {e}")

    # ------------------------------------------------------------------
    # Phase 2: place exits with 3-tier defense
    # ------------------------------------------------------------------

    async def _place_exits_with_defense(
        self,
        trade: TradeRow,
        fill_qty: int,
        fill_price: float,
    ) -> None:
        """Place OCA exits with marketability check + retry + emergency-stop fallback.

        Tier 1: try place_oca_exits.
        Tier 2: on failure, wait 1s and retry.
        Tier 3: on second failure, place emergency stop alone. State → degraded.
        Tier 4: emergency stop fails → kill switch trips. State stays placing_exits.

        On Tier 1/2 success, the guard stop placed alongside the parent at submit
        time is cancelled — the new OCA stop replaces it as the protective leg,
        keeping the OCA REDUCE_WITH_BLOCK cascade for scale-out semantics. The
        guard's only job was bridging the naked window; once the OCA stop verifies
        protective at IBKR, the guard is redundant.
        """
        trade_id = trade["id"]
        ticker = trade["ticker"]

        # Captured before _persist_exit_orderids overwrites stop_order_id with the OCA stop.
        guard_stop_oid_raw = trade.get("stop_order_id")
        guard_stop_oid = int(guard_stop_oid_raw) if guard_stop_oid_raw else None

        try:
            stop_price, tp_slots = self._build_exit_legs(trade, fill_qty, fill_price)
        except Exception as e:  # noqa: BLE001
            log_error(f"_place_exits_with_defense: failed to build exits for {trade_id}: {e}")
            await self._trade_logger.log_broker_error(trade_id, "build exits", str(e))
            await self._handle_exits_total_failure(
                trade, stop_price=None, guard_stop_oid=guard_stop_oid
            )
            return

        adjusted = await self._marketability_adjust(trade, stop_price, tp_slots)
        if adjusted is None:
            log_error(f"_place_exits_with_defense: marketability check failed for {trade_id}")
            await self._handle_exits_total_failure(
                trade, stop_price=stop_price, guard_stop_oid=guard_stop_oid
            )
            return
        stop_price, tp_slots = adjusted

        oca_group = f"kx_{str(trade_id)[:8]}"
        for attempt in (1, 2):
            result = await self._place_oca_with_verify(
                ticker=ticker,
                direction=trade["direction"],
                stop_price=stop_price,
                stop_quantity=fill_qty,
                tp_slots=tp_slots,
                oca_group=oca_group,
            )
            if result["ok"]:
                await self._persist_exit_orderids(trade, result, tp_slots)
                if guard_stop_oid is not None:
                    await self._cancel_guard_stop(trade_id, guard_stop_oid)
                await self._trade_repo.update_bracket_state(trade_id, "open")
                await self._trade_logger.log(trade_id, "BRACKET COMPLETED")
                return

            log_warning(
                f"_place_exits_with_defense attempt {attempt}: {result.get('error')} "
                f"for trade {trade_id}"
            )
            self._record_failure(f"OCA exits attempt {attempt} failed for {trade_id}")
            # Don't retry on verify_failed — same params can hit the same race.
            if result.get("error") == "verify_failed":
                break
            if attempt == 1:
                await asyncio.sleep(1.0)

        await self._handle_exits_total_failure(
            trade, stop_price=stop_price, guard_stop_oid=guard_stop_oid
        )

    async def _handle_exits_total_failure(
        self,
        trade: TradeRow,
        stop_price: Optional[float],
        guard_stop_oid: Optional[int] = None,
    ) -> None:
        """OCA TPs placement failed.

        The guard stop placed alongside the parent at submit time is still active
        — it's been the protective leg the whole time and remains so. We just
        need to transition to degraded so an operator knows TPs are missing.

        Defensive fallback: if no guard exists for some reason (shouldn't happen
        post-submit_bracket, but covered here for resilience), place an emergency
        stop. This preserves the never-naked invariant even if upstream wiring
        breaks.
        """
        trade_id = trade["id"]
        ticker = trade["ticker"]
        direction = trade["direction"]
        qty_val = trade.get("remaining_quantity") or trade.get("quantity")
        quantity = int(qty_val) if qty_val is not None else 0

        guard_alive = False
        if guard_stop_oid is not None:
            status = await self._ibkr.get_order_status(guard_stop_oid)
            guard_alive = bool(status and status.get("status") in _ALIVE_STATUSES)

        if guard_alive:
            await self._trade_repo.update_bracket_state(trade_id, "degraded")
            await self._trade_logger.log(
                trade_id,
                f"TPs MISSING — guard stop still active (orderId={guard_stop_oid})",
            )
            await send_push(
                title="CRITICAL: TPs missing — guard stop active",
                message=(
                    f"Trade {str(trade_id)[:8]} ({ticker}) — TPs missing, "
                    f"guard stop @ ${stop_price:.2f} active. Operator review required."
                ),
                priority=2,
                sound="siren",
            )
            return

        # Fallback: no guard alive — place an emergency stop the legacy way.
        if stop_price is None or quantity <= 0:
            await self._trip_kill_switch(
                f"OCA exits failed and no stop_price/quantity for emergency stop on {trade_id}"
            )
            return

        emergency_oid = await self._ibkr.place_emergency_stop(
            ticker=ticker,
            direction=direction,
            quantity=quantity,
            stop_price=stop_price,
        )
        if emergency_oid is None:
            await self._trip_kill_switch(f"emergency stop placement failed for {trade_id}")
            return

        await self._trade_repo.update_broker_order_ids(trade_id, stop_order_id=str(emergency_oid))
        await self._trade_repo.update_bracket_state(trade_id, "degraded")
        await self._trade_logger.log(
            trade_id,
            f"EMERGENCY STOP PLACED — TPs MISSING (orderId={emergency_oid} @ ${stop_price:.2f})",
        )
        await send_push(
            title="CRITICAL: TPs missing — emergency stop active",
            message=(
                f"Trade {str(trade_id)[:8]} ({ticker}) — TPs missing, "
                f"emergency stop @ ${stop_price:.2f} active. Operator review required."
            ),
            priority=2,
            sound="siren",
        )

    async def _cancel_guard_stop(self, trade_id: UUID, guard_stop_oid: int) -> None:
        """Cancel the guard stop after OCA exits have verified protective.

        Best-effort: a failed cancel leaves the guard alive at IBKR. With the
        OCA stop now also live (same price), the position is doubly protected.
        If both fire on the same price tick, IBKR rejects the second when the
        position is flat — safe, just noisy. Worth alerting so an operator
        cleans up the orphan.
        """
        try:
            cancelled = await self._ibkr.cancel_order(guard_stop_oid)
            if cancelled:
                await self._trade_logger.log(
                    trade_id, f"GUARD STOP CANCELLED (orderId={guard_stop_oid})"
                )
            else:
                log_warning(
                    f"_cancel_guard_stop: cancel returned False for guard {guard_stop_oid} "
                    f"on trade {trade_id} — guard may still be live alongside OCA stop"
                )
                await self._trade_logger.log(
                    trade_id,
                    f"GUARD STOP CANCEL FAILED: orderId={guard_stop_oid} (OCA stop also live)",
                )
        except Exception as e:  # noqa: BLE001
            log_warning(f"_cancel_guard_stop: exception for guard {guard_stop_oid}: {e}")

    async def _trip_kill_switch(self, reason: str) -> None:
        log_error(f"BracketController KILL SWITCH TRIPPED: {reason}")
        self._halted = True
        self._halted_reason = reason
        await send_push(
            title="CRITICAL: Bracket kill switch tripped",
            message=f"{reason}. New trades blocked.",
            priority=2,
            sound="siren",
        )

    def _record_failure(self, context: str) -> None:
        """Record a bracket-system failure. Trip kill switch if threshold exceeded."""
        now = datetime.now(pytz.UTC)
        self._failure_window.append(now)
        cutoff = now - KILL_SWITCH_WINDOW
        while self._failure_window and self._failure_window[0] < cutoff:
            self._failure_window.popleft()
        if len(self._failure_window) >= KILL_SWITCH_THRESHOLD and not self._halted:
            asyncio.create_task(  # noqa: RUF006 — fire and forget
                self._trip_kill_switch(
                    f"{len(self._failure_window)} bracket failures within "
                    f"{int(KILL_SWITCH_WINDOW.total_seconds() / 60)}min ({context})"
                )
            )

    # ------------------------------------------------------------------
    # Modify worker (per-trade serialization)
    # ------------------------------------------------------------------

    def _ensure_modify_worker(self, trade_id: UUID) -> None:
        existing = self._modify_workers.get(trade_id)
        if existing and not existing.done():
            return
        self._modify_workers[trade_id] = asyncio.create_task(self._modify_worker(trade_id))

    async def _modify_worker(self, trade_id: UUID) -> None:
        queue = self._modify_queues.get(trade_id)
        if queue is None:
            return
        try:
            while True:
                try:
                    request = await asyncio.wait_for(queue.get(), timeout=30.0)
                except TimeoutError:
                    return
                try:
                    success, err = await self._perform_modify(
                        trade_id, request.new_stop_price, request.new_tp_prices
                    )
                    request.success = success
                    request.error = err
                except Exception as e:  # noqa: BLE001
                    request.success = False
                    request.error = f"unhandled: {e}"
                    log_error(f"_modify_worker[{trade_id}]: unhandled error: {e}")
                finally:
                    request.done.set()
        finally:
            self._modify_queues.pop(trade_id, None)
            self._modify_workers.pop(trade_id, None)

    async def _perform_modify(
        self,
        trade_id: UUID,
        new_stop_price: Optional[float],
        new_tp_prices: Optional[list[float]],
    ) -> tuple[bool, Optional[str]]:
        """Cancel current OCA group and place a fresh one with new prices."""
        trade = await self._trade_repo.get_trade_by_id(trade_id)
        if trade is None:
            return False, "trade not found"

        bracket_state = str(trade.get("bracket_state") or "")
        if bracket_state not in ("open", "degraded"):
            return False, f"cannot modify in bracket_state={bracket_state}"

        transitioned = await self._trade_repo.update_bracket_state(
            trade_id, "modifying", expected_state=bracket_state
        )
        if transitioned is None:
            return False, "failed to enter modifying"
        trade = transitioned

        start = datetime.now(pytz.UTC)

        cancel_ok = await self._cancel_oca_group(trade)
        if not cancel_ok:
            await self._trade_repo.update_bracket_state(trade_id, "degraded")
            return False, "cancel failed"

        # Re-fetch in case the cancel updated DB state (e.g., reconciler).
        trade = await self._trade_repo.get_trade_by_id(trade_id) or trade

        # Build new exit legs from updated exit_settings.
        if new_stop_price is not None:
            # Preserve existing stop level/tvid — _perform_modify only changes
            # price. update_trade_stop_price strips level/tvid when called
            # without them, which would wipe the label the caller just wrote
            # and render the trade card stop as "Custom".
            exit_raw = safe_jsonb(trade.get("exit_settings"))
            sl = exit_raw.get("stop_loss") if isinstance(exit_raw, dict) else None
            existing_level = sl.get("level") if isinstance(sl, dict) else None
            existing_tvid = sl.get("tvid") if isinstance(sl, dict) else None
            await self._trade_repo.update_trade_stop_price(
                trade_id,
                new_stop_price,
                stop_level=existing_level,
                stop_tvid=existing_tvid,
            )
            trade = await self._trade_repo.get_trade_by_id(trade_id) or trade
        if new_tp_prices is not None:
            await self._update_tp_prices_in_settings(trade_id, new_tp_prices)
            trade = await self._trade_repo.get_trade_by_id(trade_id) or trade

        qty_val = trade.get("remaining_quantity") or trade.get("quantity") or 0
        remaining = int(qty_val)
        if remaining <= 0:
            await self._trade_repo.update_bracket_state(trade_id, "closed")
            return True, None

        # Use the entry price stored on the trade as the reference for any
        # placeholder/relative TPs; the modify path doesn't change entry.
        entry_price_val = trade.get("entry_price")
        entry_price = float(entry_price_val) if entry_price_val is not None else 0.0

        try:
            stop_price, tp_slots = self._build_exit_legs(trade, remaining, entry_price)
        except Exception as e:  # noqa: BLE001
            await self._trade_repo.update_bracket_state(trade_id, "degraded")
            return False, f"build exits failed: {e}"

        adjusted = await self._marketability_adjust(trade, stop_price, tp_slots)
        if adjusted is None:
            await self._trade_repo.update_bracket_state(trade_id, "degraded")
            return False, "marketability check failed during modify"
        stop_price, tp_slots = adjusted

        oca_group = f"kx_{str(trade_id)[:8]}_m{int(start.timestamp())}"
        result = await self._place_oca_with_verify(
            ticker=trade["ticker"],
            direction=trade["direction"],
            stop_price=stop_price,
            stop_quantity=remaining,
            tp_slots=tp_slots,
            oca_group=oca_group,
        )
        # Don't retry on verify_failed — same params can hit the same race.
        # Other broker errors (e.g., transient rejects) are worth a retry.
        if not result["ok"] and result.get("error") != "verify_failed":
            await asyncio.sleep(0.5)
            result = await self._place_oca_with_verify(
                ticker=trade["ticker"],
                direction=trade["direction"],
                stop_price=stop_price,
                stop_quantity=remaining,
                tp_slots=tp_slots,
                oca_group=oca_group,
            )
        if not result["ok"]:
            # Fallback: emergency stop alone.
            emergency_oid = await self._ibkr.place_emergency_stop(
                ticker=trade["ticker"],
                direction=trade["direction"],
                quantity=remaining,
                stop_price=stop_price,
            )
            if emergency_oid is not None:
                await self._trade_repo.update_broker_order_ids(
                    trade_id, stop_order_id=str(emergency_oid)
                )
            await self._trade_repo.update_bracket_state(trade_id, "degraded")
            self._record_failure(f"modify replace failed for {trade_id}")
            await send_push(
                title="CRITICAL: Modify failed — emergency stop only",
                message=(
                    f"Trade {str(trade_id)[:8]} — emergency stop only. Operator review required."
                ),
                priority=2,
                sound="siren",
            )
            return False, "replace failed"

        await self._persist_exit_orderids(trade, result, tp_slots)
        await self._trade_repo.update_bracket_state(trade_id, "open")

        elapsed_ms = int((datetime.now(pytz.UTC) - start).total_seconds() * 1000)
        await self._trade_logger.log(trade_id, f"BRACKET MODIFIED in {elapsed_ms}ms")
        if elapsed_ms > 1500:
            await send_push(
                title="Bracket modify slow",
                message=(
                    f"Modify on trade {str(trade_id)[:8]} took {elapsed_ms}ms "
                    f"(>1500ms). Investigate broker latency."
                ),
            )
        return True, None

    async def _update_tp_prices_in_settings(
        self, trade_id: UUID, new_tp_prices: list[float]
    ) -> None:
        """Update TP prices in exit_settings.targets, in order. Does not change
        TP quantities — those stay as configured."""
        trade = await self._trade_repo.get_trade_by_id(trade_id)
        if trade is None:
            return
        exit_raw = safe_jsonb(trade.get("exit_settings"))
        if exit_raw is None:
            return
        targets_list = cast(list[TargetDict], exit_raw.get("targets") or [])
        idx = 0
        for t in targets_list:
            if not isinstance(t, dict):
                continue
            if int(t.get("quantity", 0)) <= 0:
                continue
            if idx < len(new_tp_prices):
                t["level_price"] = new_tp_prices[idx]
                idx += 1
        await self._trade_repo.update_trade_targets(trade_id, targets_list)

    # ------------------------------------------------------------------
    # Close path
    # ------------------------------------------------------------------

    async def _cancel_parent_only(self, trade: TradeRow) -> bool:
        trade_id = trade["id"]
        entry_oid = trade.get("entry_order_id")
        if not entry_oid:
            await self._trade_repo.update_bracket_state(trade_id, "cancelled")
            return True
        cancelled = await self._ibkr.cancel_order(int(entry_oid))
        if cancelled:
            await self._trade_repo.update_bracket_state(trade_id, "cancelled")
            await self._trade_logger.log(trade_id, f"PARENT CANCELLED (orderId={entry_oid})")
            return True
        log_error(f"_cancel_parent_only: failed to cancel parent {entry_oid} for {trade_id}")
        return False

    async def cancel_protective_orders(self, trade: TradeRow) -> bool:
        """Cancel a trade's bracket / parent stop without placing a market exit.

        Used by the auto-close-on-flat path: when IBKR position is already flat
        (user manually closed via TWS / IBKR Mobile), there's no position left
        to flatten — only stale exits to clean up so the reconciler stops
        firing orphan_order alerts on them.

        Differs from request_close in that it does NOT send a market exit and
        does NOT transition bracket_state. Caller (TradeService.close_from_manual_fills)
        owns the state transition via _execute_close.
        """
        bracket_state = str(trade.get("bracket_state") or "open")
        if bracket_state == "awaiting_entry":
            return await self._cancel_parent_only(trade)
        if bracket_state in TERMINAL_STATES:
            return True
        return await self._cancel_oca_group(trade)

    async def _cancel_oca_group(self, trade: TradeRow) -> bool:
        """Cancel one OCA member; broker cascades to siblings.

        We cancel the stop order if present (any OCA member would do; stop is
        the most consistent reference). Returns True if all expected members
        reach Cancelled within the timeout.
        """
        trade_id = trade["id"]
        stop_oid = trade.get("stop_order_id")
        tp_oids = list((safe_jsonb(trade.get("tp_order_ids")) or {}).keys())

        if not stop_oid and not tp_oids:
            return True  # No bracket to cancel.

        target_oid = stop_oid or tp_oids[0]

        cancelled = await self._ibkr.cancel_order(int(target_oid))
        if not cancelled:
            return False

        # Wait for cascade-cancel to complete on all known legs.
        # We require an explicit terminal status from IBKR — `s is None` (no status
        # in the local cache) is NOT proof of cancellation. Treating it as such
        # caused the c624dcb8 incident on 2026-04-30: cascade declared success
        # 107ms after the cancel request while at least one leg was still alive
        # at IBKR, leaving stale order IDs and (compounded with the qty=0 placement
        # bug) a naked position.
        deadline = datetime.now(pytz.UTC) + timedelta(milliseconds=CANCEL_TIMEOUT_MS)
        watch_oids = [str(o) for o in (stop_oid, *tp_oids) if o]
        terminal = ("Cancelled", "ApiCancelled", "Filled", "Inactive")
        while datetime.now(pytz.UTC) < deadline:
            statuses = await asyncio.gather(
                *(self._ibkr.get_order_status(int(oid)) for oid in watch_oids)
            )
            if all(s is not None and s["status"] in terminal for s in statuses):
                await self._trade_logger.log(trade_id, "OCA GROUP CANCELLED")
                return True
            await asyncio.sleep(0.05)

        log_warning(f"_cancel_oca_group: timeout waiting for cascade on {trade_id}")
        return False

    async def _verify_bracket_protective(
        self,
        stop_oid: Optional[int],
        tp_oids: list[int],
        timeout_ms: int = VERIFY_PROTECTIVE_TIMEOUT_MS,
    ) -> bool:
        """Confirm a freshly-placed bracket has a working stop AND ≥1 working TP.

        A leg counts as protective when IBKR reports it in an alive status with
        remaining > 0. Catches the c624dcb8 failure mode (2026-04-30): place_oca_exits
        returned ok with order IDs, but two of three new legs settled at IBKR with
        qty=0 (most likely an OCA REDUCE_WITH_BLOCK race during placement). The
        original code logged "BRACKET MODIFIED" and put the trade back to `open`
        while the position was actually naked.
        """
        if not stop_oid or not tp_oids:
            return False

        terminal = ("Cancelled", "ApiCancelled", "Filled", "Inactive")

        def _is_protective(s: Optional[OrderStatusDict]) -> bool:
            return (
                s is not None
                and s.get("status") in _ALIVE_STATUSES
                and (s.get("remaining") or 0) > 0
            )

        deadline = datetime.now(pytz.UTC) + timedelta(milliseconds=timeout_ms)
        while datetime.now(pytz.UTC) < deadline:
            statuses = await asyncio.gather(
                self._ibkr.get_order_status(int(stop_oid)),
                *(self._ibkr.get_order_status(int(o)) for o in tp_oids),
            )
            stop_status, tp_statuses = statuses[0], statuses[1:]

            # Definitive failure: stop is already terminal at IBKR (the c624dcb8
            # qty=0 mode lands here). No point waiting out the timeout — escalate.
            if stop_status is not None and stop_status.get("status") in terminal:
                return False

            if _is_protective(stop_status) and any(_is_protective(s) for s in tp_statuses):
                return True

            await asyncio.sleep(0.05)

        return False

    async def _cancel_oids_silently(self, oids: list[int]) -> None:
        """Best-effort cancel a list of order IDs. Used to clean up a bracket that
        verified non-protective before falling through to the emergency-stop path."""
        for oid in oids:
            try:
                await self._ibkr.cancel_order(oid)
            except Exception as e:  # noqa: BLE001 — broker cancel failure is non-fatal
                log_warning(f"_cancel_oids_silently: cancel failed for {oid}: {e}")

    async def _place_oca_with_verify(
        self,
        *,
        ticker: str,
        direction: str,
        stop_price: float,
        stop_quantity: int,
        tp_slots: list[BracketTPSlot],
        oca_group: str,
    ) -> OcaExitsResult:
        """Place OCA exits and verify each leg is actually protective at IBKR.

        Returns the underlying `place_oca_exits` result on success. On verify
        failure cancels the placed (but neutered) orders and returns ok=False
        with error='verify_failed' so the caller falls through to the
        emergency-stop fallback. Callers should NOT retry on verify_failed —
        retrying with the same params can hit the same race.
        """
        result = await self._ibkr.place_oca_exits(
            ticker=ticker,
            direction=direction,
            stop_price=stop_price,
            stop_quantity=stop_quantity,
            tp_slots=tp_slots,
            oca_group=oca_group,
        )
        if not result["ok"]:
            return result

        new_stop_oid_raw = result.get("stop_order_id")
        new_stop_oid = int(new_stop_oid_raw) if new_stop_oid_raw is not None else None
        new_tp_oids = [int(o) for o in (result.get("tp_order_ids") or {}).keys()]

        if await self._verify_bracket_protective(new_stop_oid, new_tp_oids):
            return result

        log_error(
            f"_place_oca_with_verify: bracket placed but not protective at IBKR "
            f"(stop={new_stop_oid} qty={stop_quantity}, tps={new_tp_oids}). "
            f"Cancelling placed legs and returning verify_failed."
        )
        cleanup_oids = [new_stop_oid, *new_tp_oids] if new_stop_oid is not None else new_tp_oids
        await self._cancel_oids_silently(cleanup_oids)
        return {
            "ok": False,
            "stop_order_id": None,
            "tp_order_ids": {},
            "error": "verify_failed",
        }

    async def _send_market_exit(self, trade: TradeRow) -> bool:
        trade_id = trade["id"]
        ticker = trade["ticker"]
        direction = trade["direction"]
        qty_val = trade.get("remaining_quantity") or trade.get("quantity") or 0
        quantity = int(qty_val)
        if quantity <= 0:
            await self._trade_repo.update_bracket_state(trade_id, "closed")
            return True

        exit_action = "SELL" if direction in ("long", "bullish") else "BUY"
        exit_oid = await self._ibkr.place_market_order(ticker, exit_action, quantity)
        if exit_oid is None:
            await asyncio.sleep(1.0)
            exit_oid = await self._ibkr.place_market_order(ticker, exit_action, quantity)
        if exit_oid is None:
            log_error(f"_send_market_exit: market order failed twice for {trade_id}")
            await self._trade_logger.log_broker_error(trade_id, "market exit", "failed after retry")
            await send_push(
                title="CRITICAL: Market exit failed",
                message=(f"Trade {str(trade_id)[:8]} ({ticker}) — manual close required."),
                priority=2,
                sound="siren",
            )
            return False

        await self._trade_repo.append_exit_order_id(trade_id, str(exit_oid))
        await self._trade_logger.log_broker_exit_order(trade_id, exit_action, quantity, exit_oid)
        await self._trade_repo.update_bracket_state(trade_id, "closing")
        return True

    # ------------------------------------------------------------------
    # Recovery
    # ------------------------------------------------------------------

    async def _reconcile_trade(self, trade: TradeRow) -> None:
        trade_id = trade["id"]
        bracket_state = trade.get("bracket_state")
        log_info(f"_reconcile_trade: trade {trade_id} in bracket_state={bracket_state}")

        if bracket_state == "pending":
            # No broker orders ever placed; resubmit if Keryx still wants this trade.
            await self._trade_repo.update_bracket_state(trade_id, "cancelled")
            return

        if bracket_state == "awaiting_entry":
            entry_oid_raw = trade.get("entry_order_id")
            if not entry_oid_raw:
                await self._trade_repo.update_bracket_state(trade_id, "cancelled")
                return
            status = await self._ibkr.get_order_status(int(entry_oid_raw))
            if status is None:
                return  # Broker not reporting; reconciler will retry.
            if status["status"] == "Filled":
                await self.on_entry_fill(
                    trade_id, int(status["filled"]), float(status["avgFillPrice"])
                )
            elif status["status"] in ("Cancelled", "ApiCancelled", "Inactive"):
                await self._trade_repo.update_bracket_state(trade_id, "cancelled")

        elif bracket_state == "placing_exits":
            # Position exists; verify whether exits made it through.
            tp_oids = list((safe_jsonb(trade.get("tp_order_ids")) or {}).keys())
            stop_oid = trade.get("stop_order_id")

            stop_alive = False
            if stop_oid:
                s = await self._ibkr.get_order_status(int(stop_oid))
                stop_alive = s is not None and s["status"] in ("Submitted", "PreSubmitted")

            tps_alive = 0
            for oid in tp_oids:
                s = await self._ibkr.get_order_status(int(oid))
                if s is not None and s["status"] in ("Submitted", "PreSubmitted"):
                    tps_alive += 1

            if stop_alive and tps_alive >= 1:
                await self._trade_repo.update_bracket_state(trade_id, "open")
                return

            # Re-place exits from scratch.
            entry_price_val = trade.get("entry_price")
            qty_val = trade.get("remaining_quantity") or trade.get("quantity") or 0
            if entry_price_val is not None and int(qty_val) > 0:
                await self._place_exits_with_defense(trade, int(qty_val), float(entry_price_val))

        elif bracket_state == "modifying":
            # Cancel any survivors and rebuild.
            await self._cancel_oca_group(trade)
            qty_val = trade.get("remaining_quantity") or trade.get("quantity") or 0
            entry_price_val = trade.get("entry_price")
            if entry_price_val is not None and int(qty_val) > 0:
                await self._place_exits_with_defense(trade, int(qty_val), float(entry_price_val))

        elif bracket_state == "degraded":
            # Don't auto-recover; require operator action.
            log_warning(
                f"_reconcile_trade: trade {trade_id} in degraded state — operator action required"
            )

    # ------------------------------------------------------------------
    # Helpers: build exits, marketability, persistence
    # ------------------------------------------------------------------

    def _build_exit_legs(
        self,
        trade: TradeRow,
        position_qty: int,
        ref_price: float,
    ) -> tuple[float, list[BracketTPSlot]]:
        """Resolve stop price + TP slots from trade.exit_settings.

        Raises if stop or TPs are missing/invalid.
        """
        from services.trading._placeholder_tp import target_abs_price  # local to avoid cycle

        exit_raw = safe_jsonb(trade.get("exit_settings"))
        if exit_raw is None:
            raise ValueError("missing exit_settings")

        stop_loss = exit_raw.get("stop_loss") or {}
        if not isinstance(stop_loss, dict):
            raise ValueError("missing stop_loss")
        stop_price_val = stop_loss.get("price")
        if stop_price_val is None:
            raise ValueError("missing stop_loss.price")
        stop_price = float(stop_price_val)

        targets_list = cast(list[TargetDict], exit_raw.get("targets") or [])
        is_long = trade["direction"] in ("long", "bullish")

        tp_slots: list[BracketTPSlot] = []
        for i, t in enumerate(targets_list):
            if not isinstance(t, dict):
                continue
            qty = int(t.get("quantity", 0))
            if qty <= 0:
                continue
            tp_slots.append(
                BracketTPSlot(
                    price=target_abs_price(t, ref_price, is_long),
                    quantity=qty,
                    level=str(t.get("level", "")),
                    target_index=i,
                )
            )

        if not tp_slots:
            raise ValueError("no TP slots with qty>0")

        # Cap stop_quantity at position_qty so a fill scaling down the position
        # doesn't leave a stop oversized for what's left.
        total_tp_qty = sum(s["quantity"] for s in tp_slots)
        if total_tp_qty > position_qty:
            # Trim TP qtys to fit position_qty (rare; mostly happens during
            # modify-after-partial-close edge cases).
            remaining = position_qty
            new_slots: list[BracketTPSlot] = []
            for slot in tp_slots:
                take = min(slot["quantity"], remaining)
                if take <= 0:
                    break
                new_slots.append(
                    BracketTPSlot(
                        price=slot["price"],
                        quantity=take,
                        level=slot["level"],
                        target_index=slot["target_index"],
                    )
                )
                remaining -= take
            tp_slots = new_slots

        return stop_price, tp_slots

    async def _marketability_adjust(
        self,
        trade: TradeRow,
        stop_price: float,
        tp_slots: list[BracketTPSlot],
    ) -> Optional[tuple[float, list[BracketTPSlot]]]:
        """Verify exits are non-marketable. Adjust by 1 tick if violating.

        Returns the (possibly-adjusted) stop_price and tp_slots, or None if a
        violation can't be safely adjusted (e.g., adjustment would cross a
        sibling).
        """
        from utils.instruments import round_price_for_ticker

        ticker = trade["ticker"]
        is_long = trade["direction"] in ("long", "bullish")

        current_price = self._ibkr.get_price(ticker) if self._ibkr else None
        if current_price is None or current_price <= 0:
            # No current price — proceed anyway. The risk is the OCA-already-filled
            # race, which is documented but rare without a marketable price.
            log_warning(f"_marketability_adjust: no current price for {ticker}; skipping check")
            return stop_price, tp_slots

        tick = get_tick_size(ticker) or 0.25

        # For longs: TPs above market, stop below.
        # For shorts: TPs below market, stop above.
        if is_long:
            min_tp = current_price + tick
            max_stop = current_price - tick
            for slot in tp_slots:
                if slot["price"] <= current_price:
                    new_p = round_price_for_ticker(min_tp, ticker)
                    log_warning(
                        f"_marketability_adjust: long TP {slot['price']} ≤ market "
                        f"{current_price}, nudging to {new_p}"
                    )
                    slot["price"] = new_p
            if stop_price >= current_price:
                new_p = round_price_for_ticker(max_stop, ticker)
                log_warning(
                    f"_marketability_adjust: long stop {stop_price} ≥ market "
                    f"{current_price}, nudging to {new_p}"
                )
                stop_price = new_p
        else:
            max_tp = current_price - tick
            min_stop = current_price + tick
            for slot in tp_slots:
                if slot["price"] >= current_price:
                    new_p = round_price_for_ticker(max_tp, ticker)
                    log_warning(
                        f"_marketability_adjust: short TP {slot['price']} ≥ market "
                        f"{current_price}, nudging to {new_p}"
                    )
                    slot["price"] = new_p
            if stop_price <= current_price:
                new_p = round_price_for_ticker(min_stop, ticker)
                log_warning(
                    f"_marketability_adjust: short stop {stop_price} ≤ market "
                    f"{current_price}, nudging to {new_p}"
                )
                stop_price = new_p

        # Check that adjusted prices haven't crossed each other.
        for slot in tp_slots:
            if is_long and slot["price"] <= stop_price:
                return None
            if not is_long and slot["price"] >= stop_price:
                return None

        return stop_price, tp_slots

    async def _persist_exit_orderids(
        self,
        trade: TradeRow,
        result: OcaExitsResult,
        tp_slots: list[BracketTPSlot],
    ) -> None:
        """Persist stop_order_id and tp_order_ids; stamp order_id onto each TP target."""
        trade_id = trade["id"]
        stop_oid = result.get("stop_order_id")
        tp_order_ids = result.get("tp_order_ids") or {}

        if stop_oid is not None:
            await self._trade_repo.update_broker_order_ids(trade_id, stop_order_id=str(stop_oid))
        await self._trade_repo.update_tp_order_ids(trade_id, tp_order_ids)

        # Stamp order_id onto each TP target by matching target_index.
        exit_raw = safe_jsonb(trade.get("exit_settings"))
        if exit_raw is not None:
            targets_list = cast(list[TargetDict], exit_raw.get("targets") or [])
            for i, t in enumerate(targets_list):
                if not isinstance(t, dict):
                    continue
                for tp_oid_str, meta in tp_order_ids.items():
                    if not isinstance(meta, dict):
                        continue
                    target_index = meta.get("target_index", -1)
                    if isinstance(target_index, int) and target_index == i:
                        t["order_id"] = tp_oid_str
                        break
            await self._trade_repo.update_trade_targets(trade_id, targets_list)
