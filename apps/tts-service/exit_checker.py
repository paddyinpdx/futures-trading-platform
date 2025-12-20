"""
Exit Checker - Shared module for trade exit condition checking

Provides consistent exit logic across live trading and backtesting.
Handles breakeven, trailing stops, time decay, and fixed targets/stops.
"""

from typing import Optional, Dict, Any, Tuple
from dataclasses import dataclass


@dataclass
class ExitCheckResult:
    """Result of checking exit conditions."""
    should_exit: bool
    exit_reason: Optional[str]
    breakeven_just_triggered: bool
    effective_stop: float
    trailing_stop: Optional[float]


def check_exit_conditions(
    pnl_pct: float,
    peak_pnl_pct: float,
    profit_target: Optional[float],
    stop_loss: float,
    mode_config: Dict[str, Any],
    breakeven_triggered: bool,
    minutes_to_close: float,
    num_open_trades: int = 1,
    scale_out_pct: float = 100.0
) -> ExitCheckResult:
    """
    Check if trade should exit based on various conditions.

    Args:
        pnl_pct: Current P&L percentage
        peak_pnl_pct: Peak P&L percentage achieved
        profit_target: Target profit percentage (None = no fixed target)
        stop_loss: Stop loss percentage
        mode_config: Mode configuration dict with breakeven, trailing, time_decay settings
        breakeven_triggered: Whether breakeven has already been triggered
        minutes_to_close: Minutes until market close
        num_open_trades: Number of open trades (for scale out logic)
        scale_out_pct: P&L percentage to trigger scale out (default 100%)

    Returns:
        ExitCheckResult with exit decision and details
    """
    breakeven_just_triggered = False

    # === BREAKEVEN LOGIC ===
    be_config = mode_config.get("breakeven", {})
    be_enabled = be_config.get("enabled", False)
    be_trigger = be_config.get("trigger_pct", 25.0)
    be_lock = be_config.get("lock_pct", 2.0)

    if be_enabled and not breakeven_triggered and pnl_pct >= be_trigger:
        breakeven_just_triggered = True
        breakeven_triggered = True

    # === TRAILING STOP LOGIC ===
    trail_config = mode_config.get("trailing", {})
    trail_enabled = trail_config.get("enabled", False)
    trail_trigger = trail_config.get("trigger_pct", 30.0)
    trail_pct = trail_config.get("trail_pct", 15.0)

    trailing_stop = None
    if trail_enabled and peak_pnl_pct >= trail_trigger:
        trailing_stop = peak_pnl_pct - trail_pct

    # === TIME DECAY GUARD ===
    time_config = mode_config.get("time_decay", {})
    time_enabled = time_config.get("enabled", False)
    time_start = time_config.get("start_minutes", 30)
    time_final_stop = time_config.get("final_stop_pct", 10)

    time_adjusted_stop = None
    if time_enabled and minutes_to_close <= time_start:
        # Linear interpolation from current stop to final stop
        progress = 1 - (minutes_to_close / time_start)  # 0 at start, 1 at close
        time_adjusted_stop = stop_loss - (stop_loss - time_final_stop) * progress

    # === DETERMINE EFFECTIVE STOP ===
    effective_stop = -stop_loss  # Default

    if be_enabled and breakeven_triggered:
        effective_stop = -be_lock

    if trailing_stop is not None and trailing_stop > effective_stop:
        effective_stop = trailing_stop

    if time_adjusted_stop is not None:
        time_stop_value = -time_adjusted_stop
        if time_stop_value > effective_stop:
            effective_stop = time_stop_value

    # === CHECK EXIT CONDITIONS ===
    exit_reason = None

    # Scale out: close at scale_out_pct if multiple positions open
    if num_open_trades > 1 and pnl_pct >= scale_out_pct:
        exit_reason = "scale_out"

    # Check fixed target (if set)
    elif profit_target is not None and pnl_pct >= profit_target:
        exit_reason = "target"

    # Check trailing stop
    elif trailing_stop is not None and pnl_pct <= trailing_stop:
        exit_reason = "trailing_stop"

    # Check time decay stop
    elif time_adjusted_stop is not None and pnl_pct <= -time_adjusted_stop:
        exit_reason = "time_decay"

    # Check breakeven stop
    elif be_enabled and breakeven_triggered and pnl_pct <= -be_lock:
        exit_reason = "breakeven"

    # Check regular stop
    elif pnl_pct <= -stop_loss:
        exit_reason = "stop_loss"

    return ExitCheckResult(
        should_exit=exit_reason is not None,
        exit_reason=exit_reason,
        breakeven_just_triggered=breakeven_just_triggered,
        effective_stop=effective_stop,
        trailing_stop=trailing_stop
    )
