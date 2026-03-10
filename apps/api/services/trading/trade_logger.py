"""
Trade Logger Service - Logs trade lifecycle events for debugging.

Provides a simple interface to log events at each step of a trade's lifecycle.
All logs include the context time (which may be historical for backtests).

Supports batching mode for backtests to reduce database round-trips.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Optional
from uuid import UUID

import pytz

from domain.types import NearestLevelDict, TradeLogRow
from utils.logger import log_warning

if TYPE_CHECKING:
    import asyncpg

    from brokers.ibkr.client import IBKRClient
    from repositories import Repositories


@dataclass
class TradeLogEntry:
    """A single trade log entry."""

    trade_id: UUID
    message: str
    context_time: datetime


# =============================================================================
# Batch Mode for Backtests
# =============================================================================

# Module-level batch accumulator (enabled during backtests)
_batch_mode_enabled: bool = False
_batch_logs: list[tuple[UUID, str, datetime]] = []

# Skip mode: completely disables trade logging (no formatting, no accumulation)
_skip_mode_enabled: bool = False


def enable_batch_mode() -> None:
    """Enable batch mode - logs are accumulated instead of written immediately."""
    global _batch_mode_enabled, _batch_logs
    _batch_mode_enabled = True
    _batch_logs = []


def disable_batch_mode() -> None:
    """Disable batch mode and clear any pending logs."""
    global _batch_mode_enabled, _batch_logs
    _batch_mode_enabled = False
    _batch_logs = []


def enable_skip_mode() -> None:
    """Enable skip mode - all log calls return immediately (no-op)."""
    global _skip_mode_enabled
    _skip_mode_enabled = True


def disable_skip_mode() -> None:
    """Disable skip mode."""
    global _skip_mode_enabled
    _skip_mode_enabled = False


def is_batch_mode() -> bool:
    """Check if batch mode is enabled."""
    return _batch_mode_enabled


def add_to_batch(trade_id: UUID, message: str, context_time: datetime) -> None:
    """Add a log entry to the batch (only works in batch mode)."""
    if _batch_mode_enabled:
        _batch_logs.append((trade_id, message, context_time))


async def flush_batch(db_pool: "asyncpg.Pool[asyncpg.Record]") -> int:
    """
    Flush all batched logs to the database.

    Args:
        db_pool: Database connection pool

    Returns:
        Number of logs flushed
    """
    global _batch_logs

    if not _batch_logs:
        return 0

    from repositories.trade_logs import TradeLogRepository

    repo = TradeLogRepository(db_pool)
    count = await repo.insert_batch(_batch_logs)
    _batch_logs = []
    return count


def get_batch_size() -> int:
    """Get the number of pending logs in the batch."""
    return len(_batch_logs)


class TradeLogger:
    """
    Logs trade lifecycle events to the database.

    Usage:
        logger = TradeLogger(repos)
        await logger.log(trade_id, "Trade opened at $6935.50", context_time)
        await logger.log(trade_id, "Checking stop loss: price=$6940, target=$6945.50", context_time)
        await logger.log(trade_id, "Stop loss triggered at $6945.75", context_time)
    """

    def __init__(self, repos: "Repositories"):
        self.repos = repos

    async def log(
        self,
        trade_id: UUID,
        message: str,
        context_time: Optional[datetime] = None,
    ) -> Optional[UUID]:
        """
        Log a trade event.

        In skip mode (backtests), returns immediately without any work.
        In batch mode (backtests), logs are accumulated and flushed later.
        In normal mode, logs are written immediately.

        Args:
            trade_id: ID of the trade
            message: Log message describing the event
            context_time: The logical time of the event (defaults to now for live trading)

        Returns:
            UUID of the log entry, or None in skip/batch mode / on failure
        """
        if _skip_mode_enabled:
            return None

        effective_time = context_time or datetime.now(pytz.UTC)

        # In batch mode, accumulate instead of writing
        if is_batch_mode():
            add_to_batch(trade_id, message, effective_time)
            return None

        return await self.repos.trade_logs.insert(
            trade_id=trade_id,
            log=message,
            context_time_at=effective_time,
        )

    async def log_qualification_summary(
        self,
        trade_id: UUID,
        source: str,
        ticker: str,
        direction: str,
        tags: list[str],
        context_time: Optional[datetime] = None,
        nearest_support: Optional[NearestLevelDict] = None,
        nearest_resistance: Optional[NearestLevelDict] = None,
    ) -> Optional[UUID]:
        """
        Log the trade alert qualification summary as the first trade log entry.

        Args:
            trade_id: ID of the trade
            source: Alert source (REV, MAC, etc.)
            ticker: Alert ticker (SPX, MES, etc.)
            direction: Trade direction (bullish, bearish)
            tags: Qualification tags applied
            context_time: The logical time of the event
            nearest_support: Optional nearest support level info
            nearest_resistance: Optional nearest resistance level info

        Returns:
            UUID of the log entry, or None on failure
        """
        # Build main message
        parts = [f"QUALIFIED: {source} {ticker} {direction}"]

        # Add tags if any
        if tags:
            parts.append(f"tags: [{', '.join(tags)}]")

        msg = ", ".join(parts)

        # Add level context on a second line if available
        level_info = []
        if nearest_support:
            name = nearest_support.get("name", "support")
            price = nearest_support.get("price")
            distance = nearest_support.get("distance")
            if price:
                level_info.append(f"support: {name} @ ${price:.2f}")
                if distance is not None:
                    level_info[-1] += f" ({distance:.1f} pts)"
        if nearest_resistance:
            name = nearest_resistance.get("name", "resistance")
            price = nearest_resistance.get("price")
            distance = nearest_resistance.get("distance")
            if price:
                level_info.append(f"resistance: {name} @ ${price:.2f}")
                if distance is not None:
                    level_info[-1] += f" ({distance:.1f} pts)"

        if level_info:
            msg += f" | {', '.join(level_info)}"

        return await self.log(trade_id, msg, context_time)

    async def log_trade_opened(
        self,
        trade_id: UUID,
        ticker: str,
        direction: str,
        entry_price: float,
        stop_price: Optional[float],
        target_price: Optional[float],
        context_time: Optional[datetime] = None,
    ) -> Optional[UUID]:
        """Log trade opening with entry details."""
        parts = [f"OPENED: {ticker} {direction} @ ${entry_price:.2f}"]
        if stop_price:
            parts.append(f"stop=${stop_price:.2f}")
        if target_price:
            parts.append(f"target=${target_price:.2f}")
        return await self.log(trade_id, ", ".join(parts), context_time)

    async def log_tighter_stop_triggered(
        self,
        trade_id: UUID,
        trigger_points: float,
        stop_points: float,
        context_time: Optional[datetime] = None,
    ) -> Optional[UUID]:
        """Log when tighter stop is triggered (stop moved closer to entry)."""
        msg = f"TIGHTER STOP: at {trigger_points:.1f} pts profit, stop moved to {stop_points:.1f} pts against entry"
        return await self.log(trade_id, msg, context_time)

    async def log_ema_tracking(
        self,
        trade_id: UUID,
        timeframe: str,
        period: int,
        ema_price: float,
        current_price: float,
        direction: str,
        context_time: Optional[datetime] = None,
        note: Optional[str] = None,
    ) -> Optional[UUID]:
        """Log EMA level being tracked for exit monitoring."""
        # Determine if price is above/below EMA
        relation = "above" if current_price > ema_price else "below"
        msg = f"EMA TRACKING: {timeframe} {period}EMA @ ${ema_price:.2f}, price ${current_price:.2f} ({relation})"
        if note:
            msg = f"{msg} - {note}"
        return await self.log(trade_id, msg, context_time)

    async def log_ema_initial_state(
        self,
        trade_id: UUID,
        timeframe: str,
        period: int,
        ema_price: float,
        entry_price: float,
        direction: str,
        context_time: Optional[datetime] = None,
    ) -> Optional[UUID]:
        """Log the initial EMA state at trade open (whether trade has or needs to reclaim EMA)."""
        is_long = direction in ("long", "bullish")

        # Determine if opened on right side (has EMA) or wrong side (needs reclaim)
        if is_long:
            on_right_side = entry_price >= ema_price
            side_label = "above" if entry_price > ema_price else "at"
        else:
            on_right_side = entry_price <= ema_price
            side_label = "below" if entry_price < ema_price else "at"

        delta = abs(entry_price - ema_price)
        status = "HAS EMA" if on_right_side else "NEEDS RECLAIM"

        msg = (
            f"EMA INITIAL STATE: {timeframe} {period}EMA @ ${ema_price:.2f}, "
            f"entry ${entry_price:.2f} ({side_label}, {delta:.1f}pts) - {status}"
        )
        return await self.log(trade_id, msg, context_time)

    async def log_ema_reclaim_started(
        self,
        trade_id: UUID,
        ema_price: Optional[float],
        current_price: float,
        direction: str,
        context_time: Optional[datetime] = None,
    ) -> Optional[UUID]:
        """Log when price crosses to right side and reclaim window starts."""
        if ema_price is None:
            return None  # Can't log without EMA price
        is_long = direction in ("long", "bullish")
        side = "above" if is_long else "below"
        return await self.log(
            trade_id,
            f"EMA RECLAIM STARTED: price ${current_price:.2f} crossed {side} EMA ${ema_price:.2f}",
            context_time,
        )

    async def log_ema_reclaimed(
        self,
        trade_id: UUID,
        elapsed_minutes: float,
        reclaim_minutes: int,
        context_time: Optional[datetime] = None,
    ) -> Optional[UUID]:
        """Log when EMA is successfully reclaimed after holding right side."""
        return await self.log(
            trade_id,
            f"EMA RECLAIMED: held right side for {elapsed_minutes:.1f} min (required: {reclaim_minutes} min)",
            context_time,
        )

    async def log_ema_reclaim_failed(
        self,
        trade_id: UUID,
        ema_price: Optional[float],
        current_price: float,
        direction: str,
        context_time: Optional[datetime] = None,
    ) -> Optional[UUID]:
        """Log when reclaim attempt failed (crossed back to wrong side)."""
        if ema_price is None:
            return None  # Can't log without EMA price
        is_long = direction in ("long", "bullish")
        side = "below" if is_long else "above"
        return await self.log(
            trade_id,
            f"EMA RECLAIM FAILED: price ${current_price:.2f} crossed back {side} EMA ${ema_price:.2f}",
            context_time,
        )

    async def log_ema_lost(
        self,
        trade_id: UUID,
        ema_price: Optional[float],
        current_price: float,
        loss_buffer: float,
        direction: str,
        context_time: Optional[datetime] = None,
    ) -> Optional[UUID]:
        """Log when EMA is lost (price crosses buffer past EMA)."""
        if ema_price is None:
            return None  # Can't log without EMA price
        is_long = direction in ("long", "bullish")
        loss_threshold = ema_price - loss_buffer if is_long else ema_price + loss_buffer
        return await self.log(
            trade_id,
            f"EMA LOST: price ${current_price:.2f} crossed {loss_buffer:.1f}pts past EMA ${ema_price:.2f} (threshold: ${loss_threshold:.2f})",
            context_time,
        )

    async def log_stop_edited(
        self,
        trade_id: UUID,
        old_price: Optional[float],
        new_price: float,
        context_time: Optional[datetime] = None,
    ) -> Optional[UUID]:
        """Log when user manually edits stop loss."""
        old_str = f"${old_price:.2f}" if old_price else "None"
        return await self.log(
            trade_id,
            f"STOP EDITED: {old_str} → ${new_price:.2f}",
            context_time,
        )

    async def log_target_edited(
        self,
        trade_id: UUID,
        old_price: Optional[float],
        new_price: float,
        context_time: Optional[datetime] = None,
    ) -> Optional[UUID]:
        """Log when user manually edits profit target."""
        old_str = f"${old_price:.2f}" if old_price else "None"
        return await self.log(
            trade_id,
            f"TARGET EDITED: {old_str} → ${new_price:.2f}",
            context_time,
        )

    async def log_exit_triggered(
        self,
        trade_id: UUID,
        reason: str,
        exit_price: float,
        context_time: Optional[datetime] = None,
    ) -> Optional[UUID]:
        """Log that an exit condition was triggered."""
        return await self.log(
            trade_id,
            f"EXIT TRIGGERED: {reason} @ ${exit_price:.2f}",
            context_time,
        )

    async def log_trade_closed(
        self,
        trade_id: UUID,
        exit_price: float,
        exit_reason: str,
        pnl_pct: float,
        context_time: Optional[datetime] = None,
    ) -> Optional[UUID]:
        """Log trade closing with P&L."""
        return await self.log(
            trade_id,
            f"CLOSED: {exit_reason} @ ${exit_price:.2f}, P&L={pnl_pct:+.1f}%",
            context_time,
        )

    # =========================================================================
    # Broker Order Logging
    # =========================================================================

    async def log_broker_entry_order(
        self,
        trade_id: UUID,
        action: str,
        quantity: int,
        order_id: int,
        context_time: Optional[datetime] = None,
    ) -> Optional[UUID]:
        """Log successful entry market order placement."""
        return await self.log(
            trade_id,
            f"BROKER ENTRY: {action} {quantity} @ market (orderId={order_id})",
            context_time,
        )

    async def log_broker_stop_order(
        self,
        trade_id: UUID,
        action: str,
        quantity: int,
        stop_price: float,
        order_id: int,
        context_time: Optional[datetime] = None,
    ) -> Optional[UUID]:
        """Log successful stop order placement."""
        return await self.log(
            trade_id,
            f"BROKER STOP: {action} {quantity} @ ${stop_price:.2f} (orderId={order_id})",
            context_time,
        )

    async def log_broker_stop_modified(
        self,
        trade_id: UUID,
        order_id: int,
        new_stop_price: float,
        new_quantity: Optional[int] = None,
        context_time: Optional[datetime] = None,
    ) -> Optional[UUID]:
        """Log successful stop order modification."""
        msg = f"BROKER STOP MODIFIED: orderId={order_id} → ${new_stop_price:.2f}"
        if new_quantity is not None:
            msg += f", qty={new_quantity}"
        return await self.log(trade_id, msg, context_time)

    async def modify_broker_stop(
        self,
        ibkr: "IBKRClient",
        trade_id: UUID,
        order_id: int,
        new_price: float,
        context: str,
        new_quantity: Optional[int] = None,
        context_time: Optional[datetime] = None,
    ) -> bool:
        """Modify a broker stop order and log the result.

        Consolidates the modify → log-success / log-warning+error pattern
        used by tighter stops, partial closes, fill corrections, and manual edits.
        """
        modified = await ibkr.modify_stop_order(order_id, new_price, new_quantity=new_quantity)
        if modified:
            await self.log_broker_stop_modified(
                trade_id, order_id, new_price, new_quantity, context_time
            )
        else:
            log_warning(
                f"Failed to modify broker stop order {order_id} for {context} on trade {trade_id}"
            )
            await self.log_broker_error(
                trade_id, f"modify stop ({context})", f"orderId={order_id}, target=${new_price:.2f}"
            )
        return modified

    async def log_broker_stop_cancelled(
        self,
        trade_id: UUID,
        order_id: int,
        context_time: Optional[datetime] = None,
    ) -> Optional[UUID]:
        """Log successful stop order cancellation."""
        return await self.log(
            trade_id,
            f"BROKER STOP CANCELLED: orderId={order_id}",
            context_time,
        )

    async def log_broker_exit_order(
        self,
        trade_id: UUID,
        action: str,
        quantity: int,
        order_id: int,
        context_time: Optional[datetime] = None,
    ) -> Optional[UUID]:
        """Log successful exit market order placement."""
        return await self.log(
            trade_id,
            f"BROKER EXIT: {action} {quantity} @ market (orderId={order_id})",
            context_time,
        )

    async def log_broker_fill_corrected(
        self,
        trade_id: UUID,
        order_id: int,
        old_price: float,
        new_price: float,
        context_time: Optional[datetime] = None,
    ) -> Optional[UUID]:
        """Log entry price correction from actual fill."""
        return await self.log(
            trade_id,
            f"BROKER FILL: entry price corrected ${old_price:.2f} → ${new_price:.2f} (orderId={order_id})",
            context_time,
        )

    async def log_broker_error(
        self,
        trade_id: UUID,
        action: str,
        detail: str,
        context_time: Optional[datetime] = None,
    ) -> Optional[UUID]:
        """Log a broker order failure."""
        return await self.log(
            trade_id,
            f"BROKER ERROR: {action} failed — {detail}",
            context_time,
        )

    async def get_logs(self, trade_id: UUID) -> list[TradeLogRow]:
        """Get all logs for a trade."""
        return await self.repos.trade_logs.get_by_trade_id(trade_id)
