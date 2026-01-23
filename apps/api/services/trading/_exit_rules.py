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
from typing import TYPE_CHECKING, Any, Dict, Optional

from schemas.trading_profiles import (
    BreakevenSettings,
    EMAExitSettings,
    ExitCondition,
    ExitSettings,
    TrailingSettings,
)
from utils.logger import log_debug

if TYPE_CHECKING:
    from repositories import Repositories


# =============================================================================
# Result Types
# =============================================================================


@dataclass
class ExitCheckResult:
    """Result of checking price/percentage-based exit conditions (legacy)."""

    should_exit: bool
    exit_reason: Optional[str]
    breakeven_just_triggered: bool
    effective_stop: float
    trailing_stop: Optional[float]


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
class EMAExitResult:
    """Result of checking EMA exit with reclaim tracking.

    States:
    - price_below_ema=False: Price is on the right side of EMA, no action needed
    - price_below_ema=True, should_exit=False: Price lost EMA, waiting for reclaim
    - price_below_ema=True, should_exit=True: Reclaim window expired, exit trade
    - reclaimed=True: Price was below but has reclaimed (reset tracking)
    """

    price_below_ema: bool  # True if price is on wrong side of EMA
    should_exit: bool  # True if reclaim window expired and should exit
    reclaimed: bool  # True if price just reclaimed EMA (was below, now above)


# =============================================================================
# NEW: Focused Exit Check Functions (1:1 with UI controls)
# =============================================================================


def check_stop_loss(
    condition: Optional[ExitCondition],
    current_price: float,
    entry_price: float,
    direction: str,
) -> Optional[str]:
    """
    Check if stop loss condition is met.

    Args:
        condition: ExitCondition with target level
        current_price: Current price
        entry_price: Trade entry price
        direction: "long"/"bullish" or "short"/"bearish"

    Returns:
        "stop_loss" if triggered, None otherwise
    """
    if condition is None:
        log_debug("check_stop_loss: condition is None")
        return None

    # Resolve target price (direction-aware for relative conditions)
    target = _resolve_condition_price(condition, entry_price, direction)
    if target is None:
        log_debug("check_stop_loss: target is None after resolve")
        return None

    # Apply zones (tolerance around target)
    zone_high = target + (condition.zone_above or 0)
    zone_low = target - (condition.zone_below or 0)

    from utils.logger import log_info

    log_info(
        f"DEBUG check_stop_loss: price={current_price}, target={target}, "
        f"zone_low={zone_low}, zone_high={zone_high}, dir={direction}"
    )

    # Direction-aware check
    # Long: stop when price falls to/below target
    # Short: stop when price rises to/above target
    if direction in ("long", "bullish"):
        if current_price <= zone_high:
            log_debug(f"Stop loss hit: price {current_price} <= zone_high {zone_high}")
            return "stop_loss"
    else:  # short/bearish
        if current_price >= zone_low:
            log_debug(f"Stop loss hit: price {current_price} >= zone_low {zone_low}")
            return "stop_loss"

    return None


def check_take_profit(
    condition: Optional[ExitCondition],
    current_price: float,
    entry_price: float,
    direction: str,
) -> Optional[str]:
    """
    Check if take profit condition is met.

    Args:
        condition: ExitCondition with target level
        current_price: Current price
        entry_price: Trade entry price
        direction: "long"/"bullish" or "short"/"bearish"

    Returns:
        "take_profit" if triggered, None otherwise
    """
    if condition is None:
        return None

    # Resolve target price (direction-aware for relative conditions)
    target = _resolve_condition_price(condition, entry_price, direction)
    if target is None:
        return None

    # Apply zones (tolerance around target)
    zone_high = target + (condition.zone_above or 0)
    zone_low = target - (condition.zone_below or 0)

    # Direction-aware check
    # Long: profit when price rises to/above target
    # Short: profit when price falls to/below target
    if direction in ("long", "bullish"):
        if current_price >= zone_low:
            log_debug(f"Take profit hit: price {current_price} >= zone_low {zone_low}")
            return "take_profit"
    else:  # short/bearish
        if current_price <= zone_high:
            log_debug(f"Take profit hit: price {current_price} <= zone_high {zone_high}")
            return "take_profit"

    return None


