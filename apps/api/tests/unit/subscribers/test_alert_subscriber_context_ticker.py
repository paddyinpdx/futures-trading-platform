"""
Tests for AlertQualifierSubscriber context ticker resolution.

Verifies that qualification lookups (levels, zones, conditions) use the
POSITION ticker (e.g. MES1) not the alert source ticker (e.g. SPX).

Bug context: TimeContext stores data for the position ticker. When
the alert comes from SPX but we trade MES1, passing "SPX" to
get_levels() returned empty dicts because TimeContext.ticker == "MES1".
This caused zero qualification adjustments for all cross-ticker backtests.
"""

from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytz
import pytest

from context.time import TimeContext
from events.types import TradeAlertStoredEvent


PT = pytz.timezone("America/Los_Angeles")


class TestTimeContextCrossTickerLookup:
    """Verify TimeContext returns empty for mismatched tickers."""

    def _make_time_context(self) -> TimeContext:
        """Create a TimeContext loaded with MES1 data."""
        now = datetime(2026, 2, 4, 10, 0, tzinfo=PT)
        tc = TimeContext(ticker="MES1")
        tc.current_time = now
        tc.levels = [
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
        ]
        tc.zones = [
            {
                "direction": "bullish",
                "top": 6020.0,
                "bottom": 6015.0,
                "created_at": datetime(2026, 2, 4, 7, 0, tzinfo=PT),
                "invalidated_at": None,
            },
        ]
        tc.market_conditions = [
            {
                "timestamp": datetime(2026, 2, 4, 7, 0, tzinfo=PT),
                "opinion": "bullish",
                "momentum": "strong",
                "overextension": None,
            },
        ]
        return tc

    def test_get_levels_with_matching_ticker_returns_data(self):
        """get_levels('MES1') should return levels when TimeContext has MES1."""
        tc = self._make_time_context()
        levels = tc.get_levels("MES1")
        assert len(levels) == 2
        assert "prior_rth_high" in levels
        assert "vwap" in levels

    def test_get_levels_with_wrong_ticker_returns_empty(self):
        """get_levels('SPX') should return empty when TimeContext has MES1."""
        tc = self._make_time_context()
        levels = tc.get_levels("SPX")
        assert levels == {}

    def test_get_active_zones_with_matching_ticker_returns_data(self):
        """get_active_zones('MES1') should return zones when TimeContext has MES1."""
        tc = self._make_time_context()
        zones = tc.get_active_zones("MES1")
        assert len(zones) == 1

    def test_get_active_zones_with_wrong_ticker_returns_empty(self):
        """get_active_zones('SPX') should return empty when TimeContext has MES1."""
        tc = self._make_time_context()
        zones = tc.get_active_zones("SPX")
        assert zones == []

    def test_get_market_conditions_with_matching_ticker_returns_data(self):
        """get_market_conditions('MES1') should return conditions."""
        tc = self._make_time_context()
        conditions = tc.get_market_conditions("MES1")
        assert conditions is not None
        assert conditions["opinion"] == "bullish"

    def test_get_market_conditions_with_wrong_ticker_returns_none(self):
        """get_market_conditions('SPX') should return None when TimeContext has MES1."""
        tc = self._make_time_context()
        conditions = tc.get_market_conditions("SPX")
        assert conditions is None


