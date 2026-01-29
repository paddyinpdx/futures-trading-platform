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
    condition: Optional[ExitCondition],
    current_price: float,
    entry_price: float,
    direction: str,
) -> StopTargetResult:
    """
    Check if stop loss condition is met.

    Args:
        condition: ExitCondition with target level
        current_price: Current price
        entry_price: Trade entry price
        direction: "long"/"bullish" or "short"/"bearish"

    Returns:
        StopTargetResult with triggered=True and exit_price=stop_level if hit,
        otherwise triggered=False
    """
    if condition is None:
        log_debug("check_stop_loss: condition is None")
        return StopTargetResult(triggered=False)

    # Resolve target price (direction-aware for relative conditions)
    target = _resolve_condition_price(condition, entry_price, direction)
    if target is None:
        log_debug("check_stop_loss: target is None after resolve")
        return StopTargetResult(triggered=False)

    # Apply zones (tolerance around target)
    zone_high = target + (condition.zone_above or 0)
    zone_low = target - (condition.zone_below or 0)

    # Direction-aware check
    # Long: stop when price falls to/below target (exit at zone_high - the stop level)
    # Short: stop when price rises to/above target (exit at zone_low - the stop level)
    if direction in ("long", "bullish"):
        if current_price <= zone_high:
            log_debug(f"Stop loss hit: price {current_price} <= zone_high {zone_high}")
            return StopTargetResult(triggered=True, exit_price=zone_high)
    else:  # short/bearish
        if current_price >= zone_low:
            log_debug(f"Stop loss hit: price {current_price} >= zone_low {zone_low}")
            return StopTargetResult(triggered=True, exit_price=zone_low)

    return StopTargetResult(triggered=False)


def check_take_profit(
    condition: Optional[ExitCondition],
    current_price: float,
    entry_price: float,
    direction: str,
) -> StopTargetResult:
    """
    Check if take profit condition is met.

    Args:
        condition: ExitCondition with target level
        current_price: Current price
        entry_price: Trade entry price
        direction: "long"/"bullish" or "short"/"bearish"

    Returns:
        StopTargetResult with triggered=True and exit_price=target_level if hit,
        otherwise triggered=False
    """
    if condition is None:
        return StopTargetResult(triggered=False)

    # Resolve target price (direction-aware for relative conditions)
    target = _resolve_condition_price(condition, entry_price, direction)
    if target is None:
        return StopTargetResult(triggered=False)

    # Apply zones (tolerance around target)
    zone_high = target + (condition.zone_above or 0)
    zone_low = target - (condition.zone_below or 0)

    # Direction-aware check
    # Long: profit when price rises to/above target (exit at zone_low - the target level)
    # Short: profit when price falls to/below target (exit at zone_high - the target level)
    if direction in ("long", "bullish"):
        if current_price >= zone_low:
            log_debug(f"Take profit hit: price {current_price} >= zone_low {zone_low}")
            return StopTargetResult(triggered=True, exit_price=zone_low)
    else:  # short/bearish
        if current_price <= zone_high:
            log_debug(f"Take profit hit: price {current_price} <= zone_high {zone_high}")
            return StopTargetResult(triggered=True, exit_price=zone_high)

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
    watch_ticker = condition.watch_ticker
    if watch_ticker is None:
        log_debug("Condition has no watch_ticker set")
        return False

    current_price = current_prices.get(watch_ticker)
    if current_price is None:
        log_debug(f"No price available for {watch_ticker}")
        return False

    # === Market condition trigger ===
    if condition.condition_name:
        current_condition = await repos.conditions.get_condition(
            watch_ticker,
            condition.condition_name,
            as_of_time,
        )
        return current_condition == condition.condition_value

    # === Zone-based trigger (demand/supply zones) ===
    if condition.zone_type:
        zone = await repos.zones.get_closest_zone(
            watch_ticker,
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
            watch_ticker,
            condition.level_name,
            as_of_time,
        )
        if level is None:
            log_debug(f"Level {condition.level_name} not found for {watch_ticker}")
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
