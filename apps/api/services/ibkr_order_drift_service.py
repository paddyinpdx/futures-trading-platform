"""
IBKR Order Drift Service

Polls IBKR open orders on a fast cadence (~5s) and writes broker truth back
to Keryx's view when stop-loss prices drift. IBKR is the source of truth.

Why this exists: today's reconciler runs every 60s and only flags orphans /
unprotected positions; it doesn't sync DB stop prices to broker truth.
That left trade aac28ad7 (2026-05-08) with a wrong stop in
``trade.exit_settings.stop_loss.price`` — the slippage-correction code
wrote the new stop value to the DB but the corresponding ``request_modify``
was rejected (bracket_state=awaiting_entry race), so Keryx's view
diverged from IBKR. Later monitoring fired a phantom stop_loss exit on
the wrong DB stop, corrupting the trade.

Scope (first cut): stop-price drift only. TP-price drift can follow.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Optional

from domain.types import BracketRow, BrokerOpenOrderDict, TradeRow
from utils.logger import log_error, log_info, log_warning

if TYPE_CHECKING:
    from brokers.ibkr.client import IBKRClient
    from repositories.trades import TradeRepository


# Faster than the reconciler (60s) because drift correction is cheap and
# the cost of acting on stale DB truth is real (phantom stop exits).
DEFAULT_DRIFT_POLL_SECONDS = 5

# States where the bracket's persisted price is the authoritative target
# Keryx is currently tracking. ``modifying`` is excluded — IBKR transiently
# disagrees while a request_modify is in flight. ``awaiting_entry`` is
# included so that drift detected against a child placed but not yet
# triggered still resolves cleanly (e.g., manual TWS edit before fill).
SYNCABLE_BRACKET_STATES = {"open", "awaiting_entry", "degraded"}

# Tolerance for float comparison. Orders rounded to instrument tick on
# placement; anything below this is just float-encoding jitter.
DRIFT_TOLERANCE = 0.005


def _resolve_stored_stop(trade: TradeRow) -> Optional[float]:
    """Read the trade's currently-stored stop price."""
    import json

    raw = trade.get("exit_settings")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    if not isinstance(raw, dict):
        return None
    sl = raw.get("stop_loss")
    if not isinstance(sl, dict):
        return None
    price = sl.get("price")
    if not isinstance(price, (int, float, str)):
        return None
    try:
        return float(price)
    except (TypeError, ValueError):
        return None


class IBKROrderDriftService:
    """Background poller that syncs IBKR's stop-price truth back to Keryx."""

    def __init__(
        self,
        ibkr_client: "IBKRClient",
        trade_repo: "TradeRepository",
    ) -> None:
        self._ibkr = ibkr_client
        self._trade_repo = trade_repo
        self._stop_event = asyncio.Event()
        self._task: Optional[asyncio.Task[None]] = None

    def start(self, *, poll_seconds: int = DEFAULT_DRIFT_POLL_SECONDS) -> None:
        """Start the background poll loop. Idempotent."""
        if self._task and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._run_loop(poll_seconds), name="ibkr-order-drift-loop")
        log_info(f"IBKROrderDriftService started (poll={poll_seconds}s)")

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

    async def _run_loop(self, poll_seconds: int) -> None:
        while not self._stop_event.is_set():
            try:
                await self.sync_once()
            except Exception as e:  # noqa: BLE001 — loop must not die
                log_error(f"IBKROrderDriftService.sync_once failed: {e}")
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=poll_seconds)
            except asyncio.TimeoutError:
                pass

    async def sync_once(self) -> int:
        """Run one drift-detection pass; return the number of corrections applied."""
        if not self._ibkr or not self._ibkr.is_connected():
            return 0

        ibkr_orders = await self._ibkr.get_open_orders()
        if not ibkr_orders:
            return 0

        # Build a fast lookup: stop-side orders only (STP / STP_LMT). TP
        # drift is out of scope for this first cut.
        stop_orders_by_oid: dict[str, BrokerOpenOrderDict] = {}
        for order in ibkr_orders:
            order_type = (order.get("order_type") or "").upper()
            if "STP" not in order_type:
                continue
            aux = order.get("aux_price")
            if aux is None:
                continue
            stop_orders_by_oid[str(order["order_id"])] = order

        if not stop_orders_by_oid:
            return 0

        corrections = 0
        # Iterate active trades (open + pending — pending trades have a
        # server-side guard stop too in some configurations). For each
        # bracket on each trade, check if its stop has drifted.
        active_trades = await self._trade_repo.get_active_trades()
        for trade in active_trades:
            if trade.get("backtest_run_id"):
                continue
            tid = trade.get("id")
            if tid is None:
                continue
            brackets = await self._trade_repo.get_brackets_for_trade(tid)
            for bracket in brackets:
                bracket_state = str(bracket.get("bracket_state") or "")
                if bracket_state not in SYNCABLE_BRACKET_STATES:
                    continue
                stop_oid = bracket.get("stop_order_id")
                if not stop_oid:
                    continue
                ibkr_order = stop_orders_by_oid.get(str(stop_oid))
                if ibkr_order is None:
                    continue  # stop already cancelled/filled at IBKR
                broker_aux = ibkr_order.get("aux_price")
                if broker_aux is None:
                    continue

                stored = _resolve_stored_stop(trade)
                if stored is None:
                    continue
                if abs(float(broker_aux) - stored) <= DRIFT_TOLERANCE:
                    continue

                if await self._apply_stop_drift_correction(
                    trade, bracket, stored, float(broker_aux)
                ):
                    corrections += 1

        return corrections

    async def _apply_stop_drift_correction(
        self,
        trade: TradeRow,
        bracket: BracketRow,
        stored_price: float,
        broker_price: float,
    ) -> bool:
        """Write IBKR's stop price back to Keryx; return True on success."""
        tid = trade.get("id")
        if tid is None:
            return False
        try:
            await self._trade_repo.update_trade_stop_price(tid, broker_price)
        except Exception as e:  # noqa: BLE001 - per-correction failure must not block others
            log_error(f"IBKROrderDriftService: failed to write stop drift for trade {tid}: {e}")
            return False
        log_warning(
            f"IBKR drift corrected: trade {str(tid)[:8]} "
            f"bracket target_index={bracket.get('target_index')} "
            f"stop ${stored_price:.2f} → ${broker_price:.2f} "
            f"(IBKR is source of truth)"
        )
        return True
