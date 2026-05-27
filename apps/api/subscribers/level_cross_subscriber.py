"""
Level Cross Subscriber

Detects when a 5-minute candle closes through a key structural level
and announces via TTS. Each level cross has a 15-minute cooldown before
re-announcing (price may cross back and forth around a level).

Subscribes to PriceUpdatedEvent (live only, skip_during_backtest=True).
Uses 300-second bar bucketing — closes-only detection avoids announcing
on intra-bar wicks that may not represent a real break.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import TYPE_CHECKING, Callable, Optional

from events import PriceUpdatedEvent
from services.tts_preferences import tts_enabled
from services.tts_service import announce
from utils.logger import log_debug, log_error
from utils.time import now_pt, trading_date_for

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
    # SpotGamma — grouped per pref category (matches tts_preferences.py)
    "sg_vt": "tts_sg_vt_cross",
    "sg_pivot": "tts_sg_pivot_cross",
    "sg_implied_move_high": "tts_sg_im_cross",
    "sg_implied_move_low": "tts_sg_im_cross",
    "sg_combo_1": "tts_sg_combo_cross",
    "sg_combo_2": "tts_sg_combo_cross",
    "sg_combo_3": "tts_sg_combo_cross",
    "sg_combo_4": "tts_sg_combo_cross",
    "sg_call_wall": "tts_sg_walls_cross",
    "sg_put_wall": "tts_sg_walls_cross",
    "sg_zero_gamma": "tts_sg_zero_gamma_cross",
    "sg_large_gamma_1": "tts_sg_large_gamma_cross",
    "sg_large_gamma_2": "tts_sg_large_gamma_cross",
    "sg_large_gamma_3": "tts_sg_large_gamma_cross",
    "sg_large_gamma_4": "tts_sg_large_gamma_cross",
}

_LEVEL_DISPLAY: dict[str, str] = {
    "prior_rth_high": "prior R T H high",
    "prior_rth_low": "prior R T H low",
    "on_high": "overnight high",
    "on_low": "overnight low",
    "settlement": "settlement",
    "poc": "prior P O C",
    "val": "prior V A L",
    "vah": "prior V A H",
    "prior_halfback": "prior halfback",
    # SpotGamma — TTS-friendly pronunciations (S G spelled out, level expanded)
    "sg_vt": "S G Volatility Trigger",
    "sg_pivot": "S G Pivot",
    "sg_implied_move_high": "S G Implied Move high",
    "sg_implied_move_low": "S G Implied Move low",
    "sg_combo_1": "S G Combo one",
    "sg_combo_2": "S G Combo two",
    "sg_combo_3": "S G Combo three",
    "sg_combo_4": "S G Combo four",
    "sg_call_wall": "S G Call Wall",
    "sg_put_wall": "S G Put Wall",
    "sg_zero_gamma": "S G Zero Gamma",
    "sg_large_gamma_1": "S G Large Gamma one",
    "sg_large_gamma_2": "S G Large Gamma two",
    "sg_large_gamma_3": "S G Large Gamma three",
    "sg_large_gamma_4": "S G Large Gamma four",
}

_BAR_INTERVAL = 300  # 5-minute bars
_CROSS_COOLDOWN_SECONDS = 15 * 60  # 15-minute cooldown between re-announcements


class LevelCrossSubscriber:
    """Detects 5-minute candle closes through key structural levels."""

    def __init__(self, get_db_pool: Callable[[], Optional["asyncpg.Pool"]]) -> None:
        self._get_db_pool = get_db_pool
        self._last_bar_bucket: dict[str, int] = {}
        self._current_bar_price: dict[str, float] = {}
        self._last_bar_close: dict[str, float | None] = {}
        self._announced_crosses: dict[str, dict[str, datetime]] = {}
        self._announced_date: date | None = None

    def _check_session_reset(self) -> None:
        """Reset cross cooldowns when the trading session changes."""
        trading_date = trading_date_for(now_pt())
        if self._announced_date != trading_date:
            self._announced_crosses.clear()
            self._announced_date = trading_date

    async def _load_levels(self, ticker: str) -> dict[str, float]:
        """Load tracked levels for a ticker from the current trading session.

        Queries fresh each bar close (~once/min) so new levels from KDL/VPL
        alerts are picked up immediately.
        """
        pool = self._get_db_pool()
        if not pool:
            return {}

        try:
            from repositories.levels import LevelRepository

            repo = LevelRepository(pool)
            rows = await repo.get_current_levels(ticker, target_date=self._announced_date)
            result: dict[str, float] = {}
            for row in rows:
                if row["name"] in LEVEL_TTS_MAP:
                    result[row["name"]] = float(row["price"])

            self._announced_crosses.setdefault(ticker, {})
            return result
        except Exception as e:  # noqa: BLE001
            log_error(f"Failed to load levels for cross detection: {e}")
            return {}

    async def handle(self, event: PriceUpdatedEvent) -> None:
        """Check for 5-min bar close level crosses on each price tick."""
        if event.time_context is not None:
            return

        ticker = event.ticker
        price = event.price
        epoch = int(event.timestamp.timestamp())
        current_bucket = epoch - (epoch % _BAR_INTERVAL)

        if ticker not in self._last_bar_bucket:
            self._last_bar_bucket[ticker] = current_bucket
            self._current_bar_price[ticker] = price
            self._last_bar_close[ticker] = None
            return

        if current_bucket <= self._last_bar_bucket[ticker]:
            # Same bar — update current price (becomes close when bar ends)
            self._current_bar_price[ticker] = price
            return

        # New bar boundary — the current_bar_price is the close of the completed bar
        bar_close = self._current_bar_price[ticker]
        prev_close = self._last_bar_close[ticker]

        # Advance state
        self._last_bar_close[ticker] = bar_close
        self._last_bar_bucket[ticker] = current_bucket
        self._current_bar_price[ticker] = price

        # Need two consecutive closes to detect a cross
        if prev_close is None:
            return

        self._check_session_reset()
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
            points = int(round(abs(bar_close - level_price)))
            announce(
                f"{ticker} did a 5 minute close {points} points {direction} {display}",
                icons="📊",
            )
            announced[level_name] = now
            log_debug(
                f"Level cross: {ticker} closed {direction} {level_name} "
                f"({level_price:.2f}) at {bar_close:.2f}"
            )
