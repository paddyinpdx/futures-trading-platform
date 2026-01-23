"""
Trade Logger Service - Logs trade lifecycle events for debugging.

Provides a simple interface to log events at each step of a trade's lifecycle.
All logs include the context time (which may be historical for backtests).
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Optional
from uuid import UUID

from repositories import Repositories


@dataclass
class TradeLogEntry:
    """A single trade log entry."""

    trade_id: UUID
    message: str
    context_time: datetime


class TradeLogger:
    """
    Logs trade lifecycle events to the database.

    Usage:
        logger = TradeLogger(repos)
        await logger.log(trade_id, "Trade opened at $6935.50", context_time)
        await logger.log(trade_id, "Checking stop loss: price=$6940, target=$6945.50", context_time)
        await logger.log(trade_id, "Stop loss triggered at $6945.75", context_time)
    """

    def __init__(self, repos: Repositories):
        self.repos = repos

    async def log(
        self,
        trade_id: UUID,
        message: str,
        context_time: datetime,
    ) -> Optional[UUID]:
        """
        Log a trade event.

        Args:
            trade_id: ID of the trade
            message: Log message describing the event
            context_time: The logical time of the event (backtests use historical time)

        Returns:
            UUID of the log entry, or None on failure
        """
        return await self.repos.trade_logs.insert(
            trade_id=trade_id,
            log=message,
            context_time_at=context_time,
        )

    async def log_qualification_summary(
        self,
        trade_id: UUID,
        source: str,
        ticker: str,
        direction: str,
        raw_score: int,
        qualified_score: int,
        tags: list[str],
        context_time: datetime,
        nearest_support: Optional[dict] = None,
        nearest_resistance: Optional[dict] = None,
    ) -> Optional[UUID]:
        """
        Log the trade alert qualification summary as the first trade log entry.

        Args:
            trade_id: ID of the trade
            source: Alert source (REV, MAC, etc.)
            ticker: Alert ticker (SPX, MES1, etc.)
            direction: Trade direction (bullish, bearish)
            raw_score: Original confidence score from indicator
            qualified_score: Adjusted score after qualification
            tags: Qualification tags applied
            context_time: The logical time of the event
            nearest_support: Optional nearest support level info
            nearest_resistance: Optional nearest resistance level info

        Returns:
            UUID of the log entry, or None on failure
        """
        delta = qualified_score - raw_score
        delta_str = f"+{delta}" if delta >= 0 else str(delta)

        # Build main message
        parts = [f"QUALIFIED: {source} {ticker} {direction}"]
        parts.append(f"{raw_score} → {qualified_score} ({delta_str})")

        # Add tags if any
        if tags:
            parts.append(f"tags: [{', '.join(tags)}]")

        msg = ", ".join(parts)

        # Add level context on a second line if available
        level_info = []
        if nearest_support:
            name = nearest_support.get("name", "support")
            price = nearest_support.get("price")
            distance = nearest_support.get("distance_pts")
            if price:
                level_info.append(f"support: {name} @ ${price:.2f}")
                if distance is not None:
                    level_info[-1] += f" ({distance:.1f} pts)"
        if nearest_resistance:
            name = nearest_resistance.get("name", "resistance")
            price = nearest_resistance.get("price")
            distance = nearest_resistance.get("distance_pts")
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
        context_time: datetime,
    ) -> Optional[UUID]:
        """Log trade opening with entry details."""
        parts = [f"OPENED: {ticker} {direction} @ ${entry_price:.2f}"]
        if stop_price:
            parts.append(f"stop=${stop_price:.2f}")
        if target_price:
            parts.append(f"target=${target_price:.2f}")
        return await self.log(trade_id, ", ".join(parts), context_time)

    async def log_breakeven_triggered(
        self,
        trade_id: UUID,
        pnl_pct: float,
        lock_pct: float,
        context_time: datetime,
        trigger_type: str = None,
        trigger_value: float = None,
    ) -> Optional[UUID]:
        """Log when breakeven is triggered (stop moved to entry)."""
        if trigger_type == "points" and trigger_value is not None:
            msg = f"BREAKEVEN TRIGGERED: up {trigger_value:.1f} pts, stop moved to entry"
        else:
            msg = f"BREAKEVEN TRIGGERED: P&L hit {pnl_pct:+.1f}%, stop moved to entry"
        return await self.log(trade_id, msg, context_time)

    async def log_ema_tracking(
        self,
        trade_id: UUID,
        timeframe: str,
        period: int,
        ema_price: float,
        current_price: float,
        direction: str,
        context_time: datetime,
        note: str = None,
    ) -> Optional[UUID]:
        """Log EMA level being tracked for exit monitoring."""
        # Determine if price is above/below EMA
        relation = "above" if current_price > ema_price else "below"
        msg = f"EMA TRACKING: {timeframe} {period}EMA @ ${ema_price:.2f}, price ${current_price:.2f} ({relation})"
        if note:
            msg = f"{msg} - {note}"
        return await self.log(trade_id, msg, context_time)

    async def log_trailing_activated(
        self,
        trade_id: UUID,
        pnl_pct: float,
        activation_pct: float,
        trail_pct: float,
        context_time: datetime,
    ) -> Optional[UUID]:
        """Log when trailing stop mode becomes active."""
        return await self.log(
            trade_id,
            f"TRAILING ACTIVATED: P&L hit {pnl_pct:+.1f}% (threshold {activation_pct}%), trailing by {trail_pct}%",
            context_time,
        )

    async def log_stop_edited(
        self,
        trade_id: UUID,
        old_price: Optional[float],
        new_price: float,
        context_time: datetime,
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
        context_time: datetime,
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
        context_time: datetime,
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
        context_time: datetime,
    ) -> Optional[UUID]:
        """Log trade closing with P&L."""
        return await self.log(
            trade_id,
            f"CLOSED: {exit_reason} @ ${exit_price:.2f}, P&L={pnl_pct:+.1f}%",
            context_time,
        )

    async def get_logs(self, trade_id: UUID) -> list[dict]:
        """Get all logs for a trade."""
        return await self.repos.trade_logs.get_by_trade_id(trade_id)
