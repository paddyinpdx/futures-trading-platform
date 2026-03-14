"""Unit tests for ON Compression Subscriber (notification-only)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from subscribers.on_compression_subscriber import OnCompressionSubscriber


@dataclass
class FakePriceEvent:
    ticker: str
    price: float
    timestamp: datetime
    source: Optional[str] = None
    time_context: Optional[object] = None
    backtest_run_id: Optional[str] = None


def _make_subscriber() -> tuple[OnCompressionSubscriber, MagicMock]:
    db_pool = MagicMock()
    get_db_pool = MagicMock(return_value=db_pool)
    sub = OnCompressionSubscriber(get_db_pool=get_db_pool)
    return sub, db_pool


class TestOnCompressionSubscriberInit:
    def test_initial_state(self) -> None:
        sub, _ = _make_subscriber()
        assert sub._current_date is None
        assert sub._computed_tickers == set()
        assert sub._pre_open_announced is False


class TestBacktestSkip:
    def test_registered_with_skip_during_backtest(self) -> None:
        """Subscriber is registered with skip_during_backtest=True in price_subscriber.py.

        No in-handler backtest check needed — the event bus filters it out.
        """
        # This is a structural assertion, not a runtime test.
        # The actual skip_during_backtest=True is verified by reading
        # the registration in price_subscriber.py register_subscribers().
        pass


class TestDayReset:
    @pytest.mark.asyncio
    async def test_new_day_resets_detectors(self) -> None:
        """When the trading date changes, detectors should be cleared."""
        sub, db_pool = _make_subscriber()

        with patch("subscribers.on_compression_subscriber.OnCompressionDetector") as MockDetector:
            mock_instance = MagicMock()
            mock_instance.compute_on_range = AsyncMock(return_value=None)
            MockDetector.return_value = mock_instance

            event1 = FakePriceEvent(
                ticker="MNQ",
                price=25000.0,
                timestamp=datetime(2026, 3, 14, 14, 30, 0, tzinfo=timezone.utc),
            )
            await sub.handle(event1)
            assert sub._current_date == datetime(2026, 3, 14).date()

            event2 = FakePriceEvent(
                ticker="MNQ",
                price=25100.0,
                timestamp=datetime(2026, 3, 15, 14, 30, 0, tzinfo=timezone.utc),
            )
            await sub.handle(event2)
            assert sub._current_date == datetime(2026, 3, 15).date()
            assert MockDetector.call_count == 2

    @pytest.mark.asyncio
    async def test_only_computes_once_per_ticker_per_day(self) -> None:
        """Second tick for same ticker should not recompute ON range."""
        sub, db_pool = _make_subscriber()

        with patch("subscribers.on_compression_subscriber.OnCompressionDetector") as MockDetector:
            mock_instance = MagicMock()
            mock_instance.compute_on_range = AsyncMock(return_value=None)
            MockDetector.return_value = mock_instance

            event = FakePriceEvent(
                ticker="MNQ",
                price=25000.0,
                timestamp=datetime(2026, 3, 14, 14, 30, 0, tzinfo=timezone.utc),
            )
            await sub.handle(event)
            await sub.handle(event)

            # Only created one detector
            assert MockDetector.call_count == 1


class TestPreOpenAnnouncement:
    @pytest.mark.asyncio
    async def test_tight_on_announces_tts_and_push(self) -> None:
        """Tight ON classification should trigger TTS + push."""
        sub, db_pool = _make_subscriber()

        from services.detection.on_compression import OnRange

        mock_range = OnRange(
            high=25200.0,
            low=25010.0,
            depth=190.0,
            bar_count=100,
            classification="tight",
            threshold_tight=210.0,
        )

        with (
            patch("subscribers.on_compression_subscriber.OnCompressionDetector") as MockDetector,
            patch("subscribers.on_compression_subscriber.announce") as mock_announce,
            patch("subscribers.on_compression_subscriber.send_push") as mock_push,
        ):
            mock_instance = MagicMock()
            mock_instance.compute_on_range = AsyncMock(return_value=mock_range)
            MockDetector.return_value = mock_instance

            mock_push.return_value = None

            event = FakePriceEvent(
                ticker="MNQ",
                price=25030.0,
                timestamp=datetime(2026, 3, 14, 14, 30, 0, tzinfo=timezone.utc),
            )
            await sub.handle(event)

            mock_announce.assert_called_once()
            assert "tight" in mock_announce.call_args[0][0].lower()
            mock_push.assert_called_once()

    @pytest.mark.asyncio
    async def test_normal_on_does_not_announce(self) -> None:
        """Normal ON classification should not trigger announcements."""
        sub, db_pool = _make_subscriber()

        from services.detection.on_compression import OnRange

        mock_range = OnRange(
            high=25300.0,
            low=25010.0,
            depth=290.0,
            bar_count=100,
            classification="normal",
            threshold_tight=210.0,
        )

        with (
            patch("subscribers.on_compression_subscriber.OnCompressionDetector") as MockDetector,
            patch("subscribers.on_compression_subscriber.announce") as mock_announce,
            patch("subscribers.on_compression_subscriber.send_push") as mock_push,
        ):
            mock_instance = MagicMock()
            mock_instance.compute_on_range = AsyncMock(return_value=mock_range)
            MockDetector.return_value = mock_instance

            event = FakePriceEvent(
                ticker="MNQ",
                price=25050.0,
                timestamp=datetime(2026, 3, 14, 14, 30, 0, tzinfo=timezone.utc),
            )
            await sub.handle(event)

            mock_announce.assert_not_called()
            mock_push.assert_not_called()
