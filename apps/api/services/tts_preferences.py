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
    # noteworthy-candles.pine "noteworthy candle" heads-up — one toggle for all
    # formations (type rides in the payload, not the source code).
    "tts_trade_alerts_nwc": True,
    # wyckoff-spring-upthrust.pine spring/upthrust reversals — companion
    # notification source (all TFs under one toggle; never opens a trade).
    "tts_trade_alerts_wyckswp": True,
    # quasimodo.pine over-and-under reversals — companion notification source
    # (all TFs under one toggle; never opens a trade).
    "tts_trade_alerts_qm": True,
    "tts_trade_alerts_lrctag": True,
    "tts_trade_alerts_htfpvtswp": True,
    # PB Weighted AD zero-line cross (informational tone-change context)
    "tts_trade_alerts_adzx": True,
    # PB Trend Regime Change — sole "trend regime change" voice (TTS + P1 push).
    "tts_trade_alerts_trc": True,
    # VMVTREG TTS retired 2026-06-13 (lagged too much); TRC replaces it. The
    # alert still stores and feeds PB_VMVT liveness, but is silenced for TTS and
    # hidden from the Alerts page (_HIDDEN_FROM_ALERTS_PAGE in data_availability).
    "tts_trade_alerts_vmvtreg": False,
    # Native confluence engine "CONF" advisory alerts (level confluence + RSI/TRC
    # overlays). Advisory only — never opens a trade.
    "tts_confluence": True,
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
    "tts_fvg_new": True,
    # Level crosses (1m candle close through level)
    "tts_prior_rth_high_low_cross": False,
    "tts_prior_on_high_low_cross": False,
    "tts_settlement_cross": False,
    "tts_poc_cross": False,
    "tts_val_cross": False,
    "tts_vah_cross": False,
    "tts_prior_hb_cross": False,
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

    NWC carries every power-move formation under one ``tts_trade_alerts_nwc``
    toggle — the formation type is in the payload, not the source code.
    """
    return f"tts_trade_alerts_{source.lower()}"
