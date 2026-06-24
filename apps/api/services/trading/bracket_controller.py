"""BracketController — lifecycle owner for N-bracket-per-trade native IBKR brackets.

See diagrams/ibkr/ (bracket-open, bracket-edit-from-keryx, bracket-edit-from-ibkr
sequences) and plans/ibkr-architecture-status-2026-05-15.md for the canonical
description. Each Keryx trade with N TP slots is decomposed into N independent
IBKR native brackets (parent + SL + TP), each sized to its TP slot. IBKR's
bracket primitive auto-cancels the sibling on fill, so Keryx does no cleanup
on that path.

Per-bracket lifecycle is DERIVED from joining keryx_orders
(Keryx-side intent) with ibkr_orders (broker-side state). See
services.trading.bracket_state_derivation for the canonical mapping:

    pending          — no entry intent or entry order not yet at broker
    awaiting_entry   — entry order live at broker, not yet filled
    open             — entry filled; SL+TP active (or pending placement)
    modifying        — a leg has a pending modify in flight
    closing          — Keryx-issued exit order in flight
    closed           — all legs terminal (filled or cancelled)
    cancelled        — entry terminal-cancelled before any fill

Trade-level state lives in `trades.status` only — six values:
    pending_approval, pending, open, closing, closed, cancelled

Public API:
    submit_bracket(trade, stop_price, entry_limit_price=None) — places N native brackets
        AND records the Keryx-side intent in keryx_orders for every leg.
    on_entry_fill(trade_id, entry_order_id, fill_qty, fill_price) — bracket entry fill
    request_modify(trade_id, new_stop_price=None, new_tp_prices=None) — modify legs
    request_close(trade) — initiate close (cancel + flatten)
    cancel_protective_orders(trade) — cancel exits without flattening
    recover_on_startup() — scan transient states and reconcile against the broker
    is_halted() / halt_reason() / clear_halt() — kill switch
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections import deque
from collections.abc import Awaitable
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Optional, TypedDict, cast
from uuid import UUID

import pytz

from domain.types import (
    BracketRow,
    BracketTPSlot,
    ExitSettingsDict,
    NativeBracketResult,
    StopLossSettingsDict,
    TargetDict,
    TradeRow,
)
from events import TradeOpenedEvent, get_event_bus
from services.pushover_service import send_push
from utils.exceptions import PartialCloseMisalignedError
from services.trading.bracket_state_derivation import (
    BracketIntent,
    BracketStateValue,
    BrokerOrderState,
    derive_bracket_state,
)
from constants.ibkr import (
    DRIFT_TOLERANCE,
    MODIFY_SETTLE_DELAY_S,
    broker_price_for_role,
    entry_slippage_threshold_for_ticker,
)
from utils.logger import log_error, log_info, log_warning
from utils.transformers import safe_jsonb

if TYPE_CHECKING:
    from brokers.ibkr.client import IBKRClient
    from repositories.ibkr_executions import IbkrExecutionsRepository
    from repositories.ibkr_orders import IbkrOrdersRepository
    from repositories.keryx_orders import KeryxOrdersRepository
    from repositories.trades import TradeRepository
    from services.trading.trade_logger import TradeLogger


TRANSIENT_STATES = frozenset({"pending", "awaiting_entry", "modifying"})
LIVE_BRACKET_STATES = frozenset({"open", "modifying"})
TERMINAL_STATES = frozenset({"closed", "cancelled"})
# Brackets at or beyond 'open' — used by trade-level promotion logic. A
# trade aggregates to 'open' iff every bracket has at least passed entry.
AT_OR_PAST_OPEN_STATES = LIVE_BRACKET_STATES | {"closing", "closed"}
RECOVERY_SCAN_TRADE_STATUSES = ["pending", "closing"]
# Derived per-bracket states where IBKR's native bracket is the authoritative
# SL/TP trigger. Used by reconciliation, recovery, and order-drift logic to
# decide whether IBKR's view of a bracket is the source of truth.
IBKR_OWNED_BRACKET_STATES = frozenset({"open", "awaiting_entry", "modifying"})

# Strict superset of IBKR_OWNED_BRACKET_STATES used only by evaluate_trade's
# price-tick exit gates. "closing" is added because a market exit for the
# full remaining qty is in flight in _send_market_exit during that window;
# a concurrent partial_close_trade from a price-tick gate would race the
# market-exit fill and double-count remaining_quantity.
KERYX_PRICE_EXIT_BLOCKED_STATES = IBKR_OWNED_BRACKET_STATES | {"closing"}

CANCEL_TIMEOUT_MS = 1500
MODIFY_TOTAL_TIMEOUT_MS = 5000
KILL_SWITCH_THRESHOLD = 3
KILL_SWITCH_WINDOW = timedelta(minutes=5)


class PendingLeg(TypedDict):
    """A leg whose intent has just been marked pending and whose broker
    confirmation is awaited by ``_confirm_modify_against_broker``."""

    leg_id: UUID
    ibkr_order_id: int
    role: str
    target_price: float


# Option A first-fill-wins for LMT entries. Manual LMT trades with qty>=2
# decompose into N parents at qty=1; when the first fills, we cancel the
# remaining parents to lock in actual fill count. The delay gives co-fired
# Filled events (same-tick fills) time to advance their own bracket state
# to 'open' before we cancel; a DB fill-existence check inside
# _maybe_cancel_lmt_siblings closes the residual race deterministically.
# Bumped from 200ms after observing the race in a same-tick double-fill.
LMT_FIRST_FILL_CANCEL_DELAY_MS = 500

_ALIVE_STATUSES = ("Submitted", "PreSubmitted", "PendingSubmit", "ApiPending")
_TERMINAL_STATUSES = ("Cancelled", "ApiCancelled", "Filled", "Inactive")


async def _none_coro() -> None:
    """Awaitable resolving to None — gather-friendly placeholder for an
    absent leg in paired SL/TP status lookups."""
    return None


class _ModifyRequest:
    """A queued modify operation. Resolved when the worker completes it."""

    def __init__(
        self,
        new_stop_price: Optional[float],
        new_tp_prices: Optional[list[float]],
        stop_modify_reason: Optional[str] = None,
        log_label: Optional[str] = None,
    ) -> None:
        self.new_stop_price = new_stop_price
        self.new_tp_prices = new_tp_prices
        # Retags keryx_orders.exit_reason on the SL leg when set
        # (tighten_on_in_profit / tighten_on_tp / stale_trade_be). None
        # leaves the column unchanged (e.g. router "move stop to X" is just
        # a price change, not a reason change).
        self.stop_modify_reason = stop_modify_reason
        # Human phrase for the trade-log result line ("manual edit",
        # "tighter", "fill correction"). The result line is the single
        # honest record of what happened at the broker, emitted by
        # _perform_modify once confirmation is known.
        self.log_label = log_label
        self.done: asyncio.Event = asyncio.Event()
        self.success: bool = False
        self.error: Optional[str] = None


class BracketController:
    """State machine and lifecycle owner for native IBKR brackets.

    One instance per trading account / IBKRClient. Concurrent modify
    requests for the same trade serialize through a per-trade queue.
    """

    def __init__(
        self,
        ibkr: IBKRClient,
        trade_repo: TradeRepository,
        trade_logger: TradeLogger,
        exec_repo: "IbkrExecutionsRepository",
        keryx_orders_repo: "KeryxOrdersRepository",
        ibkr_orders_repo: "IbkrOrdersRepository",
    ) -> None:
        self._ibkr = ibkr
        self._trade_repo = trade_repo
        self._trade_logger = trade_logger
        self._exec_repo = exec_repo
        # Keryx-side intent mirror — every bracket leg gets one row here so
        # the reconciler can compare intent vs broker state without
        # silently rolling back operator edits.
        self._keryx_orders_repo = keryx_orders_repo
        # Broker mirror — fallback for cache misses in derive_state_for_bracket.
        self._ibkr_orders_repo = ibkr_orders_repo

        self._modify_queues: dict[UUID, asyncio.Queue[_ModifyRequest]] = {}
        self._modify_workers: dict[UUID, asyncio.Task[None]] = {}

        self._failure_window: deque[datetime] = deque(maxlen=20)
        self._halted: bool = False
        self._halted_reason: Optional[str] = None

    # ------------------------------------------------------------------
    # Per-bracket state derivation
    # ------------------------------------------------------------------

    async def derive_state_for_bracket(self, bracket: BracketRow) -> BracketStateValue:
        """Resolve the canonical per-bracket lifecycle state.

        Loads the bracket's keryx_orders legs + the corresponding broker
        rows (IBKRClient cache first, ibkr_orders DB mirror for cache
        misses — the post-reconnect shape where reqAllOpenOrders only
        re-adds ALIVE orders, leaving Filled entries invisible to
        get_order_status), then calls bracket_state_derivation.derive_bracket_state.

        Returns 'pending' when no intent rows have been written yet.
        """
        intents = cast(
            list[BracketIntent],
            await self._keryx_orders_repo.get_for_bracket(bracket["id"]),
        )
        if not intents:
            return "pending"

        broker_orders: dict[int, BrokerOrderState] = {}
        for intent in intents:
            oid = intent.get("ibkr_order_id")
            if oid is None:
                continue
            try:
                status = await self._ibkr.get_order_status(int(oid))
            except Exception:  # noqa: BLE001 - broker errors → treat as unknown
                continue
            if status is not None:
                broker_orders[int(oid)] = cast(BrokerOrderState, dict(status))

        # Cache wins when both sources have a row; mirror fills the gaps.
        missing = [
            int(oid)
            for intent in intents
            if (oid := intent.get("ibkr_order_id")) is not None and int(oid) not in broker_orders
        ]
        if missing:
            try:
                mirror = await self._ibkr_orders_repo.get_by_order_ids(missing)
            except Exception as e:  # noqa: BLE001 - DB blip → treat as unknown
                log_warning(
                    f"derive_state_for_bracket: ibkr_orders fallback failed for oids {missing}: {e}"
                )
                mirror = {}
            for oid, row in mirror.items():
                broker_orders[oid] = cast(
                    BrokerOrderState,
                    {
                        "ibkr_order_id": oid,
                        "status": row.get("status") or "",
                        "filled": float(row.get("filled_qty") or 0),
                        "remaining": float(row.get("remaining_qty") or 0),
                    },
                )

        return derive_bracket_state(bracket, intents, broker_orders)

    async def derive_state_for_trade(self, trade_id: UUID) -> dict[UUID, BracketStateValue]:
        """Resolve derived state for every bracket on a trade.

        Returns `{bracket_id: state}`. Used by request_close / _reconcile_trade
        and by the dashboard read path to surface derived state without
        baking it back into trades.bracket_state.
        """
        brackets = await self._trade_repo.get_brackets_for_trade(trade_id)
        result: dict[UUID, BracketStateValue] = {}
        for b in brackets:
            result[b["id"]] = await self.derive_state_for_bracket(b)
        return result

    # ------------------------------------------------------------------
    # Kill switch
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

    # ------------------------------------------------------------------
    # Submit: place N native brackets in parallel
    # ------------------------------------------------------------------

    async def submit_bracket(
        self,
        trade: TradeRow,
        stop_price: float,
        entry_limit_price: Optional[float] = None,
    ) -> Optional[int]:
        """Place N native brackets (parent + SL + TP per TP slot) in parallel.

        Returns the FIRST bracket's parent orderId on success (callers treat
        non-None as "placed OK"; the int value isn't semantically used). On
        any failure, all already-placed brackets are cancelled and None is
        returned.
        """
        trade_id = trade["id"]
        ticker = trade["ticker"]
        direction = trade["direction"]
        quantity = int(trade.get("initial_quantity", 0) or 0)
        if quantity <= 0:
            raise ValueError(f"submit_bracket: trade {trade_id} has invalid quantity {quantity}")
        if stop_price <= 0:
            raise ValueError(
                f"submit_bracket: trade {trade_id} requires positive stop_price (got {stop_price})"
            )

        parent_type = "limit" if entry_limit_price is not None else "market"
        # ref_price is what target_abs_price() adds the per-target `points`
        # offset to when a target has no resolved `level_price`. For LMT
        # entries it's the limit price. For MKT entries we MUST NOT default
        # to 0.0: a points-only target (e.g. fallback_pts=100, no
        # level_price) would resolve to an absolute price of $100 and submit
        # as an instantly-marketable TP. Use the trade's stored entry_price
        # (the alert price at trade creation) as the best pre-fill estimate.
        if entry_limit_price is not None:
            ref_price = float(entry_limit_price)
        else:
            ref_price = float(trade.get("entry_price") or 0.0)
            if ref_price <= 0:
                raise ValueError(
                    f"submit_bracket: MKT entry trade {trade_id} missing entry_price; "
                    "cannot resolve TP absolute prices"
                )

        try:
            tp_slots = self._build_tp_slots(trade, ref_price, quantity)
        except Exception as e:  # noqa: BLE001 — surface as failure, not crash
            log_error(f"submit_bracket: failed to build TP slots for {trade_id}: {e}")
            await self._trade_logger.log_broker_error(trade_id, "submit_bracket build", str(e))
            await self._trade_repo.cancel_trade(trade_id, status="cancelled")
            return None

        # Gate placement on trade-level status. Trades can land here from
        # 'pending' (normal path) or 'closed' (re-submit after a failure).
        # Anything else means another flow already touched this trade.
        current_status = str(trade.get("status") or "")
        if current_status not in ("pending", "closed"):
            log_error(
                f"submit_bracket: trade {trade_id} status={current_status!r}, "
                f"refusing to place (expected pending or closed)"
            )
            await self._trade_logger.log_broker_error(
                trade_id, "submit_bracket", f"unexpected status={current_status}"
            )
            # status='open' here implies the row was created at 'open' but
            # the broker call never happened — a phantom. Cancel so it
            # doesn't surface as an open trade with no IBKR orders behind
            # it. Other unexpected statuses ('closing', 'cancelled', etc.)
            # are left alone — those mean a concurrent flow legitimately
            # touched the trade and overriding would race.
            if current_status == "open":
                await self._trade_repo.cancel_trade(trade_id, status="cancelled")
            return None

        # Persist bracket rows first so order-id columns have a home before the
        # placeOrder calls — if anything blows up between place and persist,
        # we have a per-bracket ledger to clean up against.
        slot_pairs = [(int(s["tp_rank"]), int(s["quantity"])) for s in tp_slots]
        bracket_rows = await self._trade_repo.create_brackets_for_trade(trade_id, slot_pairs)

        # Intent-first: write the Keryx-side intent rows with ibkr_order_id=NULL
        # BEFORE the broker call. If the broker call dies partway, the intent
        # ledger still shows what Keryx tried to place — the operator can see
        # "intended but never placed" rows during incident review without
        # needing IBKR's TWS logs.
        entry_type = "LMT" if entry_limit_price is not None else "MKT"
        intent_ids: list[tuple[Optional[UUID], Optional[UUID], Optional[UUID]]] = []
        for row, slot in zip(bracket_rows, tp_slots, strict=True):
            entry_leg_id = await self._keryx_orders_repo.insert_leg(
                {
                    "trade_id": trade_id,
                    "bracket_id": row["id"],
                    "order_role": "entry",
                    "order_type": entry_type,
                    "intended_price": (
                        float(entry_limit_price) if entry_limit_price is not None else None
                    ),
                    "intended_quantity": int(slot["quantity"]),
                    "tif": "GTC",
                    "ibkr_order_id": None,
                }
            )
            stop_leg_id = await self._keryx_orders_repo.insert_leg(
                {
                    "trade_id": trade_id,
                    "bracket_id": row["id"],
                    "order_role": "stop_loss",
                    "order_type": "STP",
                    "intended_price": float(stop_price),
                    "intended_quantity": int(slot["quantity"]),
                    "tif": "GTC",
                    "ibkr_order_id": None,
                    "exit_reason": "stop_loss",
                }
            )
            tp_leg_id = await self._keryx_orders_repo.insert_leg(
                {
                    "trade_id": trade_id,
                    "bracket_id": row["id"],
                    "order_role": "take_profit",
                    "order_type": "LMT",
                    "intended_price": float(slot["price"]),
                    "intended_quantity": int(slot["quantity"]),
                    "tif": "GTC",
                    "ibkr_order_id": None,
                    "exit_reason": f"tp:{slot['level']}",
                }
            )
            intent_ids.append((entry_leg_id, stop_leg_id, tp_leg_id))

        # Place all N brackets in parallel. Each call hits IBKR independently;
        # asyncio.gather lets the network round-trips overlap.
        placement_tasks = [
            self._ibkr.place_native_bracket(
                ticker=ticker,
                direction=direction,
                parent_type=parent_type,
                quantity=int(slot["quantity"]),
                sl_price=stop_price,
                tp_price=float(slot["price"]),
                parent_limit_price=entry_limit_price,
            )
            for slot in tp_slots
        ]
        results = await asyncio.gather(*placement_tasks, return_exceptions=False)

        # Inspect results. If any failed, cancel whichever succeeded — never
        # leave a Keryx trade with a partial bracket set live at IBKR. The
        # intent rows inserted above are left in place: their NULL ibkr_order_id
        # is the audit signal that the broker call never bound them.
        succeeded: list[
            tuple[
                BracketRow,
                NativeBracketResult,
                BracketTPSlot,
                tuple[Optional[UUID], Optional[UUID], Optional[UUID]],
            ]
        ] = []
        failed_errors: list[str] = []
        for row, result, slot, leg_ids in zip(
            bracket_rows, results, tp_slots, intent_ids, strict=True
        ):
            if result["ok"]:
                succeeded.append((row, result, slot, leg_ids))
            else:
                failed_errors.append(str(result.get("error")) or "<unknown>")

        if failed_errors:
            await self._cleanup_partial_placement([(r, res) for r, res, _, _ in succeeded])
            await self._trade_logger.log_broker_error(
                trade_id,
                "submit_bracket",
                f"{len(failed_errors)} of {len(bracket_rows)} brackets failed: "
                f"{'; '.join(failed_errors)}",
            )
            await self._trade_repo.cancel_trade(trade_id, status="cancelled")
            self._record_failure(f"native bracket placement failed for {trade_id}")
            return None

        # Bind broker-issued orderIds to the pre-inserted keryx_orders intent
        # rows — the single source of truth for leg ↔ orderId mapping.
        first_entry_oid: Optional[int] = None
        entry_oids_for_log: list[Optional[int]] = []
        for _row, result, _slot, (entry_leg_id, stop_leg_id, tp_leg_id) in succeeded:
            entry_oid = result["ibkr_entry_order_id"]
            stop_oid = result["ibkr_stop_order_id"]
            tp_oid = result["ibkr_tp_order_id"]
            if entry_leg_id is not None and entry_oid is not None:
                await self._keryx_orders_repo.bind_ibkr_order_id(entry_leg_id, int(entry_oid))
            if stop_leg_id is not None and stop_oid is not None:
                await self._keryx_orders_repo.bind_ibkr_order_id(stop_leg_id, int(stop_oid))
            if tp_leg_id is not None and tp_oid is not None:
                await self._keryx_orders_repo.bind_ibkr_order_id(tp_leg_id, int(tp_oid))
            entry_oids_for_log.append(int(entry_oid) if entry_oid is not None else None)
            if first_entry_oid is None and entry_oid is not None:
                first_entry_oid = int(entry_oid)

        await self._trade_logger.log(
            trade_id,
            f"NATIVE BRACKETS PLACED: {len(succeeded)} brackets (entries={entry_oids_for_log})",
        )
        return first_entry_oid

    async def _cleanup_partial_placement(
        self,
        placed: list[tuple[BracketRow, NativeBracketResult]],
    ) -> None:
        """Cancel children, then parent, for each placed bracket.

        IBKR's native-bracket cascade-cancel does NOT reliably fire when an
        unfilled LIMIT parent is cancelled — SL stays in PreSubmitted /
        whyHeld='trigger' and TP stays Submitted as standalone orders.
        Children-first prevents a racing parent fill from activating orphan
        children mid-cleanup.
        """
        for _row, result in placed:
            children: list[Awaitable[None]] = []
            stop_oid = result.get("ibkr_stop_order_id")
            if stop_oid is not None:
                children.append(self._cancel_quietly(int(stop_oid), label="ibkr_stop_order_id"))
            tp_oid = result.get("ibkr_tp_order_id")
            if tp_oid is not None:
                children.append(self._cancel_quietly(int(tp_oid), label="ibkr_tp_order_id"))
            if children:
                await asyncio.gather(*children)
            entry_oid = result.get("ibkr_entry_order_id")
            if entry_oid is not None:
                await self._cancel_quietly(int(entry_oid), label="ibkr_entry_order_id")

    async def _cancel_quietly(self, order_id: int, *, label: str) -> None:
        """Best-effort cancel for cleanup paths — swallows exceptions with a warning."""
        try:
            await self._ibkr.cancel_order(int(order_id))
        except Exception as e:  # noqa: BLE001
            log_warning(f"_cleanup_partial_placement: cancel {label}={order_id} failed: {e}")

    # ------------------------------------------------------------------
    # Entry fill: per-bracket
    # ------------------------------------------------------------------

    async def on_entry_fill(
        self,
        trade_id: UUID,
        entry_order_id: int,
        fill_qty: int,
        fill_price: float,
    ) -> None:
        """Called when one bracket's parent fills.

        Native brackets activate the SL+TP children server-side at fill — no
        Keryx-side phase 2 placement required. Per-bracket lifecycle is
        derived from keryx_orders + ibkr_orders (the entry leg
        showing Filled at the broker IS the awaiting_entry → open
        transition; nothing to write).

        Trade-level promotion (status pending → open) happens when the
        first bracket entry fills.
        """
        bracket = await self._trade_repo.find_bracket_by_order_id(int(entry_order_id))
        if bracket is None or bracket.get("trade_id") != trade_id:
            log_error(
                f"on_entry_fill: bracket lookup failed for trade={trade_id} "
                f"entry_order_id={entry_order_id}"
            )
            await self._trade_logger.log_broker_error(
                trade_id, "on_entry_fill", f"no bracket for orderId={entry_order_id}"
            )
            return

        await self._trade_logger.log(
            trade_id,
            f"BRACKET ENTRY FILLED: tp_rank={bracket.get('tp_rank')} "
            f"qty={fill_qty} @ ${fill_price:.2f} (orderId={entry_order_id})",
        )

        entry_legs = await self._keryx_orders_repo.get_for_trade(trade_id)
        is_lmt = any(
            intent.get("order_role") == "entry" and intent.get("order_type") == "LMT"
            for intent in entry_legs
        )

        await self._maybe_cancel_lmt_siblings(
            trade_id, this_bracket_id=bracket["id"], is_lmt=is_lmt
        )
        await self._maybe_promote_trade_to_open(
            trade_id, fill_price=fill_price, is_lmt_entry=is_lmt
        )

    async def _drop_bracket_quantity(self, trade_id: UUID, bracket: BracketRow) -> Optional[int]:
        """Idempotently remove a dead-unfilled bracket's quantity from the trade.

        Routes both the LMT first-fill-wins cancel and the rejected-entry
        (terminal-unfilled) case through the same per-bracket CAS marker
        (`abandon_bracket_entry`), so they can never double-decrement. Returns
        the trade's new initial_quantity on the winning call, else None.
        """
        bracket_id = bracket.get("id")
        if not isinstance(bracket_id, UUID):
            return None
        new_initial = await self._trade_repo.abandon_bracket_entry(trade_id, bracket_id)
        if new_initial is not None:
            await self._trade_logger.log(
                trade_id,
                f"BRACKET ENTRY ABANDONED: tp_rank={bracket.get('tp_rank')} "
                f"qty={bracket.get('quantity')} dropped; initial_quantity → {new_initial}",
            )
        return new_initial

    async def _maybe_cancel_lmt_siblings(
        self, trade_id: UUID, *, this_bracket_id: UUID, is_lmt: bool
    ) -> None:
        """Option A first-fill-wins for LMT entries: cancel sibling parents
        that haven't filled yet.

        For MKT-entry trades this is a no-op — parents fill at submission time
        and there are no "still pending" siblings to cancel. For LMT trades,
        we wait briefly so co-fired Filled events advance their own bracket
        state to 'open' before we decide; only siblings still at
        'awaiting_entry' get cancelled.
        """
        if not is_lmt:
            return  # MKT entry — Option A doesn't apply.

        await asyncio.sleep(LMT_FIRST_FILL_CANCEL_DELAY_MS / 1000.0)

        siblings = await self._trade_repo.get_brackets_for_trade(trade_id)
        for sib in siblings:
            if sib["id"] == this_bracket_id:
                continue
            sib_state = await self.derive_state_for_bracket(sib)
            if sib_state != "awaiting_entry":
                continue
            entry_oid = sib.get("ibkr_entry_order_id")
            if not entry_oid:
                continue
            # Race-proof check: the derived-state filter above races the
            # broker-side fill event landing. If a fill for this sibling
            # already landed in the ledger, on_entry_fill is in flight;
            # don't cancel.
            try:
                sibling_filled = await self._exec_repo.has_fill_for_order_id(int(entry_oid))
            except Exception as e:  # noqa: BLE001 — fail closed: skip cancel rather than risk a false-cancel
                log_warning(
                    f"LMT first-fill: fill-existence check failed for {entry_oid} on trade "
                    f"{trade_id}: {e}. Skipping cancel to avoid race."
                )
                continue
            if sibling_filled:
                continue
            try:
                ok = await self._ibkr.cancel_order(int(entry_oid))
            except Exception as e:  # noqa: BLE001 — best-effort; reconciler will catch leftovers
                log_warning(
                    f"LMT first-fill: cancel sibling parent {entry_oid} on trade "
                    f"{trade_id} raised: {e}"
                )
                continue
            if not ok:
                continue
            await self._trade_logger.log(
                trade_id,
                f"LMT FIRST-FILL: cancelled sibling parent oid={entry_oid} "
                f"tp_rank={sib.get('tp_rank')} (parent never filled)",
            )
            await self._drop_bracket_quantity(trade_id, sib)

    async def _maybe_promote_trade_to_open(
        self,
        trade_id: UUID,
        *,
        fill_price: Optional[float] = None,
        is_lmt_entry: bool = False,
    ) -> None:
        """Move trade.status from 'pending' to 'open' once entry has filled.

        Looks at the derived state of every bracket: at least one must be
        alive (open / closing / closed) and the rest must be alive-or-cancelled.
        The CAS inside `activate_pending_to_open` is authoritative for the
        trade-level flip itself.

        When the CAS flips the row for an LMT-entry trade, publish
        TradeOpenedEvent so the frontend updates the trade card and TTS
        announces — without this, manual pending trades never trigger
        the open-event chain until the operator refreshes. MKT-entry
        trades already publish eagerly at trade creation and are skipped
        here to avoid a duplicate broadcast.

        `fill_price` is the IBKR-reported price for the bracket entry that
        triggered this call. The event payload carries it as the entry_price
        so downstream consumers (FE, TTS, push) reflect the broker fill, not
        the operator-typed limit on the trade row.
        """
        brackets = await self._trade_repo.get_brackets_for_trade(trade_id)
        if not brackets:
            return
        states: list[BracketStateValue] = [await self.derive_state_for_bracket(b) for b in brackets]
        # A bracket whose entry went terminal-unfilled (IBKR rejected the parent,
        # e.g. code 201 margin) contributes zero contracts — drop its quantity
        # before promoting so the trade opens at the count that actually filled,
        # not the count placed (the a2ecf700 phantom-long fix). Idempotent CAS,
        # so this is a no-op if the rejection handler already dropped it.
        for bracket, state in zip(brackets, states, strict=True):
            if state == "cancelled":
                await self._drop_bracket_quantity(trade_id, bracket)
        any_live = any(s in AT_OR_PAST_OPEN_STATES for s in states)
        all_settled = all(s in AT_OR_PAST_OPEN_STATES or s == "cancelled" for s in states)
        if not (any_live and all_settled):
            return
        promoted = await self._trade_repo.activate_pending_to_open(trade_id)
        if promoted is None:
            return
        # Reconcile DB entry_price + dependent fields to broker fill before
        # publishing the open event, so the trade card / TTS see truth
        # immediately (B8b — no stale window between fill and the
        # check_live_orders poll backstop).
        if fill_price is not None:
            await self.reconcile_entry_fill(trade_id, fill_price)
        if not is_lmt_entry:
            return
        # Refetch so the event payload reflects the reconciled entry_price
        # (and any cascaded stop / target updates).
        refreshed = await self._trade_repo.get_trade_by_id(trade_id) or promoted
        await get_event_bus().publish(
            "TradeOpenedEvent",
            TradeOpenedEvent(
                trade=cast(TradeRow, dict(refreshed)),
                timestamp=datetime.now(pytz.UTC),
            ),
        )

    async def reconcile_entry_fill(self, trade_id: UUID, fill_price: float) -> None:
        """Reconcile DB entry_price to the actual broker fill, rebuilding
        dependent fields.

        Called from on_entry_fill post-promote (immediate, at fill time)
        and from check_live_orders' poll as a safety-net backstop. Idempotent
        when the new fill price already matches the stored entry_price.

        Updates:
          - keryx_trades.entry_price
          - exit_settings.stop_loss.price (shifted by the same delta — preserves
            tighter / time_based / atr_scale blocks B7 populated)
          - exit_settings.targets[*].points (recalculated from absolute level_price)
          - SL order at IBKR (request_modify)
          - Drops targets whose distance fell below min_level_distance_points;
            redistributes contract count across remaining KL TP targets

        Fires Pushover when |delta| exceeds the per-instrument slippage
        threshold (still auto-corrects — the fill already happened).
        """
        trade = await self._trade_repo.get_trade_by_id(trade_id)
        if not trade or trade.get("status") != "open":
            return

        old_price = float(trade["entry_price"])
        new_price = round(fill_price, 2)
        if new_price == old_price:
            return

        delta = new_price - old_price
        ticker = str(trade.get("ticker") or "")
        threshold = entry_slippage_threshold_for_ticker(ticker)

        if abs(delta) > threshold:
            try:
                await send_push(
                    title="Excessive entry slippage",
                    message=(
                        f"Trade {str(trade_id)[:8]}: typed entry ${old_price:.2f} → "
                        f"filled @ ${new_price:.2f} ({delta:+.2f} pts; threshold "
                        f"{threshold:.0f}). Stop and targets auto-shifted; review."
                    ),
                    channel="trades",
                    priority=1,
                )
            except Exception as e:  # noqa: BLE001 — push failure must not block correction
                log_error(f"reconcile_entry_fill: pushover failed for {trade_id}: {e}")
            await self._trade_logger.log(
                trade_id,
                f"ENTRY SLIPPAGE EXCESSIVE: {delta:+.2f} pts "
                f"(threshold {threshold:.0f} pts) — auto-corrected, see push alert",
            )

        log_info(
            f"reconcile_entry_fill: trade {str(trade_id)[:8]} fill ${new_price:.2f} "
            f"differs from entry ${old_price:.2f} — correcting DB"
        )
        updated_trade = await self._trade_repo.update_entry_price(trade_id, new_price)
        await self._trade_logger.log(
            trade_id,
            f"ENTRY CORRECTED: filled @ ${new_price:.2f} (expected ${old_price:.2f})",
        )
        if not updated_trade:
            return

        # Stop: shift by the same delta, preserving exit_settings.stop_loss
        # tighter / time_based / atr_scale blocks.
        exit_raw = updated_trade.get("exit_settings")
        if isinstance(exit_raw, str):
            exit_raw = json.loads(exit_raw)
        exit_settings: ExitSettingsDict | None = (
            cast(ExitSettingsDict, exit_raw) if isinstance(exit_raw, dict) else None
        )
        sl_dict: StopLossSettingsDict | None = (
            exit_settings.get("stop_loss") if exit_settings else None
        )
        current_stop = sl_dict.get("price") if sl_dict else None
        if current_stop is not None:
            new_stop = float(current_stop) + delta
            existing_level = sl_dict.get("level") if sl_dict else None
            await self._trade_repo.update_trade_stop_price(
                trade_id, new_stop, stop_level=existing_level
            )
            ok, _err = await self.request_modify(
                trade_id, new_stop_price=new_stop, log_label="fill correction"
            )
            if not ok:
                await self._trade_logger.log_broker_error(
                    trade_id,
                    "modify stop (fill correction)",
                    f"target=${new_stop:.2f}",
                )

        # Targets: recalc points from absolute level_price.
        if not exit_settings:
            return
        targets_list = exit_settings.get("targets")
        if not (isinstance(targets_list, list) and targets_list):
            return
        direction = trade["direction"]
        is_long = direction in ("long", "bullish")
        changed = False
        dropped: list[TargetDict] = []
        for t in targets_list:
            if not isinstance(t, dict):
                continue
            level_price = t.get("level_price")
            if level_price is not None:
                new_pts = (
                    (float(level_price) - new_price)
                    if is_long
                    else (new_price - float(level_price))
                )
                if new_pts > 0:
                    t["points"] = round(new_pts, 2)
                    changed = True
                elif t.get("level") != "remainder":
                    dropped.append(t)
                    changed = True
        for d in dropped:
            targets_list.remove(d)
        if not changed:
            return
        targets_list.sort(key=lambda x: float(x.get("points", 0)))
        await self._trade_repo.update_trade_targets(trade_id, targets_list)
        for d in dropped:
            await self._trade_logger.log(
                trade_id,
                f"TARGET DROPPED: {d.get('level')} @ {d.get('level_price')} "
                f"now {abs(float(d.get('level_price', 0)) - new_price):.1f} pts past entry",
            )

    # ------------------------------------------------------------------
    # Modify: parallel atomic SL / TP modifies
    # ------------------------------------------------------------------

    async def request_modify(
        self,
        trade_id: UUID,
        new_stop_price: Optional[float] = None,
        new_tp_prices: Optional[list[float]] = None,
        stop_modify_reason: Optional[str] = None,
        log_label: Optional[str] = None,
    ) -> tuple[bool, Optional[str]]:
        """Modify SL price (all brackets) and/or TP prices (per bracket).

        Modifications serialize per-trade via a queue + worker. Concurrent
        callers see their requests run one after another.

        Returns `(success, error)`. `success` means the modify was *submitted*
        to IBKR, NOT that IBKR applied it — the result line in the trade log
        (emitted by `_perform_modify` once it has re-read authoritative broker
        state) is the source of truth for whether the broker actually moved
        the order. `error` is the reason on failure (e.g. ``"no live brackets
        to modify"``, ``"cannot modify in trade status='closing'"``, ``"3 of 4
        modifies failed"``, ``"timeout waiting for IBKR modify (5000ms)"``).
        Callers map this to user-facing copy / HTTP status — never swallow it
        without logging or surfacing, or the cause of a silent rejection
        becomes invisible (see 2026-05-19 incident).

        `stop_modify_reason` retags `keryx_orders.exit_reason` on every SL
        leg of the trade to that string (e.g. `'tighten_on_in_profit'`,
        `'tighten_on_tp'`, `'stale_trade_be'`). None means "price-only modify"
        and leaves exit_reason unchanged — used by router-driven manual
        stop edits where the reason stays `'stop_loss'`.

        `log_label` is the human phrase ("manual edit", "tighter", "fill
        correction") for the broker-result trade-log line. Callers no longer
        log their own "broker adjusted" line — `_perform_modify` owns it, so
        the log can only ever claim what broker state actually confirms.
        """
        if new_stop_price is None and new_tp_prices is None:
            raise ValueError("request_modify: must provide new_stop_price or new_tp_prices")

        request = _ModifyRequest(new_stop_price, new_tp_prices, stop_modify_reason, log_label)
        queue = self._modify_queues.setdefault(trade_id, asyncio.Queue())
        await queue.put(request)
        self._ensure_modify_worker(trade_id)

        try:
            await asyncio.wait_for(request.done.wait(), timeout=MODIFY_TOTAL_TIMEOUT_MS / 1000.0)
        except TimeoutError:
            err = f"timeout waiting for IBKR modify ({MODIFY_TOTAL_TIMEOUT_MS}ms)"
            log_error(f"BracketController.request_modify: trade {trade_id}: {err}")
            return False, err

        if not request.success and request.error:
            log_warning(
                f"BracketController.request_modify: trade {trade_id} failed: {request.error}"
            )
        return request.success, request.error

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
                        trade_id,
                        request.new_stop_price,
                        request.new_tp_prices,
                        stop_modify_reason=request.stop_modify_reason,
                        log_label=request.log_label,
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
        *,
        stop_modify_reason: Optional[str] = None,
        log_label: Optional[str] = None,
    ) -> tuple[bool, Optional[str]]:
        """Modify each bracket's SL (and/or TP) atomically via IBKR's modify path.

        Live SL/TP prices live on keryx_orders intent rows (not
        trades.exit_settings JSONB). Each modify both (a) marks the leg's
        intent row as pending and updates intended_price, and (b) issues
        IBKR's modify call. The reconciler clears the pending flag when
        broker state matches the new intent.
        """
        trade = await self._trade_repo.get_trade_by_id(trade_id)
        if trade is None:
            return False, "trade not found"

        if str(trade.get("status") or "") != "open":
            return False, f"cannot modify in trade status={trade.get('status')!r}"

        brackets = await self._trade_repo.get_brackets_for_trade(trade_id)
        live_brackets: list[BracketRow] = []
        for b in brackets:
            state = await self.derive_state_for_bracket(b)
            if state in LIVE_BRACKET_STATES:
                live_brackets.append(b)
        if not live_brackets:
            return False, "no live brackets to modify"

        start = datetime.now(pytz.UTC)

        # Issue modifies in parallel. Each modify is independently atomic at IBKR.
        modify_tasks: list[asyncio.Future[bool]] = []
        descriptions: list[str] = []
        pending_legs: list[PendingLeg] = []
        for live_index, bracket in enumerate(live_brackets):
            stop_oid_raw = bracket.get("ibkr_stop_order_id")
            tp_oid_raw = bracket.get("ibkr_tp_order_id")
            tp_rank = int(bracket.get("tp_rank", 0))

            # Find the matching keryx_orders legs for this bracket.
            intents = await self._keryx_orders_repo.get_for_bracket(bracket["id"])
            sl_intent = next((i for i in intents if i.get("order_role") == "stop_loss"), None)
            tp_intent = next((i for i in intents if i.get("order_role") == "take_profit"), None)

            if new_stop_price is not None and stop_oid_raw is not None and sl_intent is not None:
                sl_id = sl_intent.get("id")
                if sl_id is not None:
                    await self._keryx_orders_repo.update_intent(
                        sl_id,
                        intended_price=float(new_stop_price),
                        exit_reason=stop_modify_reason,
                    )
                    await self._keryx_orders_repo.mark_pending(
                        sl_id,
                        pending_modification={
                            "submitted_price": float(new_stop_price),
                        },
                    )
                    pending_legs.append(
                        PendingLeg(
                            leg_id=sl_id,
                            ibkr_order_id=int(stop_oid_raw),
                            role="stop_loss",
                            target_price=float(new_stop_price),
                        )
                    )
                modify_tasks.append(
                    asyncio.ensure_future(
                        self._ibkr.modify_order(int(stop_oid_raw), new_aux_price=new_stop_price)
                    )
                )
                descriptions.append(f"SL[tp_rank={tp_rank}]@${new_stop_price:.2f}")

            # new_tp_prices is built real-first (caller pads to [real, placeholder]
            # sorted by points), so it aligns to LIVE brackets in tp_rank order —
            # NOT to absolute tp_rank slots. Indexing by absolute tp_rank-1 routed
            # an edit to a dead slot once a lower-rank bracket TP-closed (the only
            # live bracket, rank 2, would pull new_tp_prices[1] = the +1500
            # placeholder), so the surviving TP never moved (prod trade b8052806).
            # Index by position among live brackets instead.
            if (
                new_tp_prices is not None
                and tp_oid_raw is not None
                and tp_intent is not None
                and live_index < len(new_tp_prices)
            ):
                tp_price = new_tp_prices[live_index]
                tp_id = tp_intent.get("id")
                if tp_id is not None:
                    await self._keryx_orders_repo.update_intent(
                        tp_id, intended_price=float(tp_price)
                    )
                    await self._keryx_orders_repo.mark_pending(
                        tp_id,
                        pending_modification={
                            "submitted_price": float(tp_price),
                        },
                    )
                    pending_legs.append(
                        PendingLeg(
                            leg_id=tp_id,
                            ibkr_order_id=int(tp_oid_raw),
                            role="take_profit",
                            target_price=float(tp_price),
                        )
                    )
                modify_tasks.append(
                    asyncio.ensure_future(
                        self._ibkr.modify_order(int(tp_oid_raw), new_limit_price=tp_price)
                    )
                )
                descriptions.append(f"TP[tp_rank={tp_rank}]@${tp_price:.2f}")

        if not modify_tasks:
            return False, "no order IDs to modify on live brackets"

        results = await asyncio.gather(*modify_tasks, return_exceptions=False)
        all_ok = all(bool(r) for r in results)
        if not all_ok:
            failed_count = sum(1 for r in results if not r)
            self._record_failure(f"modify partial-failed for {trade_id}")
            await send_push(
                title="CRITICAL: Bracket modify partially failed",
                message=(
                    f"Trade {str(trade_id)[:8]} — {failed_count} of {len(results)} "
                    f"modifies failed. Brackets may have inconsistent SL/TP. "
                    f"Operator review required."
                ),
                channel="trades",
                priority=2,
                sound="siren",
            )
            return False, f"{failed_count} of {len(results)} modifies failed"

        confirmed = await self._confirm_modify_against_broker(pending_legs)

        elapsed_ms = int((datetime.now(pytz.UTC) - start).total_seconds() * 1000)
        label = f" [{log_label}]" if log_label else ""
        all_confirmed = bool(pending_legs) and all(
            leg["leg_id"] in confirmed for leg in pending_legs
        )
        # UNCONFIRMED ⇒ submitted but authoritative broker state doesn't (yet)
        # reflect the new price; the leg stays pending so the reconciler retries.
        # Never claim the broker moved an order it didn't (trade b45775ca).
        status = "CONFIRMED" if all_confirmed else "UNCONFIRMED"
        msg = f"BROKER MODIFY {status}{label} in {elapsed_ms}ms: {', '.join(descriptions)}"
        if not all_confirmed:
            msg += " — IBKR has not applied this; reconciler will retry"
        await self._trade_logger.log(trade_id, msg)
        return True, None

    async def _confirm_modify_against_broker(self, pending_legs: list[PendingLeg]) -> set[UUID]:
        """Poll IBKR for each just-modified order; clear pending_since iff
        broker price matches intent within DRIFT_TOLERANCE. Returns the set of
        leg_ids the broker confirmed — the caller logs an honest result line
        from it (confirmed vs awaiting-IBKR).

        IBKR does not always emit orderStatus on a status-unchanged
        modify, so without this synchronous confirmation a successful
        modify can leave the bracket stuck in 'modifying' until the next
        reconciler tick (~30s).

        Confirms against ``get_open_orders`` (authoritative — round-trips
        ``reqOpenOrdersAsync``), NOT ib_async's local order cache.
        ``modify_order`` has already mutated ib_async's cached Order to the
        requested price, so the cache always "matches" intent regardless of
        whether IBKR accepted the modify. Confirming against that local echo
        is a read-your-own-write that clears pending_since and stamps
        last_confirmed_at on a stop the broker silently dropped — exactly the
        false confirmation that left trade b45775ca (2026-06-01) with a stop
        52pts looser than the UI showed (same class as 884fc701).
        """
        confirmed: set[UUID] = set()
        if not pending_legs:
            return confirmed
        await asyncio.sleep(MODIFY_SETTLE_DELAY_S)

        try:
            broker_orders = await self._ibkr.get_open_orders()
        except Exception as e:  # noqa: BLE001 — broker poll must not break modify
            log_warning(f"_confirm_modify_against_broker: get_open_orders failed: {e}")
            return confirmed
        by_oid = {int(o["order_id"]): o for o in broker_orders if o.get("order_id") is not None}

        for leg in pending_legs:
            broker = by_oid.get(int(leg["ibkr_order_id"]))
            if broker is None:
                continue

            broker_price = broker_price_for_role(
                leg["role"], aux=broker.get("aux_price"), limit=broker.get("limit_price")
            )
            if broker_price is None:
                continue
            if abs(broker_price - leg["target_price"]) > DRIFT_TOLERANCE:
                # Broker still reports the old price (silent drop, or
                # bracket-child activation override). Leave pending set; the
                # next orderStatus event or the reconciler will resolve it.
                continue

            # Broker truth matches intent — confirmed, regardless of who clears
            # the pending flag. The async openOrder event path
            # (_maybe_clear_pending_on_confirmation) may have already cleared it
            # legitimately; confirm_pending_if_matches is then a no-op. Basing
            # the result on the price match (not on who cleared) avoids a
            # false UNCONFIRMED when the event path won the race.
            confirmed.add(leg["leg_id"])
            try:
                await self._keryx_orders_repo.confirm_pending_if_matches(
                    leg["leg_id"], broker_price, DRIFT_TOLERANCE
                )
            except Exception as e:  # noqa: BLE001 — DB failure must not break the call
                log_warning(
                    f"_confirm_modify_against_broker: confirm_pending_if_matches "
                    f"({leg['leg_id']}) failed: {e}"
                )
        return confirmed

    # ------------------------------------------------------------------
    # Close: shape (a) — combined market exit + explicit child cancels
    # ------------------------------------------------------------------

    async def request_close(self, trade: TradeRow, *, exit_reason: str) -> bool:
        """Close all live brackets: cancel SLs and TPs (await acks), then MKT exit.

        `exit_reason` labels the Path-3 close on the `order_role='exit'`
        keryx_orders row — read at fill time by the IBKR event handler so
        `trade_exits.exit_reason` reflects the close trigger
        (`eod_close`, `daily_loss_cb`, `operator_close`, etc.).

        Race shape this ordering closes: the prior shape ("cancel TPs → MKT
        → cancel SLs") let the MKT hit the matching engine while bracket
        SLs were still armed. When the MKT's selling pressure (or natural
        price drift) crossed the SL trigger before our cancel reached IBKR,
        the SL fired too. Net result: an over-fill in the close direction,
        leaving a naked opposing position. Reproduced 2026-05-26 by trade
        5cfce2cc (MKT submitted .290, SL filled .463 — 173ms race lost).

        Cancel-then-MKT here is provably race-free for the broker-vs-Keryx
        shape: we wait until the broker acknowledges each cancel as
        terminal before placing the MKT. ``_send_market_exit`` already
        re-fetches remaining_quantity AND checks IBKR positions, so if an
        SL/TP filled during the cancel-await window, we either skip the
        MKT (position drained naturally) or refuse to overshoot.
        """
        trade_id = trade["id"]
        trade_status = str(trade.get("status") or "")

        # Structural guard mirroring _cancel_broker_orders_for_trade's early-
        # zero short-circuit: if Keryx already shows zero remaining (every
        # bracket fill processed), there is nothing to flatten at IBKR.
        # Necessary because routers call request_close directly on pending-
        # cancel paths, bypassing the upstream check.
        remaining_raw = trade.get("remaining_quantity")
        remaining = int(remaining_raw) if remaining_raw is not None else 0
        if remaining <= 0:
            log_info(
                f"request_close: trade {trade_id} remaining={remaining} — "
                f"skipping market exit (position already flat in Keryx view)"
            )
            return True

        if trade_status in ("closed", "cancelled"):
            log_info(f"request_close: trade {trade_id} already terminal status={trade_status}")
            return True

        brackets = await self._trade_repo.get_brackets_for_trade(trade_id)
        # Resolve each bracket's derived state once for the rest of the flow.
        bracket_states: dict[UUID, BracketStateValue] = {}
        for b in brackets:
            bracket_states[b["id"]] = await self.derive_state_for_bracket(b)

        states = list(bracket_states.values())

        # Position already flat via native bracket cleanup: at least one bracket
        # filled-and-exited at IBKR and every bracket is now terminal
        # (closed/cancelled). This is NOT a pre-fill trade to cancel — the
        # round-trip executed at the broker, so cancelling it would falsely
        # terminate a real trade and hide it from the dashboard. Return True and
        # let the fill-side bookkeeping + finalize mark it 'closed'.
        # Repro: 2026-06-16 trade 3fe0c2c8 — both bracket stops filled the same
        # tick, a redundant Path-3 stop_loss reached request_close, saw no
        # 'open' bracket, and the pre-fill branch cancelled a fully executed
        # trade (remaining stuck at 1, only one of two SL exits booked).
        if any(s == "closed" for s in states) and all(s in ("closed", "cancelled") for s in states):
            log_info(
                f"request_close: trade {trade_id} all brackets terminal "
                f"(states={states}) — position flat via native bracket cleanup; "
                f"not cancelling (finalize will close it)"
            )
            return True

        # Pre-fill case: no bracket has reached 'open' yet. Cancel parents only.
        if trade_status == "pending" or not any(s == "open" for s in states):
            return await self._cancel_pending_brackets(trade, brackets, bracket_states)

        # Flip status to 'closing' via the repo CAS (open → closing).
        await self._trade_repo.set_closing(trade_id)
        trade = await self._trade_repo.get_trade_by_id(trade_id) or trade

        # Step 1: cancel all live bracket children (SLs AND TPs) and wait
        # for the broker to ack each cancel as terminal. 'modifying' is in
        # LIVE_BRACKET_STATES — a pending modify is still alive at IBKR.
        cancel_oids: list[int] = []
        for b in brackets:
            if bracket_states.get(b["id"]) not in LIVE_BRACKET_STATES:
                continue
            stop_oid = b.get("ibkr_stop_order_id")
            if stop_oid:
                cancel_oids.append(int(stop_oid))
            tp_oid = b.get("ibkr_tp_order_id")
            if tp_oid:
                cancel_oids.append(int(tp_oid))

        for oid in cancel_oids:
            try:
                await self._ibkr.cancel_order(oid)
            except Exception as e:  # noqa: BLE001 — best effort
                log_warning(f"request_close: cancel {oid} failed: {e}")

        await self._await_orders_terminal(cancel_oids, timeout_ms=CANCEL_TIMEOUT_MS)

        # Step 2: send a single combined market exit for the remaining position.
        # By this point bracket children are terminal (Cancelled or Filled);
        # _send_market_exit re-fetches quantity and checks IBKR positions, so
        # an SL/TP that filled during the cancel-await drains naturally.
        if not await self._send_market_exit(trade, exit_reason=exit_reason):
            return False

        return True

    async def _await_orders_terminal(
        self,
        order_ids: list[int],
        *,
        timeout_ms: int,
        poll_interval_s: float = 0.05,
    ) -> None:
        """Block until every order reaches a terminal broker status or timeout.

        Terminal = Filled (sibling fired naturally during the window) or
        any cancel state. A still-alive order at deadline is logged but
        not raised — the caller (request_close) then sends a MKT exit
        whose own preconditions (re-fetch quantity, IBKR position guard
        in ``_send_market_exit``) handle the residual race.
        """
        if not order_ids:
            return
        terminal = {"Filled", "Cancelled", "ApiCancelled", "Inactive"}
        deadline = asyncio.get_event_loop().time() + (timeout_ms / 1000.0)
        pending = set(order_ids)
        while pending and asyncio.get_event_loop().time() < deadline:
            for oid in list(pending):
                try:
                    status = await self._ibkr.get_order_status(oid)
                except Exception:  # noqa: BLE001 — transient query error: retry
                    continue
                if status and status.get("status") in terminal:
                    pending.discard(oid)
            if pending:
                await asyncio.sleep(poll_interval_s)
        if pending:
            log_warning(
                f"_await_orders_terminal: cancel ack timeout after {timeout_ms}ms "
                f"for orders {sorted(pending)}; proceeding (MKT exit guards cover residual race)"
            )

    async def _cancel_pending_brackets(
        self,
        trade: TradeRow,
        brackets: list[BracketRow],
        bracket_states: Optional[dict[UUID, BracketStateValue]] = None,
    ) -> bool:
        """Cancel parent orders of all pending/awaiting brackets.

        The caller may pass a pre-computed `bracket_states` map to avoid
        re-querying.
        """
        trade_id = trade["id"]
        if bracket_states is None:
            bracket_states = {b["id"]: await self.derive_state_for_bracket(b) for b in brackets}
        any_failed = False
        for b in brackets:
            state = bracket_states.get(b["id"], "pending")
            if state in TERMINAL_STATES:
                continue
            entry_oid = b.get("ibkr_entry_order_id")
            if not entry_oid:
                continue  # No broker order to cancel.
            try:
                ok = await self._ibkr.cancel_order(int(entry_oid))
                if not ok:
                    any_failed = True
            except Exception as e:  # noqa: BLE001
                log_error(f"_cancel_pending_brackets: cancel {entry_oid} for trade {trade_id}: {e}")
                any_failed = True
        if not any_failed:
            await self._trade_repo.cancel_trade(trade_id, status="cancelled")
        return not any_failed

    async def cancel_protective_orders(self, trade: TradeRow) -> bool:
        """Cancel a trade's bracket children without sending a market exit.

        Used by the auto-close-on-flat path: when IBKR position is flat
        (manual close via TWS), there's no position to flatten — only
        stale child orders to clean up.
        """
        trade_id = trade["id"]
        brackets = await self._trade_repo.get_brackets_for_trade(trade_id)
        bracket_states = {b["id"]: await self.derive_state_for_bracket(b) for b in brackets}

        # Pre-fill: parents may still be alive; the cancel_pending_brackets
        # path handles them (no children to clean up).
        if all(bracket_states.get(b["id"]) in ("pending", "awaiting_entry") for b in brackets):
            return await self._cancel_pending_brackets(trade, brackets, bracket_states)

        any_failed = False
        for b in brackets:
            state = bracket_states.get(b["id"], "pending")
            if state in TERMINAL_STATES:
                continue
            for oid_key, oid in (
                ("ibkr_stop_order_id", b.get("ibkr_stop_order_id")),
                ("ibkr_tp_order_id", b.get("ibkr_tp_order_id")),
            ):
                if not oid:
                    continue
                try:
                    await self._ibkr.cancel_order(int(oid))
                except Exception as e:  # noqa: BLE001 — best effort
                    log_warning(
                        f"cancel_protective_orders: cancel {oid_key}={oid} on trade {trade_id} "
                        f"failed: {e}"
                    )
                    any_failed = True
        return not any_failed

    async def _send_market_exit(
        self,
        trade: TradeRow,
        *,
        exit_reason: str,
        close_qty: Optional[int] = None,
        mark_closing: bool = True,
    ) -> bool:
        """Send a closing market order at IBKR for the trade's remaining quantity.

        The single chokepoint for close-side market orders, pinned at the AST
        level by test_inv3 in test_bracket_invariants.py. All preconditions
        fail-closed (return False) on uncertainty; the legitimate-flat case
        (re-fetched remaining_quantity == 0) CAS'es to closed and returns True.

        `exit_reason` is written to the new keryx_orders.exit_reason column
        on the inserted exit leg so the IBKR fill handler can label
        trade_exits with the actual Path-3 trigger.

        `close_qty` sizes a PARTIAL close (operator partial via
        request_partial_close): the MKT closes `close_qty` contracts instead
        of the full remaining. None (default) = full-remaining close.

        `mark_closing` controls the terminal status flip. True (default) =
        full close → flip the trade to 'closing' so the fill finalizes. False
        = partial close → leave the trade 'open' so the fill routes through
        the partial-exit bookkeeping path (decrement + trade_exits row) and
        the surviving brackets keep working.
        """
        trade_id = trade["id"]

        # Re-fetch: snapshot from request_close goes stale across step 1
        # (cancel-TPs loop), during which a bracket fill can land and
        # decrement remaining_quantity in DB but not in the in-memory snapshot.
        fresh = await self._trade_repo.get_trade_by_id(trade_id)
        if fresh is None:
            log_error(f"_send_market_exit: trade {trade_id} not found on re-fetch — aborting")
            return False
        trade = fresh

        ticker = trade["ticker"]
        direction = trade["direction"]

        # Explicit None-aware quantity: schema says NOT NULL, but `0 or X`
        # evaluates to X — never use truthiness on numeric quantities.
        remaining_raw = trade.get("remaining_quantity")
        full_remaining = int(remaining_raw) if remaining_raw is not None else 0
        # A partial close sizes to the requested slice, clamped to whatever
        # remains (a bracket fill during the cancel-await window can have
        # shrunk it). None → full-remaining close (default / full close path).
        quantity = full_remaining if close_qty is None else min(int(close_qty), full_remaining)
        if quantity <= 0:
            log_info(
                f"_send_market_exit: trade {trade_id} remaining={quantity} on re-fetch "
                f"— position is already flat at IBKR; status already reflects this"
            )
            return True

        # Re-check unreflected fills inside the chokepoint to cover fills that
        # landed after the upstream position guard ran but before this point
        # (handler mid-flight: decrement done, bracket not yet CAS'd to closed).
        try:
            unreflected = await self._exec_repo.find_unreflected_bracket_fills(trade_id)
        except Exception as e:  # noqa: BLE001 - re-check must fail closed on error
            log_error(
                f"_send_market_exit: unreflected-fills re-check failed for "
                f"{trade_id}: {e}. ABORTING — refusing to close on uncertain ledger."
            )
            await self._trade_logger.log_broker_error(
                trade_id, "market exit", f"unreflected-fills re-check failed: {e}"
            )
            return False
        if unreflected:
            order_ids = sorted({str(f.get("ibkr_order_id")) for f in unreflected})
            log_error(
                f"_send_market_exit: trade {trade_id} has {len(unreflected)} "
                f"unreflected bracket fill(s) on order_ids={order_ids} — "
                f"per-bracket handler is mid-flight. Aborting market exit."
            )
            await self._trade_logger.log_broker_error(
                trade_id,
                "market exit",
                f"unreflected fills present (order_ids={order_ids}); deferring",
            )
            return False

        # Broker-side reality check: IBKR must show at least `quantity`
        # contracts in this trade's direction. Catches off-Keryx fills
        # (manual IBKR-mobile order, third-party tool) that flattened the
        # position FIFO-style — without this, Keryx would overshoot into a
        # fresh opposing position. Mirrors the upstream guard in
        # TradeService._guard_close_against_ibkr_position; the chokepoint
        # guard covers caller paths that bypass that upstream check
        # (e.g. /trades/{id}/cancel goes directly to bracket.request_close).
        try:
            positions = await self._ibkr.get_positions()
        except Exception as e:  # noqa: BLE001 — fail-closed on uncertain broker state
            log_error(
                f"_send_market_exit: IBKR get_positions failed for {trade_id}: {e}. "
                f"ABORTING — refusing to close on uncertain broker state."
            )
            await self._trade_logger.log_broker_error(
                trade_id, "market exit", f"IBKR position query failed: {e}"
            )
            return False

        ibkr_qty = 0
        for pos in positions:
            if pos.get("ticker") == ticker:
                ibkr_qty = int(pos.get("quantity") or 0)
                break

        is_long = direction in ("long", "bullish")
        available = ibkr_qty if is_long else -ibkr_qty
        if available < quantity:
            msg = (
                f"_send_market_exit: trade {trade_id} ({ticker}) would over-close: "
                f"want to close {quantity} ({direction}), IBKR holds {ibkr_qty} "
                f"(available={available}). External fill or state mismatch — manual review."
            )
            log_error(msg)
            await self._trade_logger.log_broker_error(trade_id, "market exit", msg)
            await send_push(
                title="CRITICAL: Close blocked by position mismatch",
                message=(
                    f"Trade {str(trade_id)[:8]} ({ticker}) — Keryx wanted to close "
                    f"{quantity}, IBKR holds {ibkr_qty}. Investigate before retrying."
                ),
                channel="trades",
                priority=2,
                sound="siren",
            )
            return False

        exit_action = "SELL" if is_long else "BUY"

        # Stable orderRef across attempts so a lost-response retry can use
        # find_orders_by_ref to detect the first attempt actually reached IBKR.
        # Without this, a dropped response packet on the first call would
        # cause the retry to duplicate the market order and over-sell.
        order_ref = f"keryx-close-{trade_id}-{uuid.uuid4().hex[:8]}"
        exit_oid = await self._ibkr.place_market_order(
            ticker, exit_action, quantity, order_ref=order_ref
        )
        if exit_oid is None:
            await asyncio.sleep(1.0)
            try:
                existing = await self._ibkr.find_orders_by_ref(order_ref)
            except Exception as e:  # noqa: BLE001 - status check must fail-closed
                log_error(
                    f"_send_market_exit: orderRef status check failed for "
                    f"{trade_id} ref={order_ref}: {e}. ABORTING retry — refusing "
                    f"to risk a duplicate market order on uncertain state."
                )
                await self._trade_logger.log_broker_error(
                    trade_id,
                    "market exit",
                    f"status check failed pre-retry (ref={order_ref}): {e}",
                )
                await send_push(
                    title="CRITICAL: Market exit status uncertain",
                    message=f"Trade {str(trade_id)[:8]} ({ticker}) — manual review.",
                    channel="trades",
                    priority=2,
                    sound="siren",
                )
                return False
            if existing:
                recovered_oid = int(existing[0]["order_id"])
                log_warning(
                    f"_send_market_exit: first attempt for {trade_id} returned None "
                    f"but orderRef={order_ref} is already at IBKR "
                    f"(orderId={recovered_oid}). Skipping retry to avoid duplicate."
                )
                exit_oid = recovered_oid
            else:
                exit_oid = await self._ibkr.place_market_order(
                    ticker, exit_action, quantity, order_ref=order_ref
                )
        if exit_oid is None:
            log_error(f"_send_market_exit: market order failed twice for {trade_id}")
            await self._trade_logger.log_broker_error(trade_id, "market exit", "failed after retry")
            await send_push(
                title="CRITICAL: Market exit failed",
                message=f"Trade {str(trade_id)[:8]} ({ticker}) — manual close required.",
                channel="trades",
                priority=2,
                sound="siren",
            )
            return False

        # Record the Keryx-side exit intent before logging — the exit-leg
        # row replaces the legacy trades.exit_order_ids[] array. The
        # bracket_id field is required by the table schema; for a
        # Keryx-issued direct close we attach the exit to the trade's
        # first bracket as a synthetic anchor. Sessions 4+ may refine
        # this to one exit leg per bracket when partial-close-by-bracket
        # is implemented.
        brackets = await self._trade_repo.get_brackets_for_trade(trade_id)
        if brackets:
            anchor_bracket_id = brackets[0]["id"]
            await self._keryx_orders_repo.insert_leg(
                {
                    "trade_id": trade_id,
                    "bracket_id": anchor_bracket_id,
                    "order_role": "exit",
                    "order_type": "MKT",
                    "intended_price": None,
                    "intended_quantity": int(quantity),
                    "tif": "GTC",
                    "ibkr_order_id": int(exit_oid),
                    "exit_reason": exit_reason,
                }
            )
            # mark_pending records the in-flight submission diff. The reason
            # is owned by keryx_orders.exit_reason (written above); the JSONB
            # blob carries only the ephemeral submitted_qty so it can clear
            # on broker ack without losing the reason.
            keryx_legs = await self._keryx_orders_repo.get_for_bracket(
                anchor_bracket_id, order_role="exit"
            )
            for leg in keryx_legs:
                leg_id = leg.get("id")
                if leg_id is not None and leg.get("ibkr_order_id") == int(exit_oid):
                    await self._keryx_orders_repo.mark_pending(
                        leg_id,
                        pending_modification={"submitted_qty": int(quantity)},
                    )
                    break

        await self._trade_logger.log_broker_exit_order(trade_id, exit_action, quantity, exit_oid)
        # Full close flips the trade to 'closing' so the fill finalizes. A
        # partial close (mark_closing=False) leaves it 'open' — the fill is
        # bookkept by the partial-exit path and the surviving brackets work on.
        if mark_closing:
            await self._trade_repo.set_closing(trade_id)
        return True

    async def request_partial_close(
        self, trade: TradeRow, close_qty: int, *, exit_reason: str
    ) -> bool:
        """Flatten `close_qty` contracts of a bracketed trade, leaving the rest protected.

        The Keryx equivalent of the operator flattening N contracts by hand in
        the IBKR app. Whole-bracket, cancel-then-MKT:

          1. Select `close_qty`-worth of live brackets FIFO (by `tp_rank`).
          2. Cancel ONLY those brackets' SL+TP and await each terminal at IBKR.
          3. Place a single MKT for `close_qty` via the `_send_market_exit`
             chokepoint with `mark_closing=False` (trade stays 'open').

        The surviving brackets are never touched and keep protecting the
        remaining contracts. The fill drives the Keryx-side bookkeeping
        (decrement + trade_exits row + TradePartialCloseEvent) via
        handle_keryx_partial_exit_fill — this method does NOT decrement.

        Cancel-before-MKT is the same race-safety ordering as `request_close`:
        never a closing MKT in flight while the matching STP is armed (the
        2026-05-26 5cfce2cc over-fill shape). We cancel the TARGET bracket's
        STP specifically so our MKT can't pair with it into a naked position.

        Raises PartialCloseMisalignedError when `close_qty` can't be met with
        whole live brackets (would over-shed protection). Returns True when a
        MKT was placed (or the position was already flat), False on a
        fail-closed placement guard inside `_send_market_exit`.
        """
        trade_id = trade["id"]
        remaining_raw = trade.get("remaining_quantity")
        remaining = int(remaining_raw) if remaining_raw is not None else 0
        if close_qty <= 0 or close_qty >= remaining:
            # Partial-only entry point; full/empty closes use request_close.
            raise PartialCloseMisalignedError(trade_id, close_qty)

        brackets = await self._trade_repo.get_brackets_for_trade(trade_id)
        live: list[BracketRow] = []
        for b in brackets:
            if int(b.get("quantity") or 0) <= 0:
                continue
            if await self.derive_state_for_bracket(b) in LIVE_BRACKET_STATES:
                live.append(b)
        live.sort(key=lambda b: int(b.get("tp_rank") or 0))

        # Consume whole brackets FIFO until we reach close_qty EXACTLY. A
        # bracket that would overshoot the slice means the request falls
        # inside a bracket — reject rather than over-shed protection.
        consumed: list[BracketRow] = []
        consumed_qty = 0
        for b in live:
            if consumed_qty >= close_qty:
                break
            bqty = int(b.get("quantity") or 0)
            if consumed_qty + bqty > close_qty:
                raise PartialCloseMisalignedError(trade_id, close_qty)
            consumed.append(b)
            consumed_qty += bqty
        if consumed_qty != close_qty:
            raise PartialCloseMisalignedError(trade_id, close_qty)

        # Cancel-then-MKT, INLINE (mirrors request_close + its INV-10/INV-11
        # auditability): cancel exactly the consumed brackets' SL+TP and await
        # each terminal at IBKR BEFORE the MKT, so a still-armed STP can't race
        # the closing MKT into a naked position (the 2026-05-26 5cfce2cc shape).
        cancel_oids: list[int] = []
        for b in consumed:
            stop_oid = b.get("ibkr_stop_order_id")
            if stop_oid:
                cancel_oids.append(int(stop_oid))
            tp_oid = b.get("ibkr_tp_order_id")
            if tp_oid:
                cancel_oids.append(int(tp_oid))
        for oid in cancel_oids:
            try:
                await self._ibkr.cancel_order(oid)
            except Exception as e:  # noqa: BLE001 — best effort
                log_warning(f"request_partial_close: cancel {oid} failed: {e}")
        await self._await_orders_terminal(cancel_oids, timeout_ms=CANCEL_TIMEOUT_MS)

        return await self._send_market_exit(
            trade, exit_reason=exit_reason, close_qty=close_qty, mark_closing=False
        )

    # ------------------------------------------------------------------
    # Recovery
    # ------------------------------------------------------------------

    async def recover_on_startup(self) -> None:
        """Reconcile trades in transient lifecycle states against the broker.

        Trades in 'pending' have working LMT entries; trades in 'closing'
        have a market exit in flight. Both classes need broker-state
        reconciliation on startup.
        """
        trades = await self._trade_repo.get_trades_by_status(RECOVERY_SCAN_TRADE_STATUSES)
        if not trades:
            log_info("BracketController.recover_on_startup: no trades to reconcile")
            return

        log_info(f"BracketController.recover_on_startup: reconciling {len(trades)} trade(s)")
        for trade in trades:
            try:
                await self._reconcile_trade(trade)
            except Exception as e:  # noqa: BLE001 — recovery must not raise
                log_error(f"recover_on_startup: failed for trade {trade.get('id')}: {e}")

    async def _reconcile_trade(self, trade: TradeRow) -> None:
        trade_id = trade["id"]
        status = str(trade.get("status") or "")
        log_info(f"_reconcile_trade: trade {trade_id} status={status}")

        brackets = await self._trade_repo.get_brackets_for_trade(trade_id)
        if not brackets:
            log_warning(
                f"_reconcile_trade: trade {trade_id} status={status} but no "
                f"keryx_brackets rows — marking cancelled"
            )
            await self._trade_repo.cancel_trade(trade_id, status="cancelled")
            return

        # Snapshot each bracket's broker status; the on_entry_fill flow
        # handles promotion. _reconcile_bracket itself is now read-only
        # at the bracket level — state derivation makes write-back
        # unnecessary (the ibkr_orders row IS the canonical state).
        for b in brackets:
            await self._reconcile_bracket(trade_id, b)

        # Re-aggregate trade-level state from the derived per-bracket states.
        refreshed_states = await self.derive_state_for_trade(trade_id)
        states = list(refreshed_states.values())
        if states and all(s in TERMINAL_STATES for s in states):
            # All brackets terminal; trade is closed (or already cancelled).
            if status not in ("closed", "cancelled"):
                # Use cancel_trade with status='cancelled' if entry never
                # filled; otherwise close_trade should have been called
                # by the fill handler. For recovery, prefer the more
                # conservative 'cancelled' since we don't have fill data
                # here to compute exit_price / pnl.
                if all(s == "cancelled" for s in states):
                    await self._trade_repo.cancel_trade(trade_id, status="cancelled")
        elif states and any(s in AT_OR_PAST_OPEN_STATES for s in states):
            # At least one bracket entry has filled — promote to 'open'
            # if we were still pending.
            await self._trade_repo.activate_pending_to_open(trade_id)

    async def _reconcile_bracket(self, trade_id: UUID, bracket: BracketRow) -> None:
        """Trigger on_entry_fill if entry filled while we were offline.

        The only side effect here is firing the entry-fill handler on a
        Filled-but-not-yet-processed entry order.
        """
        state = await self.derive_state_for_bracket(bracket)
        if state in TERMINAL_STATES:
            return

        entry_oid = bracket.get("ibkr_entry_order_id")
        if not entry_oid:
            return  # Never placed.

        entry_status = await self._ibkr.get_order_status(int(entry_oid))
        if entry_status is None:
            return  # Broker not reporting yet.

        ent_str = entry_status.get("status", "")
        if state == "awaiting_entry" and ent_str == "Filled":
            filled = int(entry_status.get("filled", 0) or 0)
            avg = float(entry_status.get("avgFillPrice", 0) or 0)
            await self.on_entry_fill(trade_id, int(entry_oid), filled, avg)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _build_tp_slots(
        self, trade: TradeRow, ref_price: float, position_qty: int
    ) -> list[BracketTPSlot]:
        """Resolve TP slots from trade.exit_settings, normalized to position_qty.

        Each qty>0 target becomes one bracket. The native bracket invariant is
        sum(slots.qty) == position_qty. The legacy pad_targets_with_placeholders
        sometimes emits a non-partition pattern (e.g., position_qty=1 → 2 slots
        qty=1, designed for IBKR's per-leg auto-cancel-on-fill) which doesn't
        translate to native brackets — so we trim, taking closer TPs first.
        """
        from services.trading._placeholder_tp import target_abs_price  # local to avoid cycle

        exit_raw = safe_jsonb(trade.get("exit_settings"))
        if exit_raw is None:
            raise ValueError("missing exit_settings")
        targets_list = cast(list[TargetDict], exit_raw.get("targets") or [])
        is_long = trade["direction"] in ("long", "bullish")

        # tp_rank is 1-based (1 or 2 under the current 2-TP invariant);
        # targets_list is the 0-based JSONB array order, so we use i+1
        # when constructing each slot.
        candidates: list[BracketTPSlot] = []
        for i, t in enumerate(targets_list):
            if not isinstance(t, dict):
                continue
            qty = int(t.get("quantity", 0))
            if qty <= 0:
                continue
            candidates.append(
                BracketTPSlot(
                    price=target_abs_price(t, ref_price, is_long),
                    quantity=qty,
                    level=str(t.get("level", "")),
                    tp_rank=i + 1,
                )
            )
        if not candidates:
            raise ValueError("no TP slots with qty>0")

        total_qty = sum(s["quantity"] for s in candidates)
        if total_qty == position_qty:
            return candidates

        # Trim down to position_qty by taking closer TPs first. Sort by
        # absolute distance from ref_price, then walk in order until we hit
        # position_qty. Drops the further (typically placeholder) slot for
        # qty=1 trades that shipped with the legacy non-partition pattern.
        candidates.sort(key=lambda s: abs(s["price"] - ref_price) if ref_price else 0.0)
        trimmed: list[BracketTPSlot] = []
        remaining = position_qty
        for slot in candidates:
            if remaining <= 0:
                break
            take = min(slot["quantity"], remaining)
            trimmed.append(
                BracketTPSlot(
                    price=slot["price"],
                    quantity=take,
                    level=slot["level"],
                    tp_rank=slot["tp_rank"],
                )
            )
            remaining -= take

        if remaining > 0:
            raise ValueError(
                f"_build_tp_slots: TP slots cover {position_qty - remaining} of "
                f"{position_qty} contracts. exit_settings under-provisioned."
            )
        return trimmed

    async def _trip_kill_switch(self, reason: str) -> None:
        log_error(f"BracketController KILL SWITCH TRIPPED: {reason}")
        self._halted = True
        self._halted_reason = reason
        await send_push(
            title="CRITICAL: Bracket kill switch tripped",
            message=f"{reason}. New trades blocked.",
            channel="trades",
            priority=2,
            sound="siren",
        )

    def _record_failure(self, context: str) -> None:
        """Log a bracket-system failure. Trip kill switch above threshold."""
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
