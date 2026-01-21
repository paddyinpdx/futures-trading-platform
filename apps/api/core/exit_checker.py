"""
Exit Checker - Shared module for trade exit condition checking

Provides consistent exit logic across live trading and backtesting.
Handles breakeven, trailing stops, and fixed targets/stops.

Supports futures (MES1, MNQ1) and stocks/ETFs (SPY, QQQ).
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


def check_price_exit(
    direction: str,
    current_price: float,
    price_profit_target: Optional[float],
    price_stop_loss: Optional[float],
    pnl_pct: float,
    peak_pnl_pct: float,
    breakeven_triggered: bool,
    breakeven_mode: str,
    price_breakeven: Optional[float],
    breakeven_config: Dict[str, Any],
    trailing_config: Dict[str, Any],
) -> ExitCheckResult:
    """
    Check exit using price levels (direction-aware).

    Bullish: profit when price >= target, stop when price <= stop
    Bearish: profit when price <= target, stop when price >= stop

    Args:
        direction: "bullish" or "bearish"
        current_price: Current price
        price_profit_target: Price target for profit
        price_stop_loss: Price for stop loss
        pnl_pct: Current P&L percentage
        peak_pnl_pct: Peak P&L percentage
        breakeven_triggered: Whether breakeven has been triggered
        breakeven_mode: "price_pct" for price-based breakeven
        price_breakeven: Price for breakeven trigger
        breakeven_config: Breakeven settings (enabled, trigger_pct, lock_pct)
        trailing_config: Trailing stop settings (enabled, trigger_pct, trail_pct)

    Returns:
        ExitCheckResult with exit decision and details
    """
    # Check breakeven trigger (can be % or price based)
    breakeven_just_triggered = False
    if not breakeven_triggered:
        be_config = breakeven_config
        if be_config.get("enabled"):
            if breakeven_mode == "price_level" and price_breakeven:
                # Price-based breakeven: trigger when price reaches breakeven level
                if direction in ("bullish", "long"):
                    breakeven_just_triggered = current_price >= price_breakeven
                else:
                    breakeven_just_triggered = current_price <= price_breakeven
            else:
                # % based breakeven (default) - trigger when P&L % reaches threshold
                trigger_pct = be_config.get("trigger_pct", 25)
                breakeven_just_triggered = pnl_pct >= trigger_pct

    # Update breakeven_triggered for remaining logic
    if breakeven_just_triggered:
        breakeven_triggered = True

    # Effective stop (considering breakeven)
    if breakeven_triggered and breakeven_mode == "price_level" and price_breakeven:
        # When price_level mode: use price_breakeven as the stop
        effective_stop = price_breakeven
    else:
        effective_stop = price_stop_loss

    # Direction-specific exit checks
    exit_reason = None

    if direction in ("bullish", "long"):
        # BULLISH: profit on price rise, stop on price fall
        if price_profit_target and current_price >= price_profit_target:
            exit_reason = "price_target"
        elif effective_stop and current_price <= effective_stop:
            # For breakeven stops: exit when price hits breakeven level (lock in gains)
            # For regular stops: only exit if actually losing money (prevents misconfigured stops)
            if breakeven_triggered and breakeven_mode == "price_level":
                exit_reason = "price_breakeven"
            elif pnl_pct < 0:
                exit_reason = "price_stop"
    else:
        # BEARISH: profit on price fall, stop on price rise
        if price_profit_target and current_price <= price_profit_target:
            exit_reason = "price_target"
        elif effective_stop and current_price >= effective_stop:
            # For breakeven stops: exit when price hits breakeven level (lock in gains)
            # For regular stops: only exit if actually losing money (prevents misconfigured stops)
            if breakeven_triggered and breakeven_mode == "price_level":
                exit_reason = "price_breakeven"
            elif pnl_pct < 0:
                exit_reason = "price_stop"

    # Check % based breakeven stop (only when using price_pct mode)
    if exit_reason is None and breakeven_triggered and breakeven_mode == "price_pct":
        lock_pct = breakeven_config.get("lock_pct", 2.0)
        # Exit when P&L drops to lock_pct (e.g., lock in +2% profit)
        if pnl_pct <= lock_pct:
            exit_reason = "breakeven"

    # Trailing stops use % (protect gains)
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
        trailing_stop=None,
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

    For bullish: Exit if price < EMA (lost support)
    For bearish: Exit if price > EMA (lost resistance)

    Args:
        direction: "bullish" or "bearish"
        current_price: Current price
        ema_price: Current EMA level (None if not available)

    Returns:
        Exit reason string ("lost_ema") or None if no exit triggered
    """
    if ema_price is None:
        return None

    if direction in ("bullish", "long") and current_price < ema_price:
        return "lost_ema"
    elif direction in ("bearish", "short") and current_price > ema_price:
        return "lost_ema"

    return None
