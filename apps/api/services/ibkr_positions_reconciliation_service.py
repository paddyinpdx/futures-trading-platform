"""
IBKR↔Keryx Reconciliation Service

Background poller that detects divergences between IBKR's live state and
Keryx's recorded state, and pages the user via emergency-priority Pushover
when issues persist.

Five classes of mismatch:
1. Position mismatch — IBKR net position ≠ Keryx open-trade sum
2. Ghost trade — Keryx open with no IBKR position
3. Orphan order — live IBKR order not tracked by any Keryx open trade
4. Stale reference — Keryx tracks an order that IBKR reports Cancelled/Filled
5. Unprotected position — Keryx open in bracket_state=open but no working stop
   AND no working TPs at IBKR (the bdb706db pattern: parent filled, exits
   never placed; the other 4 checks all stay silent because Keryx and IBKR
   agree on position size and there are no orders to flag)
6. Phantom pending entry — Keryx stuck in status='pending' whose entry never
   acked at IBKR (no working order, no fill, no position). Auto-cancelled
   after a confirm window. A position-present variant is paged ("possible lost
   fill"), never cancelled — UNLESS the durable ibkr_orders mirror proves every
   entry leg is terminal/unfilled, in which case the position is another
   trade's and the stuck row is reconciled to 'cancelled' silently (the
   2026-06-16 81310e52 false page: a cancelled manual LMT whose DB status was
   never flipped). All paths are pure DB status flips (no broker action), so
   this check is NOT on the "permitted Keryx-initiated closes" list in
   CLAUDE.md — there is nothing at the broker to close.

Motivated by the Apr 24 orphan-TP leak that left a phantom −2 short for ~50
minutes without Keryx noticing. Check #3 (orphan order) is the specific signal
that would have caught that within 5 minutes. Check #5 was added Apr 28 after
trade bdb706db opened naked for ~50 minutes. Check #6 was added 2026-06-04
after trade e7798dc5 sat pending ~10h from a placeOrder into a half-open
("zombie") IBKR socket.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Iterable, Literal, Optional
from uuid import UUID

from brokers.ibkr.client import IBKRClient
from domain.types import (
    BracketRow,
    BrokerOpenOrderDict,
    BrokerPositionDict,
    TradeRow,
)
from constants.market import RTH_CLOSE_TIME, RTH_OPEN_TIME
from repositories.ibkr_executions import IbkrExecutionsRepository
from repositories.ibkr_orders import IbkrOrderRow, IbkrOrdersRepository
from repositories.trades import TradeRepository
from services.pushover_service import send_push
from utils.logger import log_error, log_info, log_warning
from utils.time import now_pt

if TYPE_CHECKING:
    from services.trading.trade_service import TradeService

IssueKind = Literal[
    "position_mismatch",
    "ghost_trade",
    "orphan_order",
    "stale_ref",
    "unprotected_position",
    "ghost_sl_fill",
    "ghost_tp_fill",
    "auto_close_qty_mismatch",
    "auto_close_ambiguous",
    "auto_close_no_fills",
    "rth_only_during_on",
    "phantom_pending_has_position",
]

# IBKR statuses that mean "the order is currently working/protective at the broker."
_ALIVE_STATUSES = ("Submitted", "PreSubmitted", "PendingSubmit", "ApiPending")
# The terminal status that means a child actually executed (vs. Cancelled). A
# Filled bracket child closed its contract; a Cancelled one may have left it naked.
_FILLED_STATUS = "Filled"
# Terminal statuses that mean an order never executed. An entry leg in one of
# these never opened a contract, so its bracket holds nothing to protect.
_TERMINAL_UNFILLED_STATUSES = ("Cancelled", "ApiCancelled", "Inactive")


@dataclass
class ReconciliationIssue:
    kind: IssueKind
    signature: str  # stable identifier for de-dup/ack
    summary: str  # short line for push title
    detail: str  # longer context for push body


DEFAULT_CONTRACTS = ("MNQ", "MES")
DEFAULT_POLL_SECONDS = 60
# Re-alert cadence per signature. Set to 30 min to match Pushover's emergency
# retry expire window — prevents stacking a new priority-2 alarm on top of one
# that's still actively ringing. User acks a specific issue for longer via
# POST /reconciliation/ack {signature, minutes}.
DEFAULT_ALERT_CADENCE_SECONDS = 1800
# Confirm window: when the first poll surfaces issues, re-run after this delay
# and only alert on signatures that persist in both runs. Filters out transient
# divergences during fill-processing / close-path commit windows. Witnessed on
# 2026-04-30 trade 6e97dd46: stale_ref + unprotected_position fired during the
# ~ms gap between status=closed and bracket_state=closed writes.
DEFAULT_CONFIRM_DELAY_SECONDS = 3
# Auto-close confirm window: when an open Keryx trade matches a flat IBKR
# position (user manually closed via TWS / IBKR Mobile), wait this long before
# auto-closing the trade row from the manual fills. Separate from the 3s alert
# confirm — auto-close is a higher-stakes write (closes a trade with real P&L,
# cancels broker orders) and benefits from extra time for in-flight IBKR fill
# events to land in ibkr_executions (so VWAP across slices is complete).
DEFAULT_AUTO_CLOSE_CONFIRM_SECONDS = 15
# Cap on the exponential-backoff per-signature cadence so a stuck signature
# can't push the next fire arbitrarily far into the future.
MAX_ALERT_CADENCE_SECONDS = 14_400  # 4 hours

# Stuck-closing reconciler. Runs on a separate, fast loop from the main 60s
# reconciliation pipeline. The main pipeline does 7 heavy checks with IBKR API
# calls and is rate-shaped for alerting; stuck-closing recovery only reads the
# DB (cheap) and writes only when fills cover the remaining quantity
# (idempotent). Operator wants near-instant recovery so trades don't stay stuck
# for hours like a6004633 and 18dc93c6 did on 2026-05-12.
STUCK_CLOSING_POLL_SECONDS = 5
STUCK_CLOSING_AGE_SECONDS = 5

# Phantom-pending reconciler. A live trade stuck in status='pending' whose
# entry never acked at IBKR (the 2026-06-04 e7798dc5 zombie-socket incident:
# placeOrder consumed an order id and bound it to keryx_orders but nothing
# reached the broker — no openOrder, no fill, no errorEvent, so the
# pending→open promotion never fired). Alert-triggered entries are MKT and
# fill within ~1s; this age floor is far beyond any normal fill/event latency,
# so a still-pending trade older than this with NO broker footprint is a
# phantom. The confirm window guards against racing an in-flight fill before
# the auto-cancel write.
PHANTOM_PENDING_AGE_SECONDS = 120
PHANTOM_PENDING_CONFIRM_SECONDS = 15


class IBKRPositionsReconciliationService:
    def __init__(
        self,
        ibkr_client: IBKRClient,
        trade_repo: TradeRepository,
        contracts: Iterable[str] = DEFAULT_CONTRACTS,
        *,
        executions_repo: Optional[IbkrExecutionsRepository] = None,
        trade_service: Optional["TradeService"] = None,
        ibkr_orders_repo: Optional[IbkrOrdersRepository] = None,
    ) -> None:
        self._ibkr = ibkr_client
        self._trade_repo = trade_repo
        self._ibkr_orders_repo = ibkr_orders_repo
        self._contracts = set(contracts)
        self._last_alerted_at: dict[str, datetime] = {}
        self._consecutive_alert_count: dict[str, int] = {}
        self._acked_until: dict[str, datetime] = {}
        self._stop_event = asyncio.Event()
        self._task: Optional[asyncio.Task[None]] = None
        self._executions_repo = executions_repo
        self._trade_service = trade_service
        self._flat_first_seen_at: dict[UUID, datetime] = {}
        # Confirm-window tracker for phantom-pending auto-cancel (mirrors
        # _flat_first_seen_at): trade_id → first time it was seen as a phantom.
        self._phantom_first_seen_at: dict[UUID, datetime] = {}
        # Separate task for the stuck-closing fast loop.
        self._stuck_closing_task: Optional[asyncio.Task[None]] = None

    async def run_once(self) -> list[ReconciliationIssue]:
        """Run all checks once; return the set of currently-active issues."""
        if not self._ibkr or not self._ibkr.is_connected():
            return []

        all_active = await self._trade_repo.get_active_trades()
        # Exclude backtest trades and trades currently mid-close (in-flight
        # exit fill is expected divergence we shouldn't page on).
        active_trades = [
            t for t in all_active if not t.get("backtest_run_id") and t.get("status") != "closing"
        ]
        # Position/ghost/stale/unprotected checks need filled positions only;
        # a pending trade has no IBKR position yet and would manufacture
        # position_mismatch + ghost_trade alerts. The orphan-order check still
        # gets active_trades (see get_active_trades docstring).
        open_trades = [t for t in active_trades if t.get("status") == "open"]

        ibkr_positions = await self._ibkr.get_positions()
        ibkr_orders = await self._ibkr.get_open_orders()

        # One-shot per-trade bracket fetch reused across the checks that
        # need it. Without this, each check re-queries keryx_brackets and
        # we'd do 3× the DB work per tick.
        active_trade_ids = [t["id"] for t in active_trades if isinstance(t.get("id"), UUID)]
        brackets_by_trade: dict[UUID, list[BracketRow]] = (
            await self._trade_repo.get_brackets_for_trades(active_trade_ids)
            if active_trade_ids
            else {}
        )

        issues: list[ReconciliationIssue] = []
        issues.extend(self._check_position_mismatch(open_trades, ibkr_positions))
        issues.extend(self._check_ghost_trades(open_trades, ibkr_positions))
        issues.extend(
            await self._check_orphan_orders(active_trades, ibkr_orders, brackets_by_trade)
        )
        issues.extend(await self._check_stale_references(open_trades, brackets_by_trade))
        issues.extend(await self._check_unprotected_positions(open_trades, brackets_by_trade))
        # Drop phantom quantity from any open trade carrying a bracket whose
        # entry was rejected/cancelled unfilled — backstop for the live
        # rejection + promotion handlers when their events were missed
        # (process restart). Runs before auto-close so a corrected trade can
        # finalize this same tick.
        await self._check_quantity_overbooked(open_trades, brackets_by_trade)
        # Ghost-fill recovery: a bracket SL/TP fill that landed in our ledger
        # but whose owning bracket never transitioned to terminal. Catches
        # missed execDetailsEvent on reconnect or callback wiring failures.
        # Auto-recovers by retroactively invoking handle_sl_fill / handle_tp_fill.
        issues.extend(await self._check_ghost_bracket_fills(brackets_by_trade))
        issues.extend(self._check_rth_only_during_on(ibkr_orders))

        if self._can_auto_close():
            issues = await self._maybe_auto_close(open_trades, ibkr_positions, issues)
        issues.extend(await self._check_phantom_pending_entries(ibkr_positions, ibkr_orders))
        return issues

    def ack(self, signature: str, minutes: int) -> datetime:
        """Silence alerts for this signature until NOW + minutes."""
        until = datetime.now(timezone.utc) + timedelta(minutes=max(1, minutes))
        self._acked_until[signature] = until
        return until

    def start(
        self,
        *,
        poll_seconds: int = DEFAULT_POLL_SECONDS,
        alert_cadence_seconds: int = DEFAULT_ALERT_CADENCE_SECONDS,
        confirm_delay_seconds: int = DEFAULT_CONFIRM_DELAY_SECONDS,
        stuck_closing_poll_seconds: int = STUCK_CLOSING_POLL_SECONDS,
        stuck_closing_age_seconds: int = STUCK_CLOSING_AGE_SECONDS,
    ) -> None:
        """Start both background poll loops. Idempotent.

        Two loops run concurrently:
          - Main reconciliation (heavy 7-check pipeline, poll_seconds=60s).
          - Stuck-closing recovery (DB-only, poll_seconds=5s).
        Separate loops so the cheap fast check isn't gated by the slow one.
        """
        self._stop_event.clear()
        if not self._task or self._task.done():
            self._task = asyncio.create_task(
                self._run_loop(poll_seconds, alert_cadence_seconds, confirm_delay_seconds),
                name="ibkr-reconciliation-loop",
            )
        if not self._stuck_closing_task or self._stuck_closing_task.done():
            self._stuck_closing_task = asyncio.create_task(
                self._stuck_closing_loop(stuck_closing_poll_seconds, stuck_closing_age_seconds),
                name="ibkr-stuck-closing-loop",
            )
        log_info(
            f"IBKRPositionsReconciliationService started (poll={poll_seconds}s, "
            f"cadence={alert_cadence_seconds}s, confirm_delay={confirm_delay_seconds}s, "
            f"stuck_closing_poll={stuck_closing_poll_seconds}s, "
            f"stuck_closing_age={stuck_closing_age_seconds}s)"
        )

    async def stop(self) -> None:
        self._stop_event.set()
        for task in (self._task, self._stuck_closing_task):
            if task is None:
                continue
            try:
                await asyncio.wait_for(task, timeout=5)
            except asyncio.TimeoutError:
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass

    async def _run_loop(
        self,
        poll_seconds: int,
        alert_cadence_seconds: int,
        confirm_delay_seconds: int,
    ) -> None:
        while not self._stop_event.is_set():
            try:
                issues = await self.run_once()
                if issues and confirm_delay_seconds > 0:
                    issues = await self._confirm_issues(issues, confirm_delay_seconds)
                await self._process_alerts(issues, alert_cadence_seconds)
            except Exception as e:  # noqa: BLE001 - loop must not die
                log_error(f"ReconciliationService.run_once failed: {e}")
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=poll_seconds)
            except asyncio.TimeoutError:
                pass

    async def _stuck_closing_loop(self, poll_seconds: int, age_seconds: int) -> None:
        """Fast loop: detect and auto-recover trades stuck in 'closing'.

        Independent of the main 60s loop. Each tick is cheap (one indexed
        SELECT on trades + a per-stuck-trade SELECT on ibkr_executions).
        No IBKR API calls — recovery is derived entirely from the executions
        ledger that has already received the fills.
        """
        while not self._stop_event.is_set():
            try:
                await self._check_and_recover_stuck_closing(age_seconds)
            except Exception as e:  # noqa: BLE001 - loop must not die
                log_error(f"stuck_closing_loop tick failed: {e}")
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=poll_seconds)
            except asyncio.TimeoutError:
                pass

    async def _check_and_recover_stuck_closing(self, age_seconds: int) -> int:
        """Find trades stuck in 'closing' older than age_seconds and recover.

        Backstop for the reactive _finalize_if_ready hook in
        IBKREventService._store_order_event: if a terminal event was missed
        (process restart, callback wiring failure), this loop picks the
        trade up after `age_seconds` and re-runs the closure_ready gate.
        Idempotent — re-running on an already-closed trade is a no-op
        (it won't be in the stuck set).
        """
        if self._executions_repo is None or self._trade_service is None:
            return 0
        recovered = 0
        recovered_ids: set[UUID] = set()

        # Pass A — flat bracket-native closes (no order_role='exit' leg). These
        # are invisible to get_stuck_closing_trades (which keys off the exit
        # leg's pending_since), so finalize them straight from the booked
        # trade_exits, bypassing closure_ready (the 2026-05-30 class).
        flat = await self._trade_repo.get_flat_closing_trades(older_than_seconds=age_seconds)
        for trade in flat:
            trade_id = trade["id"]
            try:
                if await self._recover_flat_closing_trade(trade):
                    recovered += 1
                    recovered_ids.add(trade_id)
            except Exception as e:  # noqa: BLE001 - per-trade isolation
                log_error(f"flat-closing recovery failed for trade {trade_id}: {e}")

        # Pass B — Path-3 exit-leg closes: VWAP from the executions ledger,
        # gated on closure_ready. Skip any trade Pass A already finalized.
        stuck = await self._trade_repo.get_stuck_closing_trades(older_than_seconds=age_seconds)
        for trade in stuck:
            if trade["id"] in recovered_ids:
                continue
            try:
                if await self._recover_stuck_closing_trade(trade):
                    recovered += 1
            except Exception as e:  # noqa: BLE001 - per-trade isolation
                log_error(f"stuck-closing recovery failed for trade {trade.get('id')}: {e}")
        return recovered

    async def _recover_flat_closing_trade(self, trade: TradeRow) -> bool:
        """Finalize a flat trade wedged in 'closing' from its booked trade_exits.

        For a bracket-native close the position is already flat and every slice
        is in trade_exits; closure_ready may still be false if a terminal
        Cancelled event was missed (PendingCancel mirror leg). Delegate to
        ``TradeService.close_from_existing_exits``, which finalizes from the
        exits without consulting closure_ready or the executions ledger, and
        writes no duplicate exit row.

        Returns True iff the trade finalized.
        """
        assert self._trade_service is not None  # caller checks
        trade_id = trade["id"]
        result = await self._trade_service.close_from_existing_exits(trade_id)
        if result is None:
            return False

        ticker = trade.get("ticker") or "?"
        direction = trade.get("direction") or ""
        log_info(
            f"Flat-closing auto-recovered trade {trade_id} ({ticker} {direction}) "
            f"from booked trade_exits — bracket-native close that never finalized"
        )
        await self._notify_recovered(
            f"Trade {str(trade_id)[:8]} ({ticker} {direction}) — finalized "
            f"from booked exits (flat bracket-native close). Check API logs "
            f"for the original finalize miss."
        )
        return True

    async def _notify_recovered(self, message: str) -> None:
        """Priority-1 'Stuck trade auto-recovered' push; never raises (a push
        failure must not roll back a recovery that already committed)."""
        try:
            await send_push(
                title="Stuck trade auto-recovered",
                message=message,
                channel="trades",
                priority=1,
            )
        except Exception as e:  # noqa: BLE001 - push must never block recovery
            log_error(f"Pushover send failed during stuck-closing recovery: {e}")

    async def _recover_stuck_closing_trade(self, trade: TradeRow) -> bool:
        """Recover one stuck-closing trade by retrying the canonical finalize path.

        Gate is `TradeRepository.closure_ready` — the same SQL the live
        reactive hook in IBKREventService uses. VWAP is sourced from
        `ibkr_executions` rows scoped to the trade's exit-side fills
        (entry excluded), then delegated to `TradeService.finalize_close`.

        Returns True iff finalize succeeded.
        """
        assert self._executions_repo is not None  # caller checks
        assert self._trade_service is not None  # caller checks
        trade_id = trade["id"]

        if not await self._trade_repo.closure_ready(trade_id):
            return False

        # VWAP across all closing-side fills the trade has accumulated.
        # Path 3 closes have an order_role='exit' leg; Path 1/2 bracket
        # closes don't (the fills come from take_profit / stop_loss legs).
        # Build the order-id set from every keryx_orders leg that isn't
        # the entry — exit, take_profit, stop_loss all contribute.
        keryx_legs = await self._trade_service.repos.keryx_orders.get_for_trade(trade_id)
        closing_order_ids: list[int] = []
        for leg in keryx_legs:
            if leg.get("order_role") == "entry":
                continue
            oid = leg.get("ibkr_order_id")
            if isinstance(oid, int):
                closing_order_ids.append(oid)
        if not closing_order_ids:
            return False

        fills = await self._executions_repo.get_exit_fills_for_trade(trade_id, closing_order_ids)
        if not fills:
            return False

        sum_pq = sum(float(f["price"]) * float(f["quantity"]) for f in fills)
        total_qty = sum(int(f["quantity"]) for f in fills)
        total_q = sum(float(f["quantity"]) for f in fills)
        if total_q <= 0:
            return False
        vwap = round(sum_pq / total_q, 2)

        result = await self._trade_service.finalize_close(trade_id, vwap)
        if result is None:
            return False

        ticker = trade.get("ticker") or "?"
        direction = trade.get("direction") or ""
        log_info(
            f"Stuck-closing auto-recovered trade {trade_id} ({ticker} {direction}) "
            f"via canonical finalize_close (vwap=${vwap:.2f}, {total_qty} contracts)"
        )
        await self._notify_recovered(
            f"Trade {str(trade_id)[:8]} ({ticker} {direction}) — "
            f"finalized via canonical close path (vwap=${vwap:.2f}, "
            f"{total_qty} contracts). Check API logs for the "
            f"original finalize exception that caused the stick."
        )
        return True

    async def _confirm_issues(
        self,
        first_issues: list[ReconciliationIssue],
        delay_seconds: int,
    ) -> list[ReconciliationIssue]:
        """Re-poll after a short delay; keep only issues that persist.

        Suppresses transient divergences that resolve themselves within seconds —
        notably the close-path commit window where status=closed has landed but
        bracket_state / order-id cleanup is still in flight.
        """
        first_sigs = {i.signature for i in first_issues}
        try:
            await asyncio.wait_for(self._stop_event.wait(), timeout=delay_seconds)
            return []  # stopping
        except asyncio.TimeoutError:
            pass
        second_issues = await self.run_once()
        second_sigs = {i.signature for i in second_issues}
        confirmed = [i for i in first_issues if i.signature in second_sigs]
        if len(confirmed) < len(first_issues):
            cleared = first_sigs - second_sigs
            log_info(
                f"Reconciliation: {len(cleared)} transient issue(s) cleared on re-check: {cleared}"
            )
        return confirmed

    async def _process_alerts(
        self, issues: list[ReconciliationIssue], alert_cadence_seconds: int
    ) -> None:
        now = datetime.now(timezone.utc)
        active_sigs = {i.signature for i in issues}
        # Resolved issues: clear their alert-timing state so a recurrence fires fresh
        for sig in list(self._last_alerted_at.keys()):
            if sig not in active_sigs:
                del self._last_alerted_at[sig]
                self._consecutive_alert_count.pop(sig, None)
                log_info(f"Reconciliation issue resolved: {sig}")

        for issue in issues:
            if self._is_acked(issue.signature, now):
                continue
            last = self._last_alerted_at.get(issue.signature)
            # Exponential backoff per signature: base × 2^prior_fires, capped.
            # Keeps the first alert fast, dampens persistent ones.
            prior_fires = self._consecutive_alert_count.get(issue.signature, 0)
            effective_cadence = min(
                alert_cadence_seconds * (2**prior_fires),
                MAX_ALERT_CADENCE_SECONDS,
            )
            if last and (now - last).total_seconds() < effective_cadence:
                continue
            await self._send_alert(issue)
            self._last_alerted_at[issue.signature] = now
            self._consecutive_alert_count[issue.signature] = prior_fires + 1

    def _is_acked(self, signature: str, now: datetime) -> bool:
        until = self._acked_until.get(signature)
        return until is not None and until > now

    async def _send_alert(self, issue: ReconciliationIssue) -> None:
        title = f"⚠️ Keryx: {issue.kind.replace('_', ' ')}"
        body = f"{issue.summary}\n\n{issue.detail}\n\nSig: {issue.signature}"
        log_info(f"Reconciliation alert firing: {issue.signature} — {issue.summary}")
        try:
            await send_push(
                title=title,
                message=body,
                channel="trades",
                priority=2,
                retry=60,
                expire=1800,
                sound="siren",
            )
        except Exception as e:  # noqa: BLE001 - never block loop
            log_error(f"Failed to send reconciliation push for {issue.signature}: {e}")

    def _check_position_mismatch(
        self,
        open_trades: list[TradeRow],
        ibkr_positions: list[BrokerPositionDict],
    ) -> list[ReconciliationIssue]:
        keryx_by_ticker: dict[str, int] = {}
        for t in open_trades:
            ticker = t.get("ticker") or ""
            if ticker not in self._contracts:
                continue
            qty = int(t.get("remaining_quantity") or t.get("initial_quantity") or 0)
            sign = 1 if t.get("direction") in ("long", "bullish") else -1
            keryx_by_ticker[ticker] = keryx_by_ticker.get(ticker, 0) + sign * qty

        ibkr_by_ticker = {p["ticker"]: int(p["quantity"]) for p in ibkr_positions}

        issues: list[ReconciliationIssue] = []
        # Check both union of tickers so we catch "IBKR has position, Keryx has 0"
        for ticker in self._contracts | set(ibkr_by_ticker.keys()):
            if ticker not in self._contracts:
                continue
            k = keryx_by_ticker.get(ticker, 0)
            i = ibkr_by_ticker.get(ticker, 0)
            if k != i:
                issues.append(
                    ReconciliationIssue(
                        kind="position_mismatch",
                        signature=f"position_mismatch:{ticker}",
                        summary=f"{ticker}: Keryx={k:+d}, IBKR={i:+d}",
                        detail=(
                            f"Net position mismatch on {ticker}. "
                            f"Keryx open-trade sum: {k:+d} contracts. "
                            f"IBKR portfolio: {i:+d} contracts."
                        ),
                    )
                )
        return issues

    def _check_rth_only_during_on(
        self,
        ibkr_orders: list[BrokerOpenOrderDict],
    ) -> list[ReconciliationIssue]:
        """Flag manual IBKR orders with outside_rth=false during ON.

        Such orders cannot fill while RTH is closed. Keryx-issued orders
        (``client_id == 1``) are skipped — RTH flag is set deliberately
        on placement.
        """
        cur_t = now_pt().time()
        if RTH_OPEN_TIME <= cur_t < RTH_CLOSE_TIME:
            return []
        issues: list[ReconciliationIssue] = []
        for order in ibkr_orders:
            if order.get("client_id") == 1:
                continue
            if order.get("outside_rth", True):
                continue
            ticker = order.get("ticker") or "?"
            order_id = order.get("order_id")
            otype = order.get("order_type") or "?"
            action = order.get("action") or "?"
            qty = order.get("quantity") or 0
            issues.append(
                ReconciliationIssue(
                    kind="rth_only_during_on",
                    signature=f"rth_only_during_on:{order_id}",
                    summary=f"{ticker} {action} {qty:g} {otype}: outside_rth=false during ON",
                    detail=(
                        f"IBKR-mobile order #{order_id} ({action} {qty:g} {ticker} {otype}) "
                        f"is working with outside_rth=false; RTH is closed "
                        f"(now {cur_t.strftime('%H:%M PT')}). Edit the order in TWS/IBKR "
                        f"to enable outside_rth if you intend it to be active overnight."
                    ),
                )
            )
        return issues

    def _check_ghost_trades(
        self,
        open_trades: list[TradeRow],
        ibkr_positions: list[BrokerPositionDict],
    ) -> list[ReconciliationIssue]:
        ibkr_nonzero = {p["ticker"] for p in ibkr_positions if p["quantity"] != 0}
        issues: list[ReconciliationIssue] = []
        for t in open_trades:
            ticker = t.get("ticker") or ""
            if ticker not in self._contracts:
                continue
            if ticker not in ibkr_nonzero:
                tid = str(t.get("id"))[:8]
                issues.append(
                    ReconciliationIssue(
                        kind="ghost_trade",
                        signature=f"ghost_trade:{tid}",
                        summary=f"Keryx trade {tid} ({ticker}) open, IBKR flat",
                        detail=(
                            f"Trade {tid} is status=open on Keryx but IBKR "
                            f"reports no position in {ticker}."
                        ),
                    )
                )
        return issues

    async def _check_orphan_orders(
        self,
        open_trades: list[TradeRow],
        ibkr_orders: list[BrokerOpenOrderDict],
        brackets_by_trade: dict[UUID, list[BracketRow]],
    ) -> list[ReconciliationIssue]:
        known_oids = await self._collect_known_order_ids(open_trades, brackets_by_trade)
        issues: list[ReconciliationIssue] = []
        for o in ibkr_orders:
            # Only flag Keryx-issued orders (client_id=1). Manual orders from
            # IBKR Mobile / TWS aren't supposed to match a Keryx trade. NULL
            # client_id is treated as Keryx for backward-compat with rows
            # captured before migration 141.
            cid = o.get("client_id")
            if cid is not None and cid != 1:
                continue
            oid = str(o["order_id"])
            if oid in known_oids:
                continue
            bits = [
                f"orderId={oid}",
                f"{o['action']} {o['quantity']:g} {o['contract_ticker'] or o['ticker']}",
                o["order_type"] or "",
            ]
            if o.get("limit_price"):
                bits.append(f"LMT ${o['limit_price']:.2f}")
            if o.get("aux_price"):
                bits.append(f"STP ${o['aux_price']:.2f}")
            bits.append(f"status={o['status']}")
            issues.append(
                ReconciliationIssue(
                    kind="orphan_order",
                    signature=f"orphan_order:{oid}",
                    summary=f"Orphan IBKR order {oid} — not in any Keryx open trade",
                    detail=" | ".join(b for b in bits if b),
                )
            )
        return issues

    async def _check_stale_references(
        self,
        open_trades: list[TradeRow],
        brackets_by_trade: dict[UUID, list[BracketRow]],
    ) -> list[ReconciliationIssue]:
        """Per-bracket stale-ref check. For each open trade, walk its
        keryx_brackets rows and verify each non-terminal bracket's SL and TP
        are alive at IBKR.

        Per-bracket terminality is derived from the order tables. We
        approximate "non-terminal" here as "has live ibkr_stop_order_id /
        ibkr_tp_order_id columns" and check broker status — if both child
        legs are alive at the broker the bracket isn't terminal, so a
        divergent broker status surfaces as stale_ref.
        """
        issues: list[ReconciliationIssue] = []
        for t in open_trades:
            tid = t.get("id")
            if not isinstance(tid, UUID):
                continue
            tid_short = str(tid)[:8]
            for b in brackets_by_trade.get(tid, []):
                stop_oid = b.get("ibkr_stop_order_id")
                tp_oid = b.get("ibkr_tp_order_id")
                if not stop_oid and not tp_oid:
                    continue
                stop_status, tp_status = await asyncio.gather(
                    self._ibkr.get_order_status(int(stop_oid)) if stop_oid else _none_status(),
                    self._ibkr.get_order_status(int(tp_oid)) if tp_oid else _none_status(),
                )
                # If both legs are terminal at IBKR (Filled+Cancelled), this
                # bracket is closed — skip surfacing it as stale.
                stop_terminal = stop_status is not None and stop_status.get("status") in (
                    "Cancelled",
                    "Filled",
                )
                tp_terminal = tp_status is not None and tp_status.get("status") in (
                    "Cancelled",
                    "Filled",
                )
                if stop_terminal and tp_terminal:
                    continue
                if (
                    stop_oid
                    and stop_status is not None
                    and stop_status.get("status") in ("Cancelled", "Filled")
                ):
                    issues.append(
                        ReconciliationIssue(
                            kind="stale_ref",
                            signature=f"stale_ref:{tid_short}:stop:{stop_oid}",
                            summary=(
                                f"Trade {tid_short} bracket stop {stop_oid} is "
                                f"{stop_status['status']} but trade still open"
                            ),
                            detail=(
                                f"Keryx trade {tid_short} bracket "
                                f"tp_rank={b.get('tp_rank')} tracks "
                                f"ibkr_stop_order_id={stop_oid} as live, but IBKR "
                                f"reports it {stop_status['status']}."
                            ),
                        )
                    )
                if tp_oid and tp_status is not None and tp_status.get("status") == "Cancelled":
                    issues.append(
                        ReconciliationIssue(
                            kind="stale_ref",
                            signature=f"stale_ref:{tid_short}:tp:{tp_oid}",
                            summary=(
                                f"Trade {tid_short} bracket TP {tp_oid} is "
                                f"Cancelled but still tracked"
                            ),
                            detail=(
                                f"Keryx trade {tid_short} bracket "
                                f"tp_rank={b.get('tp_rank')} tracks "
                                f"ibkr_tp_order_id={tp_oid} but IBKR reports Cancelled."
                            ),
                        )
                    )
        return issues

    async def _check_ghost_bracket_fills(
        self,
        brackets_by_trade: dict[UUID, list[BracketRow]],
    ) -> list[ReconciliationIssue]:
        """Detect bracket-child fills > 30s old whose owning bracket never
        transitioned to terminal, and auto-recover by retroactively invoking
        handle_sl_fill / handle_tp_fill.

        This is the structural insurance against missed execDetailsEvent on
        reconnect or callback wiring failures. The per-bracket fill handlers
        are idempotent (CAS on bracket_state), so re-invoking them is safe
        even if the original event was already partially processed.

        On successful auto-recovery the issue is logged but no Pushover is
        sent — the recovery already happened. Failed recoveries surface as
        ghost_sl_fill / ghost_tp_fill issues that page on the normal cadence.
        """
        if self._executions_repo is None or self._trade_service is None:
            return []

        try:
            stale_fills = await self._executions_repo.find_stale_unreflected_bracket_fills(
                min_age_seconds=30
            )
        except Exception as e:  # noqa: BLE001 — never crash the reconciler loop
            log_error(f"_check_ghost_bracket_fills: query failed: {e}")
            return []

        if not stale_fills:
            return []

        issues: list[ReconciliationIssue] = []
        # Build a lookup: (trade_id, order_id_str) → bracket role + qty so we
        # can dispatch to the right handler.
        bracket_index: dict[tuple[UUID, str], tuple[str, int, str]] = {}
        for tid, brackets in brackets_by_trade.items():
            for b in brackets:
                qty = int(b.get("quantity") or 0)
                stop_oid = b.get("ibkr_stop_order_id")
                tp_oid = b.get("ibkr_tp_order_id")
                if stop_oid:
                    bracket_index[(tid, str(stop_oid))] = ("sl", qty, str(b.get("id") or ""))
                if tp_oid:
                    bracket_index[(tid, str(tp_oid))] = ("tp", qty, str(b.get("id") or ""))

        for fill in stale_fills:
            fill_tid = fill.get("trade_id")
            if not isinstance(fill_tid, UUID):
                continue
            tid = fill_tid
            key = (tid, str(fill.get("order_id")))
            entry = bracket_index.get(key)
            if entry is None:
                continue  # Bracket fetched in run_once doesn't include this trade.
            role, bracket_qty, bracket_id = entry
            tid_short = str(tid)[:8]
            fill_price = float(fill.get("avg_price") or fill.get("price") or 0)
            order_id_str = str(fill.get("order_id"))
            kind: IssueKind = "ghost_sl_fill" if role == "sl" else "ghost_tp_fill"
            sig = f"{kind}:{tid_short}:{order_id_str}"

            try:
                if role == "sl":
                    await self._trade_service.handle_sl_fill(
                        trade_id=tid,
                        fill_price=fill_price,
                        order_id=order_id_str,
                        slice_qty=bracket_qty,
                        is_final=True,
                    )
                else:
                    await self._trade_service.handle_tp_fill(
                        trade_id=tid,
                        fill_price=fill_price,
                        order_id=order_id_str,
                        slice_qty=bracket_qty,
                        is_final=True,
                    )
                log_info(
                    f"_check_ghost_bracket_fills: auto-recovered {role.upper()} fill "
                    f"trade={tid_short} order_id={order_id_str} bracket={bracket_id[:8]} "
                    f"@ ${fill_price:.2f}"
                )
                # No issue surfaced — recovery succeeded.
            except Exception as e:  # noqa: BLE001 — surface as paged issue
                log_error(
                    f"_check_ghost_bracket_fills: auto-recovery FAILED for "
                    f"trade={tid_short} order_id={order_id_str}: {e}"
                )
                issues.append(
                    ReconciliationIssue(
                        kind=kind,
                        signature=sig,
                        summary=(
                            f"Trade {tid_short} stale {role.upper()} fill "
                            f"order_id={order_id_str} @ ${fill_price:.2f} — "
                            f"auto-recovery failed"
                        ),
                        detail=(
                            f"Bracket child fill recorded in ibkr_executions "
                            f"but owning bracket still non-terminal after >30s. "
                            f"handle_{role}_fill retry raised: {e}. "
                            f"Manual investigation required."
                        ),
                    )
                )
        return issues

    async def _check_unprotected_positions(
        self,
        open_trades: list[TradeRow],
        brackets_by_trade: dict[UUID, list[BracketRow]],
    ) -> list[ReconciliationIssue]:
        """Trade with status='open' but no live stop AND no live TPs at IBKR.

        Catches the bdb706db pattern: parent filled, position open, but the
        exits were never placed (silent failure upstream). Post-migration
        145 we gate on trade.status='open' (rather than the dropped
        bracket_state column) and check IBKR-side broker status for each
        bracket's child legs.
        """
        issues: list[ReconciliationIssue] = []
        for t in open_trades:
            ticker = t.get("ticker") or ""
            if ticker not in self._contracts:
                continue
            if str(t.get("status") or "") != "open":
                continue
            remaining = int(t.get("remaining_quantity") or 0)
            if remaining <= 0:
                continue

            tid = t.get("id")
            if not isinstance(tid, UUID):
                continue
            tid_short = str(tid)[:8]
            brackets = brackets_by_trade.get(tid, [])
            # A bracket is "open" iff it has both child order ids set
            # (entry has been placed and SL+TP are alive at the broker).
            open_brackets = [
                b for b in brackets if b.get("ibkr_stop_order_id") or b.get("ibkr_tp_order_id")
            ]

            if not open_brackets:
                # No bracket protecting the position — naked outright.
                issues.append(
                    ReconciliationIssue(
                        kind="unprotected_position",
                        signature=f"unprotected_position:{tid_short}",
                        summary=(
                            f"Trade {tid_short} ({ticker}) {t.get('direction')} "
                            f"qty={remaining} — NO WORKING EXITS AT IBKR"
                        ),
                        detail=(
                            f"Trade {tid_short} is status=open with "
                            f"remaining_quantity={remaining}, but no open brackets "
                            f"exist for this trade. Position is naked."
                        ),
                    )
                )
                continue

            # Fetch each open bracket's entry+SL+TP broker status in parallel.
            oid_triples = [
                (
                    b.get("ibkr_entry_order_id"),
                    b.get("ibkr_stop_order_id"),
                    b.get("ibkr_tp_order_id"),
                )
                for b in open_brackets
            ]
            status_results = await asyncio.gather(
                *(
                    asyncio.gather(
                        self._ibkr.get_order_status(int(entry_oid))
                        if entry_oid
                        else _none_status(),
                        self._ibkr.get_order_status(int(stop_oid)) if stop_oid else _none_status(),
                        self._ibkr.get_order_status(int(tp_oid)) if tp_oid else _none_status(),
                    )
                    for entry_oid, stop_oid, tp_oid in oid_triples
                )
            )
            unprotected: list[dict[str, object]] = []
            for b, (entry_status, stop_status, tp_status) in zip(
                open_brackets, status_results, strict=True
            ):
                e_status = entry_status.get("status") if entry_status else None
                # A bracket whose entry never executed holds no contract — its
                # dead SL/TP are expected, not naked. This is the LMT
                # first-fill-wins shape (trade 77a83da6, 2026-06-15): a
                # multi-contract LMT entry decomposes into N qty=1 parents, and
                # when the first fills the sibling parents are cancelled. Their
                # already-placed SL/TP child ids linger on the bracket row, so
                # both children read Cancelled and the bracket would otherwise
                # look naked. Suppress only on positive "entry cancelled"
                # evidence — an absent (None) or Filled entry still falls
                # through to the genuine bdb706db naked-position detection.
                if e_status in _TERMINAL_UNFILLED_STATUSES:
                    continue
                s_status = stop_status.get("status") if stop_status else None
                t_status = tp_status.get("status") if tp_status else None
                # A Filled SL/TP means this bracket's contract was already
                # exited at IBKR via its native bracket child — the bracket
                # holds no position, so "neither child alive" is expected, not
                # naked. Trade 9e70be0f (2026-05-22) repeatedly paged because a
                # bracket whose TP had filled (sibling SL auto-cancelled) was
                # flagged unprotected while the live position lived entirely on
                # the other bracket, whose SL was alive the whole time.
                # (Each bracket carries one contract, so a Filled child closes
                # the whole bracket — no partial-fill residue to protect.)
                if s_status == _FILLED_STATUS or t_status == _FILLED_STATUS:
                    continue
                if s_status not in _ALIVE_STATUSES and t_status not in _ALIVE_STATUSES:
                    unprotected.append(
                        {
                            "tp_rank": b.get("tp_rank"),
                            "ibkr_stop_order_id": b.get("ibkr_stop_order_id"),
                            "ibkr_tp_order_id": b.get("ibkr_tp_order_id"),
                        }
                    )
            if not unprotected:
                continue

            issues.append(
                ReconciliationIssue(
                    kind="unprotected_position",
                    signature=f"unprotected_position:{tid_short}",
                    summary=(
                        f"Trade {tid_short} ({ticker}) {t.get('direction')} "
                        f"qty={remaining} — NO WORKING EXITS AT IBKR ({len(unprotected)} naked bracket(s))"
                    ),
                    detail=(
                        f"Trade {tid_short} is status=open with "
                        f"remaining_quantity={remaining}, but {len(unprotected)} "
                        f"of {len(open_brackets)} open brackets have neither SL "
                        f"nor TP alive at IBKR: {unprotected}"
                    ),
                )
            )
        return issues

    def _can_auto_close(self) -> bool:
        """True iff both auto-close dependencies were wired at construction."""
        return self._executions_repo is not None and self._trade_service is not None

    async def _maybe_auto_close(
        self,
        open_trades: list[TradeRow],
        ibkr_positions: list[BrokerPositionDict],
        issues: list[ReconciliationIssue],
    ) -> list[ReconciliationIssue]:
        """Drive the 15s-confirmed auto-close path for ghost trades.

        For each Keryx open trade that has no matching IBKR position:
        - First sighting: record _flat_first_seen_at[trade_id], let alerts fire.
        - After 15s of confirmed flatness: attempt match + auto-close.
          Successful close suppresses the now-stale ghost_trade /
          position_mismatch / unprotected_position alerts for this trade.
          Failed match emits a specific auto_close_* alert instead.

        Trades whose IBKR position reappears clear from the tracker so a
        subsequent flatness re-starts the 15s window from scratch.
        """
        ibkr_qty_by_ticker = {p["ticker"]: int(p.get("quantity") or 0) for p in ibkr_positions}

        flat_trades: list[TradeRow] = []
        ticker_open_count: dict[str, int] = {}
        for t in open_trades:
            ticker = t.get("ticker") or ""
            if ticker not in self._contracts:
                continue
            ticker_open_count[ticker] = ticker_open_count.get(ticker, 0) + 1
            if ibkr_qty_by_ticker.get(ticker, 0) == 0:
                flat_trades.append(t)

        active_flat_ids = {t["id"] for t in flat_trades}
        for tid in list(self._flat_first_seen_at.keys()):
            if tid not in active_flat_ids:
                del self._flat_first_seen_at[tid]

        now = datetime.now(timezone.utc)
        suppressed_signatures: set[str] = set()
        new_issues: list[ReconciliationIssue] = []

        for t in flat_trades:
            tid = t["id"]
            first_seen = self._flat_first_seen_at.setdefault(tid, now)
            elapsed = (now - first_seen).total_seconds()
            if elapsed < DEFAULT_AUTO_CLOSE_CONFIRM_SECONDS:
                continue

            ticker = t.get("ticker") or ""
            tid_short = str(tid)[:8]
            if ticker_open_count.get(ticker, 0) > 1:
                new_issues.append(
                    ReconciliationIssue(
                        kind="auto_close_ambiguous",
                        signature=f"auto_close_ambiguous:{ticker}",
                        summary=(
                            f"Auto-close blocked: {ticker_open_count[ticker]} open trades on "
                            f"{ticker}, can't safely attribute manual fills"
                        ),
                        detail=(
                            f"Multiple open Keryx trades on {ticker} while IBKR is flat. "
                            f"Trade {tid_short} not auto-closed to avoid misattribution. "
                            f"Manual reconciliation needed."
                        ),
                    )
                )
                continue

            outcome = await self._try_auto_close_one(t)
            if outcome is None:
                suppressed_signatures.update(
                    {
                        f"ghost_trade:{tid_short}",
                        f"unprotected_position:{tid_short}",
                        f"position_mismatch:{ticker}",
                    }
                )
                self._flat_first_seen_at.pop(tid, None)
            else:
                new_issues.append(outcome)

        if suppressed_signatures:
            issues = [i for i in issues if i.signature not in suppressed_signatures]

        return issues + new_issues

    async def _try_auto_close_one(self, trade: TradeRow) -> Optional[ReconciliationIssue]:
        """Match unattributed fills and close the trade.

        Returns None on success (caller suppresses related alerts).
        Returns a specific auto_close_* issue when the path can't safely
        complete (qty mismatch, no fills found, broker cancel failure).
        """
        assert self._executions_repo is not None
        assert self._trade_service is not None

        tid = trade["id"]
        tid_short = str(tid)[:8]
        ticker = str(trade.get("ticker") or "")
        contract_ticker = trade.get("contract_ticker")
        direction = str(trade.get("direction") or "")
        opened_at = trade.get("opened_at")
        if not isinstance(opened_at, datetime):
            log_error(
                f"_try_auto_close_one: trade {tid_short} missing opened_at; cannot bound fill query"
            )
            return ReconciliationIssue(
                kind="auto_close_no_fills",
                signature=f"auto_close_no_fills:{tid_short}",
                summary=f"Auto-close blocked: trade {tid_short} missing opened_at",
                detail="Cannot run fill query without trade.opened_at.",
            )

        # Defense-in-depth: race-stuck recovery.
        # When Keryx-tracked partial exits already cover the full initial
        # quantity but the trade itself never finalized (e.g. a future
        # regression of the partial-close race that #1+#2 closed in
        # commit 7209e7e4), finalize from the existing trade_exits without
        # consulting ibkr_executions at all.
        initial_qty = int(trade.get("initial_quantity") or 0)
        exits_sum = await self._trade_repo.sum_exit_quantities(tid)
        if initial_qty > 0 and exits_sum >= initial_qty:
            recovered = await self._trade_service.close_from_existing_exits(tid)
            if recovered is not None:
                log_info(
                    f"Auto-closed trade {tid_short} from existing trade_exits — "
                    f"race-stuck recovery (sum={exits_sum}, initial={initial_qty})"
                )
                return None
            # Fall through to the fills path if recovery couldn't finalize.

        fills = await self._executions_repo.get_attributable_close_fills(
            trade_id=tid,
            contract_ticker=contract_ticker if isinstance(contract_ticker, str) else None,
            ticker=ticker,
            direction=direction,
            since=opened_at,
        )
        if not fills:
            return ReconciliationIssue(
                kind="auto_close_no_fills",
                signature=f"auto_close_no_fills:{tid_short}",
                summary=f"Auto-close blocked: no manual fills found for trade {tid_short}",
                detail=(
                    f"Trade {tid_short} ({ticker} {direction}) has been flat at IBKR for "
                    f">{DEFAULT_AUTO_CLOSE_CONFIRM_SECONDS}s but no unattributed closing "
                    f"fills found in ibkr_executions. Manual SQL needed."
                ),
            )

        expected_qty = int(trade.get("remaining_quantity") or trade.get("initial_quantity") or 0)
        actual_qty = sum(float(f["quantity"]) for f in fills)
        if abs(actual_qty - expected_qty) > 0.0001:
            return ReconciliationIssue(
                kind="auto_close_qty_mismatch",
                signature=f"auto_close_qty_mismatch:{tid_short}",
                summary=(
                    f"Auto-close blocked: qty mismatch on trade {tid_short} "
                    f"(expected {expected_qty}, fills sum {actual_qty:g})"
                ),
                detail=(
                    f"Trade {tid_short} expects {expected_qty} contracts to close but "
                    f"unattributed fills sum to {actual_qty:g}. This is unexpected and "
                    f"likely indicates a bug — investigate before manual reconciliation."
                ),
            )

        result = await self._trade_service.close_from_manual_fills(tid, fills)
        if result is None:
            return ReconciliationIssue(
                kind="auto_close_no_fills",
                signature=f"auto_close_no_fills:{tid_short}",
                summary=f"Auto-close failed for trade {tid_short}",
                detail=(
                    "Match found but TradeService.close_from_manual_fills returned None. "
                    "Likely race or broker-cancel failure; check API logs."
                ),
            )

        log_info(
            f"Auto-closed trade {tid_short} from {len(fills)} manual fill(s) — "
            f"reconciler self-healed after user manually flattened at IBKR"
        )
        return None

    async def _check_phantom_pending_entries(
        self,
        ibkr_positions: list[BrokerPositionDict],
        ibkr_orders: list[BrokerOpenOrderDict],
    ) -> list[ReconciliationIssue]:
        """Detect and clean up trades stuck in status='pending' whose entry
        never acked at IBKR (zombie-socket placement).

        Classification by IBKR truth — the only safe discriminator, since a
        legit resting entry (operator LMT below market, unfilled MKT) is also
        status='pending', manual=False, bound to an oid:
          1. Entry oid live in get_open_orders → working, never a phantom.
          2. A position exists for the contract:
             a. Entry NOT provably dead (filled / unknown in the mirror) → it
                may have filled with a lost promotion event, so the position
                could be ours. NEVER cancel; page (no-naked-cancel).
             b. Every entry leg terminal/unfilled in the ibkr_orders mirror →
                the entry never opened a contract, so the position is another
                trade's. Reconcile the stuck row to 'cancelled' silently (no
                page) — the operator's own cancel just never reached the DB.
          3. No working entry AND no position → phantom. After the confirm
             window, auto-cancel + priority-1 notify.

        Requires a wired trade_service (the cancel path); otherwise inert.
        """
        if self._trade_service is None:
            return []

        candidates = await self._trade_repo.get_pending_trades_older_than(
            PHANTOM_PENDING_AGE_SECONDS
        )
        candidate_ids = {t["id"] for t in candidates if isinstance(t.get("id"), UUID)}
        # Prune the confirm tracker so a trade that filled (no longer a
        # candidate) restarts its window if it ever re-phantoms.
        for stale_id in list(self._phantom_first_seen_at.keys()):
            if stale_id not in candidate_ids:
                del self._phantom_first_seen_at[stale_id]
        if not candidates:
            return []

        working_oids = {int(o["order_id"]) for o in ibkr_orders}
        pos_by_ticker = {p["ticker"]: int(p["quantity"]) for p in ibkr_positions}

        now = datetime.now(timezone.utc)
        issues: list[ReconciliationIssue] = []
        for trade in candidates:
            tid = trade.get("id")
            if not isinstance(tid, UUID):
                continue
            tid_short = str(tid)[:8]
            ticker = str(trade.get("ticker") or "")
            entry_oid = trade.get("entry_ibkr_order_id")

            if isinstance(entry_oid, int) and entry_oid in working_oids:
                self._phantom_first_seen_at.pop(tid, None)
                continue

            if pos_by_ticker.get(ticker, 0) != 0:
                if not await self._entry_definitively_unfilled(tid, entry_oid):
                    # Entry may have filled with a lost promotion event, so the
                    # position could be ours. No-naked-cancel: page, never cancel.
                    self._phantom_first_seen_at.pop(tid, None)
                    issues.append(
                        ReconciliationIssue(
                            kind="phantom_pending_has_position",
                            signature=f"phantom_pending_has_position:{tid_short}",
                            summary=(
                                f"Pending trade {tid_short} ({ticker}) has no working entry at "
                                f"IBKR but a {ticker} position exists — possible lost fill"
                            ),
                            detail=(
                                f"Trade {tid_short} is status=pending with entry "
                                f"ibkr_order_id={entry_oid} not live at IBKR, yet IBKR holds a "
                                f"{ticker} position ({pos_by_ticker.get(ticker)}). NOT cancelling: "
                                f"the entry may have filled and the promotion event been lost. "
                                f"Investigate and reconcile manually."
                            ),
                        )
                    )
                    continue
                # The durable ibkr_orders mirror proves every entry leg is
                # terminal/unfilled at IBKR — the entry never opened a contract,
                # so the ticker position belongs to a DIFFERENT trade. This is a
                # manual LMT the operator cancelled whose DB status was never
                # flipped (2026-06-16 81310e52, which paged every cadence).
                # Reconcile the stuck row to 'cancelled' silently — it's the
                # operator's own action, not an incident — and skip the page.
                # Broker-order cancel runs first (a no-op here; the legs are
                # already terminal) to keep the cancel-before-flip invariant. No
                # confirm window: a terminal status cannot race an in-flight fill.
                self._phantom_first_seen_at.pop(tid, None)
                await self._cancel_phantom_broker_orders(tid, tid_short)
                try:
                    await self._trade_repo.cancel_trade(tid)
                    log_info(
                        f"Phantom-pending {tid_short} ({ticker}) reconciled to cancelled — "
                        f"entry terminal/unfilled at IBKR; the open {ticker} position is "
                        f"another trade's. No lost fill."
                    )
                except Exception as e:  # noqa: BLE001 — per-trade isolation
                    log_error(f"phantom-pending reconcile-cancel failed for trade {tid_short}: {e}")
                continue

            first_seen = self._phantom_first_seen_at.setdefault(tid, now)
            if (now - first_seen).total_seconds() < PHANTOM_PENDING_CONFIRM_SECONDS:
                continue
            # Cancel any broker orders still bound to this phantom BEFORE the DB
            # flip. A true phantom has nothing live (no-op); but if the
            # classification is wrong — a live resting bracket the open-orders
            # fetch still missed — this prevents orphaning it at IBKR (the
            # 2026-06-16 dea8ba67 incident, where the trade flipped to cancelled
            # while two BUY LMT + their brackets stayed live). Naked-safe: the
            # no-position branch above already ruled out a stranded position.
            await self._cancel_phantom_broker_orders(tid, tid_short)
            try:
                await self._trade_repo.cancel_trade(tid)
            except Exception as e:  # noqa: BLE001 — per-trade isolation
                log_error(f"phantom-pending cancel failed for trade {tid_short}: {e}")
                continue
            self._phantom_first_seen_at.pop(tid, None)
            await self._notify_phantom_cancelled(trade)
        return issues

    @staticmethod
    def _entry_row_terminal_unfilled(row: Optional[IbkrOrderRow]) -> bool:
        """True iff a durable ibkr_orders mirror row proves the entry is
        terminal with zero fills (Cancelled / ApiCancelled / Inactive,
        filled_qty 0) — i.e. it never opened a contract. False on a missing
        row or any non-proof, so callers stay conservative."""
        if row is None:
            return False
        if str(row.get("status") or "") not in _TERMINAL_UNFILLED_STATUSES:
            return False
        return float(row.get("filled_qty") or 0) == 0

    async def _check_quantity_overbooked(
        self,
        open_trades: list[TradeRow],
        brackets_by_trade: dict[UUID, list[BracketRow]],
    ) -> None:
        """Drop quantity for brackets whose entry is terminal-unfilled at IBKR.

        Backstop for the reactive rejection handler
        (``IBKROrdersReconciliationService._maybe_abandon_rejected_entry``) and
        the promotion-time drop (``BracketController._maybe_promote_trade_to_open``):
        if both missed the event (e.g. a process restart between the entry fill
        and the rejection), an open trade keeps a phantom contract that never
        opened. Resolve it from the durable ibkr_orders mirror — the same proof
        source as the phantom-pending path — and abandon each still-unaccounted
        dead entry. Idempotent (CAS marker), so it no-ops once handled.
        """
        if self._ibkr_orders_repo is None:
            return
        # Gather candidate dead brackets (entry not yet abandoned) across ALL
        # open trades, then resolve their broker truth in ONE mirror query —
        # one round-trip per tick, not one per open trade.
        candidates: list[tuple[UUID, BracketRow, int]] = []
        for trade in open_trades:
            trade_id = trade.get("id")
            if not isinstance(trade_id, UUID):
                continue
            for bracket in brackets_by_trade.get(trade_id, []):
                oid = bracket.get("ibkr_entry_order_id")
                if (
                    bracket.get("entry_abandoned_at") is None
                    and isinstance(bracket.get("id"), UUID)
                    and isinstance(oid, int)
                ):
                    candidates.append((trade_id, bracket, oid))
        if not candidates:
            return
        mirror = await self._ibkr_orders_repo.get_by_order_ids(
            sorted({oid for _, _, oid in candidates})
        )
        for trade_id, bracket, oid in candidates:
            if not self._entry_row_terminal_unfilled(mirror.get(oid)):
                continue
            try:
                new_initial = await self._trade_repo.abandon_bracket_entry(trade_id, bracket["id"])
            except Exception as e:  # noqa: BLE001 — per-bracket isolation
                log_error(
                    f"quantity_overbooked: abandon failed trade={trade_id} "
                    f"bracket={bracket['id']}: {e}"
                )
                continue
            if new_initial is None:
                continue
            log_info(
                f"quantity_overbooked: dropped dead entry bracket "
                f"{str(bracket['id'])[:8]} (oid={oid}) from open trade "
                f"{str(trade_id)[:8]}; initial_quantity → {new_initial} — "
                f"backstop for a missed rejection event"
            )

    async def _entry_definitively_unfilled(
        self, trade_id: UUID, fallback_entry_oid: object
    ) -> bool:
        """True iff EVERY entry leg of the trade is terminal-unfilled at IBKR
        (Cancelled / ApiCancelled / Inactive, filled_qty 0) per the durable
        ibkr_orders mirror — proof the entry never opened a contract, so any
        ticker position must belong to a different trade.

        Reads the persisted mirror, NOT IBKRClient.get_order_status: the latter
        reads the in-memory trades cache, which drops cancelled/filled orders
        after a reconnect (the same blindness behind the dea8ba67 incident) and
        so cannot distinguish 'Cancelled' from 'unknown'.

        Conservative by construction — returns False whenever the proof is
        incomplete (no mirror wired, no entry oids, an entry with no mirror row,
        or any leg not terminal-unfilled). The caller keeps paging on False,
        preserving the genuine lost-fill safety net.
        """
        if self._ibkr_orders_repo is None:
            return False
        entry_oids: set[int] = set()
        try:
            brackets = await self._trade_repo.get_brackets_for_trade(trade_id)
        except Exception as e:  # noqa: BLE001 — fall back to the candidate oid
            log_warning(f"phantom-pending {str(trade_id)[:8]}: bracket fetch failed: {e}")
            brackets = []
        for b in brackets:
            oid = b.get("ibkr_entry_order_id")
            if oid:
                entry_oids.add(int(oid))
        if not entry_oids and isinstance(fallback_entry_oid, int):
            entry_oids.add(fallback_entry_oid)
        if not entry_oids:
            return False
        mirror = await self._ibkr_orders_repo.get_by_order_ids(sorted(entry_oids))
        return all(self._entry_row_terminal_unfilled(mirror.get(oid)) for oid in entry_oids)

    async def _cancel_phantom_broker_orders(self, trade_id: UUID, tid_short: str) -> None:
        """Best-effort cancel of every broker order bound to a phantom trade's
        brackets (entry + SL + TP). Never raises — a cancel failure must not
        block the DB cleanup, since a genuine phantom has nothing live anyway."""
        if self._ibkr is None or not self._ibkr.is_connected():
            return
        try:
            brackets = await self._trade_repo.get_brackets_for_trade(trade_id)
        except Exception as e:  # noqa: BLE001 — cleanup must not break the loop
            log_warning(f"phantom-pending {tid_short}: bracket fetch failed: {e}")
            return
        oids: set[int] = set()
        for b in brackets:
            for key in ("ibkr_entry_order_id", "ibkr_stop_order_id", "ibkr_tp_order_id"):
                oid = b.get(key)
                if isinstance(oid, int):
                    oids.add(oid)
        for oid in sorted(oids):
            try:
                await self._ibkr.cancel_order(oid)
            except Exception as e:  # noqa: BLE001 — per-order isolation
                log_warning(f"phantom-pending {tid_short}: cancel_order({oid}) failed: {e}")

    async def _notify_phantom_cancelled(self, trade: TradeRow) -> None:
        """Priority-1 'Phantom pending auto-cancelled' push; never raises (a
        push failure must not roll back a cancel that already committed)."""
        tid_short = str(trade.get("id"))[:8]
        ticker = trade.get("ticker") or "?"
        direction = trade.get("direction") or ""
        entry_oid = trade.get("entry_ibkr_order_id")
        log_info(
            f"Phantom pending trade {tid_short} ({ticker} {direction}) auto-cancelled — "
            f"entry ibkr_order_id={entry_oid} never reached IBKR (no working order, no "
            f"position). Likely a placeOrder into a half-open socket."
        )
        try:
            await send_push(
                title="Phantom pending auto-cancelled",
                message=(
                    f"Trade {tid_short} ({ticker} {direction}) was stuck pending with entry "
                    f"order {entry_oid} that never reached IBKR (zombie socket). No position "
                    f"existed; the trade has been cancelled. Check API logs around the "
                    f"original placement."
                ),
                channel="trades",
                priority=1,
            )
        except Exception as e:  # noqa: BLE001 — push must not block the loop
            log_error(f"Pushover send failed during phantom-pending cancel: {e}")

    async def _collect_known_order_ids(
        self,
        open_trades: list[TradeRow],
        brackets_by_trade: dict[UUID, list[BracketRow]],
    ) -> set[str]:
        """All IBKR order IDs Keryx considers 'owned' across open trades.

        Walks per-bracket ibkr_*_order_id columns plus Keryx-issued exit
        order ids from keryx_orders (order_role='exit'). Post-migration
        145 replaces the dropped trades.exit_order_ids[] array.

        When _trade_service is not wired (e.g., the reconciler is running in
        a context that doesn't need the full service graph), only the
        per-bracket ids are returned — the exit-leg walk is skipped.
        """
        known: set[str] = set()
        for t in open_trades:
            tid = t.get("id")
            if not isinstance(tid, UUID):
                continue
            # keryx_orders exit legs — requires trade_service wiring.
            if self._trade_service is not None:
                keryx_legs = await self._trade_service.repos.keryx_orders.get_for_trade(tid)
                for leg in keryx_legs:
                    if leg.get("order_role") != "exit":
                        continue
                    oid = leg.get("ibkr_order_id")
                    if oid is not None:
                        known.add(str(oid))
            # Per-bracket entry/SL/TP ids
            for b in brackets_by_trade.get(tid, []):
                for key in (
                    "ibkr_entry_order_id",
                    "ibkr_stop_order_id",
                    "ibkr_tp_order_id",
                ):
                    bracket_oid = b.get(key)
                    if bracket_oid:
                        known.add(str(bracket_oid))
        return known


async def _none_status() -> None:
    """Awaitable that resolves to None — gather-friendly placeholder for
    the absent leg in `_check_stale_references`'s paired SL/TP lookup."""
    return None
