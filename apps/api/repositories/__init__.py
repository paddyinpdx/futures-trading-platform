"""
Repository Layer

Provides a clean data access layer that centralizes all database operations.
Repositories are accessed via dependency injection in routers.

Usage:
    from utils.dependencies import get_repositories

    @router.get("/levels")
    async def get_levels(repos: Repositories = Depends(get_repositories)):
        return await repos.levels.get_current("SPX")
"""

from collections.abc import Awaitable, Callable
from datetime import date, datetime, timedelta
from typing import Literal, Optional
from uuid import UUID

from domain.types import QualificationStatsDict, TradeRowWithContext

from .trades import CLOSED_STATUSES, OPEN_STATUSES, PENDING_STATUSES

from .alerts import AlertRepository
from .backtest_runs import BacktestRunRepository
from .base import BaseRepository as BaseRepository  # Re-exported
from .base import DbConnection
from .conditions import ConditionsRepository
from .data import DataRepository
from .events import EventRepository
from .gaps import GapRepository
from .levels import LevelRepository
from .prices import PriceRepository
from .system_settings import SystemSettingsRepository
from .trade_executions_ibkr import TradeExecutionIBKRRepository
from .trade_logs import TradeLogRepository
from .trades import TradeRepository
from .trading_profiles import TradingProfileRepository
from .zones import ZoneRepository


