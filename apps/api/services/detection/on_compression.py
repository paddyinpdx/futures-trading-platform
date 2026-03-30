"""
ON Compression Detector — identifies tight overnight sessions and detects breakouts.

Two functions:
1. Pre-open classification: compute ON range, classify as tight/normal/wide
2. Breakout detection: monitor for ON high/low break with confirmation

Research basis (Phase 12):
- Tight ON sessions (RTH/ON expansion ratio 3.0+) have 100% backtest win rate
- Average +425 pts/day on tight ON days
- Breakouts detectable within 90 seconds from 5-second data
- 30-second directional window (range > 5 pts, ratio > 0.70) confirms breakout

Usage:
    from services.detection.on_compression import OnCompressionDetector

    detector = OnCompressionDetector(ticker="MNQ")
    await detector.compute_on_range(db_pool, current_date)
    result = detector.check_breakout(price, timestamp)
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Optional

import asyncpg

from constants.market import PT_TZ
from repositories.levels import LevelRepository
from repositories.prices import PriceRepository
from utils.logger import log_debug, log_info

# NQ tickers move ~2.5x more than ES
_NQ_SCALE = 2.5


def _is_nq(ticker: str) -> bool:
    return "NQ" in ticker.upper()


def _scale(ticker: str) -> float:
    return _NQ_SCALE if _is_nq(ticker) else 1.0


@dataclass
class OnRange:
    """Computed ON session range."""

    high: float
    low: float
    depth: float  # high - low
    bar_count: int  # number of price ticks in the ON session
    classification: str  # "tight", "normal", "wide"
    threshold_tight: float  # depth below this = tight
    midpoint_crossings: int = 0  # times 5-min close crossed midpoint (chop indicator)
    source: str = "prices"  # "levels" (KDL) or "prices" (fallback)


@dataclass
class BreakoutSignal:
    """A confirmed breakout from ON range."""

    direction: str  # "long" (broke above ON high) or "short" (broke below ON low)
    entry_price: float
    stop_price: float  # 50% of ON range from broken edge
    on_high: float
    on_low: float
    on_depth: float
    confirmation_strength: float  # directional ratio of confirmation window
    break_body: float  # body size of the break candle/window


class OnCompressionDetector:
    """Detects ON compression and breakouts for a single ticker.

    Lifecycle:
    1. Pre-open: call compute_on_range() to classify the overnight session
    2. At/after open: call on_price_tick() on each price update
    3. When breakout confirmed: returns BreakoutSignal
    4. Reset daily via reset()
    """

    # Classification thresholds (MES base, auto-scaled for NQ)
    # MNQ tight = 210 pts, MNQ wide = 350 pts
    # Empirical: confirmed BO days had ON ranges of 160, 190, 208 pts MNQ
    _MES_TIGHT_THRESHOLD = 84.0  # ON range below this = tight
    _MES_WIDE_THRESHOLD = 140.0  # ON range above this = wide

    # Breakout confirmation
    _CONFIRM_WINDOW_SECONDS = 30  # seconds of price data for confirmation
    _MES_MIN_WINDOW_RANGE = 2.0  # minimum range in confirmation window
    _MIN_DIRECTIONAL_RATIO = 0.70  # net change / range must exceed this
    _MES_MIN_BREAK_BODY = 3.0  # minimum body size on the break

    def __init__(self, ticker: str):
        self.ticker = ticker
        self._scale = _scale(ticker)

        # ON range state
        self.on_range: Optional[OnRange] = None

        # Breakout detection state
        self._broke_high = False
        self._broke_low = False
        self._breakout_pending_dir: Optional[str] = None
        self._breakout_start_time: Optional[datetime] = None
        self._breakout_start_price: Optional[float] = None
        self._confirm_prices: list[tuple[datetime, float]] = []
        self._signal_fired = False  # only fire once per direction per day

        # Price tracking for confirmation window
        self._last_price: Optional[float] = None

    def reset(self) -> None:
        """Reset for a new trading day."""
        self.on_range = None
        self._broke_high = False
        self._broke_low = False
        self._breakout_pending_dir = None
        self._breakout_start_time = None
        self._breakout_start_price = None
        self._confirm_prices = []
        self._signal_fired = False
        self._last_price = None

    # Minimum midpoint crossings to qualify as "tight" (horizontal chop, not a grind)
    _MIN_MIDPOINT_CROSSINGS = 4

    async def compute_on_range(
        self,
        db_pool: asyncpg.Pool,
        trading_date: date,
    ) -> Optional[OnRange]:
        """Compute ON session range and classify compression quality.

        Uses KDL levels (on_high/on_low) for accurate range measurement,
        falling back to MIN/MAX of prices if levels are unavailable.

        Classification requires BOTH a small range AND horizontal chop
        (measured by midpoint crossings of 5-min closes). A tight range
        with a directional grind is classified as "normal", not "tight".

        Args:
            db_pool: asyncpg connection pool
            trading_date: The trading date (RTH date)

        Returns:
            OnRange with classification, or None if insufficient data
        """
        on_start = PT_TZ.localize(
            datetime.combine(trading_date - timedelta(days=1), datetime.min.time().replace(hour=15))
        )
        on_end = PT_TZ.localize(
            datetime.combine(trading_date, datetime.min.time().replace(hour=6, minute=30))
        )

        level_repo = LevelRepository(db_pool)
        price_repo = PriceRepository(db_pool)

        # Primary: use KDL levels for accurate ON range (includes wicks)
        high, low = await level_repo.get_on_range(self.ticker, trading_date)
        source = "levels"

        # Fallback: compute from raw prices (misses intrabar wicks)
        if high is None or low is None:
            high, low, bar_count = await price_repo.get_on_session_stats(
                self.ticker, on_start, on_end
            )
            source = "prices"

        if high is None or low is None:
            log_debug(f"ON compression: no data for {self.ticker} on {trading_date}")
            return None

        depth = high - low

        # Compute midpoint crossings from 5-min closes (chop detection)
        crossings = await self._compute_midpoint_crossings(price_repo, on_start, on_end, high, low)

        # Get bar count for metadata
        _, _, bar_count = await price_repo.get_on_session_stats(self.ticker, on_start, on_end)

        tight_threshold = self._MES_TIGHT_THRESHOLD * self._scale
        wide_threshold = self._MES_WIDE_THRESHOLD * self._scale

        if depth <= tight_threshold and crossings >= self._MIN_MIDPOINT_CROSSINGS:
            classification = "tight"
        elif depth >= wide_threshold:
            classification = "wide"
        else:
            classification = "normal"

        self.on_range = OnRange(
            high=high,
            low=low,
            depth=depth,
            bar_count=int(bar_count or 0),
            classification=classification,
            threshold_tight=tight_threshold,
            midpoint_crossings=crossings,
            source=source,
        )

        log_debug(
            f"ON compression: {self.ticker} {trading_date} — "
            f"range {low:.2f}-{high:.2f} ({depth:.1f} pts, {classification}, "
            f"midX={crossings}, src={source})"
        )

        return self.on_range

    async def _compute_midpoint_crossings(
        self,
        price_repo: PriceRepository,
        on_start: datetime,
        on_end: datetime,
        high: float,
        low: float,
    ) -> int:
        """Count midpoint crossings of 5-min closes during the ON session.

        High crossing count = horizontal chop (genuine compression).
        Low crossing count = directional grind within a tight range.
        """
        closes = await price_repo.get_5min_closes(self.ticker, on_start, on_end)
        if len(closes) < 10:
            return 0

        midpoint = (high + low) / 2
        crossings = 0
        above = closes[0] > midpoint
        for c in closes[1:]:
            now_above = c > midpoint
            if now_above != above:
                crossings += 1
                above = now_above
        return crossings

    def on_price_tick(
        self,
        price: float,
        timestamp: datetime,
    ) -> Optional[BreakoutSignal]:
        """Process a price tick and check for breakout.

        Call this on each PriceUpdatedEvent after ON range is computed.

        Args:
            price: Current price
            timestamp: Current timestamp

        Returns:
            BreakoutSignal if a confirmed breakout is detected, else None
        """
        if self.on_range is None or self._signal_fired:
            return None

        self._last_price = price

        # Check for initial break of ON range
        if not self._breakout_pending_dir:
            if price > self.on_range.high and not self._broke_high:
                self._broke_high = True
                self._breakout_pending_dir = "long"
                self._breakout_start_time = timestamp
                self._breakout_start_price = price
                self._confirm_prices = [(timestamp, price)]
                log_debug(
                    f"ON breakout pending: {self.ticker} broke above "
                    f"ON high {self.on_range.high:.2f} at {price:.2f}"
                )
            elif price < self.on_range.low and not self._broke_low:
                self._broke_low = True
                self._breakout_pending_dir = "short"
                self._breakout_start_time = timestamp
                self._breakout_start_price = price
                self._confirm_prices = [(timestamp, price)]
                log_debug(
                    f"ON breakout pending: {self.ticker} broke below "
                    f"ON low {self.on_range.low:.2f} at {price:.2f}"
                )
            return None

        # Collecting confirmation window prices
        self._confirm_prices.append((timestamp, price))

        # Check if confirmation window has elapsed
        assert self._breakout_start_time is not None
        elapsed = (timestamp - self._breakout_start_time).total_seconds()
        if elapsed < self._CONFIRM_WINDOW_SECONDS:
            return None

        # Evaluate confirmation window
        prices_in_window = [p for _, p in self._confirm_prices]
        if len(prices_in_window) < 2:
            self._breakout_pending_dir = None
            self._confirm_prices = []
            return None

        window_high = max(prices_in_window)
        window_low = min(prices_in_window)
        window_range = window_high - window_low
        first_price = prices_in_window[0]
        last_price = prices_in_window[-1]
        net_change = last_price - first_price

        min_range = self._MES_MIN_WINDOW_RANGE * self._scale
        min_body = self._MES_MIN_BREAK_BODY * self._scale

        # Directional ratio: how much of the range was in the breakout direction
        if window_range < min_range:
            # Range too small — not a real breakout, reset
            log_debug(f"ON breakout failed: window range {window_range:.1f} < {min_range:.1f}")
            self._breakout_pending_dir = None
            self._confirm_prices = []
            return None

        directional_ratio = abs(net_change) / window_range

        # Check direction matches the break
        direction_ok = (self._breakout_pending_dir == "long" and net_change > 0) or (
            self._breakout_pending_dir == "short" and net_change < 0
        )

        body_size = abs(net_change)

        if (
            direction_ok
            and directional_ratio >= self._MIN_DIRECTIONAL_RATIO
            and body_size >= min_body
        ):
            # Confirmed breakout
            direction = self._breakout_pending_dir
            entry_price = price

            # Stop at 50% of ON range from broken edge
            half_depth = self.on_range.depth * 0.5
            if direction == "long":
                stop_price = self.on_range.high - half_depth
            else:
                stop_price = self.on_range.low + half_depth

            self._signal_fired = True

            signal = BreakoutSignal(
                direction=direction,
                entry_price=entry_price,
                stop_price=stop_price,
                on_high=self.on_range.high,
                on_low=self.on_range.low,
                on_depth=self.on_range.depth,
                confirmation_strength=directional_ratio,
                break_body=body_size,
            )

            log_info(
                f"ON BREAKOUT CONFIRMED: {self.ticker} {direction} @ {entry_price:.2f} "
                f"(ON range {self.on_range.low:.2f}-{self.on_range.high:.2f}, "
                f"depth {self.on_range.depth:.1f}, stop {stop_price:.2f}, "
                f"strength {directional_ratio:.2f}, body {body_size:.1f})"
            )

            return signal

        # Failed confirmation — reset and allow retry
        log_debug(
            f"ON breakout not confirmed: dir_ok={direction_ok}, "
            f"ratio={directional_ratio:.2f}, body={body_size:.1f}"
        )
        self._breakout_pending_dir = None
        self._confirm_prices = []
        return None
