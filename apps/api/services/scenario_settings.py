"""
Load / save the native scenario detectors' configuration.

Single JSONB blob under the ``scenarios_config`` key in system_settings. Shared by the
settings router (read/write) and ScenarioDetectorSubscriber (read, cached per tick).
Missing or invalid stored config falls back to defaults so the detectors and UI always
have a complete object.
"""

import json
from typing import Optional

from pydantic import ValidationError

from repositories.system_settings import SystemSettingsRepository
from schemas.scenarios import ScenariosConfig
from utils.logger import log_warning

SCENARIOS_CONFIG_KEY = "scenarios_config"


async def load_scenarios_config(repo: SystemSettingsRepository) -> ScenariosConfig:
    raw = await repo.get(SCENARIOS_CONFIG_KEY, default=None)
    if raw is None:
        return ScenariosConfig()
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
        log_warning(f"Invalid stored scenarios_config ({raw!r}); using defaults.")
        return ScenariosConfig()
    try:
        return ScenariosConfig.model_validate(data)
    except ValidationError as e:
        log_warning(f"scenarios_config failed validation; using defaults: {e}")
        return ScenariosConfig()


async def save_scenarios_config(repo: SystemSettingsRepository, config: ScenariosConfig) -> None:
    await repo.set(SCENARIOS_CONFIG_KEY, config.model_dump(by_alias=True))
