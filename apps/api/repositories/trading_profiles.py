"""
Trading Profile Repository

Provides CRUD operations for trading_profiles table.
Profiles contain qualification and management settings as JSONB.
"""

import json
from typing import Any, Optional, cast

from domain.types import TradingProfileRow
from .base import BaseRepository


class TradingProfileRepository(BaseRepository):
    """Repository for trading profile operations."""

    def _parse_profile(self, row: Optional[dict[str, object]]) -> Optional[TradingProfileRow]:
        """Parse JSONB settings field from string to dict."""
        if row is None:
            return None
        if row.get("settings") and isinstance(row["settings"], str):
            row["settings"] = json.loads(row["settings"])
        return cast(TradingProfileRow, row)

    def _parse_profiles(self, rows: list[dict[str, object]]) -> list[TradingProfileRow]:
        """Parse JSONB settings field for multiple rows."""
        return [r for r in (self._parse_profile(row) for row in rows) if r is not None]

    async def get_all(self) -> list[TradingProfileRow]:
        """Get all trading profiles ordered by name."""
        query = """
            SELECT name, settings, is_active, is_system, description,
                   created_at, updated_at
            FROM trading_profiles
            ORDER BY
                CASE WHEN name = 'DEFAULT' THEN 0 ELSE 1 END,
                name
        """
        rows = await self.fetch(query)
        return self._parse_profiles(rows)

    async def get_by_name(self, name: str) -> Optional[TradingProfileRow]:
        """Get a profile by name (case-insensitive)."""
        query = """
            SELECT name, settings, is_active, is_system, description,
                   created_at, updated_at
            FROM trading_profiles
            WHERE LOWER(name) = LOWER($1)
        """
        row = await self.fetchrow(query, name)
        return self._parse_profile(row)

    async def get_active(self) -> Optional[TradingProfileRow]:
        """
        Get the currently active profile.

        Uses is_active column as the source of truth.
        Only one profile can be active at a time.
        """
        query = """
            SELECT name, settings, is_active, is_system, description,
                   created_at, updated_at
            FROM trading_profiles
            WHERE is_active = true
        """
        row = await self.fetchrow(query)
        return self._parse_profile(row)

    async def get_system_default(self) -> Optional[TradingProfileRow]:
        """
        Get the system default profile (is_system = true).

        This is the fallback profile used when no specific profile is specified.
        There should always be exactly one system profile.
        """
        query = """
            SELECT name, settings, is_active, is_system, description,
                   created_at, updated_at
            FROM trading_profiles
            WHERE is_system = true
        """
        row = await self.fetchrow(query)
        return self._parse_profile(row)

    async def create(  # type: ignore[explicit-any]  # JSONB input config
        self,
        name: str,
        settings: dict[str, Any],
        description: Optional[str] = None,
        is_system: bool = False,
    ) -> TradingProfileRow:
        """
        Create a new trading profile.

        Args:
            name: Unique profile name
            settings: JSONB settings (qualification + management)
            description: Optional description
            is_system: Whether this is a system profile (default False)

        Returns:
            The created profile record

        Raises:
            asyncpg.UniqueViolationError: If name already exists
        """
        query = """
            INSERT INTO trading_profiles (name, settings, description, is_system)
            VALUES ($1, $2, $3, $4)
            RETURNING name, settings, is_active, is_system, description,
                      created_at, updated_at
        """
        row = await self.fetchrow(query, name, json.dumps(settings), description, is_system)
        result = self._parse_profile(row)
        assert result is not None  # INSERT RETURNING always returns a row
        return result

    async def update(  # type: ignore[explicit-any]  # JSONB input config
        self,
        name: str,
        settings: dict[str, Any],
        description: Optional[str] = None,
    ) -> Optional[TradingProfileRow]:
        """
        Update a profile's settings and/or description.
        All profiles can be updated, including DEFAULT.

        Args:
            name: Profile name to update
            settings: New settings dict
            description: New description (None to leave unchanged)

        Returns:
            Updated profile or None if not found
        """
        # Build dynamic update based on what's provided
        if description is not None:
            query = """
                UPDATE trading_profiles
                SET settings = $2, description = $3
                WHERE LOWER(name) = LOWER($1)
                RETURNING name, settings, is_active, is_system, description,
                          created_at, updated_at
            """
            row = await self.fetchrow(query, name, json.dumps(settings), description)
        else:
            query = """
                UPDATE trading_profiles
                SET settings = $2
                WHERE LOWER(name) = LOWER($1)
                RETURNING name, settings, is_active, is_system, description,
                          created_at, updated_at
            """
            row = await self.fetchrow(query, name, json.dumps(settings))
        return self._parse_profile(row)

    async def delete(self, name: str) -> bool:
        """
        Delete a profile by name.
        The active profile cannot be deleted (checked at repository level).
        DEFAULT profile check is done at API layer.

        Returns:
            True if deleted, False if not found or is active
        """
        query = """
            DELETE FROM trading_profiles
            WHERE LOWER(name) = LOWER($1)
              AND is_active = false
            RETURNING name
        """
        result = await self.fetchrow(query, name)
        return result is not None

    async def activate(self, name: str) -> Optional[TradingProfileRow]:
        """
        Set a profile as active.

        Only one profile can be active at a time. This deactivates all other
        profiles and activates the specified one.

        Args:
            name: Profile name to activate

        Returns:
            Activated profile or None if not found
        """
        # First verify the profile exists
        profile = await self.get_by_name(name)
        if not profile:
            return None

        # Deactivate all profiles and activate the specified one
        await self.execute("UPDATE trading_profiles SET is_active = false")
        query = """
            UPDATE trading_profiles
            SET is_active = true
            WHERE LOWER(name) = LOWER($1)
            RETURNING name, settings, is_active, is_system, description,
                      created_at, updated_at
        """
        row = await self.fetchrow(query, name)
        return self._parse_profile(row)

    async def duplicate(
        self, source_name: str, new_name: str, description: Optional[str] = None
    ) -> Optional[TradingProfileRow]:
        """
        Create a copy of an existing profile with a new name.

        Args:
            source_name: Profile to copy from
            new_name: Name for the new profile
            description: Optional description (defaults to "Copy of {source_name}")

        Returns:
            New profile or None if source not found

        Raises:
            asyncpg.UniqueViolationError: If new_name already exists
        """
        source = await self.get_by_name(source_name)
        if not source:
            return None

        desc = description or f"Copy of {source['name']}"
        # settings is JsonValue in TypedDict but always dict from DB
        settings = source["settings"]
        if not isinstance(settings, dict):
            return None  # Defensive: settings should always be a dict
        return await self.create(
            new_name,
            settings,
            desc,
            is_system=False,
        )

    async def exists(self, name: str) -> bool:
        """Check if a profile with the given name exists."""
        query = "SELECT 1 FROM trading_profiles WHERE LOWER(name) = LOWER($1)"
        result = await self.fetchval(query, name)
        return result is not None
