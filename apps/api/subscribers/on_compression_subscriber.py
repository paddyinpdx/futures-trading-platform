"""Subscriber that monitors overnight compression and notifies on tight sessions.

Computes the ON range each trading day and sends TTS + push notification
when the session is classified as "tight" — signaling a potential breakout day
for the trader to manage manually.
"""

from __future__ import annotations

from datetime import date
from typing import Callable, Optional

import asyncpg

from constants.market import PT_TZ, RTH_OPEN_TIME
from events import PriceUpdatedEvent
from services.detection.on_compression import OnCompressionDetector, OnRange
from services.pushover_service import send_push
from services.tts_service import announce
from utils.logger import log_debug, log_error, log_info

# Module-level cache for REST API access (keyed by ticker)
_cached_on_ranges: dict[str, OnRange] = {}
_cached_date: Optional[date] = None


def get_cached_on_range(ticker: str) -> Optional[OnRange]:
    """Get the cached ON range for a ticker (for the market-status endpoint)."""
    return _cached_on_ranges.get(ticker)


def set_cached_on_range(ticker: str, on_range: OnRange) -> None:
    """Write back to cache from the market-status endpoint on cache miss."""
    _cached_on_ranges[ticker] = on_range


class OnCompressionSubscriber:
    """Monitors overnight compression and notifies on tight sessions.

    Lifecycle per trading day:
    1. On first price tick after ON session ends (06:30 PT), compute ON range
    2. If tight: announce via TTS + push notification
    3. Reset on new trading day

    Notification-only — no trade alerts fired. The trader manages manually
    on tight ON days (which historically produce big directional moves).
    """

    def __init__(
        self,
        get_db_pool: Callable[[], asyncpg.Pool],
    ) -> None:
        self._get_db_pool = get_db_pool
        self._computed_tickers: set[str] = set()
        self._current_date: Optional[date] = None
        self._pre_open_announced: bool = False

    async def handle(self, event: PriceUpdatedEvent) -> None:
        """Handle a PriceUpdatedEvent — compute ON range and notify if tight."""
        global _cached_on_ranges, _cached_date

        ticker = event.ticker
        timestamp = event.timestamp

        ts_pt = timestamp.astimezone(PT_TZ)

        # ON session runs 15:00 PT → 06:30 PT. Don't compute until the session
        # is complete — otherwise midnight ticks trigger with partial data.
        if ts_pt.time() < RTH_OPEN_TIME:
            return

        trading_date = ts_pt.date()

        if trading_date != self._current_date:
            self._current_date = trading_date
            self._computed_tickers.clear()
            self._pre_open_announced = False
            _cached_on_ranges.clear()
            _cached_date = trading_date
            log_debug(f"ON compression subscriber: new trading day {trading_date}")

        if ticker in self._computed_tickers:
            return

        try:
            db_pool = self._get_db_pool()
            detector = OnCompressionDetector(ticker)
            on_range = await detector.compute_on_range(db_pool, trading_date)
            self._computed_tickers.add(ticker)

            if on_range is not None:
                _cached_on_ranges[ticker] = on_range
                log_info(
                    f"ON compression: {ticker} range={on_range.classification} "
                    f"depth={on_range.depth:.1f} pts midX={on_range.midpoint_crossings}"
                )

                if on_range.classification == "tight" and not self._pre_open_announced:
                    self._pre_open_announced = True
                    depth_str = f"{on_range.depth:.0f}"

                    from services.tts_preferences import tts_enabled

                    if await tts_enabled("tts_on_compression", ticker):
                        announce(
                            f"{ticker} overnight range is tight at {depth_str} points. "
                            f"Watch for breakout at the open."
                        )
                    await send_push(
                        f"ON Compression: {ticker}",
                        f"Range: {on_range.high:.2f}-{on_range.low:.2f} "
                        f"({depth_str} pts)\n"
                        f"Classification: {on_range.classification}",
                    )
            else:
                log_debug(f"ON compression: no ON range data for {ticker} on {trading_date}")
        except Exception as e:
            log_error(f"ON compression: failed to compute ON range for {ticker}: {e}")
