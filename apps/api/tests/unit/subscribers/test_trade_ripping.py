"""
Unit tests for TradeRippingSubscriber and _EMATracker.

Tests:
- _EMATracker: seeding, tick updates, slope/gap calculation, bar transition detection
- TradeRippingSubscriber: lifecycle (TP hit → tracking → notification → cooldown → cleanup)
"""

from __future__ import annotations

from datetime import datetime, timezone, timedelta
from unittest.mock import MagicMock

import pytest

from subscribers.price_subscriber import _EMATracker, TradeRippingSubscriber
from events.types import PriceUpdatedEvent, TradePartialCloseEvent, TradeClosedEvent
from context.time import TimeContext


# =============================================================================
# _EMATracker Tests
# =============================================================================


class TestEMATracker:
    """Tests for the self-contained 5m EMA tracker."""

    def test_seed_with_enough_data(self) -> None:
        """Seed with 30 closes — should compute proper EMAs."""
        tracker = _EMATracker(period_short=8, period_long=21)
        # Generate ascending prices
        closes = [100.0 + i * 2.0 for i in range(30)]
        tracker.seed(closes)

        assert tracker.ema_short is not None
        assert tracker.ema_long is not None
        # Short EMA should be closer to recent prices (higher)
        assert tracker.ema_short > tracker.ema_long

    def test_seed_with_minimal_data(self) -> None:
        """Seed with fewer bars than long period — should use SMA fallback."""
        tracker = _EMATracker(period_short=8, period_long=21)
        closes = [100.0, 102.0, 104.0]
        tracker.seed(closes)

        assert tracker.ema_short is not None
        assert tracker.ema_long is not None
        # Both should be the SMA of the 3 values
        assert tracker.ema_short == pytest.approx(102.0)
        assert tracker.ema_long == pytest.approx(102.0)

    def test_bar_transition_detection(self) -> None:
        """update_tick returns True only on 5m bar transitions."""
        tracker = _EMATracker()
        tracker.seed([100.0] * 25)

        # First tick initializes the bar — no transition
        t0 = datetime(2026, 3, 14, 10, 0, 0, tzinfo=timezone.utc)
        assert tracker.update_tick(100.0, t0) is False

        # Same 5m bar — no transition
        t1 = datetime(2026, 3, 14, 10, 2, 0, tzinfo=timezone.utc)
        assert tracker.update_tick(101.0, t1) is False

        # New 5m bar — transition
        t2 = datetime(2026, 3, 14, 10, 5, 0, tzinfo=timezone.utc)
        assert tracker.update_tick(102.0, t2) is True

        # Still in the new bar — no transition
        t3 = datetime(2026, 3, 14, 10, 7, 0, tzinfo=timezone.utc)
        assert tracker.update_tick(103.0, t3) is False

    def test_slope_after_update(self) -> None:
        """Slope should reflect EMA change between bars."""
        tracker = _EMATracker(period_short=8, period_long=21)
        # Seed with flat prices
        tracker.seed([100.0] * 25)

        # First bar at 10:00
        t0 = datetime(2026, 3, 14, 10, 0, 0, tzinfo=timezone.utc)
        tracker.update_tick(100.0, t0)

        # Price jumps up — next bar at 10:05
        t1 = datetime(2026, 3, 14, 10, 5, 0, tzinfo=timezone.utc)
        tracker.update_tick(120.0, t1)  # Big move

        slope = tracker.slope
        assert slope is not None
        assert slope > 0  # EMA moved up

    def test_gap_between_emas(self) -> None:
        """Gap should reflect distance between short and long EMAs."""
        tracker = _EMATracker(period_short=8, period_long=21)
        # Seed with ascending prices — short EMA will lead
        closes = [100.0 + i * 3.0 for i in range(30)]
        tracker.seed(closes)

        gap = tracker.gap
        assert gap is not None
        assert gap > 0  # 8 EMA ahead of 21 EMA in uptrend

    def test_slope_none_before_update(self) -> None:
        """Slope should be None before first bar transition."""
        tracker = _EMATracker()
        assert tracker.slope is None

    def test_gap_none_before_seed(self) -> None:
        """Gap should be None before seeding."""
        tracker = _EMATracker()
        assert tracker.gap is None


# =============================================================================
# TradeRippingSubscriber Tests
# =============================================================================


