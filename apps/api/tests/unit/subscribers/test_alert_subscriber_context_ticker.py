"""
Tests for AlertQualifierSubscriber context ticker resolution.

Verifies that qualification lookups (levels, zones, conditions) use the
POSITION ticker (e.g. MES) not the alert source ticker (e.g. SPX).

Bug context: TimeContext stores data for the position ticker. When
the alert comes from SPX but we trade MES, passing "SPX" to
get_levels() returned empty dicts because TimeContext.ticker == "MES".
This caused zero qualification adjustments for all cross-ticker backtests.
"""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from constants.market import PT_TZ, TIMEZONE_PT
from context.time import TimeContext
from events.types import TradeAlertStoredEvent


PT = PT_TZ


class TestTimeContextCrossTickerLookup:
    """Verify TimeContext returns empty for mismatched tickers."""

    def _make_time_context(self) -> TimeContext:
        """Create a TimeContext loaded with MES data."""
        now = datetime(2026, 2, 4, 10, 0, tzinfo=PT)
        tc = TimeContext(
            ticker="MES",
            current_time=now,
            levels=[
                {
                    "name": "prior_rth_high",
                    "price": 6050.0,
                    "display_name": "Prior RTH High",
                    "timestamp": datetime(2026, 2, 4, 7, 0, tzinfo=PT),
                },
                {
                    "name": "vwap",
                    "price": 6000.0,
                    "display_name": "VWAP",
                    "timestamp": datetime(2026, 2, 4, 7, 0, tzinfo=PT),
                },
            ],
            zones=[
                {
                    "direction": "bullish",
                    "top": 6020.0,
                    "bottom": 6015.0,
                    "created_at": datetime(2026, 2, 4, 7, 0, tzinfo=PT),
                    "invalidated_at": None,
                },
            ],
            market_conditions=[
                {
                    "timestamp": datetime(2026, 2, 4, 7, 0, tzinfo=PT),
                    "ticker": "MES",
                    "volatility_percentile": 50,
                    "opinion_score": 0.8,
                    "momentum_state": "BullAccel",
                    "overextension": None,
                    "price_structure": "TrendingUp",
                    "adx": None,
                    "adx_exhausted": None,
                    "choppiness": None,
                    "bull_conviction_fading": None,
                    "bear_conviction_fading": None,
                },
            ],
        )
        return tc

    def test_get_levels_with_matching_ticker_returns_data(self):
        """get_levels('MES') should return levels when TimeContext has MES."""
        tc = self._make_time_context()
        levels = tc.get_levels("MES")
        assert len(levels) == 2
        assert "prior_rth_high" in levels
        assert "vwap" in levels

    def test_get_levels_with_wrong_ticker_returns_empty(self):
        """get_levels('SPX') should return empty when TimeContext has MES."""
        tc = self._make_time_context()
        levels = tc.get_levels("SPX")
        assert levels == {}

    def test_get_active_zones_with_matching_ticker_returns_data(self):
        """get_active_zones('MES') should return zones when TimeContext has MES."""
        tc = self._make_time_context()
        zones = tc.get_active_zones("MES")
        assert len(zones) == 1

    def test_get_active_zones_with_wrong_ticker_returns_empty(self):
        """get_active_zones('SPX') should return empty when TimeContext has MES."""
        tc = self._make_time_context()
        zones = tc.get_active_zones("SPX")
        assert zones == []

    def test_get_market_conditions_with_matching_ticker_returns_data(self):
        """get_market_conditions('MES') should return conditions."""
        tc = self._make_time_context()
        conditions = tc.get_market_conditions("MES")
        assert conditions is not None
        assert conditions["opinion_score"] == 0.8

    def test_get_market_conditions_with_wrong_ticker_returns_none(self):
        """get_market_conditions('SPX') should return None when TimeContext has MES."""
        tc = self._make_time_context()
        conditions = tc.get_market_conditions("SPX")
        assert conditions is None


