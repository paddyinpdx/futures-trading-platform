"""
Unit tests for price_subscriber.py event handlers.

Tests:
- TradeMonitoringSubscriber: safe behavior when settings fail to load
- ProfileConfigChangedSubscriber: cache invalidation on config changes
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from events.types import PriceUpdatedEvent, ProfileConfigChangedEvent

if TYPE_CHECKING:
    from context.time import TimeContext


# =============================================================================
# TradeMonitoringSubscriber Tests
# =============================================================================


def _make_price_event(
    ticker: str = "MES",
    price: float = 6000.0,
    time_context: "TimeContext | None" = None,
    backtest_run_id: str | None = None,
) -> PriceUpdatedEvent:
    """Create a PriceUpdatedEvent for testing."""
    return PriceUpdatedEvent(
        ticker=ticker,
        price=price,
        timestamp=datetime(2026, 2, 23, 10, 30, tzinfo=timezone.utc),
        time_context=time_context,
        backtest_run_id=backtest_run_id,
    )


class TestTradeMonitoringSubscriberFailure:
    """Tests for safe behavior when get_management_settings() fails.

    The original bug: if settings lookup threw, a silent except-pass
    fell through to close_at_eod=True default, force-closing trades
    the user explicitly configured to keep open.

    After the fix: failure skips the tick entirely (returns early).
    """

    @pytest.mark.asyncio
    @patch("subscribers.price_subscriber.is_market_hours_for_ticker", return_value=True)
    async def test_skips_tick_when_settings_lookup_fails(self, _mock_market_hours):
        """When get_management_settings() throws, the tick is skipped entirely."""
        from subscribers.price_subscriber import TradeMonitoringSubscriber

        mock_engine = MagicMock()
        mock_pcs = MagicMock()
        mock_pcs.get_management_settings = AsyncMock(side_effect=Exception("DB connection lost"))

        subscriber = TradeMonitoringSubscriber(
            get_trading_engine=lambda: mock_engine,
            get_profile_config_service=lambda: mock_pcs,
        )

        event = _make_price_event()
        await subscriber.handle(event)

        # Trade engine should NOT have been called at all — tick was skipped
        mock_engine.check_pending_trades.assert_not_called()
        mock_engine.check_open_trades.assert_not_called()
        mock_engine.check_live_trades.assert_not_called()

    @pytest.mark.asyncio
    @patch("subscribers.price_subscriber.is_market_hours_for_ticker", return_value=True)
    async def test_does_not_default_to_close_at_eod_on_failure(self, _mock_market_hours):
        """Verify close_at_eod is not defaulted to True when settings fail.

        This is the core bug fix: the old code defaulted close_at_eod=True
        in the except branch, which could force-close trades at EOD even
        when the user had disabled it.
        """
        from subscribers.price_subscriber import TradeMonitoringSubscriber

        mock_engine = MagicMock()
        mock_engine.check_pending_trades = AsyncMock()
        mock_engine.check_open_trades = AsyncMock(return_value=[])
        mock_engine.check_live_trades = AsyncMock(return_value=[])

        mock_pcs = MagicMock()
        mock_pcs.get_management_settings = AsyncMock(side_effect=Exception("DB timeout"))

        subscriber = TradeMonitoringSubscriber(
            get_trading_engine=lambda: mock_engine,
            get_profile_config_service=lambda: mock_pcs,
        )

        event = _make_price_event()
        await subscriber.handle(event)

        # check_open_trades should NOT have been called with close_at_eod=True
        mock_engine.check_open_trades.assert_not_called()

    @pytest.mark.asyncio
    @patch("subscribers.price_subscriber.is_market_hours_for_ticker", return_value=True)
    async def test_respects_close_at_eod_false(self, _mock_market_hours):
        """When close_trades_at_end_of_rth=False, it's passed to check_open_trades."""
        from subscribers.price_subscriber import TradeMonitoringSubscriber

        mock_engine = MagicMock()
        mock_engine.check_pending_trades = AsyncMock()
        mock_engine.check_open_trades = AsyncMock(return_value=[])
        mock_engine.check_live_trades = AsyncMock(return_value=[])

        mock_mgmt = MagicMock()
        mock_mgmt.allow_opening_trades_during_extended_hours = False
        mock_mgmt.close_trades_at_end_of_rth = False
        mock_mgmt.daily_loss_limit = None

        mock_pcs = MagicMock()
        mock_pcs.get_management_settings = AsyncMock(return_value=mock_mgmt)

        subscriber = TradeMonitoringSubscriber(
            get_trading_engine=lambda: mock_engine,
            get_profile_config_service=lambda: mock_pcs,
        )

        event = _make_price_event()
        await subscriber.handle(event)

        # Verify close_trades_at_end_of_rth=False was passed through
        mock_engine.check_open_trades.assert_called_once()
        call_kwargs = mock_engine.check_open_trades.call_args
        assert call_kwargs.kwargs.get("close_trades_at_end_of_rth") is False

    @pytest.mark.asyncio
    async def test_no_profile_config_service_uses_safe_defaults(self):
        """When no ProfileConfigService is available, uses safe defaults."""
        from subscribers.price_subscriber import TradeMonitoringSubscriber

        mock_engine = MagicMock()
        mock_engine.check_pending_trades = AsyncMock()
        mock_engine.check_open_trades = AsyncMock(return_value=[])
        mock_engine.check_live_trades = AsyncMock(return_value=[])

        subscriber = TradeMonitoringSubscriber(
            get_trading_engine=lambda: mock_engine,
            get_profile_config_service=None,
        )

        # In backtest mode (time_context set), market hours check is skipped
        tc = MagicMock()
        event = _make_price_event(time_context=tc)
        await subscriber.handle(event)

        # Should proceed with safe defaults (close_at_eod=False)
        mock_engine.check_open_trades.assert_called_once()
        call_kwargs = mock_engine.check_open_trades.call_args
        assert call_kwargs.kwargs.get("close_trades_at_end_of_rth") is False


