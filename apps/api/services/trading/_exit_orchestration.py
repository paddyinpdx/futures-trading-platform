"""
Exit Orchestration - Pure evaluation of exit conditions for a single trade.

Extracts the per-trade decision logic from TradeMonitoringService.check_exits()
into a pure function that requires no DB access. This enables fast mutation testing
of the exit priority chain, P&L tracking, and EMA state machine routing.

The service calls evaluate_trade() for each open trade, then applies
the returned decisions (DB writes, logging, events).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import List, Optional, cast
from uuid import UUID

from domain.types import ExitSettingsDict, TradeRow
from schemas.trading_profiles import EMAExitSettings, ExitSettings
from utils.logger import log_error

from ._exit_rules import (
    check_ema_exit,
    check_stop_loss,
    check_take_profit,
    check_tighter_stop,
    check_time_based_exit,
)
from ._take_profit_targets import collect_targets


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
    tighter_stop_triggers: List[tuple[UUID, float]] = field(default_factory=list)
    peak_pnl_updates: List[tuple[UUID, Decimal]] = field(default_factory=list)
    max_drawdown_updates: List[tuple[UUID, Decimal]] = field(default_factory=list)
    circuit_breaker_triggered: bool = False
    is_eod: bool = False


class EMATransition(Enum):
    """EMA state machine transitions returned by evaluate_trade()."""

    LOST = "lost"
    RECLAIM_STARTED = "reclaim_started"
    RECLAIM_CONFIRMED = "reclaim_confirmed"
    RECLAIM_FAILED = "reclaim_failed"


@dataclass
class TradeEvaluation:
    """Result of evaluating a single trade's exit conditions (pure).

    The service reads these fields to apply DB writes and logging.
    """

    exit: Optional[TradeExitDecision] = None
    partial_closes: list[PartialCloseDecision] = field(default_factory=list)
    tighter_stop: Optional[tuple[UUID, float]] = None
    peak_pnl_update: Optional[tuple[UUID, Decimal]] = None
    max_drawdown_update: Optional[tuple[UUID, Decimal]] = None
    ema_transition: Optional[EMATransition] = None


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


def get_ema_config(exit_settings_dict: dict[str, object]) -> Optional[tuple[str, int]]:
    """Extract EMA timeframe and period from exit settings dict.

    Returns (timeframe, period) or None if no EMA exit configured.
    """
    ema_cfg = exit_settings_dict.get("ema_exit")
    if not ema_cfg or not isinstance(ema_cfg, dict):
        return None
    if not ema_cfg.get("enabled", True):
        return None
    return (str(ema_cfg.get("timeframe", "5m")), int(ema_cfg.get("period", 8)))


def evaluate_margin_trim(
    open_trades: Sequence[TradeRow],
    already_closed_ids: set[UUID],
    current_price: float,
    max_open_contracts_overnight: int,
) -> list[TradeExitDecision]:
    """
    Pure function: determine which trades to close for overnight margin compliance.

    Closes the least profitable trades (whole trades only) until remaining
    contracts are within the overnight limit.

    Args:
        open_trades: All open trades for the ticker
        already_closed_ids: Trade IDs already scheduled for exit (excluded from count)
        current_price: Current market price (for P&L sorting)
        max_open_contracts_overnight: Maximum contracts allowed overnight

    Returns:
        List of TradeExitDecision for trades to close
    """
    surviving_trades = [t for t in open_trades if t["id"] not in already_closed_ids]
    total_contracts = sum(
        t.get("remaining_quantity", t.get("quantity", 1)) for t in surviving_trades
    )
    if total_contracts <= max_open_contracts_overnight:
        return []

    # Sort by unrealized P&L ascending (least profitable first)
    def _pnl(t: TradeRow) -> float:
        entry = float(t["entry_price"])
        d = t.get("direction", "long")
        return (current_price - entry) if d == "long" else (entry - current_price)

    surviving_trades.sort(key=_pnl)
    contracts_to_close = total_contracts - max_open_contracts_overnight

    exits: list[TradeExitDecision] = []
    for trade in surviving_trades:
        if contracts_to_close <= 0:
            break
        exits.append(
            TradeExitDecision(
                trade_id=trade["id"],
                trade=trade,
                reason="close_eod_due_to_margin_reqts",
                exit_underlying=Decimal(str(current_price)),
            )
        )
        contracts_to_close -= trade.get("remaining_quantity", trade.get("quantity", 1))

    return exits


def evaluate_trade(
    trade: TradeRow,
    current_price: float,
    current_time: datetime,
    is_eod_close_time: bool,
    ema_level: Optional[float],
) -> TradeEvaluation:
    """
    Pure function: evaluate all exit conditions for a single trade.

    Checks exits in priority order:
    1. EOD close
    2. Take profit targets (partial closes)
    3. Stop loss (full close)
    4. Tighter stop trigger (move stop, no exit)
    5. EMA exit (full close)

    Circuit breaker is handled separately (aggregate across all trades).

    Args:
        trade: Trade row dict from database
        current_price: Current market price
        current_time: Current timestamp (for EMA reclaim elapsed time)
        is_eod_close_time: Whether we're past EOD exit time
        ema_level: Current EMA level (None if unavailable)

    Returns:
        TradeEvaluation with decisions (no side effects applied)
    """
    result = TradeEvaluation()

    tighter_stop_triggered = trade.get("tighter_stop_triggered", False)
    peak_pnl = float(trade.get("peak_pnl_pts", 0) or 0)
    direction = trade.get("direction", "long")
    entry_price = float(trade["entry_price"])

    # P&L calculation
    if direction == "long":
        pnl_points = current_price - entry_price
    else:
        pnl_points = entry_price - current_price

    # Peak P&L tracking
    if pnl_points > peak_pnl:
        peak_pnl = pnl_points
        result.peak_pnl_update = (trade["id"], Decimal(str(peak_pnl)))

    # Max drawdown tracking
    current_drawdown = float(trade.get("max_drawdown_pts", 0) or 0)
    if pnl_points < current_drawdown:
        result.max_drawdown_update = (trade["id"], Decimal(str(pnl_points)))

    # =================================================================
    # EOD CLOSE: Highest per-trade priority
    # =================================================================
    if is_eod_close_time:
        result.exit = TradeExitDecision(
            trade_id=trade["id"],
            trade=trade,
            reason="eod_close",
            exit_underlying=Decimal(str(current_price)),
        )
        return result

    # Parse exit settings
    exit_settings_dict = parse_exit_settings_json(trade)
    remaining_qty = trade.get("remaining_quantity", trade.get("quantity", 1))
    # =================================================================
    # TAKE PROFIT TARGETS
    # =================================================================
    if exit_settings_dict and remaining_qty > 0:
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

        # Check stop_loss — read resolved absolute price
        stop_price: float | None = None
        if exit_settings.stop_loss and exit_settings.stop_loss.price is not None:
            stop_price = exit_settings.stop_loss.price
        if stop_price is not None:
            stop_result = check_stop_loss(
                stop_price=stop_price,
                current_price=current_price,
                direction=direction,
            )
            if stop_result.triggered:
                stop_exit_price = stop_result.exit_price or current_price
                exit_reason = "tighter_stop" if tighter_stop_triggered else "stop_loss"
                result.exit = TradeExitDecision(
                    trade_id=trade["id"],
                    trade=trade,
                    reason=exit_reason,
                    exit_underlying=Decimal(str(stop_exit_price)),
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
                    result.tighter_stop = (trade["id"], new_stop_price)

        # Check EMA exit
        if exit_settings.ema_exit:
            try:
                ema_settings = (
                    exit_settings.ema_exit
                    if isinstance(exit_settings.ema_exit, EMAExitSettings)
                    else EMAExitSettings(**exit_settings.ema_exit)
                )

                ema_at_open_raw = trade.get("ema_at_open")
                ema_at_open: float | None = (
                    float(ema_at_open_raw) if ema_at_open_raw is not None else None
                )
                ema_reclaimed = trade.get("ema_reclaimed", False)
                ema_reclaim_start = trade.get("ema_reclaim_start")

                ema_result = check_ema_exit(
                    settings=ema_settings,
                    direction=direction,
                    current_price=current_price,
                    ema_price=ema_level,
                    entry_price=entry_price,
                    ema_at_open=ema_at_open,
                    ema_reclaimed=ema_reclaimed,
                    ema_reclaim_start=ema_reclaim_start,
                    current_time=current_time,
                )

                if ema_result.should_exit:
                    result.exit = TradeExitDecision(
                        trade_id=trade["id"],
                        trade=trade,
                        reason="lost_ema",
                        exit_underlying=Decimal(str(current_price)),
                    )
                    result.ema_transition = EMATransition.LOST
                elif ema_result.start_reclaim_window:
                    result.ema_transition = EMATransition.RECLAIM_STARTED
                elif ema_result.reclaim_confirmed:
                    result.ema_transition = EMATransition.RECLAIM_CONFIRMED
                elif ema_result.reclaim_failed:
                    result.ema_transition = EMATransition.RECLAIM_FAILED

            except Exception:  # noqa: BLE001 - EMA check failure
                log_error(f"EMA check failed for trade {trade['id']}: {trade.get('ticker')}")
                # PROTECTIVE EXIT: EMA is critical protection - exit if check fails
                result.exit = TradeExitDecision(
                    trade_id=trade["id"],
                    trade=trade,
                    reason="protection_degraded",
                    exit_underlying=Decimal(str(current_price)),
                )

    return result
