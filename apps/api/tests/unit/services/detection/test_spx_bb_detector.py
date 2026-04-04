"""Unit tests for the SPX 0DTE BB %B detector."""

from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from services.detection.spx_bb_detector import (
    BEARISH_ABOVE_OPEN_POINTS,
    EARLIEST_ET_HOUR,
    MAX_SIGNALS_PER_DIRECTION,
    MIN_OVEREXTENSION,
    MIN_PENETRATION,
    SOURCE,
    SPXBBDetector,
)


def _make_detector() -> tuple[SPXBBDetector, MagicMock]:
    db_pool = AsyncMock()
    get_db_pool = MagicMock(return_value=db_pool)
    detector = SPXBBDetector(get_db_pool=get_db_pool)
    return detector, db_pool


def _make_event(
    ticker: str = "SPX",
    price: float = 6500.0,
    ts: datetime | None = None,
) -> MagicMock:
    if ts is None:
        ts = datetime(2026, 3, 15, 15, 0, 0, tzinfo=timezone.utc)
    event = MagicMock()
    event.ticker = ticker
    event.price = price
    event.timestamp = ts
    return event


class TestSPXBBDetectorFilters:
    """Test that the detector filters correctly."""

    @pytest.mark.asyncio
    async def test_ignores_non_spx_tickers(self):
        """Only SPX events should be processed."""
        detector, _ = _make_detector()
        event = _make_event(ticker="MNQ", price=25000.0)
        await detector.handle(event)
        assert detector._last_5m_boundary is None

    @pytest.mark.asyncio
    async def test_processes_spx_events(self):
        """SPX events should update detector state."""
        detector, _ = _make_detector()
        event = _make_event(ticker="SPX", price=6500.0)
        await detector.handle(event)
        assert detector._last_5m_boundary is not None

    @pytest.mark.asyncio
    async def test_rth_open_capture(self):
        """First tick at/after 9:30 ET captures RTH open price."""
        detector, _ = _make_detector()
        # 9:30 ET = 14:30 UTC
        event = _make_event(
            price=6500.0,
            ts=datetime(2026, 3, 15, 14, 30, 0, tzinfo=timezone.utc),
        )
        await detector.handle(event)
        assert detector._rth_open_price == 6500.0
        assert detector._rth_open_captured is True

    @pytest.mark.asyncio
    async def test_rth_open_capture_after_10am(self):
        """RTH open should still capture at 10:00 ET (minute=0)."""
        detector, _ = _make_detector()
        # 10:00 ET = 14:00 UTC (EDT)
        event = _make_event(
            price=6500.0,
            ts=datetime(2026, 3, 15, 14, 0, 0, tzinfo=timezone.utc),
        )
        await detector.handle(event)
        assert detector._rth_open_price == 6500.0
        assert detector._rth_open_captured is True

    @pytest.mark.asyncio
    async def test_rth_open_not_captured_before_930(self):
        """Ticks before 9:30 ET should not capture RTH open."""
        detector, _ = _make_detector()
        # 9:00 EDT = 13:00 UTC (March is EDT)
        event = _make_event(
            price=6500.0,
            ts=datetime(2026, 3, 15, 13, 0, 0, tzinfo=timezone.utc),
        )
        await detector.handle(event)
        assert detector._rth_open_captured is False


