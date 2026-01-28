"""
System Settings Repository

Provides database access for runtime system settings.
These settings persist across restarts (unlike the previous in-memory approach).

Usage:
    settings = await repos.system_settings.get("live_trading")  # Returns True/False
    await repos.system_settings.set("live_trading", True)
    all_settings = await repos.system_settings.get_all()  # Returns dict
"""

import json
from typing import Any

from .base import BaseRepository


class SystemSettingsRepository(BaseRepository):
    """Repository for system_settings table."""

    async def get(  # type: ignore[explicit-any]  # Settings store any JSON primitive
        self, key: str, default: Any = None
    ) -> Any:
        """
        Get a setting value by key.

        Args:
            key: Setting key (e.g., 'live_trading', 'require_approval_always')
            default: Default value if key not found

        Returns:
            The setting value (bool, int, string, or None)
        """
        row = await self.fetchrow(
            "SELECT value FROM system_settings WHERE key = $1",
            key,
        )
        if row is None:
            return default
        value = row["value"]
        # Asyncpg returns JSONB primitives as strings - convert to Python types
        if value == "null":
            return None
        if value == "true":
            return True
        if value == "false":
            return False
        # Try to parse as int/float
        if isinstance(value, str):
            try:
                return int(value)
            except ValueError:
                try:
                    return float(value)
                except ValueError:
                    pass
        return value

    async def set(  # type: ignore[explicit-any]  # Settings store any JSON primitive
        self, key: str, value: Any
    ) -> None:
        """
        Set a setting value.

        Args:
            key: Setting key
            value: Value to store (bool, int, string, None)
        """
        # Convert Python value to JSONB
        json_value = json.dumps(value)
        await self.execute(
            """
            INSERT INTO system_settings (key, value, updated_at)
            VALUES ($1, $2, NOW())
            ON CONFLICT (key) DO UPDATE SET
                value = EXCLUDED.value,
                updated_at = NOW()
            """,
            key,
            json_value,
        )

    async def get_all(  # type: ignore[explicit-any]  # Settings store any JSON primitive
        self,
    ) -> dict[str, Any]:
        """
        Get all settings as a dictionary.

        Returns:
            Dict of key -> value for all settings
        """
        rows = await self.fetch("SELECT key, value FROM system_settings")
        result = {}
        for row in rows:
            value = row["value"]
            # Asyncpg returns JSONB primitives as strings - convert to Python types
            if value == "null":
                value = None
            elif value == "true":
                value = True
            elif value == "false":
                value = False
            elif isinstance(value, str):
                try:
                    value = int(value)
                except ValueError:
                    try:
                        value = float(value)
                    except ValueError:
                        pass
            result[row["key"]] = value
        return result

    async def get_bool(self, key: str, default: bool = False) -> bool:
        """Get a boolean setting (convenience method with type safety)."""
        value = await self.get(key, default)
        if value is None:
            return default
        if isinstance(value, bool):
            return value
        return bool(value)

    async def get_int(self, key: str, default: int | None = None) -> int | None:
        """Get an integer setting (convenience method with type safety)."""
        value = await self.get(key, default)
        if value is None:
            return default
        if isinstance(value, int):
            return value
        return int(value)
