"""
Exit Rules - Private module for trade exit condition checking

DO NOT IMPORT DIRECTLY - use TradeService public API instead.

Provides consistent exit logic across live trading and backtesting.

Architecture: 1:1 mapping between UI controls and check functions:
- Stop Loss    → check_stop_loss()
- Take Profit  → check_take_profit()
- Breakeven    → check_breakeven()
- Trailing     → check_trailing_stop()
- EMA Exit     → check_ema_exit()
"""

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Optional

from schemas.trading_profiles import (
    BreakevenSettings,
    EMAExitSettings,
    TrailingSettings,
)
from utils.logger import log_debug

if TYPE_CHECKING:
    pass


# =============================================================================
# Result Types
# =============================================================================


@dataclass
class BreakevenResult:
    """Result of checking breakeven condition."""

    triggered: bool  # True if breakeven was just triggered this tick
    active: bool  # True if breakeven is currently active (triggered previously or now)
    lock_pct: float  # The P&L % to lock in when breakeven is active


@dataclass
class ExitConditionResult:
    """Result of checking condition-based exit triggers."""

    triggered: bool
    reason: Optional[str] = None  # e.g., "take_profit", "stop_loss", "breakeven"
    details: Optional[str] = None  # Human-readable description


@dataclass
class StopTargetResult:
    """Result of checking stop loss or take profit conditions.

    For simulated orders, exit_price is the stop/target level (not current price),
    since a real broker would fill at the order price.
    """

    triggered: bool
    exit_price: Optional[float] = None  # The stop/target level to use as exit price


@dataclass
class EMAExitResult:
    """Result of checking EMA exit with reclaim tracking.

    EMA exit state machine:
    1. Trade opens on RIGHT side → ema_held=true → monitor for LOSS
    2. Trade opens on WRONG side → ema_held=false → monitor for RECLAIM
    3. RECLAIM: price crosses to right side → start timer → held for X min → reclaimed
    4. LOSS: ema_held=true and price crosses loss_buffer past EMA → exit

    Result actions:
    - should_exit=True: Exit the trade (lost EMA)
    - start_reclaim_window=True: Price just crossed to right side, start timer
    - reclaim_confirmed=True: Held right side for reclaim_minutes, now ema_held
    - reclaim_failed=True: Was reclaiming but crossed back to wrong side
    """

    should_exit: bool  # True if should exit (lost EMA with buffer)
    start_reclaim_window: bool = False  # True if should start reclaim timer
    reclaim_confirmed: bool = False  # True if reclaim window completed successfully
    reclaim_failed: bool = False  # True if was reclaiming but crossed back to wrong side
    price_vs_ema: float = 0.0  # Points from EMA (positive=above, negative=below)


# =============================================================================
# NEW: Focused Exit Check Functions (1:1 with UI controls)
# =============================================================================


def check_stop_loss(
    stop_loss_points: Optional[float],
    current_price: float,
    entry_price: float,
    direction: str,
) -> StopTargetResult:
    """
    Check if stop loss is hit.

    Args:
        stop_loss_points: Points from entry (negative = against trade, positive = profit protection)
        current_price: Current price
        entry_price: Trade entry price
        direction: "long"/"bullish" or "short"/"bearish"

    Returns:
        StopTargetResult with triggered=True and exit_price=stop_level if hit,
        otherwise triggered=False

    Sign convention:
        -10 = stop 10 points against the trade direction (normal stop loss)
        +5 = stop 5 points in the trade's favor (breakeven/profit protection)

    Direction handling is automatic (code flips for shorts).
    """
    if stop_loss_points is None:
        log_debug("check_stop_loss: stop_loss_points is None")
        return StopTargetResult(triggered=False)

    # Calculate stop price based on direction
    # For longs: stop is entry + points (negative points = below entry)
    # For shorts: stop is entry - points (negative points = above entry)
    is_short = direction in ("short", "bearish")

    if is_short:
        # Short: price going UP is loss, so negate the offset
        stop_price = entry_price - stop_loss_points
    else:
        # Long: price going DOWN is loss
        stop_price = entry_price + stop_loss_points

    # Direction-aware check
    # Long: stop when price falls to/below stop level
    # Short: stop when price rises to/above stop level
    if direction in ("long", "bullish"):
        if current_price <= stop_price:
            log_debug(f"Stop loss hit: price {current_price} <= stop {stop_price}")
            return StopTargetResult(triggered=True, exit_price=stop_price)
    else:  # short/bearish
        if current_price >= stop_price:
            log_debug(f"Stop loss hit: price {current_price} >= stop {stop_price}")
            return StopTargetResult(triggered=True, exit_price=stop_price)

    return StopTargetResult(triggered=False)


