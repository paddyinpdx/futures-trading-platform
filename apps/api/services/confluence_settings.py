"""
Load / save the native confluence engine's configuration.

Single JSONB blob under the ``confluence_config`` key in system_settings. Shared by
the settings router (read/write) and the ConfluenceDetectorSubscriber (read, cached
per bar). Missing or invalid stored config falls back to defaults so the engine and
UI always have a complete object.
"""

import json
from typing import Optional

from pydantic import ValidationError

from repositories.system_settings import SystemSettingsRepository
from schemas.confluence import ConfluenceConfig
from utils.logger import log_warning

CONFLUENCE_CONFIG_KEY = "confluence_config"


async def load_confluence_config(repo: SystemSettingsRepository) -> ConfluenceConfig:
    raw = await repo.get(CONFLUENCE_CONFIG_KEY, default=None)
    if raw is None:
        return ConfluenceConfig()
    data: Optional[dict[str, object]] = None
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                data = parsed
        except (ValueError, TypeError):
            data = None
    elif isinstance(raw, dict):
        data = raw
    if data is None:
        log_warning(f"Invalid stored confluence_config ({raw!r}); using defaults.")
        return ConfluenceConfig()
    try:
        return ConfluenceConfig.model_validate(data)
    except ValidationError as e:
        log_warning(f"confluence_config failed validation; using defaults: {e}")
        return ConfluenceConfig()


async def save_confluence_config(repo: SystemSettingsRepository, config: ConfluenceConfig) -> None:
    await repo.set(CONFLUENCE_CONFIG_KEY, config.model_dump(by_alias=True))
