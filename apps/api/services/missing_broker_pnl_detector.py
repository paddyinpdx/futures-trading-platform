"""Detector for dropped IBKR CommissionReports.

IBKR occasionally fails to deliver the ``commissionReportEvent`` for a
closing fill (seen on trade baf60349, 2026-06-02). When that happens the
fill's ``commission`` and ``realized_pnl`` stay NULL/0, and because the
dashboard prefers broker truth (``SUM(ibkr_executions.realized_pnl)``) over
Keryx's points math, the P&L is understated. A *full* dropout (every closing
fill missing) displays a real winner as $0; a *partial* dropout (only some
closing fills missing — trade cc593d7c, 2026-06-04) understates by the lost
slice's share while the sum stays non-zero. The report is unrecoverable — a
same-day ``reqExecutions`` re-fetch returns an empty CommissionReport — so
the durable repair is a manual UPDATE reconstructing realized_pnl from the
known fills.

This detector makes the silent failure loud. It polls for the fingerprint —
a *closing* fill with no commission, which is an unambiguous "report never
arrived" signal (every real fill is charged commission) — and pushes a
notification so the operator can apply the repair instead of catching it by
eye. Keying on the closing side catches both full and partial dropouts and
ignores entry-side drops (entries realize nothing).

The read-model (``get_trade_pnl_dollars``) independently falls back to points
math when ``ibkr_pnl_incomplete`` flags the same closing-side signal, so the
card self-corrects immediately; this detector still fires so the operator
repairs the durable record that broker-truth aggregates (``get_daily_pnl``)
read directly.
"""

import asyncio
from typing import Optional
from uuid import UUID

from domain.types import MissingBrokerPnlRow
from repositories.ibkr_executions import IbkrExecutionsRepository
from services.pushover_service import send_push
from utils.logger import log_error, log_info, log_warning

DEFAULT_POLL_SECONDS = 300
# Reports arrive seconds-to-minutes after the fill; only flag trades closed
# longer ago than this, so a delayed report isn't mistaken for a dropped one.
DEFAULT_GRACE_MINUTES = 15
# Upper bound on the scan window so we don't re-examine ancient history; also
# bounds how far back a process restart can re-alert.
DEFAULT_LOOKBACK_HOURS = 24
# Below this the trade is indistinguishable from a true scratch (whose
# realized_pnl is legitimately ~0), so we don't flag it.
DEFAULT_MIN_ABS_POINTS = 2.0


class MissingBrokerPnlDetector:
    def __init__(self, executions_repo: IbkrExecutionsRepository) -> None:
        self._exec_repo = executions_repo
        self._stop_event = asyncio.Event()
        self._task: Optional[asyncio.Task[None]] = None
        self._alerted: set[UUID] = set()

    def start(self, *, poll_seconds: int = DEFAULT_POLL_SECONDS) -> None:
        """Start the background poll loop. Idempotent."""
        self._stop_event.clear()
        if not self._task or self._task.done():
            self._task = asyncio.create_task(
                self._run_loop(poll_seconds),
                name="missing-broker-pnl-detector-loop",
            )
        log_info(f"MissingBrokerPnlDetector started (poll={poll_seconds}s)")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is None:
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
                await self.run_once()
            except Exception as e:  # noqa: BLE001 - loop must not die
                log_error(f"MissingBrokerPnlDetector tick failed: {e}")
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=poll_seconds)
            except asyncio.TimeoutError:
                pass

    async def run_once(
        self,
        *,
        grace_minutes: int = DEFAULT_GRACE_MINUTES,
        lookback_hours: int = DEFAULT_LOOKBACK_HOURS,
        min_abs_points: float = DEFAULT_MIN_ABS_POINTS,
    ) -> list[MissingBrokerPnlRow]:
        """One detection pass. Alerts once per trade per process lifetime."""
        suspects = await self._exec_repo.find_closed_trades_missing_broker_pnl(
            grace_minutes=grace_minutes,
            lookback_hours=lookback_hours,
            min_abs_points=min_abs_points,
        )
        fresh = [s for s in suspects if s["id"] not in self._alerted]
        for s in fresh:
            self._alerted.add(s["id"])
            await self._alert(s)
        return fresh

    async def _alert(self, trade: MissingBrokerPnlRow) -> None:
        tid = str(trade["id"])
        ticker = trade["ticker"]
        points = float(trade["pnl_points"] or 0)
        log_warning(
            f"Missing broker P&L: trade {tid} ({ticker}, {points:+.2f}pts) has IBKR "
            "fills but realized_pnl=0 — likely a dropped CommissionReport. Repair "
            "manually (see trade baf60349, 2026-06-02)."
        )
        try:
            await send_push(
                title="⚠️ Missing broker P&L",
                message=(
                    f"{ticker} trade closed {points:+.2f}pts but IBKR reported $0 "
                    f"realized — likely a dropped commission report. Trade {tid[:8]} "
                    "needs a manual P&L repair."
                ),
                channel="trades",
                priority=1,
            )
        except Exception as e:  # noqa: BLE001 - push must never break the loop
            log_error(f"MissingBrokerPnlDetector push failed for {tid}: {e}")