def check_breakeven(
    settings: Optional[BreakevenSettings],
    pnl_pct: float,
    already_triggered: bool,
) -> BreakevenResult:
    """
    Check if breakeven should be triggered or if breakeven stop hit.

    Args:
        settings: BreakevenSettings with trigger_pct and lock_pct
        pnl_pct: Current P&L percentage
        already_triggered: Whether breakeven was previously triggered

    Returns:
        BreakevenResult with triggered, active, and lock_pct
    """
    # Default: inactive
    if settings is None or not settings.enabled:
        return BreakevenResult(triggered=False, active=False, lock_pct=0.0)

    trigger_pct = settings.trigger_pct
    lock_pct = settings.lock_pct

    # If already triggered, just return active state
    if already_triggered:
        return BreakevenResult(triggered=False, active=True, lock_pct=lock_pct)

    # Check if we should trigger breakeven
    if pnl_pct >= trigger_pct:
        log_debug(f"Breakeven triggered: P&L {pnl_pct:.1f}% >= trigger {trigger_pct}%")
        return BreakevenResult(triggered=True, active=True, lock_pct=lock_pct)

    return BreakevenResult(triggered=False, active=False, lock_pct=lock_pct)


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
    ema_reclaim_start: Optional[datetime] = None,
    current_time: Optional[datetime] = None,
) -> EMAExitResult:
    """
    Check if price has lost the specified EMA, with optional reclaim window support.

    When reclaim tracking is used (ema_reclaim_start and current_time provided):
    - First time losing EMA: starts reclaim window (don't exit yet)
    - In reclaim window: waits for price to reclaim or window to expire
    - Window expired: triggers exit

    Without reclaim tracking (or reclaim_minutes=0): exits immediately on EMA loss.

    Args:
        settings: EMAExitSettings with enabled flag and config
        direction: "long"/"bullish" or "short"/"bearish"
        current_price: Current price
        ema_price: Current EMA level (None if not available)
        ema_reclaim_start: When EMA loss started (None if not currently in loss state)
        current_time: Current timestamp for calculating elapsed time

    Returns:
        EMAExitResult with price_below_ema, should_exit, and reclaimed flags
    """
    # Not enabled or no EMA price - no action
    if settings is None or not settings.enabled:
        return EMAExitResult(price_below_ema=False, should_exit=False, reclaimed=False)

    if ema_price is None:
        return EMAExitResult(price_below_ema=False, should_exit=False, reclaimed=False)

    # Check if price is on wrong side of EMA
    is_long = direction in ("long", "bullish")
    price_below_ema = (is_long and current_price < ema_price) or (
        not is_long and current_price > ema_price
    )

    # Price is on the right side of EMA
    if not price_below_ema:
        # Was in reclaim period but price recovered
        if ema_reclaim_start is not None:
            log_debug(f"EMA reclaimed: price {current_price} back on right side of EMA {ema_price}")
            return EMAExitResult(price_below_ema=False, should_exit=False, reclaimed=True)
        # Normal state - price on right side of EMA
        return EMAExitResult(price_below_ema=False, should_exit=False, reclaimed=False)

    # Price is on wrong side of EMA - check reclaim window
    reclaim_minutes = settings.reclaim_minutes or 0

    # No reclaim window configured or no current_time for tracking - exit immediately
    if reclaim_minutes <= 0 or current_time is None:
        log_debug(f"EMA exit (no reclaim): price {current_price} lost EMA {ema_price}")
        return EMAExitResult(price_below_ema=True, should_exit=True, reclaimed=False)

    # First time losing EMA - start reclaim window (don't exit yet)
    if ema_reclaim_start is None:
        log_debug(
            f"EMA loss detected: price {current_price} vs EMA {ema_price}, "
            f"starting {reclaim_minutes}min reclaim window"
        )
        return EMAExitResult(price_below_ema=True, should_exit=False, reclaimed=False)

    # In reclaim window - check if expired
    elapsed = (current_time - ema_reclaim_start).total_seconds() / 60.0

    if elapsed >= reclaim_minutes:
        log_debug(f"EMA reclaim window expired: {elapsed:.1f}min >= {reclaim_minutes}min, exiting")
        return EMAExitResult(price_below_ema=True, should_exit=True, reclaimed=False)

    # Still in reclaim window
    log_debug(f"EMA reclaim window: {elapsed:.1f}min / {reclaim_minutes}min, waiting for reclaim")
    return EMAExitResult(price_below_ema=True, should_exit=False, reclaimed=False)