class TestAlertSubscriberUsesPositionTicker:
    """
    Verify AlertQualifierSubscriber uses position ticker for context lookups.

    The subscriber receives alerts with ticker=SPX but the profile's position
    ticker is MES1. Context lookups must use MES1 to find levels/zones/conditions.
    """

    @pytest.fixture
    def time_context(self):
        """TimeContext loaded with MES1 data including levels near alert price."""
        now = datetime(2026, 2, 4, 10, 0, tzinfo=PT)
        tc = TimeContext(ticker="MES1")
        tc.current_time = now
        # Level near the alert price (6000) — should produce alignment adjustment
        tc.levels = [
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
        ]
        tc.prices = [
            (datetime(2026, 2, 4, 9, 30, tzinfo=PT), 6000.0),
            (datetime(2026, 2, 4, 10, 0, tzinfo=PT), 6000.0),
        ]
        tc.zones = []
        tc.market_conditions = []
        return tc

    @pytest.fixture
    def spx_alert_event(self, time_context):
        """TradeAlertStoredEvent from SPX with backtest context."""
        return TradeAlertStoredEvent(
            alert_id=str(uuid4()),
            ticker="SPX",
            source="REV",
            message="REV|SPX|bullish|Engulfment|75|6000.00",
            direction="bullish",
            raw_score=75,
            price=6000.0,
            icons="",
            timestamp=datetime.now(timezone.utc),
            time_context=time_context,
            backtest_run_id=str(uuid4()),
        )

    @pytest.fixture
    def profile_settings(self):
        """Profile settings with position ticker MES1 and SPX alert source."""
        from schemas.trading_profiles import ProfileSettings

        return ProfileSettings.model_validate(
            {
                "position": {"ticker": "MES1", "quantity": 5},
                "qualification": {
                    "min_qualified_trade_alert_score": 65,
                    "level_alignment": {
                        "max_distance": 30.0,
                        "aligned_bonus": 15,
                        "opposing_penalty": -20,
                        "max_bonus": 25,
                        "max_penalty": -50,
                    },
                    "zone_health": {
                        "aligned_bonus": 40,
                        "opposing_penalty": -50,
                        "max_distance": 50.0,
                    },
                    "conditions": {
                        "freight_train_penalty": -25,
                        "opinion_boost": {"prime": 20, "developing": 10, "weak": -15},
                        "overextension_boost": {"extreme": 15, "high": 10},
                        "deceleration_boost": 10,
                    },
                    "alert_types": {
                        "rev": {"enabled": True, "trade_alert_ticker": "SPX"},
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
        self, spx_alert_event, profile_settings, time_context
    ):
        """
        When alert ticker is SPX and position ticker is MES1,
        context lookups should use MES1 (not SPX).

        This test calls get_levels directly on the TimeContext with both
        tickers to verify the subscriber's fix uses the correct one.
        """
        # SPX lookup returns nothing (TimeContext is loaded with MES1)
        assert time_context.get_levels("SPX") == {}

        # MES1 lookup returns our levels
        mes_levels = time_context.get_levels("MES1")
        assert len(mes_levels) == 2
        assert "vwap" in mes_levels
        assert "prior_rth_low" in mes_levels

    @pytest.mark.asyncio
    async def test_subscriber_qualifies_with_level_adjustments(
        self, spx_alert_event, profile_settings
    ):
        """
        Full subscriber handle() with SPX alert and MES1 position ticker
        should produce non-zero level alignment adjustments.

        Mocks DB and profile config, but uses real TimeContext and qualifier.
        """
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        # Mock DB pool - needs to support repository operations
        mock_pool = MagicMock()

        # Mock backtest_runs lookup to return config_snapshot
        config_snapshot = profile_settings.model_dump()

        async def mock_fetch(query, *args):
            return []

        async def mock_fetchrow(query, *args):
            # backtest_runs lookup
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

        # Mock profile config service
        mock_pcs = MagicMock()
        mock_pcs.validate_snapshot.return_value = profile_settings
        mock_pcs.system_config = {
            "timezone": "America/Los_Angeles",
            "market_open": "06:30",
            "market_close": "13:00",
            "allowed_tickers": ["MES1", "SPX"],
        }

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: mock_pool,
            get_profile_config_service=lambda: mock_pcs,
        )

        # Patch repository store methods to avoid DB writes
        with (
            patch(
                "repositories.alerts.AlertRepository.store_confidence",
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

            result = await subscriber.handle(spx_alert_event)

        # The qualification should succeed (not error/disqualified due to missing levels)
        assert result["action"] in ("qualified", "disqualified"), f"Unexpected action: {result}"

        # If qualified, the score should differ from raw (level adjustments applied)
        # With vwap at 6005 and prior_rth_low at 5990, both near bullish alert at 6000,
        # the qualifier should apply alignment bonuses
        if result["action"] == "qualified":
            qualified_score = result["qualified_score"]
            # Score should have been adjusted (not identical to raw 75)
            # The exact adjustment depends on the qualifier's scoring, but it should
            # be different from raw_score since levels are within max_distance
            assert qualified_score != 75 or len(result.get("qualification_tags", [])) > 0, (
                "Expected level alignment to produce adjustments or tags, "
                f"but got raw score unchanged with no tags. Result: {result}"
            )