class TestSPXBBDetectorCrossover:
    """Test crossover detection and signal filtering."""

    def _warm_up_detector(self, detector: SPXBBDetector, base_price: float = 6500.0):
        """Pre-populate 20 candles for BB warmup."""
        from collections import deque

        closes: deque[float] = deque(maxlen=25)
        for i in range(20):
            closes.append(base_price + (i % 3) * 2)
        detector._candle_closes = closes

    @pytest.mark.asyncio
    async def test_earliest_et_filter(self):
        """Signals before EARLIEST_ET_HOUR should be suppressed."""
        detector, _ = _make_detector()
        self._warm_up_detector(detector)
        detector._rth_open_price = 6500.0
        detector._rth_open_captured = True

        # 9:00 ET = 13:00 UTC (EDT, March is after DST)
        with patch.object(detector, "_store_alert", new_callable=AsyncMock) as mock_store:
            await detector._check_crossover(
                price=6500.0,
                candle_ts=datetime(2026, 3, 15, 13, 0, 0, tzinfo=timezone.utc),
                prev_pctb=-0.10,
                curr_pctb=0.15,
            )
            mock_store.assert_not_called()

    @pytest.mark.asyncio
    async def test_signal_fires_after_earliest_et(self):
        """Valid crossover at/after 10:00 ET should fire."""
        detector, _ = _make_detector()
        detector._rth_open_price = 6500.0
        detector._rth_open_captured = True

        # 10:00 ET = 15:00 UTC
        with patch.object(detector, "_store_alert", new_callable=AsyncMock) as mock_store:
            await detector._check_crossover(
                price=6500.0,
                candle_ts=datetime(2026, 3, 15, 15, 0, 0, tzinfo=timezone.utc),
                prev_pctb=-0.10,
                curr_pctb=0.15,
            )
            mock_store.assert_called_once()
            call_kwargs = mock_store.call_args[1]
            assert call_kwargs["direction"] == "bullish"

    @pytest.mark.asyncio
    async def test_bearish_crossover_detection(self):
        """Bearish crossover: prev above 1+overext, curr below 1-pen."""
        detector, _ = _make_detector()
        detector._rth_open_price = 6500.0
        detector._rth_open_captured = True

        with patch.object(detector, "_store_alert", new_callable=AsyncMock) as mock_store:
            await detector._check_crossover(
                price=6500.0,
                candle_ts=datetime(2026, 3, 15, 15, 0, 0, tzinfo=timezone.utc),
                prev_pctb=1.10,
                curr_pctb=0.85,
            )
            mock_store.assert_called_once()
            call_kwargs = mock_store.call_args[1]
            assert call_kwargs["direction"] == "bearish"
            assert call_kwargs["option_type"] == "P"

    @pytest.mark.asyncio
    async def test_daily_cap_enforced(self):
        """Max signals per direction per day should be enforced."""
        detector, _ = _make_detector()
        detector._rth_open_price = 6500.0
        detector._rth_open_captured = True
        detector._daily_signal_counts["bullish"] = MAX_SIGNALS_PER_DIRECTION

        with patch.object(detector, "_store_alert", new_callable=AsyncMock) as mock_store:
            await detector._check_crossover(
                price=6500.0,
                candle_ts=datetime(2026, 3, 15, 15, 0, 0, tzinfo=timezone.utc),
                prev_pctb=-0.10,
                curr_pctb=0.15,
            )
            mock_store.assert_not_called()

    @pytest.mark.asyncio
    async def test_bearish_above_open_filter(self):
        """Bearish signals suppressed when price > open + threshold."""
        detector, _ = _make_detector()
        detector._rth_open_price = 6400.0
        detector._rth_open_captured = True

        with patch.object(detector, "_store_alert", new_callable=AsyncMock) as mock_store:
            # Price 6500 > open 6400 + 75 = 6475
            await detector._check_crossover(
                price=6500.0,
                candle_ts=datetime(2026, 3, 15, 15, 0, 0, tzinfo=timezone.utc),
                prev_pctb=1.10,
                curr_pctb=0.85,
            )
            mock_store.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_crossover_when_thresholds_not_met(self):
        """No signal when overextension or penetration thresholds not met."""
        detector, _ = _make_detector()
        detector._rth_open_price = 6500.0
        detector._rth_open_captured = True

        with patch.object(detector, "_store_alert", new_callable=AsyncMock) as mock_store:
            # prev not overextended enough
            await detector._check_crossover(
                price=6500.0,
                candle_ts=datetime(2026, 3, 15, 15, 0, 0, tzinfo=timezone.utc),
                prev_pctb=-0.05,
                curr_pctb=0.10,
            )
            mock_store.assert_not_called()


class TestSPXBBDetectorDailyReset:
    """Test daily state reset."""

    @pytest.mark.asyncio
    async def test_new_day_clears_state(self):
        """New trading day should reset all state."""
        detector, _ = _make_detector()
        detector._daily_signal_counts["bullish"] = 2
        detector._rth_open_price = 6500.0
        detector._rth_open_captured = True
        detector._prev_pctb = 0.5

        # Trigger new day via handle (use pre-RTH time so open isn't recaptured)
        # 8:00 EDT = 12:00 UTC
        event = _make_event(
            price=6500.0,
            ts=datetime(2026, 3, 16, 12, 0, 0, tzinfo=timezone.utc),
        )
        await detector.handle(event)

        assert len(detector._daily_signal_counts) == 0
        assert detector._rth_open_captured is False
        assert detector._prev_pctb is None


class TestSPXBBDetectorConstants:
    """Verify configuration constants match the validated backtest config."""

    def test_source(self):
        assert SOURCE == "BBREV_SPX"

    def test_overextension(self):
        assert MIN_OVEREXTENSION == 0.07

    def test_penetration(self):
        assert MIN_PENETRATION == 0.08

    def test_daily_cap(self):
        assert MAX_SIGNALS_PER_DIRECTION == 2

    def test_earliest_hour(self):
        assert EARLIEST_ET_HOUR == 10

    def test_bearish_above_open(self):
        assert BEARISH_ABOVE_OPEN_POINTS == 75.0
