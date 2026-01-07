"""
Exit Checker - Shared module for trade exit condition checking

Provides consistent exit logic across live trading and backtesting.
Handles breakeven, trailing stops, time decay, and fixed targets/stops.

Supports two exit modes:
1. Option % based (legacy): Exits based on option price P&L percentage
2. SPX price based: Exits based on underlying SPX price levels
"""

from dataclasses import dataclass
from typing import Any, Dict, Optional


@dataclass
class ExitCheckResult:
    """Result of checking exit conditions."""

    should_exit: bool
    exit_reason: Optional[str]
    breakeven_just_triggered: bool
    effective_stop: float
    trailing_stop: Optional[float]


def check_option_price_exit(
    current_option_price: float,
    stop_loss_option_price: Optional[float],
    profit_target_option_price: Optional[float],
) -> Optional[str]:
    """
    Check if trade should exit based on absolute option price levels.

    Args:
        current_option_price: Current option price
        stop_loss_option_price: Stop loss price level (exit if price <= this)
        profit_target_option_price: Profit target price level (exit if price >= this)

    Returns:
        Exit reason string or None if no exit triggered
    """
    if profit_target_option_price is not None:
        if current_option_price >= profit_target_option_price:
            return "option_price_target"

    if stop_loss_option_price is not None:
        if current_option_price <= stop_loss_option_price:
            return "option_price_stop"

    return None


def check_spx_price_exit(
    option_type: str,
    current_spx_price: float,
    spx_profit_target: Optional[float],
    spx_stop_loss: Optional[float],
    pnl_pct: float,
    peak_pnl_pct: float,
    breakeven_triggered: bool,
    breakeven_mode: str,
    spx_breakeven_price: Optional[float],
    breakeven_config: Dict[str, Any],
    trailing_config: Dict[str, Any],
) -> ExitCheckResult:
    """
    Check exit using SPX price levels (direction-aware).

    Call (bullish): profit when SPX >= target, stop when SPX <= stop
    Put (bearish): profit when SPX <= target, stop when SPX >= stop

    Args:
        option_type: "call" or "put"
        current_spx_price: Current SPX price
        spx_profit_target: SPX price target for profit
        spx_stop_loss: SPX price for stop loss
        pnl_pct: Current option P&L percentage
        peak_pnl_pct: Peak option P&L percentage
        breakeven_triggered: Whether breakeven has been triggered
        breakeven_mode: "option_pct" or "spx_price"
        spx_breakeven_price: SPX price for breakeven (if spx_price mode)
        breakeven_config: Breakeven settings (enabled, trigger_pct, lock_pct)
        trailing_config: Trailing stop settings (enabled, trigger_pct, trail_pct)

    Returns:
        ExitCheckResult with exit decision and details
    """
    # Check breakeven trigger (can be % or SPX price)
    breakeven_just_triggered = False
    if not breakeven_triggered:
        be_config = breakeven_config
        if be_config.get("enabled"):
            if breakeven_mode == "spx_price" and spx_breakeven_price:
                # SPX price-based breakeven
                if option_type == "call":
                    breakeven_just_triggered = current_spx_price >= spx_breakeven_price
                else:
                    breakeven_just_triggered = current_spx_price <= spx_breakeven_price
            else:
                # % based breakeven (default)
                trigger_pct = be_config.get("trigger_pct", 25)
                breakeven_just_triggered = pnl_pct >= trigger_pct

    # Update breakeven_triggered for remaining logic
    if breakeven_just_triggered:
        breakeven_triggered = True

    # Effective stop (considering breakeven)
    if breakeven_triggered and breakeven_mode == "spx_price" and spx_breakeven_price:
        effective_stop = spx_breakeven_price
    else:
        effective_stop = spx_stop_loss

    # Direction-specific exit checks
    exit_reason = None

    if option_type == "call":
        # CALL: profit on SPX rise, stop on SPX fall
        if spx_profit_target and current_spx_price >= spx_profit_target:
            exit_reason = "spx_target"
        elif effective_stop and current_spx_price <= effective_stop:
            exit_reason = "spx_breakeven" if breakeven_triggered else "spx_stop"
    else:
        # PUT: profit on SPX fall, stop on SPX rise
        if spx_profit_target and current_spx_price <= spx_profit_target:
            exit_reason = "spx_target"
        elif effective_stop and current_spx_price >= effective_stop:
            exit_reason = "spx_breakeven" if breakeven_triggered else "spx_stop"

    # Check option % based breakeven stop (when breakeven_mode is "option_pct")
    if exit_reason is None and breakeven_triggered and breakeven_mode == "option_pct":
        lock_pct = breakeven_config.get("lock_pct", 2.0)
        # Exit when P&L drops to lock_pct (e.g., lock in +2% profit)
        if pnl_pct <= lock_pct:
            exit_reason = "breakeven"

    # Trailing stops still use option % (protect against decay)
    if exit_reason is None:
        if trailing_config.get("enabled"):
            trigger_pct = trailing_config.get("trigger_pct", 30)
            trail_pct = trailing_config.get("trail_pct", 15)

            if peak_pnl_pct >= trigger_pct:
                trailing_stop = peak_pnl_pct - trail_pct
                if pnl_pct <= trailing_stop:
                    exit_reason = "trailing_stop"

    return ExitCheckResult(
        should_exit=exit_reason is not None,
        exit_reason=exit_reason,
        breakeven_just_triggered=breakeven_just_triggered,
        effective_stop=float(effective_stop) if effective_stop else 0,
        trailing_stop=None,  # Not implemented for SPX price mode yet
    )