def check_take_profit(
    take_profit_points: Optional[float],
    current_price: float,
    entry_price: float,
    direction: str,
) -> StopTargetResult:
    """
    Check if take profit is hit.

    Args:
        take_profit_points: Points from entry (positive = profit target)
        current_price: Current price
        entry_price: Trade entry price
        direction: "long"/"bullish" or "short"/"bearish"

    Returns:
        StopTargetResult with triggered=True and exit_price=target_level if hit,
        otherwise triggered=False

    Note: This is provided for completeness but profit targets are typically
    handled via scale_out.targets instead.
    """
    if take_profit_points is None:
        return StopTargetResult(triggered=False)

    # Calculate target price based on direction
    # For longs: target is entry + points (above entry)
    # For shorts: target is entry - points (below entry)
    is_short = direction in ("short", "bearish")

    if is_short:
        # Short: price going DOWN is profit
        target_price = entry_price - take_profit_points
    else:
        # Long: price going UP is profit
        target_price = entry_price + take_profit_points

    # Direction-aware check
    # Long: profit when price rises to/above target
    # Short: profit when price falls to/below target
    if direction in ("long", "bullish"):
        if current_price >= target_price:
            log_debug(f"Take profit hit: price {current_price} >= target {target_price}")
            return StopTargetResult(triggered=True, exit_price=target_price)
    else:  # short/bearish
        if current_price <= target_price:
            log_debug(f"Take profit hit: price {current_price} <= target {target_price}")
            return StopTargetResult(triggered=True, exit_price=target_price)

    return StopTargetResult(triggered=False)


def check_breakeven(
    settings: Optional[BreakevenSettings],
    current_price: float,
    entry_price: float,
    direction: str,
    already_triggered: bool,
) -> BreakevenResult:
    """
    Check if breakeven should be triggered.

    Supports two trigger types:
    - "points": Trigger when profit reaches X points from entry
    - "percentage": Trigger when profit reaches X% of entry price

    Args:
        settings: BreakevenSettings with trigger_type and trigger_value
        current_price: Current market price
        entry_price: Trade entry price
        direction: "long"/"bullish" or "short"/"bearish"
        already_triggered: Whether breakeven was previously triggered

    Returns:
        BreakevenResult with triggered, active, and lock_pct (always 0 for simplified breakeven)
    """
    # Default: inactive
    if settings is None or not settings.enabled:
        return BreakevenResult(triggered=False, active=False, lock_pct=0.0)

    # If already triggered, just return active state
    if already_triggered:
        return BreakevenResult(triggered=False, active=True, lock_pct=0.0)

    # Calculate current profit
    is_long = direction in ("long", "bullish")
    if is_long:
        profit_points = current_price - entry_price
    else:
        profit_points = entry_price - current_price

    profit_pct = (profit_points / entry_price) * 100

    # Determine trigger type and value
    trigger_type = getattr(settings, "trigger_type", None)
    trigger_value = getattr(settings, "trigger_value", None)

    # Handle legacy settings (backward compatibility)
    if trigger_type is None or trigger_value is None:
        # Fall back to legacy trigger_pct if available
        legacy_trigger_pct = getattr(settings, "trigger_pct", None)
        if legacy_trigger_pct is not None:
            trigger_type = "percentage"
            trigger_value = legacy_trigger_pct
        else:
            # No valid trigger configured
            return BreakevenResult(triggered=False, active=False, lock_pct=0.0)

    # Check trigger based on type
    if trigger_type == "points":
        if profit_points >= trigger_value:
            log_debug(
                f"Breakeven triggered: profit {profit_points:.2f} pts >= trigger {trigger_value} pts"
            )
            return BreakevenResult(triggered=True, active=True, lock_pct=0.0)
    elif trigger_type == "percentage":
        if profit_pct >= trigger_value:
            log_debug(f"Breakeven triggered: profit {profit_pct:.2f}% >= trigger {trigger_value}%")
            return BreakevenResult(triggered=True, active=True, lock_pct=0.0)

    return BreakevenResult(triggered=False, active=False, lock_pct=0.0)