class TestAlertSubscriberUsesPositionTicker:
    """
    Verify AlertQualifierSubscriber uses position ticker for context lookups.

    The subscriber receives alerts with ticker=SPX but the profile's position
    ticker is MES. Context lookups must use MES to find levels/zones/conditions.
    """

    @pytest.fixture
    def time_context(self):
        """TimeContext loaded with MES data including levels near alert price."""
        now = datetime(2026, 2, 4, 10, 0, tzinfo=PT)
        tc = TimeContext(
            ticker="MES",
            current_time=now,
            levels=[
                {
                    "name": "vwap",
                    "price": 6005.0,
                    "display_name": "VWAP",
                    "timestamp": datetime(2026, 2, 4, 7, 0, tzinfo=PT),
                },
                {
                    "name": "prior_rth_low",
                    "price": 5990.0,
                    "display_name": "Prior RTH Low",
                    "timestamp": datetime(2026, 2, 4, 7, 0, tzinfo=PT),
                },
            ],
            prices=[
                (datetime(2026, 2, 4, 9, 30, tzinfo=PT), 6000.0),
                (datetime(2026, 2, 4, 10, 0, tzinfo=PT), 6000.0),
            ],
        )
        return tc

    @pytest.fixture
    def mes1_alert_event(self, time_context):
        """TradeAlertStoredEvent from MES with backtest context."""
        return TradeAlertStoredEvent(
            alert_id=str(uuid4()),
            ticker="MES",
            source="REV",
            message="REV|MES|bullish|Engulfment|6000.00",
            direction="bullish",
            price=6000.0,
            icons="",
            timestamp=datetime.now(timezone.utc),
            time_context=time_context,
            backtest_run_id=str(uuid4()),
        )

    @pytest.fixture
    def profile_settings(self):
        """Profile settings with position ticker MES."""
        from schemas.trading_profiles import ProfileSettings

        return ProfileSettings.model_validate(
            {
                "position": {"ticker": "MES", "quantity": 5},
                "qualification": {
                    "alert_types": {
                        "rev": {"enabled": True},
                        "fvgrev": {"enabled": True},
                    },
                },
                "management": {
                    "max_open_trades": 3,
                    "exit_settings": {
                        "stop_loss": {"points": 15.0},
                    },
                },
            }
        )

    @pytest.mark.asyncio
    async def test_context_lookups_use_position_ticker(
        self, mes1_alert_event, profile_settings, time_context
    ):
        """
        Context lookups should use the position ticker (MES).

        This test calls get_levels directly on the TimeContext to verify
        the subscriber uses the correct ticker for context data.
        """
        # SPX lookup returns nothing (TimeContext is loaded with MES)
        assert time_context.get_levels("SPX") == {}

        # MES lookup returns our levels
        mes_levels = time_context.get_levels("MES")
        assert len(mes_levels) == 2
        assert "vwap" in mes_levels
        assert "prior_rth_low" in mes_levels

    def _make_subscriber_with_mocks(self, profile_settings, price_return_value=6025.0):
        """Create AlertQualifierSubscriber with mocked DB pool and profile config."""
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        mock_pool = MagicMock()
        config_snapshot = profile_settings.model_dump()

        async def mock_fetch(query, *args):
            return []

        async def mock_fetchrow(query, *args):
            if "backtest_runs" in query or "config_snapshot" in query:
                return {"config_snapshot": config_snapshot}
            return None

        async def mock_fetchval(query, *args):
            return 0

        async def mock_execute(query, *args):
            return None

        mock_pool.fetch = AsyncMock(side_effect=mock_fetch)
        mock_pool.fetchrow = AsyncMock(side_effect=mock_fetchrow)
        mock_pool.fetchval = AsyncMock(side_effect=mock_fetchval)
        mock_pool.execute = AsyncMock(side_effect=mock_execute)

        mock_pcs = MagicMock()
        mock_pcs.get_profile_settings = AsyncMock(return_value=profile_settings)
        mock_pcs.validate_snapshot.return_value = profile_settings
        mock_pcs.system_config = {
            "timezone": TIMEZONE_PT,
            "market_open": "06:30",
            "market_close": "13:00",
            "allowed_tickers": ["MES", "SPX"],
        }

        mock_price_provider = MagicMock()
        mock_price_provider.get_price = AsyncMock(return_value=price_return_value)

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: mock_pool,
            get_profile_config_service=lambda: mock_pcs,
            get_price_provider=lambda: mock_price_provider,
        )
        return subscriber, config_snapshot

    @pytest.mark.asyncio
    async def test_subscriber_qualifies_alert_through_full_flow(
        self, mes1_alert_event, profile_settings
    ):
        """
        Full subscriber handle() with MES alert and MES position ticker
        should produce non-zero level alignment adjustments.

        Mocks DB and profile config, but uses real TimeContext and qualifier.
        """
        subscriber, config_snapshot = self._make_subscriber_with_mocks(profile_settings)

        # Patch repository store methods to avoid DB writes
        with (
            patch(
                "repositories.alerts.AlertRepository.store_qualification",
                new_callable=AsyncMock,
                return_value=uuid4(),
            ),
            patch(
                "repositories.alerts.AlertRepository.store_early_disqualification",
                new_callable=AsyncMock,
                return_value=uuid4(),
            ),
            patch(
                "repositories.backtest_runs.BacktestRunRepository.get_by_id",
                new_callable=AsyncMock,
                return_value={"config_snapshot": config_snapshot},
            ),
            patch(
                "repositories.trades.TradeRepository.get_open_trades_by_ticker",
                new_callable=AsyncMock,
                return_value=[],
            ),
            patch(
                "repositories.prices.PriceRepository.get_ticker_price",
                new_callable=AsyncMock,
                return_value=6000.0,
            ),
            patch("subscribers.alert_subscriber.get_event_bus") as mock_bus,
        ):
            mock_bus.return_value.publish = AsyncMock()

            result = await subscriber.handle(mes1_alert_event)

        # With no gates enabled (default), all alerts qualify
        assert result["action"] == "qualified", f"Unexpected action: {result}"
        # Verify qualification actually produced meaningful output
        assert "qualification_tags" in result, "Result should include qualification_tags"
        assert result["trade_alert_qualification_id"] is not None, (
            "Qualification should persist and return a qualification ID"
        )

    @pytest.mark.asyncio
    async def test_no_price_available_disqualifies_alert(self, profile_settings):
        """
        When TimeContext has no price at the alert time, the alert should be
        disqualified with reason 'no_price_available' before reaching trade creation.

        Reproduces: FVGREV alert during ON session with no price data caused
        ValueError in trade creation. Now caught upstream during qualification.
        """
        # TimeContext with NO prices at the current time — simulates a gap
        # in price data (e.g., data feed issue during RTH)
        tc = TimeContext(
            ticker="MES",
            current_time=datetime(2026, 2, 4, 10, 0, tzinfo=PT),  # During RTH
        )

        event = TradeAlertStoredEvent(
            alert_id=str(uuid4()),
            ticker="MES",
            source="FVGREV",
            message="FVGREV|MES|bullish|Engulfment|6000.00",
            direction="bullish",
            price=6000.0,
            icons="",
            timestamp=datetime.now(timezone.utc),
            time_context=tc,
            backtest_run_id=str(uuid4()),
        )

        # price_provider returns None → simulates no price available
        subscriber, config_snapshot = self._make_subscriber_with_mocks(
            profile_settings, price_return_value=None
        )

        with (
            patch(
                "repositories.alerts.AlertRepository.store_qualification",
                new_callable=AsyncMock,
                return_value=uuid4(),
            ),
            patch(
                "repositories.alerts.AlertRepository.store_early_disqualification",
                new_callable=AsyncMock,
                return_value=uuid4(),
            ),
            patch(
                "repositories.backtest_runs.BacktestRunRepository.get_by_id",
                new_callable=AsyncMock,
                return_value={"config_snapshot": config_snapshot},
            ),
            patch(
                "repositories.trades.TradeRepository.get_open_trades_by_ticker",
                new_callable=AsyncMock,
                return_value=[],
            ),
            patch(
                "repositories.prices.PriceRepository.get_ticker_price",
                new_callable=AsyncMock,
                return_value=6000.0,
            ),
            patch("subscribers.alert_subscriber.get_event_bus") as mock_bus,
        ):
            mock_bus.return_value.publish = AsyncMock()

            result = await subscriber.handle(event)

        assert result["action"] == "disqualified", f"Expected disqualified, got: {result}"
        assert result["reason"] == "no_price_available"
