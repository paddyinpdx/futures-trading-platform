"""SPX 0DTE BB %B crossover detector.

Detects BB %B(20,2) crossovers on SPX 5-min bars and publishes trade alerts
for manual 0DTE options execution. Completely independent from the MNQ BBREV
pipeline — no profile config dependency, no qualification gates.

On valid crossover: stores trade alert (source=BBREV_SPX), sends push notification.
"""

from __future__ import annotations

from collections import deque
from datetime import date, datetime
from typing import TYPE_CHECKING, Callable, Optional

import pytz

from constants.market import ET_TZ
from utils.indicators import compute_bb_pctb
from utils.logger import log_debug, log_error, log_info

if TYPE_CHECKING:
    import asyncpg

    from events import PriceUpdatedEvent

BB_PERIOD = 20
BB_STDDEV = 2.0
_MAX_5M_CANDLES = BB_PERIOD + 5

# Signal filters (hardcoded — no profile dependency)
MIN_OVEREXTENSION = 0.07
MIN_PENETRATION = 0.08
MAX_SIGNALS_PER_DIRECTION = 2
EARLIEST_ET_HOUR = 10  # 10:00 AM ET
BEARISH_ABOVE_OPEN_POINTS = 75.0

SOURCE = "BBREV_SPX"


class SPXBBDetector:
    """Detects BB %B crossovers on SPX for 0DTE options signals."""

    def __init__(
        self,
        get_db_pool: Callable[[], asyncpg.Pool | None],
    ) -> None:
        self._get_db_pool = get_db_pool

        self._current_date: Optional[date] = None
        self._candle_closes: deque[float] = deque(maxlen=_MAX_5M_CANDLES)
        self._last_5m_boundary: Optional[datetime] = None
        self._prev_pctb: Optional[float] = None
        self._daily_signal_counts: dict[str, int] = {}
        self._rth_open_price: Optional[float] = None
        self._rth_open_captured: bool = False

    async def handle(self, event: PriceUpdatedEvent) -> None:
        if event.ticker != "SPX":
            return

        price = event.price
        ts = event.timestamp
        if ts.tzinfo is None:
            ts = pytz.UTC.localize(ts)

        ts_et = ts.astimezone(ET_TZ)
        trading_date = ts_et.date()

        if trading_date != self._current_date:
            self._reset_day(trading_date)

        # Capture RTH open price (first tick at or after 9:30 ET)
        if not self._rth_open_captured and (
            ts_et.hour > 9 or (ts_et.hour == 9 and ts_et.minute >= 30)
        ):
            self._rth_open_price = price
            self._rth_open_captured = True
            log_debug(f"SPX RTH open captured: {price:.2f}")

        boundary_5m = _floor_to_5m(ts)
        if self._last_5m_boundary is not None and boundary_5m > self._last_5m_boundary:
            self._candle_closes.append(price)
            await self._on_5m_close(price, self._last_5m_boundary)
        self._last_5m_boundary = boundary_5m

    async def _on_5m_close(self, close_price: float, candle_ts: datetime) -> None:
        if len(self._candle_closes) < BB_PERIOD:
            log_debug(
                f"SPX BB detector: warming up ({len(self._candle_closes)}/{BB_PERIOD} candles)"
            )
            return

        prev_pctb = self._prev_pctb
        curr_pctb = _compute_pctb(list(self._candle_closes))

        if prev_pctb is not None and curr_pctb is not None:
            await self._check_crossover(close_price, candle_ts, prev_pctb, curr_pctb)

        self._prev_pctb = curr_pctb

    async def _check_crossover(
        self, price: float, candle_ts: datetime, prev_pctb: float, curr_pctb: float
    ) -> None:
        short_overext = 1.0 + MIN_OVEREXTENSION
        short_pen = 1.0 - MIN_PENETRATION
        long_overext = 0.0 - MIN_OVEREXTENSION
        long_pen = 0.0 + MIN_PENETRATION

        direction: str | None = None
        if prev_pctb >= short_overext and curr_pctb <= short_pen:
            direction = "bearish"
        elif prev_pctb <= long_overext and curr_pctb >= long_pen:
            direction = "bullish"

        if not direction:
            return

        ts_et = candle_ts.astimezone(ET_TZ)

        # Time filter
        if ts_et.hour < EARLIEST_ET_HOUR:
            log_debug(f"SPX BB: {direction} suppressed (before {EARLIEST_ET_HOUR}:00 ET)")
            return

        # Daily cap
        count = self._daily_signal_counts.get(direction, 0)
        if count >= MAX_SIGNALS_PER_DIRECTION:
            log_debug(f"SPX BB: {direction} suppressed (daily cap {MAX_SIGNALS_PER_DIRECTION})")
            return

        # Bearish-above-open filter
        if direction == "bearish" and self._rth_open_price is not None:
            if price > self._rth_open_price + BEARISH_ABOVE_OPEN_POINTS:
                log_debug(
                    f"SPX BB: bearish suppressed (price {price:.0f} > open "
                    f"{self._rth_open_price:.0f} + {BEARISH_ABOVE_OPEN_POINTS:.0f})"
                )
                return

        self._daily_signal_counts[direction] = count + 1

        option_type = "C" if direction == "bullish" else "P"
        atm_strike = round(price)

        log_info(
            f"SPX 0DTE signal: {direction} at {price:.2f} "
            f"(%B {prev_pctb:.3f} → {curr_pctb:.3f}) "
            f"→ {atm_strike}{option_type}"
        )

        await self._store_alert(
            price=price,
            direction=direction,
            prev_pctb=prev_pctb,
            curr_pctb=curr_pctb,
            atm_strike=atm_strike,
            option_type=option_type,
            timestamp=candle_ts,
        )
        # Push notification handled by TradeAlertTTSSubscriber on TradeAlertStoredEvent

    async def _store_alert(
        self,
        price: float,
        direction: str,
        prev_pctb: float,
        curr_pctb: float,
        atm_strike: int,
        option_type: str,
        timestamp: datetime,
    ) -> None:
        db_pool = self._get_db_pool()
        if not db_pool:
            return

        try:
            from schemas.alerts import TradeAlertRequest
            from services.alerts import TradeAlertService

            msg = (
                f"BBREV_SPX|SPX|{direction}|{price:.2f}|BB %B crossover"
                f"|{prev_pctb:.4f}|{curr_pctb:.4f}|{atm_strike}{option_type}"
            )
            alert_service = TradeAlertService(db_pool=db_pool)
            alert = TradeAlertRequest(
                ticker="SPX",
                source=SOURCE,
                direction=direction,
                price=price,
                message=msg,
                icons="📊",
                timestamp=timestamp,
            )
            alert_id, is_new = await alert_service.store_trade_alert(alert)
            if is_new:
                log_info(
                    f"SPX 0DTE alert stored: {alert_id} ({direction} {atm_strike}{option_type})"
                )
        except Exception as e:
            log_error(f"SPX BB detector: failed to store alert: {e}")

    def _reset_day(self, trading_date: date) -> None:
        self._current_date = trading_date
        self._candle_closes.clear()
        self._last_5m_boundary = None
        self._prev_pctb = None
        self._daily_signal_counts.clear()
        self._rth_open_price = None
        self._rth_open_captured = False
        log_debug(f"SPX BB detector: new trading day {trading_date}")


def _floor_to_5m(ts: datetime) -> datetime:
    return ts.replace(minute=(ts.minute // 5) * 5, second=0, microsecond=0)


def _compute_pctb(closes: list[float]) -> float | None:
    if len(closes) < BB_PERIOD:
        return None
    result = compute_bb_pctb(closes[-BB_PERIOD:], BB_PERIOD, BB_STDDEV)
    return result[-1] if result and result[-1] is not None else None
