"""Live BBREV alert detector — generates BBREV trade alerts from real-time price data.

On each PriceUpdatedEvent:
1. Accumulates 1m and 5m candle close prices
2. On 5m boundary: computes BB %B(20,2), stores to indicator_values, detects crossovers
3. On 1m boundary: computes 200 SMA, stores to indicator_values
4. On crossover: stores trade alert → publishes TradeAlertStoredEvent

Reads filter params (overextension, penetration, cooldown) from the active
trading profile's bbrev config. Skipped during backtests.
"""

from __future__ import annotations

from collections import deque
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Callable, Optional

import pytz

from constants.market import PT_TZ
from utils.indicators import compute_bb_pctb
from utils.logger import log_debug, log_error, log_info

if TYPE_CHECKING:
    import asyncpg

    from events import PriceUpdatedEvent
    from services.profile_config import ProfileConfigService

BB_PERIOD = 20
BB_STDDEV = 2.0
SMA_PERIOD = 200

# Keep enough history for indicator computation + a small buffer
_MAX_5M_CANDLES = BB_PERIOD + 5
_MAX_1M_CANDLES = SMA_PERIOD + 5

INDICATOR_BB = "bb_pctb_5m_20_2"
INDICATOR_SMA = "sma_1m_200"


class BBAlertDetector:
    """Detects BBREV crossovers from live price ticks.

    State is per-ticker, reset daily at session boundary (15:00 PT).
    """

    def __init__(
        self,
        get_db_pool: Callable[[], asyncpg.Pool | None],
        get_profile_config_service: Callable[[], ProfileConfigService | None],
    ) -> None:
        self._get_db_pool = get_db_pool
        self._get_profile_config_service = get_profile_config_service

        self._current_date: Optional[date] = None
        self._candle_5m_closes: dict[str, deque[float]] = {}
        self._candle_1m_closes: dict[str, deque[float]] = {}
        self._last_5m_boundary: dict[str, datetime] = {}
        self._last_1m_boundary: dict[str, datetime] = {}
        # Cache prev %B per ticker to avoid recomputing on each 5m close
        self._prev_pctb: dict[str, float | None] = {}
        self._last_alert_ts: dict[str, dict[str, datetime]] = {}

    async def handle(self, event: PriceUpdatedEvent) -> None:
        """Handle a PriceUpdatedEvent — detect candle closes and crossovers."""
        ticker = event.ticker
        price = event.price
        ts = event.timestamp

        if ts.tzinfo is None:
            ts = pytz.UTC.localize(ts)

        ts_pt = ts.astimezone(PT_TZ)
        trading_date = ts_pt.date()

        if trading_date != self._current_date:
            self._reset_day(trading_date)

        boundary_5m = self._floor_to_interval(ts, 5)
        last_5m = self._last_5m_boundary.get(ticker)
        if last_5m is not None and boundary_5m > last_5m:
            if ticker not in self._candle_5m_closes:
                self._candle_5m_closes[ticker] = deque(maxlen=_MAX_5M_CANDLES)
            self._candle_5m_closes[ticker].append(price)
            await self._on_5m_close(ticker, price, last_5m)
        self._last_5m_boundary[ticker] = boundary_5m

        boundary_1m = self._floor_to_interval(ts, 1)
        last_1m = self._last_1m_boundary.get(ticker)
        if last_1m is not None and boundary_1m > last_1m:
            if ticker not in self._candle_1m_closes:
                self._candle_1m_closes[ticker] = deque(maxlen=_MAX_1M_CANDLES)
            self._candle_1m_closes[ticker].append(price)
            await self._on_1m_close(ticker, price, last_1m)
        self._last_1m_boundary[ticker] = boundary_1m

    async def _on_5m_close(self, ticker: str, close_price: float, candle_ts: datetime) -> None:
        """Process a completed 5m candle: compute BB %B and check for crossover."""
        closes = self._candle_5m_closes.get(ticker)
        if not closes or len(closes) < BB_PERIOD:
            log_debug(
                f"BBREV detector: {ticker} warming up "
                f"({len(closes) if closes else 0}/{BB_PERIOD} candles)"
            )
            return

        prev_pctb = self._prev_pctb.get(ticker)
        curr_pctb = self._compute_pctb(list(closes))

        if curr_pctb is not None:
            await self._store_indicator(ticker, INDICATOR_BB, candle_ts, curr_pctb)

        if prev_pctb is not None and curr_pctb is not None:
            await self._check_crossover(ticker, close_price, candle_ts, prev_pctb, curr_pctb)

        self._prev_pctb[ticker] = curr_pctb

    async def _on_1m_close(self, ticker: str, close_price: float, candle_ts: datetime) -> None:
        """Process a completed 1m candle: compute and store 200 SMA."""
        closes = self._candle_1m_closes.get(ticker)
        if not closes or len(closes) < SMA_PERIOD:
            return

        window = list(closes)[-SMA_PERIOD:]
        sma = sum(window) / SMA_PERIOD
        await self._store_indicator(ticker, INDICATOR_SMA, candle_ts, round(sma, 4))

    def _compute_pctb(self, closes: list[float]) -> float | None:
        """Compute BB %B from the last BB_PERIOD closes using the shared indicator function."""
        if len(closes) < BB_PERIOD:
            return None
        result = compute_bb_pctb(closes[-BB_PERIOD:], BB_PERIOD, BB_STDDEV)
        return result[-1] if result and result[-1] is not None else None

    async def _check_crossover(
        self,
        ticker: str,
        price: float,
        candle_ts: datetime,
        prev_pctb: float,
        curr_pctb: float,
    ) -> None:
        """Check for BB %B crossover and generate alert if conditions met."""
        pcs = self._get_profile_config_service()
        if not pcs:
            return

        try:
            settings = await pcs.get_profile_settings()
        except Exception:
            return

        if not settings:
            return

        from schemas.trading_profiles import BBREVAlertTypeConfig

        bbrev_cfg = settings.qualification.alert_types.bbrev
        if not isinstance(bbrev_cfg, BBREVAlertTypeConfig) or not bbrev_cfg.enabled:
            return

        if settings.position.ticker != ticker:
            return

        min_overext = bbrev_cfg.min_overextension
        min_pen = bbrev_cfg.min_penetration

        short_overext = 1.0 + min_overext
        short_pen = 1.0 - min_pen
        long_overext = 0.0 - min_overext
        long_pen = 0.0 + min_pen

        direction: str | None = None
        if prev_pctb >= short_overext and curr_pctb <= short_pen:
            direction = "bearish"
        elif prev_pctb <= long_overext and curr_pctb >= long_pen:
            direction = "bullish"

        if not direction:
            return

        if bbrev_cfg.cooldown_minutes:
            cooldown_delta = timedelta(minutes=bbrev_cfg.cooldown_minutes)
            ticker_cooldowns = self._last_alert_ts.get(ticker, {})
            last_ts = ticker_cooldowns.get(direction)
            if last_ts and (candle_ts - last_ts) < cooldown_delta:
                log_debug(
                    f"BBREV cooldown: {ticker} {direction} suppressed "
                    f"({(candle_ts - last_ts).total_seconds() / 60:.0f}m "
                    f"< {bbrev_cfg.cooldown_minutes}m)"
                )
                return

        source = bbrev_cfg.source
        msg = (
            f"BBREV|{ticker}|{direction}|{price:.2f}|BB %B crossover"
            f"|{prev_pctb:.4f}|{curr_pctb:.4f}"
        )

        log_info(
            f"BBREV alert: {ticker} {direction} at {price:.2f} "
            f"(%B {prev_pctb:.3f} → {curr_pctb:.3f})"
        )

        await self._store_and_publish_alert(
            ticker=ticker,
            source=source,
            direction=direction,
            price=price,
            message=msg,
            timestamp=candle_ts,
        )

        if ticker not in self._last_alert_ts:
            self._last_alert_ts[ticker] = {}
        self._last_alert_ts[ticker][direction] = candle_ts

    async def _store_indicator(
        self, ticker: str, indicator: str, ts: datetime, value: float
    ) -> None:
        """Store an indicator value via the repository."""
        db_pool = self._get_db_pool()
        if not db_pool:
            return

        from repositories.indicators import IndicatorRepository

        repo = IndicatorRepository(db_pool)
        await repo.upsert(ticker, indicator, ts, value)

    async def _store_and_publish_alert(
        self,
        ticker: str,
        source: str,
        direction: str,
        price: float,
        message: str,
        timestamp: datetime,
    ) -> None:
        """Store a BBREV trade alert and publish the event."""
        db_pool = self._get_db_pool()
        if not db_pool:
            return

        try:
            from schemas.alerts import TradeAlertRequest
            from services.alerts import TradeAlertService

            alert_service = TradeAlertService(db_pool=db_pool)
            alert = TradeAlertRequest(
                ticker=ticker,
                source=source,
                direction=direction,
                price=price,
                message=message,
                icons="📊",
                timestamp=timestamp,
            )
            alert_id, is_new = await alert_service.store_trade_alert(alert)
            if is_new:
                log_info(f"BBREV alert stored: {alert_id} ({source} {direction} {ticker})")
        except Exception as e:
            log_error(f"BBREV detector: failed to store alert for {ticker}: {e}")

    def _reset_day(self, trading_date: date) -> None:
        """Reset state for a new trading day."""
        self._current_date = trading_date
        self._candle_5m_closes.clear()
        self._candle_1m_closes.clear()
        self._last_5m_boundary.clear()
        self._last_1m_boundary.clear()
        self._prev_pctb.clear()
        self._last_alert_ts.clear()
        log_debug(f"BBREV detector: new trading day {trading_date}")

    @staticmethod
    def _floor_to_interval(ts: datetime, minutes: int) -> datetime:
        """Floor a timestamp to the nearest interval boundary."""
        return ts.replace(
            minute=(ts.minute // minutes) * minutes,
            second=0,
            microsecond=0,
        )
