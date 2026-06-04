"""
Exit Rules - Private module for trade exit condition checking

DO NOT IMPORT DIRECTLY - use TradeService public API instead.

Provides consistent exit logic across live trading and backtesting.

Architecture: 1:1 mapping between UI controls and check functions:
- Stop Loss     → check_stop_loss()
- Take Profit   → check_take_profit()
- Tighter Stop  → check_tighter_stop()
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from utils.logger import log_debug


# =============================================================================
# Result Types
# =============================================================================


@dataclass
class TighterStopResult:
    """Result of checking tighter stop condition."""

    triggered: bool  # True if tighter stop was just triggered this tick
    stop_points: float = 0.0  # Signed pts from entry (+profit/0=BE/-loss)


@dataclass
class StopTargetResult:
    """Result of checking stop loss or take profit conditions.

    For simulated orders, exit_price is the stop/target level (not current price),
    since a real broker would fill at the order price.
    """

    triggered: bool
    exit_price: Optional[float] = None  # The stop/target level to use as exit price


# =============================================================================
# Focused Exit Check Functions (1:1 with UI controls)
# =============================================================================


def check_stop_loss(
    stop_price: Optional[float],
    current_price: float,
    direction: str,
    prev_price: Optional[float] = None,
) -> StopTargetResult:
    """
    Check if stop loss is hit.

    Args:
        stop_price: Absolute stop loss price (resolved at trade creation or manual edit)
        current_price: Current price
        direction: "long"/"bullish" or "short"/"bearish"
        prev_price: Price at the previous check. Used to distinguish a clean
            cross (prev on correct side, current past) from a stop that was
            moved behind a market already past it. When None, falls back to
            pessimistic current_price fill.

    Returns:
        StopTargetResult with triggered set and exit_price reflecting the most
        realistic fill:
          - Clean cross: exit at stop_price (resting stop order fills near the level)
          - Already past (or unknown): exit at current_price (stop effectively
            moved behind market; backtest books adverse fill)

    Note:
        Why the prev_price branch exists: a resting IBKR stop order fills at
        ~stop_price the instant price touches it. Under 5-sec backtest
        downsampling, the sample where the cross is first observed can be many
        points past the stop, producing phantom slippage that doesn't exist in
        live trading. prev_price lets us detect the clean-cross case and price
        the fill realistically. The already-past branch is still needed for
        legitimately-placed stops behind the market (e.g. a manual operator
        edit moving the stop adverse) — those immediately fill at the
        prevailing price.
    """
    if stop_price is None:
        return StopTargetResult(triggered=False)

    is_long = direction in ("long", "bullish")

    if is_long:
        if current_price > stop_price:
            return StopTargetResult(triggered=False)
        log_debug(f"Stop loss hit: price {current_price} <= stop {stop_price}")
        clean_cross = prev_price is not None and prev_price > stop_price
        fill = stop_price if clean_cross else min(stop_price, current_price)
        return StopTargetResult(triggered=True, exit_price=fill)
    else:
        if current_price < stop_price:
            return StopTargetResult(triggered=False)
        log_debug(f"Stop loss hit: price {current_price} >= stop {stop_price}")
        clean_cross = prev_price is not None and prev_price < stop_price
        fill = stop_price if clean_cross else max(stop_price, current_price)
        return StopTargetResult(triggered=True, exit_price=fill)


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


def check_time_based_exit(
    pnl_points: float,
    peak_pnl_points: float,
    opened_at: datetime,
    current_time: datetime,
    minutes: float,
    adverse_points: float,
) -> StopTargetResult:
    """
    Check if trade should exit based on time + adverse excursion.

    After `minutes` since entry, if the trade is `adverse_points` or more
    against the position AND never bounced significantly, trigger exit.

    Trades that reached meaningful profit (peak > adverse threshold) are
    excluded — those are retracements, not failed entries.

    Research basis: trades 10+ pts adverse after 5 minutes have only 38.5%
    win rate vs 67% for clean trades.

    Args:
        pnl_points: Current P&L in points (negative = adverse)
        peak_pnl_points: Best P&L reached so far (from peak_pnl_pts)
        opened_at: Trade entry timestamp
        current_time: Current timestamp
        minutes: Minutes after entry to start checking
        adverse_points: Adverse points threshold (positive number)

    Returns:
        StopTargetResult with triggered=True if exit condition met
    """
    elapsed_seconds = (current_time - opened_at).total_seconds()
    if elapsed_seconds < minutes * 60:
        return StopTargetResult(triggered=False)

    # Skip if trade already bounced significantly — this is a retracement,
    # not a failed entry. Let the tighter stop / TP handle it.
    if peak_pnl_points >= adverse_points:
        return StopTargetResult(triggered=False)

    # pnl_points is negative when trade is adverse
    if pnl_points <= -adverse_points:
        log_debug(
            f"Time-based exit: {elapsed_seconds / 60:.1f}min elapsed, "
            f"pnl={pnl_points:.1f} pts, peak={peak_pnl_points:.1f} "
            f"(threshold: -{adverse_points})"
        )
        return StopTargetResult(triggered=True)

    return StopTargetResult(triggered=False)


def signed_stop_price(entry_price: float, stop_points: float, is_long: bool) -> float:
    """Resolve an absolute stop price from signed points-from-entry.

    Convention: + = stop in profit, 0 = breakeven, - = stop in loss. A long's
    profit side is above entry, a short's is below. (This is the single source
    of truth for the ratchet sign convention — `stop_points` / `stop_on_tp_points`.
    The `initial` stop uses the opposite, always-positive against-entry distance
    and does NOT go through here.)
    """
    return entry_price + stop_points if is_long else entry_price - stop_points


def check_tighter_stop(
    trigger_points: float,
    stop_points: float,
    current_price: float,
    entry_price: float,
    direction: str,
    already_triggered: bool,
) -> TighterStopResult:
    """
    Check if tighter stop should be triggered.

    When profit reaches trigger_points, move the stop to stop_points from entry.
    Signed convention: + = stop in profit, 0 = breakeven, - = stop in loss. The
    absolute price is computed by the caller (_exit_orchestration); this function
    only decides whether the profit threshold has been reached and passes the
    signed stop_points through unchanged.

    Args:
        trigger_points: Profit threshold in points to trigger
        stop_points: Signed points from entry for the new stop (+profit/0=BE/-loss)
        current_price: Current market price
        entry_price: Trade entry price
        direction: "long"/"bullish" or "short"/"bearish"
        already_triggered: Whether tighter stop was previously triggered

    Returns:
        TighterStopResult with triggered=True if should be activated now
    """
    if already_triggered:
        return TighterStopResult(triggered=False)

    # Calculate current profit in points
    is_long = direction in ("long", "bullish")
    if is_long:
        profit_points = current_price - entry_price
    else:
        profit_points = entry_price - current_price

    if profit_points >= trigger_points:
        log_debug(
            f"Tighter stop triggered: profit {profit_points:.2f} pts >= trigger {trigger_points} pts, "
            f"stop moving to {stop_points:+g} pts from entry (+profit/-loss)"
        )
        return TighterStopResult(triggered=True, stop_points=stop_points)

    return TighterStopResult(triggered=False)