def _resolve_condition_price(
    condition: ExitCondition,
    entry_price: float,
    direction: str = "long",
) -> Optional[float]:
    """
    Resolve an ExitCondition to a concrete price.

    Handles static_price, points_from_entry, and pct_from_entry.
    Level-based conditions require async lookup (handled separately).

    Args:
        condition: The exit condition
        entry_price: Trade entry price for relative calculations
        direction: Trade direction for relative calculations ("long"/"bullish" or "short"/"bearish")

    Returns:
        Resolved price or None if cannot be resolved synchronously
    """
    if condition.static_price is not None:
        return condition.static_price

    # Direction matters for relative conditions:
    # For SHORT, price going UP is a loss, so we negate the offset
    is_short = direction in ("short", "bearish")

    if condition.points_from_entry is not None:
        points = condition.points_from_entry
        if is_short:
            points = -points
        return entry_price + points

    if condition.pct_from_entry is not None:
        pct = condition.pct_from_entry
        if is_short:
            pct = -pct
        return entry_price * (1 + pct / 100)

    # Level-based or zone-based conditions need async resolution
    if condition.level_name is not None:
        return None  # Requires database lookup

    if condition.zone_type is not None:
        return None  # Requires database lookup

    return None


# =============================================================================
# Price-Based Exit Checks
# =============================================================================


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
            # For breakeven stops in price_level mode: exit when price hits breakeven (lock in gains)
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
            # For breakeven stops in price_level mode: exit when price hits breakeven (lock in gains)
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