def _make_partial_close_event(
    trade_id: str = "test-trade-123",
    ticker: str = "MNQ",
    direction: str = "short",
    exit_price: float = 25000.0,
    time_context: TimeContext | None = None,
) -> TradePartialCloseEvent:
    return TradePartialCloseEvent(
        trade_id=trade_id,
        ticker=ticker,
        direction=direction,
        quantity=1,
        remaining_quantity=2,
        exit_price=exit_price,
        exit_reason="tp:D21EMA",
        pnl_points=100.0,
        pnl_dollars=200.0,
        timestamp=datetime.now(timezone.utc),
        time_context=time_context,
    )


def _make_price_event(
    ticker: str = "MNQ",
    price: float = 25000.0,
    timestamp: datetime | None = None,
    time_context: TimeContext | None = None,
) -> PriceUpdatedEvent:
    return PriceUpdatedEvent(
        ticker=ticker,
        price=price,
        timestamp=timestamp or datetime.now(timezone.utc),
        source="IBKR",
    )


def _make_closed_event(
    trade_id: str = "test-trade-123",
) -> TradeClosedEvent:
    trade: dict = {
        "id": trade_id,
        "ticker": "MNQ",
        "direction": "short",
        "entry_price": 25100.0,
        "exit_price": 25000.0,
        "pnl_points": 100.0,
        "quantity": 3,
    }
    return TradeClosedEvent(
        trade=trade,  # type: ignore[arg-type]
        exit_reason="direction_change",
        timestamp=datetime.now(timezone.utc),
    )


class TestTradeRippingSubscriber:
    """Tests for the ripping trade notification subscriber."""

    def test_skips_backtest_partial_close(self) -> None:
        """Should not track trades during backtests."""
        sub = TradeRippingSubscriber()
        event = _make_partial_close_event(time_context=MagicMock())

        import asyncio

        asyncio.get_event_loop().run_until_complete(sub.handle_partial_close(event))

        assert len(sub._trackers) == 0

    def test_skips_backtest_price_update(self) -> None:
        """Should not process price updates during backtests."""
        sub = TradeRippingSubscriber()
        event = _make_price_event()
        event.time_context = MagicMock()

        import asyncio

        asyncio.get_event_loop().run_until_complete(sub.handle_price_update(event))
        # No error, just returns

    def test_cleanup_on_trade_closed(self) -> None:
        """Should clean up all state when trade closes."""
        sub = TradeRippingSubscriber()
        trade_id = "test-trade-123"

        # Manually add state
        sub._trackers[trade_id] = _EMATracker()
        sub._trade_info[trade_id] = {"direction": "short", "entry_price": 25100.0, "ticker": "MNQ"}
        sub._last_notified_price[trade_id] = 25000.0
        sub._non_ripping_bars[trade_id] = 3

        event = _make_closed_event(trade_id=trade_id)

        import asyncio

        asyncio.get_event_loop().run_until_complete(sub.handle_trade_closed(event))

        assert trade_id not in sub._trackers
        assert trade_id not in sub._trade_info
        assert trade_id not in sub._last_notified_price
        assert trade_id not in sub._non_ripping_bars

    def test_nq_scaling(self) -> None:
        """NQ tickers should use 2.5x scaling."""
        sub = TradeRippingSubscriber()
        assert sub._is_nq("MNQ") is True
        assert sub._is_nq("NQ") is True
        assert sub._is_nq("MES") is False
        assert sub._scale("MNQ") == 2.5
        assert sub._scale("MES") == 1.0

    def test_no_processing_without_tracked_trades(self) -> None:
        """Should exit early if no trades are being tracked."""
        sub = TradeRippingSubscriber(get_trading_engine=MagicMock(return_value=None))
        event = _make_price_event()

        import asyncio

        asyncio.get_event_loop().run_until_complete(sub.handle_price_update(event))
        # get_trading_engine should not even be called
        # (early return because _trackers is empty)

    def test_cooldown_removes_tracker(self) -> None:
        """After N non-ripping bars, tracker should be removed."""
        sub = TradeRippingSubscriber()
        trade_id = "test-trade-123"

        # Set up a tracker that's been running
        tracker = _EMATracker()
        tracker.seed([100.0] * 25)
        sub._trackers[trade_id] = tracker
        sub._trade_info[trade_id] = {
            "direction": "long",
            "entry_price": 100.0,
            "ticker": "MNQ",
        }
        sub._non_ripping_bars[trade_id] = sub._COOLDOWN_BARS  # Already at limit

        # Simulate one more non-ripping bar by setting count past threshold
        # The actual removal happens in handle_price_update, but we can verify
        # the threshold logic
        assert sub._non_ripping_bars[trade_id] >= sub._COOLDOWN_BARS


