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
    "tts_trade_alerts_rev": True,
    "tts_trade_alerts_mac": True,
    "tts_trade_alerts_fvgrev": True,
    # Trade lifecycle
    "tts_trade_opens": True,
    "tts_trade_closes": True,
    "tts_trade_momentum": True,
    # System
    "tts_profile_changes": True,
    "tts_scheduled": True,
    "tts_errors": True,
    "tts_report": True,
    # Market conditions
    "tts_gaps": True,
    "tts_on_compression": True,
    # Manual TV alerts (user-set price alerts, not from indicators)
    "tts_manual_alerts": True,
    # Level crosses (1m candle close through level)
    "tts_prior_rth_high_low_cross": False,
    "tts_prior_on_high_low_cross": False,
    "tts_settlement_cross": False,
    "tts_poc_cross": False,
    "tts_val_cross": False,
    "tts_vah_cross": False,
    "tts_prior_hb_cross": False,
}

# Ticker filter: "all" means no filtering, otherwise comma-separated tickers (e.g. "MNQ,MES")
TTS_TICKER_DEFAULT = "all"
_TTS_TICKER_KEY = "tts_ticker"

_CACHE_TTL = 10.0  # seconds


class TtsPreferences:
    def __init__(self, get_db_pool: Callable[[], Optional["asyncpg.Pool"]]) -> None:
        self._get_db_pool = get_db_pool
        self._cache: dict[str, bool] | None = None
        self._ticker_filter: str = TTS_TICKER_DEFAULT
        self._allowed_tickers: set[str] | None = None
        self._cache_loaded_at: float = 0.0

    async def _load(self) -> dict[str, bool]:
        now = time.monotonic()
        if self._cache is not None and (now - self._cache_loaded_at) < _CACHE_TTL:
            return self._cache

        result = dict(TTS_DEFAULTS)
        ticker_filter = TTS_TICKER_DEFAULT
        pool = self._get_db_pool()
        if pool:
            try:
                from repositories.system_settings import SystemSettingsRepository

                repo = SystemSettingsRepository(pool)
                all_settings = await repo.get_all()
                for key in TTS_DEFAULTS:
                    if key in all_settings:
                        result[key] = bool(all_settings[key])
                if _TTS_TICKER_KEY in all_settings:
                    raw = all_settings[_TTS_TICKER_KEY]
                    if isinstance(raw, str) and raw:
                        ticker_filter = raw
            except Exception as e:  # noqa: BLE001
                log_debug(f"TTS preferences: could not load from DB, using defaults: {e}")

        self._cache = result
        self._ticker_filter = ticker_filter
        self._allowed_tickers = (
            None
            if ticker_filter == "all"
            else {t.strip().upper() for t in ticker_filter.split(",")}
        )
        self._cache_loaded_at = time.monotonic()
        return result

    async def is_enabled(self, key: str, ticker: str | None = None) -> bool:
        prefs = await self._load()
        if not prefs.get(key, TTS_DEFAULTS.get(key, True)):
            return False
        if ticker and self._allowed_tickers is not None:
            if ticker.upper() not in self._allowed_tickers:
                return False
        return True

    async def get_ticker_filter(self) -> str:
        await self._load()
        return self._ticker_filter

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
    """Check if a TTS category is enabled for a given ticker. Returns True if prefs not initialized (fail-open)."""
    prefs = _instance
    return not prefs or await prefs.is_enabled(key, ticker)
