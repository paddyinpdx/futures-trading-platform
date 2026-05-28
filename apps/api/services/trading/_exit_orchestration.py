"""
Exit Orchestration - Pure evaluation of exit conditions for a single trade.

Extracts the per-trade decision logic from TradeMonitoringService.check_exits()
into a pure function that requires no DB access. This enables fast mutation testing
of the exit priority chain and P&L tracking.

The service calls evaluate_trade() for each open trade, then applies
the returned decisions (DB writes, logging, events).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import List, Optional, cast
from uuid import UUID

from constants.market import PRE_ON_BE_BUFFER_POINTS
from domain.types import ExitSettingsDict, TradeRow
from schemas.trading_profiles import ExitSettings
from utils.logger import log_error
from utils.ticker import normalize_ticker

from ._exit_rules import (
    check_stop_loss,
    check_take_profit,
    check_tighter_stop,
    check_time_based_exit,
)
from ._take_profit_targets import collect_targets
from .bracket_controller import KERYX_PRICE_EXIT_BLOCKED_STATES


# =============================================================================
# Result Types
# =============================================================================


@dataclass
class TradeExitDecision:
    """Decision to exit a trade."""

    trade_id: UUID
    trade: TradeRow
    reason: str
    exit_underlying: Decimal
    # Sampled price at the tick the exit was decided. When it differs from
    # exit_underlying, a fill-realism adjustment was applied (currently only
    # stop_loss clean-cross detection — see check_stop_loss). Used by
    # trade_service to log BT STOP SLIP.
    sample_price: Optional[float] = None


@dataclass
class PartialCloseDecision:
    """Decision for a single partial close (take-profit target exit)."""

    trade_id: UUID
    trade: TradeRow
    quantity: int
    exit_price: float
    exit_reason: str
    level_tvid: str | None = None


@dataclass
class TradeMonitoringResult:
    """Results from monitoring open trades."""

    exits: List[TradeExitDecision] = field(default_factory=list)
    partial_close_exits: List[PartialCloseDecision] = field(default_factory=list)
    tighter_stop_triggers: List[tuple[UUID, float, str]] = field(default_factory=list)
    peak_pnl_updates: List[tuple[UUID, Decimal]] = field(default_factory=list)
    max_drawdown_updates: List[tuple[UUID, Decimal]] = field(default_factory=list)
    circuit_breaker_triggered: bool = False
    is_eod: bool = False


@dataclass
class TradeEvaluation:
    """Result of evaluating a single trade's exit conditions (pure).

    The service reads these fields to apply DB writes and logging.
    """

    exit: Optional[TradeExitDecision] = None
    partial_closes: list[PartialCloseDecision] = field(default_factory=list)
    tighter_stop: Optional[tuple[UUID, float, str]] = None  # (id, price, level)
    tighter_stop_skip: Optional[tuple[UUID]] = None
    peak_pnl_update: Optional[tuple[UUID, Decimal]] = None
    max_drawdown_update: Optional[tuple[UUID, Decimal]] = None


# =============================================================================
# Pure Functions
# =============================================================================


def parse_exit_settings_json(trade: TradeRow) -> Optional[dict[str, object]]:
    """Parse exit_settings from trade row (handles str/dict/None)."""
    exit_settings_dict = trade.get("exit_settings")
    if isinstance(exit_settings_dict, str):
        exit_settings_dict = json.loads(exit_settings_dict)
    if not isinstance(exit_settings_dict, dict):
        return None
    return cast(dict[str, object], exit_settings_dict)


def evaluate_margin_trim(
    open_trades: Sequence[TradeRow],
    already_closed_ids: set[UUID],
    current_price: float,
    max_open_contracts_overnight: int,
) -> tuple[list[TradeExitDecision], list[PartialCloseDecision]]:
    """
    Pure function: determine trades to fully or partially close for overnight
    margin compliance.

    Closes the least profitable trades first. If the next trade's quantity would
    overshoot the remaining excess, partial-closes that trade for exactly the
    excess so the remaining position lands at the overnight limit.

    Args:
        open_trades: All open trades for the ticker
        already_closed_ids: Trade IDs already scheduled for exit (excluded from count)
        current_price: Current market price (for P&L sorting)
        max_open_contracts_overnight: Maximum contracts allowed overnight

    Returns:
        (full_exits, partial_exits) — whole-trade closes and marginal partial closes
    """
    surviving_trades = [t for t in open_trades if t["id"] not in already_closed_ids]
    total_contracts = sum(
        t.get("remaining_quantity", t.get("initial_quantity", 1)) for t in surviving_trades
    )
    if total_contracts <= max_open_contracts_overnight:
        return ([], [])

    def _pnl(t: TradeRow) -> float:
        entry = float(t["entry_price"])
        d = t.get("direction", "long")
        return (current_price - entry) if d == "long" else (entry - current_price)

    surviving_trades.sort(key=_pnl)
    contracts_to_close = total_contracts - max_open_contracts_overnight
    reason = "close_eod_due_to_margin_reqts"

    full_exits: list[TradeExitDecision] = []
    partial_exits: list[PartialCloseDecision] = []
    for trade in surviving_trades:
        if contracts_to_close <= 0:
            break
        qty = trade.get("remaining_quantity", trade.get("initial_quantity", 1))
        if qty <= contracts_to_close:
            full_exits.append(
                TradeExitDecision(
                    trade_id=trade["id"],
                    trade=trade,
                    reason=reason,
                    exit_underlying=Decimal(str(current_price)),
                )
            )
            contracts_to_close -= qty
        else:
            partial_exits.append(
                PartialCloseDecision(
                    trade_id=trade["id"],
                    trade=trade,
                    quantity=contracts_to_close,
                    exit_price=current_price,
                    exit_reason=reason,
                )
            )
            contracts_to_close = 0

    return (full_exits, partial_exits)


def evaluate_trade(
    trade: TradeRow,
    current_price: float,
    current_time: datetime,
    is_pre_on_flat_time: bool,
    ema_level: Optional[float] = None,
    is_friday_close: bool = False,
    prev_price: Optional[float] = None,
    is_pre_on_be_window: bool = False,
) -> TradeEvaluation:
    """
    Pure function: evaluate all exit conditions for a single trade.

    Checks exits in priority order:
    1. Pre-ON forced flat (and Friday weekend flat)
    2. Pre-ON best-effort BE move (tighter_stop only, no exit)
    3. Take profit targets (partial closes)
    4. Stop loss (full close)
    5. Tighter stop trigger (move stop, no exit)

    Circuit breaker is handled separately (aggregate across all trades).

    Args:
        trade: Trade row dict from database
        current_price: Current market price
        current_time: Current timestamp
        is_pre_on_flat_time: Past the 14:15 PT force-flat moment (when
            close_trades_before_on_session is enabled), or the Friday
            weekend-flat rule is active. Closes the trade.
        ema_level: Unused, kept for API compatibility
        is_friday_close: Whether the forced-flat trigger is Friday weekend-flat
            specifically (vs. the pre-ON daily flat). Used only to tag the
            exit reason so analysis can tell the two apart.
        prev_price: Price at the previous check (per ticker). Forwarded to
            check_stop_loss for clean-cross detection; see that function's
            docstring.
        is_pre_on_be_window: Inside [13:00, 14:15) PT with
            close_trades_before_on_session enabled. Best-effort move stops to
            entry when the trade is in profit past the per-ticker buffer.

    Returns:
        TradeEvaluation with decisions (no side effects applied)
    """
    result = TradeEvaluation()

    tighter_stop_triggered = trade.get("tighter_stop_triggered", False)
    peak_pnl = float(trade.get("peak_pnl_pts", 0) or 0)
    direction = trade.get("direction", "long")
    entry_price = float(trade["entry_price"])

    if direction == "long":
        pnl_points = current_price - entry_price
    else:
        pnl_points = entry_price - current_price

    if pnl_points > peak_pnl:
        peak_pnl = pnl_points
        result.peak_pnl_update = (trade["id"], Decimal(str(peak_pnl)))

    current_drawdown = float(trade.get("max_drawdown_pts", 0) or 0)
    if pnl_points < current_drawdown:
        result.max_drawdown_update = (trade["id"], Decimal(str(pnl_points)))

    # =================================================================
    # PRE-ON FORCED FLAT: Highest per-trade priority
    # =================================================================
    if is_pre_on_flat_time:
        result.exit = TradeExitDecision(
            trade_id=trade["id"],
            trade=trade,
            reason="friday_flat" if is_friday_close else "pre_on_flat",
            exit_underlying=Decimal(str(current_price)),
        )
        return result

    exit_settings_dict = parse_exit_settings_json(trade)
    remaining_qty = trade.get("remaining_quantity", trade.get("initial_quantity", 1))

    # Two distinct price-tick exit gates — TP and SL have different
    # safety profiles.
    #
    # TP gate: IBKR's bracket TP child is THE authoritative trigger for
    # take-profit on any live trade. Keryx-side TP must NEVER fire for
    # broker-bracketed trades — doing so writes a synthetic trade_exits
    # row at current_price with no ibkr_exit_order_id, which then races
    # the real IBKR fill. Backtest replay has no broker, so Keryx-side
    # TP is the only mechanism there.
    # Repro: 2026-05-19 trade a075354f. Entry orders 161/164 filled at
    # 22:11 UTC, aged out of IBKR's open-orders cache by 23:10 UTC.
    # `derive_bracket_state` returned 'pending' (cache miss), the prior
    # narrow gate (`derived_bracket_state in KERYX_PRICE_EXIT_BLOCKED_STATES`)
    # let the Keryx-side TP check run, and Keryx booked a phantom partial
    # close at $28938.25 with ibkr_exit_order_id=NULL — moments before
    # the real bracket TP fill at $28940.
    keryx_tp_check_blocked = not trade.get("backtest_run_id")

    # SL gate: stays on the narrow denylist. The Keryx-side SL is the
    # operator's safety net — if IBKR's bracket child has gone away
    # for any reason (cancel-replace race, broker glitch, derived
    # 'pending' from cache miss), the price-tick SL check might be the
    # only thing that closes a runaway loss. Blocking it would re-open
    # the naked-position failure mode that motivated keeping it on by
    # default (see test_exit_orchestration_brackets_gate.py).
    keryx_sl_check_blocked = (
        str(trade.get("derived_bracket_state") or "") in KERYX_PRICE_EXIT_BLOCKED_STATES
    )

    # =================================================================
    # PRE-ON BEST-EFFORT BE MOVE
    # Between 13:00 PT and 14:15 PT (when close_trades_before_on_session is
    # enabled), if a trade is in profit past a per-ticker buffer, pull its
    # stop up to entry so the upcoming forced flat can't close it at a loss.
    # Only moves the stop closer — never loosens an already-tighter one.
    # Falls through so same-tick TP/SL evaluation still runs.
    # =================================================================
    if is_pre_on_be_window:
        ticker_raw = trade.get("ticker")
        base = normalize_ticker(ticker_raw) if ticker_raw else None
        buffer_pts = PRE_ON_BE_BUFFER_POINTS.get(base) if base else None
        if buffer_pts is not None and pnl_points >= buffer_pts:
            current_stop: float | None = None
            if exit_settings_dict:
                sl = exit_settings_dict.get("stop_loss")
                if isinstance(sl, dict):
                    sp = sl.get("price")
                    if sp is not None:
                        current_stop = float(sp)
            is_long = direction in ("long", "bullish")
            should_move = current_stop is None or (
                (is_long and current_stop < entry_price)
                or (not is_long and current_stop > entry_price)
            )
            if should_move:
                result.tighter_stop = (trade["id"], entry_price, "pre_on_be")
    # =================================================================
    # TAKE PROFIT TARGETS
    # =================================================================
    if exit_settings_dict and remaining_qty > 0 and not keryx_tp_check_blocked:
        tp_targets = collect_targets(cast(ExitSettingsDict, exit_settings_dict), remaining_qty)
        for tp_target in tp_targets:
            if remaining_qty <= 0:
                break

            tp_result = check_take_profit(
                take_profit_points=tp_target.points,
                current_price=current_price,
                entry_price=entry_price,
                direction=direction,
            )
            if tp_result.triggered:
                actual_qty = min(tp_target.quantity, remaining_qty)
                result.partial_closes.append(
                    PartialCloseDecision(
                        trade_id=trade["id"],
                        trade=trade,
                        quantity=actual_qty,
                        exit_price=current_price,
                        exit_reason=tp_target.exit_reason,
                        level_tvid=tp_target.level_tvid,
                    )
                )
                remaining_qty -= actual_qty

    # =================================================================
    # CONDITION-BASED EXITS
    # =================================================================
    if exit_settings_dict:
        try:
            exit_settings = ExitSettings.model_validate(exit_settings_dict)
        except Exception as e:  # noqa: BLE001 - exit settings parse failure
            log_error(f"Failed to parse exit_settings for trade {trade['id']}: {e}")
            return result

        # =============================================================
        # STOP ON TP: Move stop closer to entry when a TP target fires
        # =============================================================
        if result.partial_closes and exit_settings.stop_loss:
            stp_cfg = exit_settings.stop_loss.stop_on_tp_points
            if stp_cfg is not None:
                is_long = direction in ("long", "bullish")
                new_stop = entry_price - stp_cfg if is_long else entry_price + stp_cfg
                stop_price_current = exit_settings.stop_loss.price
                already_tighter = stop_price_current is not None and (
                    (is_long and stop_price_current >= new_stop)
                    or (not is_long and stop_price_current <= new_stop)
                )
                if not already_tighter:
                    result.tighter_stop = (trade["id"], new_stop, "tighten_on_tp")

        # Check time-based exit (early adverse excursion)
        # Priority: BEFORE stop loss — exits at market price to avoid the full
        # stop loss hit. E.g., exit at -10 pts after 5 min instead of -50 stop.
        if exit_settings.time_based and exit_settings.time_based.enabled:
            eae = exit_settings.time_based.early_adverse_exit
            if eae and eae.enabled:
                opened_at = trade.get("opened_at")
                if opened_at is not None:
                    tb_result = check_time_based_exit(
                        pnl_points=pnl_points,
                        peak_pnl_points=peak_pnl,
                        opened_at=opened_at,
                        current_time=current_time,
                        minutes=eae.minutes,
                        adverse_points=eae.adverse_points,
                    )
                    if tb_result.triggered:
                        result.exit = TradeExitDecision(
                            trade_id=trade["id"],
                            trade=trade,
                            reason="time_based_adverse",
                            exit_underlying=Decimal(str(current_price)),
                        )
                        return result

        if (
            exit_settings.time_based
            and exit_settings.time_based.enabled
            and exit_settings.time_based.stale_trade_be
            and exit_settings.time_based.stale_trade_be.enabled
        ):
            stb = exit_settings.time_based.stale_trade_be
            opened_at = trade.get("opened_at")
            if opened_at is not None:
                elapsed_min = (current_time - opened_at).total_seconds() / 60.0
                # "Stale" requires BOTH: peak never reached the threshold AND the
                # trade is currently in profit. Moving the stop to BE while price
                # is already adverse would fire the new stop on the next tick —
                # that's not protecting a stalled winner, it's just a worse exit
                # than the original stop. Guard with pnl_points > 0.
                if (
                    elapsed_min >= stb.minutes
                    and peak_pnl < stb.min_profit_points
                    and pnl_points > 0
                ):
                    apply_rule = True
                    if stb.session != "both":
                        from constants.market import RTH_CLOSE_TIME, RTH_OPEN_TIME
                        from utils.time import to_pt

                        current_pt = to_pt(current_time)
                        is_rth = RTH_OPEN_TIME <= current_pt.time() < RTH_CLOSE_TIME
                        if stb.session == "on" and is_rth:
                            apply_rule = False
                        elif stb.session == "rth" and not is_rth:
                            apply_rule = False

                    if apply_rule:
                        is_long = direction in ("long", "bullish")
                        be_price = entry_price
                        current_stop = (
                            exit_settings.stop_loss.price if exit_settings.stop_loss else None
                        )
                        should_move = current_stop is not None and (
                            (is_long and current_stop < be_price)
                            or (not is_long and current_stop > be_price)
                        )
                        if should_move:
                            result.tighter_stop = (
                                trade["id"],
                                be_price,
                                "stale_trade_be",
                            )

        # Check stop_loss — read resolved absolute price.
        stop_price: float | None = None
        if exit_settings.stop_loss and exit_settings.stop_loss.price is not None:
            stop_price = exit_settings.stop_loss.price
        if stop_price is not None and not keryx_sl_check_blocked:
            stop_result = check_stop_loss(
                stop_price=stop_price,
                current_price=current_price,
                direction=direction,
                prev_price=prev_price,
            )
            if stop_result.triggered:
                stop_exit_price = stop_result.exit_price or current_price
                if tighter_stop_triggered:
                    sl_level = exit_settings.stop_loss.level if exit_settings.stop_loss else None
                    if sl_level == "tighten_on_tp":
                        exit_reason = "tighten_on_tp"
                    elif sl_level == "stale_trade_be":
                        exit_reason = "stale_trade_be"
                    else:
                        exit_reason = "tighten_on_in_profit"
                else:
                    exit_reason = "stop_loss"
                result.exit = TradeExitDecision(
                    trade_id=trade["id"],
                    trade=trade,
                    reason=exit_reason,
                    exit_underlying=Decimal(str(stop_exit_price)),
                    sample_price=current_price,
                )
                return result

        # Check tighter stop TRIGGER — moves stop closer when profit threshold reached
        if exit_settings.stop_loss:
            ts = exit_settings.stop_loss.tighter
            if ts and ts.enabled:
                ts_result = check_tighter_stop(
                    trigger_points=ts.trigger_points,
                    stop_points=ts.stop_points,
                    current_price=current_price,
                    entry_price=entry_price,
                    direction=direction,
                    already_triggered=tighter_stop_triggered,
                )
                if ts_result.triggered:
                    is_long = direction in ("long", "bullish")
                    new_stop_price = (
                        entry_price - ts.stop_points if is_long else entry_price + ts.stop_points
                    )
                    # A manual edit may have already set a tighter stop (e.g., breakeven)
                    already_tighter = stop_price is not None and (
                        (is_long and stop_price >= new_stop_price)
                        or (not is_long and stop_price <= new_stop_price)
                    )
                    if already_tighter:
                        result.tighter_stop_skip = (trade["id"],)
                    else:
                        result.tighter_stop = (trade["id"], new_stop_price, "tighten_on_in_profit")

    return result