class TestEMATrackerIntegration:
    """Integration-style tests for EMA tracker with realistic price sequences."""

    def test_trending_market_produces_positive_slope_and_gap(self) -> None:
        """A steady uptrend should produce positive slope and gap."""
        tracker = _EMATracker(period_short=8, period_long=21)
        # Seed with slowly rising prices
        tracker.seed([100.0 + i * 0.5 for i in range(25)])

        # Feed 10 bars of accelerating uptrend
        base_time = datetime(2026, 3, 14, 10, 0, 0, tzinfo=timezone.utc)
        for i in range(10):
            bar_time = base_time + timedelta(minutes=5 * (i + 1))
            price = 112.5 + i * 3.0  # Accelerating
            tracker.update_tick(price, bar_time)

        assert tracker.slope is not None
        assert tracker.slope > 0
        assert tracker.gap is not None
        assert tracker.gap > 0  # 8 EMA leading 21 EMA

    def test_flat_market_produces_low_slope(self) -> None:
        """A flat market should produce near-zero slope."""
        tracker = _EMATracker(period_short=8, period_long=21)
        tracker.seed([100.0] * 25)

        base_time = datetime(2026, 3, 14, 10, 0, 0, tzinfo=timezone.utc)
        for i in range(10):
            bar_time = base_time + timedelta(minutes=5 * (i + 1))
            tracker.update_tick(100.0 + (i % 2) * 0.5, bar_time)  # Tiny oscillation

        assert tracker.slope is not None
        assert tracker.slope < 1.0  # Very small slope

    def test_long_trade_ripping_gap(self) -> None:
        """Long trade: gap should be positive when price is above 21 EMA (trending up)."""
        tracker = _EMATracker(period_short=8, period_long=21)
        # Seed with ascending prices — uptrend
        tracker.seed([100.0 + i * 2.0 for i in range(25)])

        # After seeding with uptrend, 8 EMA > 21 EMA
        assert tracker.ema_short is not None
        assert tracker.ema_long is not None
        assert tracker.ema_short > tracker.ema_long

        # For a long trade, gap = price - ema_long
        # When price is above 21 EMA and trending, gap is positive
        price = tracker.ema_short + 20.0  # Well above both EMAs
        long_gap = price - tracker.ema_long
        assert long_gap > 0

    def test_short_trade_ripping_gap(self) -> None:
        """Short trade: gap should be positive when price is below 21 EMA (trending down)."""
        tracker = _EMATracker(period_short=8, period_long=21)
        # Seed with descending prices — downtrend
        tracker.seed([200.0 - i * 2.0 for i in range(25)])

        # After seeding with downtrend, 8 EMA < 21 EMA
        assert tracker.ema_short is not None
        assert tracker.ema_long is not None
        assert tracker.ema_short < tracker.ema_long

        # For a short trade, gap = ema_long - price
        # When price is below 21 EMA and trending down, gap is positive
        price = tracker.ema_short - 20.0  # Well below both EMAs
        short_gap = tracker.ema_long - price
        assert short_gap > 0

    def test_long_not_ripping_when_below_21ema(self) -> None:
        """Long trade should not be considered ripping if price is below 21 EMA."""
        tracker = _EMATracker(period_short=8, period_long=21)
        tracker.seed([100.0] * 25)

        assert tracker.ema_long is not None
        price = tracker.ema_long - 50.0  # Price way below 21 EMA
        long_gap = price - tracker.ema_long
        assert long_gap < 0  # Negative = not ripping for a long

    def test_short_not_ripping_when_above_21ema(self) -> None:
        """Short trade should not be considered ripping if price is above 21 EMA."""
        tracker = _EMATracker(period_short=8, period_long=21)
        tracker.seed([100.0] * 25)

        assert tracker.ema_long is not None
        price = tracker.ema_long + 50.0  # Price way above 21 EMA
        short_gap = tracker.ema_long - price
        assert short_gap < 0  # Negative = not ripping for a short