# =============================================================================
# ProfileConfigChangedSubscriber Tests
# =============================================================================


class TestProfileConfigChangedSubscriber:
    """Tests for ProfileConfigChangedSubscriber cache invalidation."""

    @pytest.mark.asyncio
    async def test_invalidates_cache_on_settings_update(self):
        """Subscriber should call invalidate_cache() when handling a settings update."""
        from subscribers.price_subscriber import ProfileConfigChangedSubscriber

        mock_pcs = MagicMock()
        mock_pcs.invalidate_cache = MagicMock()
        mock_pcs.get_profile_settings = AsyncMock(return_value=MagicMock())

        subscriber = ProfileConfigChangedSubscriber(
            get_profile_config_service=lambda: mock_pcs,
        )

        event = ProfileConfigChangedEvent(
            profile_name="TEST",
            reason="settings_updated",
            timestamp=datetime.now(timezone.utc),
        )
        await subscriber.handle(event)

        mock_pcs.invalidate_cache.assert_called_once()

    @pytest.mark.asyncio
    async def test_invalidates_cache_on_activation(self):
        """Subscriber should call invalidate_cache() when a profile is activated."""
        from subscribers.price_subscriber import ProfileConfigChangedSubscriber

        mock_pcs = MagicMock()
        mock_pcs.invalidate_cache = MagicMock()
        mock_pcs.get_profile_settings = AsyncMock(return_value=MagicMock())

        subscriber = ProfileConfigChangedSubscriber(
            get_profile_config_service=lambda: mock_pcs,
        )

        event = ProfileConfigChangedEvent(
            profile_name="NEW_PROFILE",
            reason="activated",
            timestamp=datetime.now(timezone.utc),
        )
        await subscriber.handle(event)

        mock_pcs.invalidate_cache.assert_called_once()

    @pytest.mark.asyncio
    async def test_reloads_settings_after_invalidation(self):
        """After invalidating cache, subscriber should reload settings."""
        from subscribers.price_subscriber import ProfileConfigChangedSubscriber

        mock_pcs = MagicMock()
        mock_pcs.invalidate_cache = MagicMock()
        mock_pcs.get_profile_settings = AsyncMock(return_value=MagicMock())

        subscriber = ProfileConfigChangedSubscriber(
            get_profile_config_service=lambda: mock_pcs,
        )

        event = ProfileConfigChangedEvent(
            profile_name="TEST",
            reason="settings_updated",
            timestamp=datetime.now(timezone.utc),
        )
        await subscriber.handle(event)

        # invalidate_cache called BEFORE get_profile_settings
        mock_pcs.invalidate_cache.assert_called_once()
        mock_pcs.get_profile_settings.assert_called_once()

    @pytest.mark.asyncio
    async def test_no_pcs_does_not_crash(self):
        """When no ProfileConfigService available, handler completes without error."""
        from subscribers.price_subscriber import ProfileConfigChangedSubscriber

        subscriber = ProfileConfigChangedSubscriber(
            get_profile_config_service=lambda: None,
        )

        event = ProfileConfigChangedEvent(
            profile_name="TEST",
            reason="activated",
            timestamp=datetime.now(timezone.utc),
        )
        # Should not raise
        await subscriber.handle(event)