class Repositories:
    """Container for all repositories. Created via dependency injection."""

    def __init__(self, db: DbConnection) -> None:
        self.db = db
        self._levels: Optional[LevelRepository] = None
        self._zones: Optional[ZoneRepository] = None
        self._gaps: Optional[GapRepository] = None
        self._alerts: Optional[AlertRepository] = None
        self._trades: Optional[TradeRepository] = None
        self._conditions: Optional[ConditionsRepository] = None
        self._data: Optional[DataRepository] = None
        self._trading_profiles: Optional[TradingProfileRepository] = None
        self._backtest_runs: Optional[BacktestRunRepository] = None
        self._prices: Optional[PriceRepository] = None
        self._trade_logs: Optional[TradeLogRepository] = None
        self._system_settings: Optional[SystemSettingsRepository] = None
        self._events: Optional[EventRepository] = None
        self._trade_executions_ibkr: Optional[TradeExecutionIBKRRepository] = None

    @property
    def levels(self) -> LevelRepository:
        if self._levels is None:
            self._levels = LevelRepository(self.db)
        return self._levels

    @property
    def zones(self) -> ZoneRepository:
        if self._zones is None:
            self._zones = ZoneRepository(self.db)
        return self._zones

    @property
    def gaps(self) -> GapRepository:
        if self._gaps is None:
            self._gaps = GapRepository(self.db)
        return self._gaps

    @property
    def alerts(self) -> AlertRepository:
        if self._alerts is None:
            self._alerts = AlertRepository(self.db)
        return self._alerts

    @property
    def trades(self) -> TradeRepository:
        if self._trades is None:
            self._trades = TradeRepository(self.db)
        return self._trades

    @property
    def conditions(self) -> ConditionsRepository:
        if self._conditions is None:
            self._conditions = ConditionsRepository(self.db)
        return self._conditions

    @property
    def data(self) -> DataRepository:
        if self._data is None:
            self._data = DataRepository(self.db)
        return self._data

    @property
    def trading_profiles(self) -> TradingProfileRepository:
        if self._trading_profiles is None:
            self._trading_profiles = TradingProfileRepository(self.db)
        return self._trading_profiles

    @property
    def backtest_runs(self) -> BacktestRunRepository:
        if self._backtest_runs is None:
            self._backtest_runs = BacktestRunRepository(self.db)
        return self._backtest_runs

    @property
    def prices(self) -> PriceRepository:
        if self._prices is None:
            self._prices = PriceRepository(self.db)
        return self._prices

    @property
    def trade_logs(self) -> TradeLogRepository:
        if self._trade_logs is None:
            self._trade_logs = TradeLogRepository(self.db)
        return self._trade_logs

    @property
    def system_settings(self) -> SystemSettingsRepository:
        if self._system_settings is None:
            self._system_settings = SystemSettingsRepository(self.db)
        return self._system_settings

    @property
    def events(self) -> EventRepository:
        if self._events is None:
            self._events = EventRepository(self.db)
        return self._events

    @property
    def trade_executions_ibkr(self) -> TradeExecutionIBKRRepository:
        if self._trade_executions_ibkr is None:
            self._trade_executions_ibkr = TradeExecutionIBKRRepository(self.db)
        return self._trade_executions_ibkr

    async def get_trades_for_date(
        self,
        category: Literal["open", "closed", "pending"],
        target_date: date,
        day_start: datetime,
    ) -> list[TradeRowWithContext]:
        """
        Get trades for a date using EFFECTIVE STATE.

        Single source of truth for UI trade display. For any category:
        1. If a completed backtest exists for the date -> show backtest trades + post-backtest live trades
        2. Otherwise -> show all live/sim trades

        For "open" trades specifically: also checks for carry-forward from past backtests
        (a backtest from yesterday may have left open positions).

        Args:
            category: "open", "closed", or "pending"
            target_date: The date to check for backtest runs (date object)
            day_start: Start of the day as datetime

        Returns:
            List of trade rows with context
        """
        statuses = {
            "open": OPEN_STATUSES,
            "closed": CLOSED_STATUSES,
            "pending": PENDING_STATUSES,
        }[category]

        # Closed trades are filtered by closed_at date; open/pending by opened_at
        date_field: Literal["opened_at", "closed_at"] = (
            "closed_at" if category == "closed" else "opened_at"
        )

        day_end = day_start + timedelta(days=1)
        latest_run = await self.backtest_runs.get_latest_for_date(target_date)

        # Open trades: carry-forward from past backtests
        if category == "open" and not latest_run:
            fallback_run = await self.backtest_runs.get_latest_completed_before(target_date)
            if fallback_run:
                carry_forward = await self.trades.get_trades_by_run(statuses, fallback_run["id"])
                if carry_forward:
                    latest_run = fallback_run

        if latest_run:
            # Open/pending trades: no date filter — a backtest may have carry-over
            # trades opened on prior days that are still open/pending.
            # Closed trades: filter by closed_at date to show only today's closes.
            if category in ("open", "pending"):
                backtest_trades = await self.trades.get_trades_by_run(statuses, latest_run["id"])
            else:
                backtest_trades = await self.trades.get_trades_by_run(
                    statuses, latest_run["id"], day_start, day_end, date_field=date_field
                )
            completed_at = latest_run.get("completed_at")
            if completed_at:
                live_after = await self.trades.get_non_backtest_trades_after(
                    statuses, completed_at, day_start, day_end, date_field=date_field
                )
                return backtest_trades + live_after
            return backtest_trades
        else:
            if category in ("open", "pending"):
                return await self.trades.get_non_backtest_trades(statuses)
            else:
                return await self.trades.get_non_backtest_trades(
                    statuses, day_start, day_end, date_field=date_field
                )

    async def get_effective_open_trades(
        self,
        backtest_run_id: Optional[UUID] = None,
        ticker: Optional[str] = None,
        today_start: Optional[datetime] = None,
    ) -> list[TradeRowWithContext]:
        """
        Get open trades using EFFECTIVE STATE.

        Single source of truth for open trade queries. Callers use this instead
        of TradeRepository.get_open_trades_by_ticker() directly.

        - Backtest mode (backtest_run_id set): delegates to get_open_trades_by_ticker
          which uses the in-memory cache for performance.
        - SIM/live mode (backtest_run_id is None): returns latest backtest's open trades
          + post-backtest SIM trades, with carry-forward fallback.

        Args:
            backtest_run_id: If set, strict backtest scoping (cache-aware).
            ticker: Optional ticker filter (applied in-memory on small result set).
            today_start: Only return trades opened on or after this time.
        """
        # Backtest mode: strict scoping, use cache-aware repo method
        if backtest_run_id is not None:
            return await self.trades.get_open_trades_by_ticker(
                ticker=ticker,
                backtest_run_id=backtest_run_id,
                today_start=today_start,
            )

        # SIM/live mode: effective state
        target_date = (today_start or datetime.now().astimezone()).date()
        latest_run = await self.backtest_runs.get_latest_for_date(target_date)

        # Carry-forward fallback: check past backtest for still-open trades
        if not latest_run:
            fallback_run = await self.backtest_runs.get_latest_completed_before(target_date)
            if fallback_run:
                carry_forward = await self.trades.get_trades_by_run(
                    OPEN_STATUSES, fallback_run["id"]
                )
                if carry_forward:
                    latest_run = fallback_run

        if latest_run:
            backtest_trades = await self.trades.get_trades_by_run(OPEN_STATUSES, latest_run["id"])
            completed_at = latest_run.get("completed_at")
            if completed_at:
                live_after = await self.trades.get_non_backtest_trades(OPEN_STATUSES)
                # Filter to trades opened after backtest completed
                live_after = [
                    t for t in live_after if t.get("opened_at") and t["opened_at"] > completed_at
                ]
                all_trades = backtest_trades + live_after
            else:
                all_trades = backtest_trades
        else:
            all_trades = await self.trades.get_non_backtest_trades(OPEN_STATUSES)

        # Apply in-memory filters (result set is tiny: max ~5 trades)
        if ticker:
            all_trades = [t for t in all_trades if t.get("ticker") == ticker]
        if today_start:
            all_trades = [
                t for t in all_trades if t.get("opened_at") and t["opened_at"] >= today_start
            ]

        return all_trades

    async def get_alert_stats_for_date(self, target_date, day_start) -> QualificationStatsDict:
        """
        Get alert statistics for a specific date using EFFECTIVE STATE.

        Follows the same effective-state pattern:
        - If a backtest run exists for the date, count qualifications from that run
        - Otherwise, count live qualifications

        Args:
            target_date: The date to get stats for (date object)
            day_start: Start of the day as datetime

        Returns:
            Dict with alerts_total, alerts_traded, alerts_skipped
        """
        from datetime import timedelta

        day_end = day_start + timedelta(days=1)
        latest_run = await self.backtest_runs.get_latest_for_date(target_date)

        if latest_run:
            # Get alert stats from backtest run qualifications
            stats = await self.alerts.get_qualification_stats_for_run(
                latest_run["id"], day_start=day_start, day_end=day_end
            )
        else:
            # Get alert stats from live qualifications
            stats = await self.alerts.get_qualification_stats_for_day(
                day_start=day_start, day_end=day_end
            )

        return stats

    async def get_effective_daily_realized_pnl(
        self,
        target_date,
        day_start,
        backtest_run_id=None,
        opened_after=None,
    ) -> float:
        """
        Get daily realized P&L using EFFECTIVE STATE.

        Follows the same effective-state pattern:
        - If backtest_run_id is provided (backtest mode), delegates directly
          to trades.get_daily_realized_pnl() — backtest is already isolated.
        - For live mode: if a completed backtest exists for this date,
          counts backtest trades P&L + live trades opened after backtest completed.
        - If no backtest exists, counts all non-backtest closed trades.

        Args:
            target_date: The date to check for backtest runs (date object)
            day_start: Start of the day as datetime (for filtering)
            backtest_run_id: If provided, use this backtest run directly
            opened_after: If provided, only count trades opened on or after this time.
                Used by CB to exclude carryover trades from previous days.

        Returns:
            Total realized P&L in dollars (negative = losses)
        """
        from datetime import timedelta
        from uuid import UUID

        # Backtest mode: directly query for that run
        if backtest_run_id is not None:
            run_id = (
                UUID(str(backtest_run_id))
                if not isinstance(backtest_run_id, UUID)
                else backtest_run_id
            )
            return await self.trades.get_daily_realized_pnl(
                day_start, run_id, opened_after=opened_after
            )

        # Live mode: check for effective state
        day_end = day_start + timedelta(days=1)
        latest_run = await self.backtest_runs.get_latest_for_date(target_date)

        if latest_run:
            # Backtest trades P&L for this date
            bt_pnl = await self.trades.get_daily_realized_pnl(
                day_start, latest_run["id"], opened_after=opened_after
            )

            # Live trades opened AFTER backtest completed
            backtest_completed_at = latest_run.get("completed_at")
            if backtest_completed_at:
                live_pnl = await self.trades.get_non_backtest_realized_pnl_after(
                    day_start=day_start,
                    day_end=day_end,
                    created_after=backtest_completed_at,
                )
                return bt_pnl + live_pnl

            return bt_pnl
        else:
            # No backtest — all non-backtest trades
            return await self.trades.get_daily_realized_pnl(day_start, opened_after=opened_after)

    async def _get_effective_state_trades(
        self,
        target_date: date,
        fetch_for_run: Callable[[UUID], Awaitable[list[TradeRowWithContext]]],
        fetch_live_after: Callable[[datetime], Awaitable[list[TradeRowWithContext]]],
        fetch_no_backtest: Callable[[], Awaitable[list[TradeRowWithContext]]],
    ) -> list[TradeRowWithContext]:
        """
        Shared effective-state pattern for trade queries.

        1. Look up latest backtest run for date
        2. If run exists: get backtest trades + live trades after completed_at
        3. If no run: get non-backtest trades
        """
        latest_run = await self.backtest_runs.get_latest_for_date(target_date)

        if latest_run:
            backtest_trades = await fetch_for_run(latest_run["id"])
            completed_at = latest_run.get("completed_at")
            if completed_at:
                live_after = await fetch_live_after(completed_at)
                return backtest_trades + live_after
            return backtest_trades
        else:
            return await fetch_no_backtest()

    async def get_carried_over_trades_for_date(
        self, target_date: date, day_start: datetime
    ) -> list[TradeRowWithContext]:
        """
        Get carried-over trades for a date using EFFECTIVE STATE.

        Carried-over trades are opened on this date but closed on a later date
        (or still open). Follows the same backtest effective state pattern as
        get_trades_for_date().
        """
        day_end = day_start + timedelta(days=1)
        return await self._get_effective_state_trades(
            target_date,
            fetch_for_run=lambda run_id: self.trades.get_carried_over_trades(
                day_start, day_end, backtest_run_id=run_id
            ),
            fetch_live_after=lambda completed_at: self.trades.get_carried_over_trades(
                day_start, day_end, opened_after=completed_at
            ),
            fetch_no_backtest=lambda: self.trades.get_carried_over_trades(day_start, day_end),
        )

    async def get_open_positions_carried_in_for_date(
        self, target_date: date, day_start: datetime
    ) -> list[TradeRowWithContext]:
        """
        Get trades that carried into this date as open positions, using EFFECTIVE STATE.

        These are trades opened BEFORE this date that were still active (open or
        closed on/after this date).
        """
        return await self._get_effective_state_trades(
            target_date,
            fetch_for_run=lambda run_id: self.trades.get_open_trades_carried_in(
                day_start, backtest_run_id=run_id
            ),
            fetch_live_after=lambda completed_at: self.trades.get_open_trades_carried_in(
                day_start, opened_after=completed_at
            ),
            fetch_no_backtest=lambda: self.trades.get_open_trades_carried_in(day_start),
        )

    @classmethod
    def create(cls, db) -> "Repositories":
        """Factory method to create a Repositories container."""
        return cls(db)
