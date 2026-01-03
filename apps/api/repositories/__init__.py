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

from .base import BaseRepository
from .levels import LevelRepository
from .zones import ZoneRepository


class Repositories:
    """Container for all repositories. Created via dependency injection."""

    def __init__(self, db):
        self.db = db
        self._levels = None
        self._zones = None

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

    @classmethod
    def create(cls, db) -> "Repositories":
        """Factory method to create a Repositories container."""
        return cls(db)
