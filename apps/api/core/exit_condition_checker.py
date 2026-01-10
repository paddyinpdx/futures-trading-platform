"""
Exit Condition Checker

Evaluates condition-based exit triggers for trades.
Supports cross-ticker references, dynamic levels, and market conditions.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from schemas.trading_profiles import ExitCondition, ExitSettings
from utils.logger import log_debug


@dataclass
class ExitConditionResult:
    """Result of checking an exit condition."""

    triggered: bool
    reason: Optional[str] = None  # e.g., "take_profit", "stop_loss", "breakeven"
    details: Optional[str] = None  # Human-readable description


async def get_level_price(
    db_pool,
    ticker: str,
    level_name: str,
    as_of_time: Optional[datetime] = None,
) -> Optional[float]:
    """
    Get the current price of a level from the database.

    Args:
        db_pool: Database connection pool
        ticker: Ticker symbol (e.g., "MES1", "SPX")
        level_name: Level name (e.g., "2d_vwap", "ONL", "5m21EMA")
        as_of_time: For backtesting - get level as of this time

    Returns:
        Level price or None if not found
    """
    if as_of_time:
        # Historical lookup for backtesting
        row = await db_pool.fetchrow(
            """
            SELECT price FROM levels
            WHERE ticker = $1 AND name = $2 AND created_at <= $3
            ORDER BY created_at DESC
            LIMIT 1
            """,
            ticker,
            level_name,
            as_of_time,
        )
    else:
        # Current level
        row = await db_pool.fetchrow(
            """
            SELECT price FROM levels
            WHERE ticker = $1 AND name = $2
            ORDER BY created_at DESC
            LIMIT 1
            """,
            ticker,
            level_name,
        )

    if row and row["price"] is not None:
        return float(row["price"])
    return None


async def get_closest_zone(
    db_pool,
    ticker: str,
    zone_type: str,
    current_price: float,
    as_of_time: Optional[datetime] = None,
) -> Optional[tuple[float, float]]:
    """
    Get the closest active zone of the given type to the current price.

    Args:
        db_pool: Database connection pool
        ticker: Ticker symbol (e.g., "MES1", "SPX")
        zone_type: Zone type ("demand" or "supply")
        current_price: Current price to find closest zone to
        as_of_time: For backtesting - get zone as of this time

    Returns:
        Tuple of (top_price, bottom_price) or None if no zone found
    """
    if as_of_time:
        # Historical lookup for backtesting - get zones active at that time
        rows = await db_pool.fetch(
            """
            SELECT top_price, bottom_price FROM zones
            WHERE ticker = $1 AND name = $2 AND filled_at IS NULL
              AND created_at <= $3
            ORDER BY created_at DESC
            """,
            ticker,
            zone_type,
            as_of_time,
        )
    else:
        # Get all active (unfilled) zones of this type
        rows = await db_pool.fetch(
            """
            SELECT top_price, bottom_price FROM zones
            WHERE ticker = $1 AND name = $2 AND filled_at IS NULL
            ORDER BY created_at DESC
            """,
            ticker,
            zone_type,
        )

    if not rows:
        return None

    # Find the zone closest to current price
    closest_zone = None
    min_distance = float("inf")

    for row in rows:
        top = float(row["top_price"])
        bottom = float(row["bottom_price"])
        # Distance is 0 if price is inside the zone, otherwise distance to nearest edge
        if bottom <= current_price <= top:
            distance = 0
        else:
            distance = min(abs(current_price - top), abs(current_price - bottom))

        if distance < min_distance:
            min_distance = distance
            closest_zone = (top, bottom)

    return closest_zone


# Whitelist of valid market_conditions columns that can be queried
VALID_CONDITION_COLUMNS = {
    "momentum_state",
    "opinion_score",
    "overextension",
    "volatility_percentile",
    "price_deviation",
    "volume_surge",
    "price_structure",
    "time_multiplier",
    "session_progress",
}


async def get_market_condition(
    db_pool,
    ticker: str,
    condition_name: str,
    as_of_time: Optional[datetime] = None,
) -> Optional[str]:
    """
    Get the current value of a market condition.

    Args:
        db_pool: Database connection pool
        ticker: Ticker symbol
        condition_name: Condition field name (e.g., "momentum_state")
        as_of_time: For backtesting - get condition as of this time

    Returns:
        Condition value or None if not found
    """
    # Validate condition_name against whitelist to prevent SQL injection
    if condition_name not in VALID_CONDITION_COLUMNS:
        log_debug(
            f"Invalid condition_name: {condition_name}, must be one of {VALID_CONDITION_COLUMNS}"
        )
        return None

    if as_of_time:
        row = await db_pool.fetchrow(
            f"""
            SELECT {condition_name} FROM market_conditions
            WHERE ticker = $1 AND created_at <= $2
            ORDER BY created_at DESC
            LIMIT 1
            """,
            ticker,
            as_of_time,
        )
    else:
        row = await db_pool.fetchrow(
            f"""
            SELECT {condition_name} FROM market_conditions
            WHERE ticker = $1
            ORDER BY created_at DESC
            LIMIT 1
            """,
            ticker,
        )

    if row:
        return row[condition_name]
    return None


async def is_condition_met(
    condition: ExitCondition,
    current_prices: dict[str, float],
    entry_price: float,
    db_pool,
    is_candle_close: bool = False,
    as_of_time: Optional[datetime] = None,
) -> bool:
    """
    Check if an exit condition is currently met.

    Args:
        condition: The exit condition to evaluate
        current_prices: Dict of ticker -> current price
        entry_price: The trade's entry price
        db_pool: Database connection pool
        is_candle_close: True if this is a candle close event
        as_of_time: For backtesting - evaluate as of this time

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
        current_condition = await get_market_condition(
            db_pool,
            condition.watch_ticker,
            condition.condition_name,
            as_of_time,
        )
        return current_condition == condition.condition_value

    # === Zone-based trigger (demand/supply zones) ===
    if condition.zone_type:
        zone = await get_closest_zone(
            db_pool,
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
        level = await get_level_price(
            db_pool,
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
        level = entry_price + condition.points_from_entry

    else:
        # No trigger configured
        return False

    # Check if price is within zone
    zone_high = level + condition.zone_above
    zone_low = level - condition.zone_below

    return zone_low <= current_price <= zone_high


async def check_exit_conditions(
    exit_settings: ExitSettings,
    current_prices: dict[str, float],
    entry_price: float,
    db_pool,
    breakeven_triggered: bool = False,
    is_candle_close: bool = False,
    as_of_time: Optional[datetime] = None,
) -> ExitConditionResult:
    """
    Check all exit conditions and return result.

    Priority order:
    1. Take profit
    2. Stop loss
    3. Breakeven trigger (if not already triggered)

    Args:
        exit_settings: The exit configuration to evaluate
        current_prices: Dict of ticker -> current price
        entry_price: The trade's entry price
        db_pool: Database connection pool
        breakeven_triggered: Whether breakeven has already been triggered
        is_candle_close: True if this is a candle close event
        as_of_time: For backtesting

    Returns:
        ExitConditionResult with triggered status and reason
    """
    # Check take profit
    if exit_settings.take_profit:
        if await is_condition_met(
            exit_settings.take_profit,
            current_prices,
            entry_price,
            db_pool,
            is_candle_close,
            as_of_time,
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
            db_pool,
            is_candle_close,
            as_of_time,
        ):
            sl = exit_settings.stop_loss
            details = _describe_condition(sl, "stop loss")
            return ExitConditionResult(
                triggered=True,
                reason="stop_loss",
                details=details,
            )

    # Check breakeven trigger (only if not already triggered)
    if exit_settings.breakeven_trigger and not breakeven_triggered:
        if await is_condition_met(
            exit_settings.breakeven_trigger,
            current_prices,
            entry_price,
            db_pool,
            is_candle_close,
            as_of_time,
        ):
            be = exit_settings.breakeven_trigger
            details = _describe_condition(be, "breakeven trigger")
            return ExitConditionResult(
                triggered=True,
                reason="breakeven_trigger",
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


async def is_condition_invalidated(
    condition: ExitCondition,
    entry_price: float,
    trade_ticker: str,
    db_pool,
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
        db_pool: Database connection pool

    Returns:
        True if condition should be SKIPPED (invalidated), False if it should apply
    """
    # No invalidation zones configured means condition always applies
    if condition.invalidate_zone_above is None and condition.invalidate_zone_below is None:
        return False

    # Get the target level
    target_level: Optional[float] = None

    if condition.level_name:
        target_level = await get_level_price(
            db_pool,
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
        target_level = entry_price + condition.points_from_entry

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
    db_pool,
) -> ExitSettings:
    """
    Filter out exit conditions that are invalidated due to entry price proximity.

    This should be called at trade entry to remove conditions that shouldn't
    apply because the entry price is too close to their target levels.

    Args:
        exit_settings: The exit configuration
        entry_price: The trade's entry price
        trade_ticker: The ticker being traded
        db_pool: Database connection pool

    Returns:
        New ExitSettings with invalidated conditions set to None
    """
    import copy

    filtered = copy.deepcopy(exit_settings)

    # Check each condition for invalidation
    for field in ["take_profit", "stop_loss", "breakeven_trigger"]:
        condition = getattr(filtered, field)
        if condition:
            if await is_condition_invalidated(condition, entry_price, trade_ticker, db_pool):
                setattr(filtered, field, None)
                log_debug(f"Filtered out {field} due to invalidation zone")

    return filtered


def resolve_entry_relative_conditions(
    exit_settings: ExitSettings,
    entry_price: float,
    trade_ticker: str,
) -> ExitSettings:
    """
    Resolve points_from_entry conditions to static prices at trade entry.

    This converts relative conditions (e.g., "-10 points from entry") to
    absolute prices (e.g., "5940.0") so they don't need recalculation.

    Args:
        exit_settings: The exit configuration
        entry_price: The trade's entry price
        trade_ticker: The ticker being traded

    Returns:
        New ExitSettings with resolved static prices
    """
    import copy

    resolved = copy.deepcopy(exit_settings)

    for field in ["take_profit", "stop_loss", "breakeven_trigger"]:
        condition = getattr(resolved, field)
        if condition and condition.points_from_entry is not None:
            # Convert to static price
            original_points = condition.points_from_entry
            resolved_price = entry_price + original_points
            condition.static_price = resolved_price
            condition.points_from_entry = None
            log_debug(f"Resolved {field}: {original_points} pts -> {resolved_price}")

    return resolved
