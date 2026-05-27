"""
TTS Preferences Service

Cached singleton that reads tts_* keys from system_settings.
Subscribers call is_enabled() on every event — the 10s TTL cache
avoids a DB round-trip on each price tick.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Callable, Optional

from utils.logger import log_debug

if TYPE_CHECKING:
    import asyncpg

TTS_DEFAULTS: dict[str, bool] = {
    # Trade alerts (per source — covers received + disqualified)
    "tts_trade_alerts_fvgrev": True,
    "tts_trade_alerts_bbrev_cross_spx": True,
    # BBREV_DIV_SPX is informational only (no trades) — always on, no UI toggle
    "tts_trade_alerts_bbrev_div_spx": True,
    # power-move.pine trade alerts
    "tts_trade_alerts_pwr": True,
    "tts_trade_alerts_pin": True,
    "tts_trade_alerts_vrev": True,
    "tts_trade_alerts_e": True,
    # U-Turn alerts (U5/U15/U30) share one toggle — see tts_key_for_source.
    "tts_trade_alerts_uturn": True,
    "tts_trade_alerts_vix_smt": True,
    "tts_trade_alerts_smcrev": True,
    # Manual TV alerts (user-set price alerts, not from indicators)
    "tts_manual_alerts": True,
    # Trade lifecycle
    "tts_trade_opens": True,
    "tts_trade_closes": True,
    # System
    "tts_profile_changes": True,
    "tts_scheduled": True,
    "tts_errors": True,
    "tts_report": True,
    # Market conditions
    "tts_candle_close_narrative": False,
    "tts_gaps": True,
    # Level crosses (1m candle close through level)
    "tts_prior_rth_high_low_cross": False,
    "tts_prior_on_high_low_cross": False,
    "tts_settlement_cross": False,
    "tts_poc_cross": False,
    "tts_val_cross": False,
    "tts_vah_cross": False,
    "tts_prior_hb_cross": False,
    # SpotGamma level crosses (grouped to mirror KDL's per-category pattern)
    "tts_sg_vt_cross": False,
    "tts_sg_pivot_cross": False,
    "tts_sg_im_cross": False,
    "tts_sg_combo_cross": False,
    "tts_sg_walls_cross": False,
    "tts_sg_zero_gamma_cross": False,
    "tts_sg_large_gamma_cross": False,
}

_CACHE_TTL = 10.0  # seconds


class TtsPreferences:
    def __init__(self, get_db_pool: Callable[[], Optional["asyncpg.Pool"]]) -> None:
        self._get_db_pool = get_db_pool
        self._cache: dict[str, bool] | None = None
        self._cache_loaded_at: float = 0.0

    async def _load(self) -> dict[str, bool]:
        now = time.monotonic()
        if self._cache is not None and (now - self._cache_loaded_at) < _CACHE_TTL:
            return self._cache

        result = dict(TTS_DEFAULTS)
        pool = self._get_db_pool()
        if pool:
            try:
                from repositories.system_settings import SystemSettingsRepository

                repo = SystemSettingsRepository(pool)
                all_settings = await repo.get_all()
                for key in TTS_DEFAULTS:
                    if key in all_settings:
                        result[key] = bool(all_settings[key])
            except Exception as e:  # noqa: BLE001
                log_debug(f"TTS preferences: could not load from DB, using defaults: {e}")

        self._cache = result
        self._cache_loaded_at = time.monotonic()
        return result

    async def is_enabled(self, key: str) -> bool:
        prefs = await self._load()
        return prefs.get(key, TTS_DEFAULTS.get(key, True))

    async def get_all(self) -> dict[str, bool]:
        return await self._load()

    def invalidate(self) -> None:
        self._cache = None
        self._cache_loaded_at = 0.0


# Module-level singleton
_instance: TtsPreferences | None = None


def init_tts_preferences(get_db_pool: Callable[[], Optional["asyncpg.Pool"]]) -> None:
    global _instance  # noqa: PLW0603
    _instance = TtsPreferences(get_db_pool)


def get_tts_preferences() -> TtsPreferences | None:
    return _instance


async def tts_enabled(key: str, ticker: str | None = None) -> bool:
    """Check if a TTS category is enabled. Returns True if prefs not initialized (fail-open).

    The ticker parameter is kept for backward compatibility but ignored — all tickers are announced.
    """
    prefs = _instance
    return not prefs or await prefs.is_enabled(key)


def tts_key_for_source(source: str) -> str:
    """Resolve the TTS preference key for a trade-alert source.

    U-Turn alerts (U5/U15/U30) share a single ``uturn`` toggle so the
    operator mutes the family with one switch instead of three.
    """
    if source in ("U5", "U15", "U30"):
        return "tts_trade_alerts_uturn"
    return f"tts_trade_alerts_{source.lower()}"
