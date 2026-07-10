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

from typing import Optional

from .alerts import AlertRepository
from .backtest_runs import BacktestRunRepository
from .base import BaseRepository as BaseRepository  # Re-exported
from .base import DbConnection
from .data import DataRepository
from .directional_states import DirectionalStateRepository
from .events import EventRepository
from .gaps import GapRepository
from .levels import LevelRepository
from .prices import PriceRepository
from .system_settings import SystemSettingsRepository
from .ibkr_executions import IbkrExecutionsRepository
from .trade_logs import TradeLogRepository
from .ibkr_orders import IbkrOrdersRepository
from .keryx_orders import KeryxOrdersRepository
from .trades import TradeRepository
from .trading_profiles import TradingProfileRepository
from .zones import ZoneRepository
from .indicator_heartbeats import IndicatorHeartbeatsRepository
from .alert_observations import AlertObservationsRepository


class Repositories:
    """Container for all repositories. Created via dependency injection."""

    def __init__(self, db: DbConnection) -> None:
        self.db = db
        self._levels: Optional[LevelRepository] = None
        self._zones: Optional[ZoneRepository] = None
        self._gaps: Optional[GapRepository] = None
        self._alerts: Optional[AlertRepository] = None
        self._trades: Optional[TradeRepository] = None
        self._data: Optional[DataRepository] = None
        self._trading_profiles: Optional[TradingProfileRepository] = None
        self._backtest_runs: Optional[BacktestRunRepository] = None
        self._prices: Optional[PriceRepository] = None
        self._trade_logs: Optional[TradeLogRepository] = None
        self._system_settings: Optional[SystemSettingsRepository] = None
        self._events: Optional[EventRepository] = None
        self._ibkr_executions: Optional[IbkrExecutionsRepository] = None
        self._ibkr_orders: Optional[IbkrOrdersRepository] = None
        self._keryx_orders: Optional[KeryxOrdersRepository] = None
        self._indicator_heartbeats: Optional[IndicatorHeartbeatsRepository] = None
        self._alert_observations: Optional[AlertObservationsRepository] = None
        self._directional_states: Optional[DirectionalStateRepository] = None

    @property
    def directional_states(self) -> DirectionalStateRepository:
        if self._directional_states is None:
            self._directional_states = DirectionalStateRepository(self.db)
        return self._directional_states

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
    def indicator_heartbeats(self) -> IndicatorHeartbeatsRepository:
        if self._indicator_heartbeats is None:
            self._indicator_heartbeats = IndicatorHeartbeatsRepository(self.db)
        return self._indicator_heartbeats

    @property
    def alert_observations(self) -> AlertObservationsRepository:
        if self._alert_observations is None:
            self._alert_observations = AlertObservationsRepository(self.db)
        return self._alert_observations

    @property
    def trades(self) -> TradeRepository:
        if self._trades is None:
            self._trades = TradeRepository(self.db)
        return self._trades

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
    def ibkr_executions(self) -> IbkrExecutionsRepository:
        if self._ibkr_executions is None:
            self._ibkr_executions = IbkrExecutionsRepository(self.db)
        return self._ibkr_executions

    @property
    def ibkr_orders(self) -> IbkrOrdersRepository:
        if self._ibkr_orders is None:
            self._ibkr_orders = IbkrOrdersRepository(self.db)
        return self._ibkr_orders

    @property
    def keryx_orders(self) -> KeryxOrdersRepository:
        if self._keryx_orders is None:
            self._keryx_orders = KeryxOrdersRepository(self.db)
        return self._keryx_orders

    @classmethod
    def create(cls, db) -> "Repositories":
        """Factory method to create a Repositories container."""
        return cls(db)
