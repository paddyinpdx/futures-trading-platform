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

Motivated by the Apr 24 orphan-TP leak that left a phantom −2 short for ~50
minutes without Keryx noticing. Check #3 (orphan order) is the specific signal
that would have caught that within 5 minutes. Check #5 was added Apr 28 after
trade bdb706db opened naked for ~50 minutes.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable, Literal, Optional

from brokers.ibkr.client import IBKRClient
from domain.types import BrokerOpenOrderDict, BrokerPositionDict, TradeRow, parse_tp_order_ids
from repositories.trades import TradeRepository
from services.pushover_service import send_push
from utils.logger import log_error, log_info

IssueKind = Literal[
    "position_mismatch", "ghost_trade", "orphan_order", "stale_ref", "unprotected_position"
]

# IBKR statuses that mean "the order is currently working/protective at the broker."
_ALIVE_STATUSES = ("Submitted", "PreSubmitted", "PendingSubmit", "ApiPending")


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


class IBKRReconciliationService:
    def __init__(
        self,
        ibkr_client: IBKRClient,
        trade_repo: TradeRepository,
        contracts: Iterable[str] = DEFAULT_CONTRACTS,
    ) -> None:
        self._ibkr = ibkr_client
        self._trade_repo = trade_repo
        self._contracts = set(contracts)
        self._last_alerted_at: dict[str, datetime] = {}
        self._acked_until: dict[str, datetime] = {}
        self._stop_event = asyncio.Event()
        self._task: Optional[asyncio.Task[None]] = None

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

        issues: list[ReconciliationIssue] = []
        issues.extend(self._check_position_mismatch(open_trades, ibkr_positions))
        issues.extend(self._check_ghost_trades(open_trades, ibkr_positions))
        issues.extend(self._check_orphan_orders(active_trades, ibkr_orders))
        issues.extend(await self._check_stale_references(open_trades))
        issues.extend(await self._check_unprotected_positions(open_trades))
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
    ) -> None:
        """Start the background poll loop. Idempotent."""
        if self._task and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(
            self._run_loop(poll_seconds, alert_cadence_seconds, confirm_delay_seconds),
            name="ibkr-reconciliation-loop",
        )
        log_info(
            f"IBKRReconciliationService started (poll={poll_seconds}s, "
            f"cadence={alert_cadence_seconds}s, confirm_delay={confirm_delay_seconds}s)"
        )

    async def stop(self) -> None:
        self._stop_event.set()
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
                log_info(f"Reconciliation issue resolved: {sig}")

        for issue in issues:
            if self._is_acked(issue.signature, now):
                continue
            last = self._last_alerted_at.get(issue.signature)
            if last and (now - last).total_seconds() < alert_cadence_seconds:
                continue
            await self._send_alert(issue)
            self._last_alerted_at[issue.signature] = now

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
            qty = int(t.get("remaining_quantity") or t.get("quantity") or 0)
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

    def _check_orphan_orders(
        self,
        open_trades: list[TradeRow],
        ibkr_orders: list[BrokerOpenOrderDict],
    ) -> list[ReconciliationIssue]:
        known_oids = self._collect_known_order_ids(open_trades)
        issues: list[ReconciliationIssue] = []
        for o in ibkr_orders:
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
        self, open_trades: list[TradeRow]
    ) -> list[ReconciliationIssue]:
        issues: list[ReconciliationIssue] = []
        for t in open_trades:
            tid_short = str(t.get("id"))[:8]
            stop_oid = t.get("stop_order_id")
            if stop_oid:
                status = await self._ibkr.get_order_status(int(stop_oid))
                if status and status.get("status") in ("Cancelled", "Filled"):
                    issues.append(
                        ReconciliationIssue(
                            kind="stale_ref",
                            signature=f"stale_ref:{tid_short}:stop:{stop_oid}",
                            summary=(
                                f"Trade {tid_short} stop order {stop_oid} is "
                                f"{status['status']} but trade still open"
                            ),
                            detail=(
                                f"Keryx trade {tid_short} references "
                                f"stop_order_id={stop_oid} as live, but IBKR "
                                f"reports it {status['status']}."
                            ),
                        )
                    )
            for oid in _safe_tp_oids(t.get("tp_order_ids")):
                status = await self._ibkr.get_order_status(int(oid))
                if status and status.get("status") == "Cancelled":
                    issues.append(
                        ReconciliationIssue(
                            kind="stale_ref",
                            signature=f"stale_ref:{tid_short}:tp:{oid}",
                            summary=(
                                f"Trade {tid_short} TP {oid} is Cancelled "
                                f"but still tracked in tp_order_ids"
                            ),
                            detail=(
                                f"Keryx trade {tid_short} tracks tp_order_id={oid} "
                                f"but IBKR reports it Cancelled."
                            ),
                        )
                    )
        return issues

    async def _check_unprotected_positions(
        self, open_trades: list[TradeRow]
    ) -> list[ReconciliationIssue]:
        """Open trade in bracket_state=open with no live stop AND no live TPs.

        Catches the bdb706db pattern: parent filled, position open, but the
        exits were never placed (silent CAS failure upstream). The other 4
        checks all stay silent because:
          - position_mismatch: Keryx remaining_quantity matches IBKR net
          - ghost_trade: IBKR has the position, so it's not ghosted
          - orphan_order: there are no orders to flag
          - stale_ref: stop_order_id was never set, nothing to look up

        Skips transient bracket states (pending, awaiting_entry, placing_exits,
        modifying, closing) because those legitimately have brief unprotected
        windows during state transitions; alerting on them would be noise.
        """
        issues: list[ReconciliationIssue] = []
        for t in open_trades:
            ticker = t.get("ticker") or ""
            if ticker not in self._contracts:
                continue
            if str(t.get("bracket_state") or "") != "open":
                continue
            remaining = int(t.get("remaining_quantity") or 0)
            if remaining <= 0:
                continue

            stop_oid = t.get("stop_order_id")
            stop_alive = await self._order_is_alive(stop_oid) if stop_oid else False
            tp_oids = _safe_tp_oids(t.get("tp_order_ids"))
            any_tp_alive = False
            for oid in tp_oids:
                if await self._order_is_alive(oid):
                    any_tp_alive = True
                    break

            if stop_alive or any_tp_alive:
                continue

            tid_short = str(t.get("id"))[:8]
            issues.append(
                ReconciliationIssue(
                    kind="unprotected_position",
                    signature=f"unprotected_position:{tid_short}",
                    summary=(
                        f"Trade {tid_short} ({ticker}) {t.get('direction')} "
                        f"qty={remaining} — NO WORKING EXITS AT IBKR"
                    ),
                    detail=(
                        f"Trade {tid_short} is bracket_state=open with "
                        f"remaining_quantity={remaining}, but neither its "
                        f"stop_order_id ({stop_oid}) nor any of its tp_order_ids "
                        f"({tp_oids or '[]'}) is alive at IBKR. Position is naked."
                    ),
                )
            )
        return issues

    async def _order_is_alive(self, order_id: str | int | None) -> bool:
        """True iff IBKR reports order_id as currently working/protective."""
        if not order_id:
            return False
        status = await self._ibkr.get_order_status(int(order_id))
        return bool(status and status.get("status") in _ALIVE_STATUSES)

    @staticmethod
    def _collect_known_order_ids(open_trades: list[TradeRow]) -> set[str]:
        known: set[str] = set()
        for t in open_trades:
            for k in ("entry_order_id", "stop_order_id"):
                v = t.get(k)
                if v:
                    known.add(str(v))
            for v in t.get("exit_order_ids") or []:
                if v:
                    known.add(str(v))
            known.update(_safe_tp_oids(t.get("tp_order_ids")))
        return known


def _safe_tp_oids(raw: object) -> list[str]:
    """Extract TP order-id keys, swallowing corrupt JSON.

    The reconciliation loop must never die on malformed DB rows; a stray
    exception on one trade's tp_order_ids would mask mismatches on every
    other trade in the same cycle. Shared ``parse_tp_order_ids`` lets the
    JSONDecodeError propagate — here we downgrade it to "no TPs known",
    the same effect as an empty dict for reconciliation purposes.
    """
    try:
        return [str(k) for k in parse_tp_order_ids(raw).keys()]
    except (ValueError, TypeError):
        return []