def check_exit_conditions(
    pnl_pct: float,
    peak_pnl_pct: float,
    profit_target: Optional[float],
    stop_loss: float,
    breakeven_config: Dict[str, Any],
    trailing_config: Dict[str, Any],
    breakeven_triggered: bool,
    minutes_to_close: float,
    num_open_trades: int = 1,
    scale_out_pct: float = 100.0,
) -> ExitCheckResult:
    """
    Check if trade should exit based on various conditions.

    Args:
        pnl_pct: Current P&L percentage
        peak_pnl_pct: Peak P&L percentage achieved
        profit_target: Target profit percentage (None = no fixed target)
        stop_loss: Stop loss percentage
        breakeven_config: Breakeven settings (enabled, trigger_pct, lock_pct)
        trailing_config: Trailing stop settings (enabled, trigger_pct, trail_pct)
        breakeven_triggered: Whether breakeven has already been triggered
        minutes_to_close: Minutes until market close
        num_open_trades: Number of open trades (for scale out logic)
        scale_out_pct: P&L percentage to trigger scale out (default 100%)

    Returns:
        ExitCheckResult with exit decision and details
    """
    breakeven_just_triggered = False

    # === BREAKEVEN LOGIC ===
    be_config = breakeven_config
    be_enabled = be_config.get("enabled", False)
    be_trigger = be_config.get("trigger_pct", 25.0)
    be_lock = be_config.get("lock_pct", 2.0)

    if be_enabled and not breakeven_triggered and pnl_pct >= be_trigger:
        breakeven_just_triggered = True
        breakeven_triggered = True

    # === TRAILING STOP LOGIC ===
    trail_config = trailing_config
    trail_enabled = trail_config.get("enabled", False)
    trail_trigger = trail_config.get("trigger_pct", 30.0)
    trail_pct = trail_config.get("trail_pct", 15.0)

    trailing_stop = None
    if trail_enabled and peak_pnl_pct >= trail_trigger:
        trailing_stop = peak_pnl_pct - trail_pct

    # === DETERMINE EFFECTIVE STOP ===
    effective_stop = -stop_loss  # Default

    if be_enabled and breakeven_triggered:
        effective_stop = -be_lock

    if trailing_stop is not None and trailing_stop > effective_stop:
        effective_stop = trailing_stop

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
        trailing_stop=trailing_stop,
    )


def check_ema_exit(
    direction: str,
    current_price: float,
    ema_price: Optional[float],
) -> Optional[str]:
    """
    Check if price has lost the specified EMA.

    For bullish (CALL): Exit if price < EMA (lost support)
    For bearish (PUT): Exit if price > EMA (lost resistance)

    Args:
        direction: "bullish" or "bearish"
        current_price: Current underlying price
        ema_price: Current EMA level (None if not available)

    Returns:
        Exit reason string ("lost_ema") or None if no exit triggered
    """
    if ema_price is None:
        return None

    if direction == "bullish" and current_price < ema_price:
        return "lost_ema"
    elif direction == "bearish" and current_price > ema_price:
        return "lost_ema"

    return None
