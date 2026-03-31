"""
Level Cross Subscriber

Detects when a 1-minute candle closes through a key structural level
and announces via TTS. Each level cross has a 15-minute cooldown before
re-announcing (price may cross back and forth around a level).

Subscribes to PriceUpdatedEvent (live only, skip_during_backtest=True).
Uses 60-second bar bucketing (same pattern as zone health tracker's 5-min bars).
"""

from __future__ import annotations

from datetime import date, datetime
from typing import TYPE_CHECKING, Callable, Optional

from events import PriceUpdatedEvent
from services.tts_preferences import tts_enabled
from services.tts_service import announce
from utils.logger import log_debug, log_error, log_info
from utils.time import now_pt, today_pt

if TYPE_CHECKING:
    import asyncpg

# Level name → TTS preference key
LEVEL_TTS_MAP: dict[str, str] = {
    "prior_rth_high": "tts_prior_rth_high_low_cross",
    "prior_rth_low": "tts_prior_rth_high_low_cross",
    "on_high": "tts_prior_on_high_low_cross",
    "on_low": "tts_prior_on_high_low_cross",
    "settlement": "tts_settlement_cross",
    "poc": "tts_poc_cross",
    "val": "tts_val_cross",
    "vah": "tts_vah_cross",
    "prior_halfback": "tts_prior_hb_cross",
}

_LEVEL_DISPLAY: dict[str, str] = {
    "prior_rth_high": "prior R T H high",
    "prior_rth_low": "prior R T H low",
    "on_high": "overnight high",
    "on_low": "overnight low",
    "settlement": "settlement",
    "poc": "P O C",
    "val": "V A L",
    "vah": "V A H",
    "prior_halfback": "prior halfback",
}

_BAR_INTERVAL = 60  # 1-minute bars
_CROSS_COOLDOWN_SECONDS = 15 * 60  # 15-minute cooldown between re-announcements


class LevelCrossSubscriber:
    """Detects 1-minute candle closes through key structural levels."""

    def __init__(self, get_db_pool: Callable[[], Optional["asyncpg.Pool"]]) -> None:
        self._get_db_pool = get_db_pool
        self._levels_cache: dict[str, dict[str, float]] = {}
        self._cache_date: date | None = None
        self._last_1m_bucket: dict[str, int] = {}
        self._current_bar_price: dict[str, float] = {}
        self._last_bar_close: dict[str, float | None] = {}
        self._announced_crosses: dict[str, dict[str, datetime]] = {}

    async def _load_levels(self, ticker: str) -> dict[str, float]:
        """Load tracked levels for a ticker, cached per trading day.

        Date-scoped: today's levels + prior-day levels from previous trading day.
        """
        current_date = today_pt()
        if self._cache_date != current_date:
            self._levels_cache.clear()
            self._announced_crosses.clear()
            self._cache_date = current_date

        if ticker in self._levels_cache:
            return self._levels_cache[ticker]

        pool = self._get_db_pool()
        if not pool:
            return {}

        try:
            from repositories.levels import LevelRepository

            repo = LevelRepository(pool)
            rows = await repo.get_current_levels(ticker, target_date=current_date)
            result: dict[str, float] = {}
            for row in rows:
                if row["name"] in LEVEL_TTS_MAP:
                    result[row["name"]] = float(row["price"])

            self._levels_cache[ticker] = result
            self._announced_crosses.setdefault(ticker, {})
            if result:
                log_info(
                    f"Level cross tracker loaded {len(result)} levels for {ticker}: "
                    f"{', '.join(f'{k}={v:.2f}' for k, v in result.items())}"
                )
            return result
        except Exception as e:  # noqa: BLE001
            log_error(f"Failed to load levels for cross detection: {e}")
            return {}

    async def handle(self, event: PriceUpdatedEvent) -> None:
        """Check for 1-min bar close level crosses on each price tick."""
        if event.time_context is not None:
            return

        ticker = event.ticker
        price = event.price
        epoch = int(event.timestamp.timestamp())
        current_bucket = epoch - (epoch % _BAR_INTERVAL)

        if ticker not in self._last_1m_bucket:
            self._last_1m_bucket[ticker] = current_bucket
            self._current_bar_price[ticker] = price
            self._last_bar_close[ticker] = None
            return

        if current_bucket <= self._last_1m_bucket[ticker]:
            # Same bar — update current price (becomes close when bar ends)
            self._current_bar_price[ticker] = price
            return

        # New bar boundary — the current_bar_price is the close of the completed bar
        bar_close = self._current_bar_price[ticker]
        prev_close = self._last_bar_close[ticker]

        # Advance state
        self._last_bar_close[ticker] = bar_close
        self._last_1m_bucket[ticker] = current_bucket
        self._current_bar_price[ticker] = price

        # Need two consecutive closes to detect a cross
        if prev_close is None:
            return

        levels = await self._load_levels(ticker)
        if not levels:
            return

        announced = self._announced_crosses.get(ticker, {})
        now = now_pt()

        for level_name, level_price in levels.items():
            last_announced = announced.get(level_name)
            if last_announced and (now - last_announced).total_seconds() < _CROSS_COOLDOWN_SECONDS:
                continue

            # Detect cross: prev close on one side, this close on the other
            crossed_above = prev_close < level_price <= bar_close
            crossed_below = prev_close > level_price >= bar_close

            if not crossed_above and not crossed_below:
                continue

            tts_key = LEVEL_TTS_MAP[level_name]
            if not await tts_enabled(tts_key, ticker):
                continue

            direction = "above" if crossed_above else "below"
            display = _LEVEL_DISPLAY.get(level_name, level_name)
            announce(
                f"Price closed {direction} {display} at {int(bar_close)}",
                icons="📊",
            )
            announced[level_name] = now
            log_debug(
                f"Level cross: {ticker} closed {direction} {level_name} "
                f"({level_price:.2f}) at {bar_close:.2f}"
            )
