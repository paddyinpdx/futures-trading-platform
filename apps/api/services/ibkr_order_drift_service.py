"""
IBKR Order Drift Service

Polls IBKR open orders on a fast cadence (~5s) and writes broker truth back
to Keryx's view when stop or TP prices drift. IBKR is the source of truth.

Why this exists: today's reconciler runs every 60s and only flags orphans /
unprotected positions; it doesn't sync DB prices to broker truth.

Two regression cases drove this:

  1. Trade aac28ad7 (2026-05-08): the slippage-correction code wrote a new
     stop value to ``trade.exit_settings.stop_loss.price`` but the
     corresponding ``request_modify`` was rejected (bracket_state=
     awaiting_entry race). Keryx saw the new stop, IBKR kept the old one.
     Later monitoring fired a phantom stop_loss exit on the wrong DB stop.

  2. Trade 3dc801cd (2026-05-08): user modified TP via the IBKR mobile app
     (29431 → 29350 on bracket 1). Keryx's exit_settings still showed the
     pre-modify points-derived target — the trade card displayed a value
     that no longer matched the live TP order.

Both cases are the same pattern: IBKR holds truth, Keryx's view drifts.
This poller closes that gap on a 5s cadence by reading every active
bracket's stop and TP order at IBKR and writing its price back to the DB
when it diverges from the trade's stored value.
"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Optional, cast

from domain.types import BracketRow, BrokerOpenOrderDict, TargetDict, TradeRow
from services.trading._placeholder_tp import target_abs_price
from utils.logger import log_error, log_info, log_warning

if TYPE_CHECKING:
    from brokers.ibkr.client import IBKRClient
    from repositories.trades import TradeRepository


# Faster than the reconciler (60s) because drift correction is cheap and
# the cost of acting on stale DB truth is real (phantom stop exits, stale
# trade-card TPs, etc.).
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


def _safe_jsonb(raw: object) -> Optional[dict[str, object]]:
    """Parse exit_settings whether asyncpg returned dict or JSON string."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    return raw if isinstance(raw, dict) else None


def _resolve_stored_stop(trade: TradeRow) -> Optional[float]:
    """Read the trade's currently-stored stop price."""
    raw = _safe_jsonb(trade.get("exit_settings"))
    if raw is None:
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


def _resolve_stored_tp(trade: TradeRow, target_index: int) -> Optional[float]:
    """Read the trade's currently-stored TP absolute price for one target.

    Resolves via target_abs_price() which prefers a stored ``level_price``
    and falls back to ``entry_price + points`` (signed by direction). This
    matches what BracketController used at placement time, so a comparison
    against the live IBKR limit_price reveals true drift.
    """
    raw = _safe_jsonb(trade.get("exit_settings"))
    if raw is None:
        return None
    targets_raw = raw.get("targets")
    if not isinstance(targets_raw, list):
        return None
    if target_index < 0 or target_index >= len(targets_raw):
        return None
    target = targets_raw[target_index]
    if not isinstance(target, dict):
        return None
    entry_raw = trade.get("entry_price")
    if entry_raw is None:
        return None
    try:
        entry_price = float(entry_raw)
    except (TypeError, ValueError):
        return None
    is_long = trade.get("direction") in ("long", "bullish")
    try:
        return float(target_abs_price(cast(TargetDict, target), entry_price, is_long))
    except Exception:  # noqa: BLE001 - malformed target shouldn't kill the loop
        return None


