"""
Trading Profile Repository

Provides CRUD operations for trading_profiles table.
Profiles contain qualification and management settings as JSONB.
"""

import json
from typing import Optional

from .base import BaseRepository


class TradingProfileRepository(BaseRepository):
    """Repository for trading profile operations."""

    def _parse_profile(self, row: Optional[dict]) -> Optional[dict]:
        """Parse JSONB settings field from string to dict."""
        if row is None:
            return None
        if row.get("settings") and isinstance(row["settings"], str):
            row["settings"] = json.loads(row["settings"])
        return row

    def _parse_profiles(self, rows: list[dict]) -> list[dict]:
        """Parse JSONB settings field for multiple rows."""
        return [self._parse_profile(row) for row in rows]

    async def get_all(self) -> list[dict]:
        """Get all trading profiles ordered by name."""
        query = """
            SELECT name, profile_type, settings, is_active, is_system, description,
                   created_at, updated_at
            FROM trading_profiles
            ORDER BY
                CASE WHEN name = 'DEFAULT' THEN 0 ELSE 1 END,
                name
        """
        rows = await self.fetch(query)
        return self._parse_profiles(rows)

    async def get_by_name(self, name: str) -> Optional[dict]:
        """Get a profile by name (case-insensitive)."""
        query = """
            SELECT name, profile_type, settings, is_active, is_system, description,
                   created_at, updated_at
            FROM trading_profiles
            WHERE LOWER(name) = LOWER($1)
        """
        row = await self.fetchrow(query, name)
        return self._parse_profile(row)

    async def get_active(self) -> Optional[dict]:
        """Get the currently active base profile (legacy - uses is_active column)."""
        query = """
            SELECT name, profile_type, settings, is_active, is_system, description,
                   created_at, updated_at
            FROM trading_profiles
            WHERE is_active = true
        """
        row = await self.fetchrow(query)
        return self._parse_profile(row)

    async def get_by_type(self, profile_type: str) -> list[dict]:
        """Get all profiles of a specific type."""
        query = """
            SELECT name, profile_type, settings, is_active, is_system, description,
                   created_at, updated_at
            FROM trading_profiles
            WHERE profile_type = $1
            ORDER BY name
        """
        rows = await self.fetch(query, profile_type)
        return self._parse_profiles(rows)

    async def get_active_by_type(self, profile_type: str) -> Optional[dict]:
        """Get the active profile for a specific type from active_profiles table."""
        query = """
            SELECT tp.name, tp.profile_type, tp.settings, tp.is_active, tp.is_system,
                   tp.description, tp.created_at, tp.updated_at
            FROM active_profiles ap
            JOIN trading_profiles tp ON tp.name = ap.profile_name
            WHERE ap.profile_type = $1
        """
        row = await self.fetchrow(query, profile_type)
        return self._parse_profile(row)

    async def get_all_active_profiles(self) -> dict[str, Optional[dict]]:
        """Get active profiles for all types (base, long, short)."""
        result = {"base": None, "long": None, "short": None}
        for profile_type in result:
            result[profile_type] = await self.get_active_by_type(profile_type)
        return result

    async def activate_for_type(self, name: str, profile_type: str) -> Optional[dict]:
        """
        Set a profile as active for a specific type.
        Uses the active_profiles table to track 3 active profiles simultaneously.

        Args:
            name: Profile name to activate
            profile_type: Which slot to activate for (base, long, short)

        Returns:
            Activated profile or None if not found or type mismatch
        """
        # Verify the profile exists and has matching type
        profile = await self.get_by_name(name)
        if not profile:
            return None
        if profile["profile_type"] != profile_type:
            return None

        # Upsert into active_profiles table
        query = """
            INSERT INTO active_profiles (profile_type, profile_name, updated_at)
            VALUES ($1, $2, NOW())
            ON CONFLICT (profile_type)
            DO UPDATE SET profile_name = $2, updated_at = NOW()
        """
        await self.execute(query, profile_type, name)

        # Also update is_active for base profile (backward compatibility)
        if profile_type == "base":
            await self.execute("UPDATE trading_profiles SET is_active = false")
            await self.execute(
                "UPDATE trading_profiles SET is_active = true WHERE LOWER(name) = LOWER($1)",
                name,
            )

        # Refetch to get updated is_active state
        return await self.get_by_name(name)

    async def create(
        self,
        name: str,
        settings: dict,
        description: Optional[str] = None,
        is_system: bool = False,
        profile_type: str = "base",
    ) -> dict:
        """
        Create a new trading profile.

        Args:
            name: Unique profile name
            settings: JSONB settings (qualification + management)
            description: Optional description
            is_system: Whether this is a system profile (default False)
            profile_type: Profile type (base, long, short)

        Returns:
            The created profile record

        Raises:
            asyncpg.UniqueViolationError: If name already exists
        """
        query = """
            INSERT INTO trading_profiles (name, profile_type, settings, description, is_system)
            VALUES ($1, $2, $3, $4, $5)
            RETURNING name, profile_type, settings, is_active, is_system, description,
                      created_at, updated_at
        """
        row = await self.fetchrow(
            query, name, profile_type, json.dumps(settings), description, is_system
        )
        return self._parse_profile(row)

    async def update(
        self, name: str, settings: dict, description: Optional[str] = None
    ) -> Optional[dict]:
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
                RETURNING name, profile_type, settings, is_active, is_system, description,
                          created_at, updated_at
            """
            row = await self.fetchrow(query, name, json.dumps(settings), description)
        else:
            query = """
                UPDATE trading_profiles
                SET settings = $2
                WHERE LOWER(name) = LOWER($1)
                RETURNING name, profile_type, settings, is_active, is_system, description,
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

    async def activate(self, name: str) -> Optional[dict]:
        """
        Set a profile as active (legacy method - uses is_active column).
        For multi-profile support, use activate_for_type instead.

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
            RETURNING name, profile_type, settings, is_active, is_system, description,
                      created_at, updated_at
        """
        row = await self.fetchrow(query, name)
        return self._parse_profile(row)

    async def duplicate(
        self, source_name: str, new_name: str, description: Optional[str] = None
    ) -> Optional[dict]:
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
        return await self.create(
            new_name,
            source["settings"],
            desc,
            is_system=False,
            profile_type=source.get("profile_type", "base"),
        )

    async def exists(self, name: str) -> bool:
        """Check if a profile with the given name exists."""
        query = "SELECT 1 FROM trading_profiles WHERE LOWER(name) = LOWER($1)"
        result = await self.fetchval(query, name)
        return result is not None