def check_trailing_stop(
    settings: Optional[TrailingSettings],
    pnl_pct: float,
    peak_pnl_pct: float,
) -> Optional[str]:
    """
    Check if trailing stop is triggered.

    Args:
        settings: TrailingSettings with trigger_pct and trail_pct
        pnl_pct: Current P&L percentage
        peak_pnl_pct: Peak P&L percentage achieved

    Returns:
        "trailing_stop" if triggered, None otherwise
    """
    if settings is None or not settings.enabled:
        return None

    trigger_pct = settings.trigger_pct
    trail_pct = settings.trail_pct

    # Only activate trailing after peak reaches trigger
    if peak_pnl_pct < trigger_pct:
        return None

    # Calculate trailing stop level
    trailing_stop_level = peak_pnl_pct - trail_pct

    # Check if P&L dropped to trailing stop
    if pnl_pct <= trailing_stop_level:
        log_debug(
            f"Trailing stop hit: P&L {pnl_pct:.1f}% <= trailing level {trailing_stop_level:.1f}%"
        )
        return "trailing_stop"

    return None


def check_ema_exit(
    settings: Optional[EMAExitSettings],
    direction: str,
    current_price: float,
    ema_price: Optional[float],
    entry_price: Optional[float] = None,
    ema_at_open: Optional[float] = None,
    ema_reclaimed: bool = False,
    ema_reclaim_start: Optional[datetime] = None,
    current_time: Optional[datetime] = None,
) -> EMAExitResult:
    """
    Check EMA exit state with reclaim window support.

    State machine:
    1. Trade opens on RIGHT side (or has reclaimed) → monitor for LOSS
       - If price crosses loss_buffer_points past EMA to wrong side → exit
    2. Trade opens on WRONG side and hasn't reclaimed → monitor for RECLAIM
       - If price crosses to right side → start reclaim window
       - If held right side for reclaim_minutes → reclaimed! → now monitor for loss
       - If crosses back to wrong side during window → reclaim failed, reset

    For longs: right side = above EMA, wrong side = below EMA
    For shorts: right side = below EMA, wrong side = above EMA

    Args:
        settings: EMAExitSettings with enabled flag and config
        direction: "long"/"bullish" or "short"/"bearish"
        current_price: Current price
        ema_price: Current EMA level (None if not available)
        entry_price: Trade entry price (for determining initial state if ema_at_open set)
        ema_at_open: The actual EMA price at trade open (not a delta)
        ema_reclaimed: Whether trade has successfully reclaimed the EMA
        ema_reclaim_start: When reclaim window started (price crossed to right side)
        current_time: Current timestamp for calculating elapsed time

    Returns:
        EMAExitResult with action flags
    """
    # Not enabled or no EMA price - no action
    if settings is None or not settings.enabled:
        return EMAExitResult(should_exit=False)

    if ema_price is None:
        return EMAExitResult(should_exit=False)

    # Calculate current price vs EMA
    price_vs_ema = current_price - ema_price  # Positive = above, negative = below
    is_long = direction in ("long", "bullish")

    # Determine if price is on right/wrong side
    # Long: right side = above (positive), wrong side = below (negative)
    # Short: right side = below (negative), wrong side = above (positive)
    if is_long:
        price_on_right_side = price_vs_ema >= 0
        price_on_wrong_side = price_vs_ema < 0
    else:
        price_on_right_side = price_vs_ema <= 0
        price_on_wrong_side = price_vs_ema > 0

    # Determine if trade "has" the EMA (opened on right side or has reclaimed)
    ema_held = ema_reclaimed
    if not ema_held and ema_at_open is not None and entry_price is not None:
        # Check initial state: did trade open on right side?
        # ema_at_open is the actual EMA price at entry time
        # Longs: right side = entry_price >= ema_at_open (opened above EMA)
        # Shorts: right side = entry_price <= ema_at_open (opened below EMA)
        if is_long:
            ema_held = entry_price >= ema_at_open
        else:
            ema_held = entry_price <= ema_at_open

    # Get settings
    reclaim_minutes = settings.reclaim_minutes or 0
    loss_buffer = getattr(settings, "loss_buffer_points", 3.0) or 3.0

    # STATE 1: Trade HAS the EMA - monitor for LOSS
    if ema_held:
        # Calculate how far past EMA price is on wrong side
        if is_long:
            # Long: loss when price is loss_buffer below EMA
            loss_threshold = ema_price - loss_buffer
            if current_price <= loss_threshold:
                log_debug(
                    f"EMA LOST: long price {current_price} <= {loss_threshold} "
                    f"({loss_buffer} pts below EMA {ema_price})"
                )
                return EMAExitResult(should_exit=True, price_vs_ema=price_vs_ema)
        else:
            # Short: loss when price is loss_buffer above EMA
            loss_threshold = ema_price + loss_buffer
            if current_price >= loss_threshold:
                log_debug(
                    f"EMA LOST: short price {current_price} >= {loss_threshold} "
                    f"({loss_buffer} pts above EMA {ema_price})"
                )
                return EMAExitResult(should_exit=True, price_vs_ema=price_vs_ema)

        # Still has EMA - no action
        return EMAExitResult(should_exit=False, price_vs_ema=price_vs_ema)

    # STATE 2: Trade NEEDS to reclaim the EMA - monitor for RECLAIM
    # Price is on RIGHT side - check reclaim status
    if price_on_right_side:
        # First time crossing to right side - start reclaim window
        if ema_reclaim_start is None:
            log_debug(
                f"EMA reclaim started: {direction} price {current_price} "
                f"crossed to right side of EMA {ema_price}"
            )
            return EMAExitResult(
                should_exit=False,
                start_reclaim_window=True,
                price_vs_ema=price_vs_ema,
            )

        # Check if reclaim window has expired (successfully held right side)
        if current_time is not None:
            elapsed = (current_time - ema_reclaim_start).total_seconds() / 60.0
            if elapsed >= reclaim_minutes:
                log_debug(
                    f"EMA RECLAIMED: held right side for {elapsed:.1f} min >= {reclaim_minutes} min"
                )
                return EMAExitResult(
                    should_exit=False,
                    reclaim_confirmed=True,
                    price_vs_ema=price_vs_ema,
                )
            else:
                log_debug(f"EMA reclaim in progress: {elapsed:.1f} / {reclaim_minutes} min")

        # Still in reclaim window, holding right side
        return EMAExitResult(should_exit=False, price_vs_ema=price_vs_ema)

    # Price is on WRONG side while trying to reclaim
    if price_on_wrong_side and ema_reclaim_start is not None:
        # Was trying to reclaim but crossed back to wrong side - failed
        log_debug(
            f"EMA reclaim FAILED: {direction} price {current_price} "
            f"crossed back to wrong side of EMA {ema_price}"
        )
        return EMAExitResult(
            should_exit=False,
            reclaim_failed=True,
            price_vs_ema=price_vs_ema,
        )

    # On wrong side, not trying to reclaim - EMA exit not in play
    return EMAExitResult(should_exit=False, price_vs_ema=price_vs_ema)