class IBKROrderDriftService:
    """Background poller that syncs IBKR's stop/TP truth back to Keryx."""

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

        # Two lookups by order_id: stops (STP/STP_LMT, aux_price) and TPs
        # (LMT, limit_price). We need both so a single pass can correct
        # either leg of any bracket.
        stop_orders_by_oid: dict[str, BrokerOpenOrderDict] = {}
        tp_orders_by_oid: dict[str, BrokerOpenOrderDict] = {}
        for order in ibkr_orders:
            order_type = (order.get("order_type") or "").upper()
            oid = str(order["order_id"])
            if "STP" in order_type:
                if order.get("aux_price") is not None:
                    stop_orders_by_oid[oid] = order
            elif "LMT" in order_type:
                if order.get("limit_price") is not None:
                    tp_orders_by_oid[oid] = order

        if not stop_orders_by_oid and not tp_orders_by_oid:
            return 0

        corrections = 0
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

                if await self._maybe_correct_stop(trade, bracket, stop_orders_by_oid):
                    corrections += 1

                if await self._maybe_correct_tp(trade, bracket, tp_orders_by_oid):
                    corrections += 1
                    # Refresh the in-memory trade so subsequent siblings see
                    # the updated targets list (their target_index is in the
                    # same JSONB column we just rewrote).
                    refreshed = await self._trade_repo.get_trade_by_id(tid)
                    if refreshed is not None:
                        trade = refreshed

        return corrections

    async def _maybe_correct_stop(
        self,
        trade: TradeRow,
        bracket: BracketRow,
        stop_orders_by_oid: dict[str, BrokerOpenOrderDict],
    ) -> bool:
        stop_oid = bracket.get("stop_order_id")
        if not stop_oid:
            return False
        ibkr_order = stop_orders_by_oid.get(str(stop_oid))
        if ibkr_order is None:
            return False
        broker_aux = ibkr_order.get("aux_price")
        if broker_aux is None:
            return False
        stored = _resolve_stored_stop(trade)
        if stored is None:
            return False
        if abs(float(broker_aux) - stored) <= DRIFT_TOLERANCE:
            return False
        return await self._apply_stop_drift_correction(trade, bracket, stored, float(broker_aux))

    async def _maybe_correct_tp(
        self,
        trade: TradeRow,
        bracket: BracketRow,
        tp_orders_by_oid: dict[str, BrokerOpenOrderDict],
    ) -> bool:
        tp_oid = bracket.get("tp_order_id")
        if not tp_oid:
            return False
        ibkr_order = tp_orders_by_oid.get(str(tp_oid))
        if ibkr_order is None:
            return False
        broker_lmt = ibkr_order.get("limit_price")
        if broker_lmt is None:
            return False
        target_index_raw = bracket.get("target_index")
        if target_index_raw is None:
            return False
        target_index = int(target_index_raw)
        stored = _resolve_stored_tp(trade, target_index)
        if stored is None:
            return False
        if abs(float(broker_lmt) - stored) <= DRIFT_TOLERANCE:
            return False
        return await self._apply_tp_drift_correction(
            trade, bracket, target_index, stored, float(broker_lmt)
        )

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

    async def _apply_tp_drift_correction(
        self,
        trade: TradeRow,
        bracket: BracketRow,
        target_index: int,
        stored_price: float,
        broker_price: float,
    ) -> bool:
        """Write IBKR's TP limit price back to Keryx via exit_settings.targets[].

        Sets the target's ``level_price`` to IBKR's value — the drift checker
        and bracket placement both prefer ``level_price`` over points when
        present, so the next sync sees the corrected target as canonical.
        """
        tid = trade.get("id")
        if tid is None:
            return False
        raw = _safe_jsonb(trade.get("exit_settings"))
        if raw is None:
            return False
        targets_raw = raw.get("targets")
        if not isinstance(targets_raw, list):
            return False
        if target_index < 0 or target_index >= len(targets_raw):
            return False
        targets = cast(list[TargetDict], list(targets_raw))
        target = targets[target_index]
        if not isinstance(target, dict):
            return False
        target["level_price"] = broker_price
        try:
            await self._trade_repo.update_trade_targets(tid, targets)
        except Exception as e:  # noqa: BLE001 - per-correction failure must not block others
            log_error(f"IBKROrderDriftService: failed to write TP drift for trade {tid}: {e}")
            return False
        log_warning(
            f"IBKR drift corrected: trade {str(tid)[:8]} "
            f"bracket target_index={target_index} "
            f"TP ${stored_price:.2f} → ${broker_price:.2f} "
            f"(IBKR is source of truth)"
        )
        return True
