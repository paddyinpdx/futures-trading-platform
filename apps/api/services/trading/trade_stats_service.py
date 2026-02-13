"""
Trade Statistics Service

Service layer for computing trade statistics with database access.
Uses pure functions from utils.stats for computation.
"""

from __future__ import annotations

from datetime import date, datetime, tzinfo
from typing import TYPE_CHECKING

from domain.types import TradeStatsDict
from utils.stats import compute_full_trade_stats

if TYPE_CHECKING:
    from repositories import Repositories


class TradeStatsService:
    """Service for computing trade statistics with database access."""

    def __init__(self, repos: "Repositories") -> None:
        self.repos = repos

    async def get_stats_for_date(self, target_date: date, tz: tzinfo) -> TradeStatsDict:
        """
        Get comprehensive trade statistics for a date.

        Applies Effective State: shows backtest trades + post-backtest live/sim trades.

        Args:
            target_date: The date to compute stats for
            tz: Timezone for date boundaries

        Returns:
            Dict with all computed statistics
        """
        day_start = datetime(target_date.year, target_date.month, target_date.day, tzinfo=tz)
        closed_trades = await self.repos.get_trades_for_date("closed", target_date, day_start)

        # Fetch exits for accurate exit breakdown (counts every individual exit)
        trade_ids = [t["id"] for t in closed_trades]
        exits_by_trade = await self.repos.trades.get_exits_for_trades(trade_ids)

        return compute_full_trade_stats(closed_trades, exits_by_trade, display_tz=tz)