def check_pnl_exit(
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
    Check if trade should exit based on percentage conditions.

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


# =============================================================================
# Condition-Based Exit Checks (zones, levels, market conditions)
# =============================================================================


async def is_condition_met(
    condition: ExitCondition,
    current_prices: dict[str, float],
    entry_price: float,
    repos: "Repositories",
    is_candle_close: bool = False,
    as_of_time: Optional[datetime] = None,
    direction: str = "long",
) -> bool:
    """
    Check if an exit condition is currently met.

    Args:
        condition: The exit condition to evaluate
        current_prices: Dict of ticker -> current price
        entry_price: The trade's entry price
        repos: Repository container for database access
        is_candle_close: True if this is a candle close event
        as_of_time: For backtesting - evaluate as of this time
        direction: Trade direction for relative calculations ("long"/"bullish" or "short"/"bearish")

    Returns:
        True if condition is met, False otherwise
    """
    # Check trigger timing - skip if condition requires close but this isn't one
    if condition.trigger_on == "close" and not is_candle_close:
        return False

    # Get current price for watched ticker
    current_price = current_prices.get(condition.watch_ticker)
    if current_price is None:
        log_debug(f"No price available for {condition.watch_ticker}")
        return False

    # === Market condition trigger ===
    if condition.condition_name:
        current_condition = await repos.conditions.get_condition(
            condition.watch_ticker,
            condition.condition_name,
            as_of_time,
        )
        return current_condition == condition.condition_value

    # === Zone-based trigger (demand/supply zones) ===
    if condition.zone_type:
        zone = await repos.zones.get_closest_zone(
            condition.watch_ticker,
            condition.zone_type,
            current_price,
            as_of_time,
        )
        if zone is None:
            log_debug(f"No active {condition.zone_type} zone found for {condition.watch_ticker}")
            return False

        top, bottom = zone
        entry_points = condition.zone_entry_points or 0

        # For demand zone: trigger when price is entry_points below the top (into the zone)
        # For supply zone: trigger when price is entry_points above the bottom (into the zone)
        if condition.zone_type == "demand":
            # Demand zone: price coming down into it, trigger when N pts into zone from top
            trigger_level = top - entry_points
            is_met = current_price <= trigger_level and current_price >= bottom
            log_debug(
                f"Demand zone check: price={current_price}, zone={bottom}-{top}, "
                f"trigger_level={trigger_level}, met={is_met}"
            )
            return is_met
        else:  # supply
            # Supply zone: price going up into it, trigger when N pts into zone from bottom
            trigger_level = bottom + entry_points
            is_met = current_price >= trigger_level and current_price <= top
            log_debug(
                f"Supply zone check: price={current_price}, zone={bottom}-{top}, "
                f"trigger_level={trigger_level}, met={is_met}"
            )
            return is_met

    # === Price-based triggers ===

    # Resolve the reference level
    level: Optional[float] = None

    if condition.level_name:
        level = await repos.levels.get_level_price(
            condition.watch_ticker,
            condition.level_name,
            as_of_time,
        )
        if level is None:
            log_debug(f"Level {condition.level_name} not found for {condition.watch_ticker}")
            return False
        # Apply level offset if specified (e.g., "5 pts below 8EMA")
        if condition.level_offset is not None:
            level = level + condition.level_offset

    elif condition.static_price is not None:
        level = condition.static_price

    elif condition.points_from_entry is not None:
        # Direction matters: for SHORT, price going UP is a loss, so negate the offset
        points = condition.points_from_entry
        if direction in ("short", "bearish"):
            points = -points
        level = entry_price + points

    else:
        # No trigger configured
        return False

    # Check if price is within zone
    zone_high = level + condition.zone_above
    zone_low = level - condition.zone_below

    return zone_low <= current_price <= zone_high


async def check_condition_based_exits(
    exit_settings: ExitSettings,
    current_prices: dict[str, float],
    entry_price: float,
    repos: "Repositories",
    breakeven_triggered: bool = False,
    is_candle_close: bool = False,
    as_of_time: Optional[datetime] = None,
    direction: str = "long",
) -> ExitConditionResult:
    """
    Check all condition-based exit rules and return result.

    Priority order:
    1. Take profit
    2. Stop loss
    3. Breakeven trigger (if not already triggered)

    Args:
        exit_settings: The exit configuration to evaluate
        current_prices: Dict of ticker -> current price
        entry_price: The trade's entry price
        repos: Repository container for database access
        breakeven_triggered: Whether breakeven has already been triggered
        is_candle_close: True if this is a candle close event
        as_of_time: For backtesting
        direction: Trade direction for relative calculations ("long"/"bullish" or "short"/"bearish")

    Returns:
        ExitConditionResult with triggered status and reason
    """
    # Check take profit
    if exit_settings.take_profit:
        if await is_condition_met(
            exit_settings.take_profit,
            current_prices,
            entry_price,
            repos,
            is_candle_close,
            as_of_time,
            direction,
        ):
            tp = exit_settings.take_profit
            details = _describe_condition(tp, "take profit")
            return ExitConditionResult(
                triggered=True,
                reason="take_profit",
                details=details,
            )

    # Check stop loss
    if exit_settings.stop_loss:
        if await is_condition_met(
            exit_settings.stop_loss,
            current_prices,
            entry_price,
            repos,
            is_candle_close,
            as_of_time,
            direction,
        ):
            sl = exit_settings.stop_loss
            details = _describe_condition(sl, "stop loss")
            return ExitConditionResult(
                triggered=True,
                reason="stop_loss",
                details=details,
            )

    return ExitConditionResult(triggered=False)


def _describe_condition(condition: ExitCondition, context: str) -> str:
    """Generate human-readable description of a triggered condition."""
    parts = [f"{context}:"]

    if condition.zone_type:
        # Zone-based trigger
        entry_pts = condition.zone_entry_points or 0
        parts.append(f"{condition.watch_ticker} {entry_pts}pts into {condition.zone_type} zone")
    elif condition.level_name:
        # Level with optional offset
        if condition.level_offset is not None and condition.level_offset != 0:
            offset_dir = "above" if condition.level_offset > 0 else "below"
            offset_abs = abs(condition.level_offset)
            parts.append(
                f"{condition.watch_ticker} {offset_abs}pts {offset_dir} {condition.level_name}"
            )
        else:
            parts.append(f"{condition.watch_ticker} at {condition.level_name}")
    elif condition.static_price is not None:
        parts.append(f"{condition.watch_ticker} at {condition.static_price}")
    elif condition.points_from_entry is not None:
        sign = "+" if condition.points_from_entry >= 0 else ""
        parts.append(f"{condition.watch_ticker} {sign}{condition.points_from_entry} pts from entry")
    elif condition.condition_name:
        parts.append(
            f"{condition.watch_ticker} {condition.condition_name}={condition.condition_value}"
        )

    if condition.zone_above > 0 or condition.zone_below > 0:
        parts.append(f"(zone: +{condition.zone_above}/-{condition.zone_below})")

    if condition.trigger_on == "close":
        parts.append("[on close]")

    return " ".join(parts)


# =============================================================================
# Condition Invalidation (for filtering exits at trade entry)
# =============================================================================


async def is_condition_invalidated(
    condition: ExitCondition,
    entry_price: float,
    trade_ticker: str,
    repos: "Repositories",
    direction: str = "long",
) -> bool:
    """
    Check if a condition should be invalidated because entry price is too close to target.

    Invalidation zones prevent exit conditions from applying when the trade
    entry price is within a specified distance of the target level.

    Example: TP at prior_rth_high with invalidate_zone_above=5, invalidate_zone_below=3
    If entry price is within 5 pts above or 3 pts below prior_rth_high, the TP is skipped.

    Args:
        condition: The exit condition to check
        entry_price: The trade's entry price
        trade_ticker: The ticker being traded
        repos: Repository container for database access
        direction: Trade direction for relative calculations ("long"/"bullish" or "short"/"bearish")

    Returns:
        True if condition should be SKIPPED (invalidated), False if it should apply
    """
    # No invalidation zones configured means condition always applies
    if condition.invalidate_zone_above is None and condition.invalidate_zone_below is None:
        return False

    # Get the target level
    target_level: Optional[float] = None

    if condition.level_name:
        target_level = await repos.levels.get_level_price(
            condition.watch_ticker or trade_ticker,
            condition.level_name,
        )
        if target_level is None:
            # Can't determine target, don't invalidate
            return False
        # Apply level offset if specified
        if condition.level_offset is not None:
            target_level = target_level + condition.level_offset

    elif condition.static_price is not None:
        target_level = condition.static_price

    elif condition.points_from_entry is not None:
        # Direction matters: for SHORT, price going UP is a loss, so negate the offset
        points = condition.points_from_entry
        if direction in ("short", "bearish"):
            points = -points
        target_level = entry_price + points

    else:
        # Zone-based or market condition triggers don't have invalidation zones
        return False

    # Check if entry price is within invalidation zone
    invalidate_above = condition.invalidate_zone_above or 0
    invalidate_below = condition.invalidate_zone_below or 0

    # Calculate the invalidation zone bounds
    zone_top = target_level + invalidate_above
    zone_bottom = target_level - invalidate_below

    # If entry price is within the invalidation zone, condition is invalidated
    is_invalidated = zone_bottom <= entry_price <= zone_top

    if is_invalidated:
        log_debug(
            f"Condition invalidated: entry_price={entry_price} within "
            f"invalidation zone [{zone_bottom}, {zone_top}] of target {target_level}"
        )

    return is_invalidated


async def filter_invalidated_conditions(
    exit_settings: ExitSettings,
    entry_price: float,
    trade_ticker: str,
    repos: "Repositories",
    direction: str = "long",
) -> ExitSettings:
    """
    Filter out exit conditions that are invalidated due to entry price proximity.

    This should be called at trade entry to remove conditions that shouldn't
    apply because the entry price is too close to their target levels.

    Args:
        exit_settings: The exit configuration
        entry_price: The trade's entry price
        trade_ticker: The ticker being traded
        repos: Repository container for database access
        direction: Trade direction for relative calculations ("long"/"bullish" or "short"/"bearish")

    Returns:
        New ExitSettings with invalidated conditions set to None
    """
    import copy

    filtered = copy.deepcopy(exit_settings)

    # Check each condition for invalidation
    for field in ["take_profit", "stop_loss"]:
        condition = getattr(filtered, field)
        if condition:
            if await is_condition_invalidated(
                condition, entry_price, trade_ticker, repos, direction
            ):
                setattr(filtered, field, None)
                log_debug(f"Filtered out {field} due to invalidation zone")

    return filtered


def resolve_entry_relative_conditions(
    exit_settings: ExitSettings,
    entry_price: float,
    trade_ticker: str,
    direction: str = "long",
) -> ExitSettings:
    """
    Resolve points_from_entry conditions to static prices at trade entry.

    This converts relative conditions (e.g., "-10 points from entry") to
    absolute prices (e.g., "5940.0") so they don't need recalculation.

    Args:
        exit_settings: The exit configuration
        entry_price: The trade's entry price
        trade_ticker: The ticker being traded
        direction: Trade direction for relative calculations ("long"/"bullish" or "short"/"bearish")

    Returns:
        New ExitSettings with resolved static prices
    """
    import copy

    resolved = copy.deepcopy(exit_settings)

    # Direction matters: for SHORT, price going UP is a loss, so negate the offset
    is_short = direction in ("short", "bearish")

    for field in ["take_profit", "stop_loss"]:
        condition = getattr(resolved, field)
        if condition and condition.points_from_entry is not None:
            # Convert to static price
            original_points = condition.points_from_entry
            points = -original_points if is_short else original_points
            resolved_price = entry_price + points
            condition.static_price = resolved_price
            condition.points_from_entry = None
            log_debug(f"Resolved {field}: {original_points} pts -> {resolved_price}")

    return resolved
