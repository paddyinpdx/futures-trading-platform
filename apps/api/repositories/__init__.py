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

from .alerts import AlertRepository
from .backtest_runs import BacktestRunRepository
from .base import BaseRepository as BaseRepository  # Re-exported
from .conditions import ConditionsRepository
from .data import DataRepository
from .gaps import GapRepository
from .levels import LevelRepository
from .reports import ReportsRepository
from .trades import TradeRepository
from .trading_profiles import TradingProfileRepository
from .zones import ZoneRepository


class Repositories:
    """Container for all repositories. Created via dependency injection."""

    def __init__(self, db):
        self.db = db
        self._levels = None
        self._zones = None
        self._gaps = None
        self._alerts = None
        self._trades = None
        self._conditions = None
        self._reports = None
        self._data = None
        self._trading_profiles = None
        self._backtest_runs = None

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
    def reports(self) -> ReportsRepository:
        if self._reports is None:
            self._reports = ReportsRepository(self.db)
        return self._reports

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

    @classmethod
    def create(cls, db) -> "Repositories":
        """Factory method to create a Repositories container."""
        return cls(db)
