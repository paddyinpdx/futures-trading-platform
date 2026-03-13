"""
Tests for the daily loss circuit breaker in AlertQualifierSubscriber.

Uses db fixture (testcontainers) — see test_trade_opening_invariant.py for pattern.

The circuit breaker blocks new trades when combined daily P&L
(realized + unrealized) exceeds a configurable threshold (daily_loss_limit).
The monitoring service handles closing open trades; this subscriber
prevents opening NEW trades on top of existing losses.

These tests exercise REAL P&L calculations against a real PostgreSQL database.
Only true externals are mocked: event bus and alert pair routing.
"""

from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytz
import pytest

from constants.market import PT_TZ
from events.types import TradeAlertStoredEvent
from tests.unit.conftest import (
    insert_alert_and_qualification,
    insert_test_trade,
    make_profile_config_service,
    make_profile_settings,
)


PT = PT_TZ
UTC = pytz.UTC

# Patch paths — true externals only
_BUILD_PAIRS = "subscribers.alert_subscriber._build_usable_alert_pairs"
_EVENT_BUS = "subscribers.alert_subscriber.get_event_bus"


def _make_event(
    alert_id: str,
    source: str = "REV",
    ticker: str = "MES",
    direction: str = "bullish",
    price: float = 6000.0,
    time_context: MagicMock | None = None,
) -> TradeAlertStoredEvent:
    """Create a TradeAlertStoredEvent with a real alert_id from the DB."""
    return TradeAlertStoredEvent(
        alert_id=alert_id,
        ticker=ticker,
        source=source,
        message=f"REV {direction}",
        direction=direction,
        price=price,
        icons="🔄",
        timestamp=datetime.now(UTC),
        backtest_run_id=None,
        time_context=time_context,
    )


def _make_time_context(current_time: datetime) -> MagicMock:
    """Create a minimal time_context mock with a known current_time.

    TimeContext is an external boundary (backtest time provider), so mocking
    is appropriate. We only need current_time for the circuit breaker check.
    After the CB check, the code uses time_context for levels/zones too.
    """
    tc = MagicMock()
    tc.current_time = current_time
    tc.get_levels = MagicMock(return_value={})
    tc.get_active_zones = MagicMock(return_value=[])
    tc.get_market_conditions = MagicMock(return_value=None)
    tc.prices = []
    tc.get_price = MagicMock(return_value=None)
    return tc


class TestDailyLossCircuitBreakerBlocks:
    """Tests where the circuit breaker SHOULD block trades.

    These insert real trades into the DB with known P&L values, then verify
    the subscriber correctly calculates combined P&L and blocks the trade.
    Disqualification records are verified in the database.
    """

    @pytest.mark.asyncio
    @patch(_BUILD_PAIRS)
    @patch(_EVENT_BUS)
    async def test_triggered_when_realized_losses_exceed_limit(self, mock_bus, mock_pairs, db):
        """When realized P&L exceeds the limit, trade is blocked.

        MES multiplier = 5, so pnl_points=-100 → -$500 per contract.
        With daily_loss_limit=400, -$500 > -$400 → CB fires.
        """
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        settings = make_profile_settings(daily_loss_limit=400.0)
        profile_svc = make_profile_config_service(settings)
        mock_pairs.return_value = {("REV", "MES")}
        mock_bus.return_value.publish = AsyncMock()

        # Insert a real trade_alert for the event's alert_id
        alert_id, _ = await insert_alert_and_qualification(db)

        # Insert a closed trade with enough losses to exceed limit
        # MES multiplier=5, pnl_points=-100 → -$500 realized
        await insert_test_trade(
            db,
            status="closed",
            pnl_points=-100.0,
            closed_at=datetime(2026, 2, 10, 9, 0, tzinfo=PT),
        )

        tc = _make_time_context(datetime(2026, 2, 10, 10, 30, tzinfo=PT))
        event = _make_event(alert_id=alert_id, time_context=tc)

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db,
            get_profile_config_service=lambda: profile_svc,
            get_price_provider=lambda: None,
        )

        result = await subscriber.handle(event)

        assert result["action"] == "disqualified"
        assert result["reason"] == "daily_loss_limit_reached"

        # Verify disqualification record was persisted in DB
        row = await db.fetchrow(
            """
            SELECT trade_skip_reason FROM trade_alert_qualifications
            WHERE trade_alert_id = $1 ORDER BY created_at DESC LIMIT 1
            """,
            __import__("uuid").UUID(alert_id),
        )
        assert row is not None
        assert row["trade_skip_reason"] == "daily_loss_limit_reached"

    @pytest.mark.asyncio
    @patch(_BUILD_PAIRS)
    @patch(_EVENT_BUS)
    async def test_triggered_at_exact_limit(self, mock_bus, mock_pairs, db):
        """When combined P&L exactly equals the negative limit, trade is blocked.

        MES multiplier=5, pnl_points=-80 → -$400. daily_loss_limit=400.
        combined_pnl (-$400) <= -daily_loss_limit (-$400) → CB fires.
        """
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        settings = make_profile_settings(daily_loss_limit=400.0)
        profile_svc = make_profile_config_service(settings)
        mock_pairs.return_value = {("REV", "MES")}
        mock_bus.return_value.publish = AsyncMock()

        alert_id, _ = await insert_alert_and_qualification(db)

        # -80 points * 5 multiplier = exactly -$400
        await insert_test_trade(
            db,
            status="closed",
            pnl_points=-80.0,
            closed_at=datetime(2026, 2, 10, 9, 0, tzinfo=PT),
        )

        tc = _make_time_context(datetime(2026, 2, 10, 10, 30, tzinfo=PT))
        event = _make_event(alert_id=alert_id, time_context=tc)

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db,
            get_profile_config_service=lambda: profile_svc,
            get_price_provider=lambda: None,
        )

        result = await subscriber.handle(event)

        assert result["action"] == "disqualified"
        assert result["reason"] == "daily_loss_limit_reached"

    @pytest.mark.asyncio
    @patch(_BUILD_PAIRS)
    @patch(_EVENT_BUS)
    async def test_triggered_with_multiple_losing_trades(self, mock_bus, mock_pairs, db):
        """Combined losses from multiple closed trades exceed the limit.

        Two losing trades: -40pts (-$200) + -50pts (-$250) = -$450 > -$400 limit.
        """
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        settings = make_profile_settings(daily_loss_limit=400.0)
        profile_svc = make_profile_config_service(settings)
        mock_pairs.return_value = {("REV", "MES")}
        mock_bus.return_value.publish = AsyncMock()

        alert_id, _ = await insert_alert_and_qualification(db)

        await insert_test_trade(
            db,
            status="closed",
            pnl_points=-40.0,
            closed_at=datetime(2026, 2, 10, 8, 30, tzinfo=PT),
        )
        await insert_test_trade(
            db,
            status="closed",
            pnl_points=-50.0,
            closed_at=datetime(2026, 2, 10, 9, 0, tzinfo=PT),
        )

        tc = _make_time_context(datetime(2026, 2, 10, 10, 30, tzinfo=PT))
        event = _make_event(alert_id=alert_id, time_context=tc)

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db,
            get_profile_config_service=lambda: profile_svc,
            get_price_provider=lambda: None,
        )

        result = await subscriber.handle(event)

        assert result["action"] == "disqualified"
        assert result["reason"] == "daily_loss_limit_reached"

    @pytest.mark.asyncio
    @patch(_BUILD_PAIRS)
    @patch(_EVENT_BUS)
    async def test_unrealized_loss_pushes_past_limit(self, mock_bus, mock_pairs, db):
        """Unrealized losses on open trades push combined P&L past the limit.

        Realized: -30pts → -$150 (below $400 limit)
        Open long at 6000, current_price=5970 → 30pts unrealized loss → -$150
        Combined: -$150 + -$150 = -$300 (still below)

        But with larger losses:
        Realized: -60pts → -$300
        Open long at 6000, current_price=5970 → -30pts → -$150
        Combined: -$300 + -$150 = -$450 > -$400 → CB fires
        """
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        settings = make_profile_settings(daily_loss_limit=400.0)
        profile_svc = make_profile_config_service(settings)
        mock_pairs.return_value = {("REV", "MES")}
        mock_bus.return_value.publish = AsyncMock()

        alert_id, _ = await insert_alert_and_qualification(db)

        # Closed trade: -60pts * 5 = -$300 realized
        await insert_test_trade(
            db,
            status="closed",
            pnl_points=-60.0,
            closed_at=datetime(2026, 2, 10, 9, 0, tzinfo=PT),
        )

        # Open long at 6000; at current_price=5970, unrealized = -30pts * 5 = -$150
        await insert_test_trade(
            db,
            status="open",
            direction="long",
            entry_price=6000.0,
        )

        tc = _make_time_context(datetime(2026, 2, 10, 10, 30, tzinfo=PT))
        # Alert price = current price for unrealized calculation
        event = _make_event(alert_id=alert_id, price=5970.0, time_context=tc)

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db,
            get_profile_config_service=lambda: profile_svc,
            get_price_provider=lambda: None,
        )

        result = await subscriber.handle(event)

        # -$300 realized + -$150 unrealized = -$450 > -$400 limit
        assert result["action"] == "disqualified"
        assert result["reason"] == "daily_loss_limit_reached"


class TestDailyLossCircuitBreakerPassThrough:
    """Tests where the circuit breaker should NOT block trades.

    These verify the circuit breaker doesn't fire when P&L is within limits.
    After passing the CB check, the code continues to the full qualification
    pipeline — we provide a time_context with empty data so the qualifier
    runs but with no context (all gates disabled = trade action).
    """

    @pytest.mark.asyncio
    @patch(_BUILD_PAIRS)
    @patch(_EVENT_BUS)
    async def test_disabled_when_limit_is_none(self, mock_bus, mock_pairs, db):
        """When daily_loss_limit is None, circuit breaker is skipped entirely."""
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        settings = make_profile_settings(daily_loss_limit=None)
        profile_svc = make_profile_config_service(settings)
        mock_pairs.return_value = {("REV", "MES")}
        mock_bus.return_value.publish = AsyncMock()

        alert_id, _ = await insert_alert_and_qualification(db)

        # Insert a trade with big losses — should be irrelevant since CB is disabled
        await insert_test_trade(
            db,
            status="closed",
            pnl_points=-200.0,
            closed_at=datetime(2026, 2, 10, 9, 0, tzinfo=PT),
        )

        tc = _make_time_context(datetime(2026, 2, 10, 10, 30, tzinfo=PT))
        event = _make_event(alert_id=alert_id, time_context=tc)

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db,
            get_profile_config_service=lambda: profile_svc,
            get_price_provider=lambda: None,
        )

        result = await subscriber.handle(event)

        # CB should NOT have fired — trade proceeds to qualification
        assert "daily_loss_limit_reached" not in result.get("reason", "")

    @pytest.mark.asyncio
    @patch(_BUILD_PAIRS)
    @patch(_EVENT_BUS)
    async def test_not_triggered_when_losses_below_limit(self, mock_bus, mock_pairs, db):
        """When combined P&L is below the limit, circuit breaker does not fire.

        -30pts * 5 = -$150 realized. Limit=$400. -$150 > -$400 → no trigger.
        """
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        settings = make_profile_settings(daily_loss_limit=400.0)
        profile_svc = make_profile_config_service(settings)
        mock_pairs.return_value = {("REV", "MES")}
        mock_bus.return_value.publish = AsyncMock()

        alert_id, _ = await insert_alert_and_qualification(db)

        # Modest loss: -30pts * 5 = -$150 (well below $400 limit)
        await insert_test_trade(
            db,
            status="closed",
            pnl_points=-30.0,
            closed_at=datetime(2026, 2, 10, 9, 0, tzinfo=PT),
        )

        tc = _make_time_context(datetime(2026, 2, 10, 10, 30, tzinfo=PT))
        event = _make_event(alert_id=alert_id, time_context=tc)

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db,
            get_profile_config_service=lambda: profile_svc,
            get_price_provider=lambda: None,
        )

        result = await subscriber.handle(event)

        assert "daily_loss_limit_reached" not in result.get("reason", "")

    @pytest.mark.asyncio
    @patch(_BUILD_PAIRS)
    @patch(_EVENT_BUS)
    async def test_zero_pnl_does_not_trigger(self, mock_bus, mock_pairs, db):
        """When there are no closed trades (zero P&L), circuit breaker does not fire."""
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        settings = make_profile_settings(daily_loss_limit=400.0)
        profile_svc = make_profile_config_service(settings)
        mock_pairs.return_value = {("REV", "MES")}
        mock_bus.return_value.publish = AsyncMock()

        alert_id, _ = await insert_alert_and_qualification(db)
        # No trades inserted — zero P&L

        tc = _make_time_context(datetime(2026, 2, 10, 10, 30, tzinfo=PT))
        event = _make_event(alert_id=alert_id, time_context=tc)

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db,
            get_profile_config_service=lambda: profile_svc,
            get_price_provider=lambda: None,
        )

        result = await subscriber.handle(event)

        assert "daily_loss_limit_reached" not in result.get("reason", "")

    @pytest.mark.asyncio
    @patch(_BUILD_PAIRS)
    @patch(_EVENT_BUS)
    async def test_positive_pnl_does_not_trigger(self, mock_bus, mock_pairs, db):
        """When combined P&L is positive (winning trades), circuit breaker does not fire."""
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        settings = make_profile_settings(daily_loss_limit=400.0)
        profile_svc = make_profile_config_service(settings)
        mock_pairs.return_value = {("REV", "MES")}
        mock_bus.return_value.publish = AsyncMock()

        alert_id, _ = await insert_alert_and_qualification(db)

        # Winning trade: +40pts * 5 = +$200
        await insert_test_trade(
            db,
            status="closed",
            pnl_points=40.0,
            closed_at=datetime(2026, 2, 10, 9, 0, tzinfo=PT),
        )

        tc = _make_time_context(datetime(2026, 2, 10, 10, 30, tzinfo=PT))
        event = _make_event(alert_id=alert_id, time_context=tc)

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db,
            get_profile_config_service=lambda: profile_svc,
            get_price_provider=lambda: None,
        )

        result = await subscriber.handle(event)

        assert "daily_loss_limit_reached" not in result.get("reason", "")

    @pytest.mark.asyncio
    @patch(_BUILD_PAIRS)
    @patch(_EVENT_BUS)
    async def test_carryover_trade_included_in_dll(self, mock_bus, mock_pairs, db):
        """Carryover trades (opened yesterday, closed today) ARE counted in DLL.

        DLL is calendar day-based: any trade closed today counts, regardless of
        when it was opened. A carryover trade with +$200 profit closed today
        offsets today's -$500 loss → combined -$300 < -$400 limit → no trigger.
        """
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        settings = make_profile_settings(daily_loss_limit=400.0)
        profile_svc = make_profile_config_service(settings)
        mock_pairs.return_value = {("REV", "MES")}
        mock_bus.return_value.publish = AsyncMock()

        alert_id, _ = await insert_alert_and_qualification(db)

        # Carryover trade: opened yesterday, closed today with profit
        # +40pts * 5 = +$200
        await insert_test_trade(
            db,
            status="closed",
            pnl_points=40.0,
            opened_at=datetime(2026, 2, 9, 12, 0, tzinfo=PT),
            closed_at=datetime(2026, 2, 10, 7, 30, tzinfo=PT),
        )

        # Today's losing trade: -100pts * 5 = -$500
        await insert_test_trade(
            db,
            status="closed",
            pnl_points=-100.0,
            closed_at=datetime(2026, 2, 10, 9, 0, tzinfo=PT),
        )

        tc = _make_time_context(datetime(2026, 2, 10, 10, 30, tzinfo=PT))
        event = _make_event(alert_id=alert_id, time_context=tc)

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db,
            get_profile_config_service=lambda: profile_svc,
            get_price_provider=lambda: None,
        )

        result = await subscriber.handle(event)

        # +$200 carryover + -$500 today = -$300, below $400 limit → NOT triggered
        assert "daily_loss_limit_reached" not in result.get("reason", "")

    @pytest.mark.asyncio
    @patch(_BUILD_PAIRS)
    @patch(_EVENT_BUS)
    async def test_cross_ticker_losses_counted_in_dll(self, mock_bus, mock_pairs, db):
        """Cross-ticker losses are counted in DLL.

        DLL is cross-ticker: MNQ losses count when evaluating an MES alert.
        MNQ loss -40pts * 2 (MNQ multiplier) = -$80, MES loss -60pts * 5 = -$300.
        Combined: -$380. Below $400 limit → no trigger.

        But if MNQ loss were bigger: -100pts * 2 = -$200 + MES -60pts * 5 = -$300
        → combined -$500 > -$400 → trigger.
        """
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        settings = make_profile_settings(daily_loss_limit=400.0)
        profile_svc = make_profile_config_service(settings)
        mock_pairs.return_value = {("REV", "MES")}
        mock_bus.return_value.publish = AsyncMock()

        alert_id, _ = await insert_alert_and_qualification(db)

        # MNQ loss: -100pts * 2 = -$200
        await insert_test_trade(
            db,
            ticker="MNQ",
            status="closed",
            pnl_points=-100.0,
            closed_at=datetime(2026, 2, 10, 8, 30, tzinfo=PT),
        )

        # MES loss: -60pts * 5 = -$300
        await insert_test_trade(
            db,
            status="closed",
            pnl_points=-60.0,
            closed_at=datetime(2026, 2, 10, 9, 0, tzinfo=PT),
        )

        tc = _make_time_context(datetime(2026, 2, 10, 10, 30, tzinfo=PT))
        event = _make_event(alert_id=alert_id, time_context=tc)

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db,
            get_profile_config_service=lambda: profile_svc,
            get_price_provider=lambda: None,
        )

        result = await subscriber.handle(event)

        # -$200 (MNQ) + -$300 (MES) = -$500 > -$400 limit → triggered
        assert result["action"] == "disqualified"
        assert result["reason"] == "daily_loss_limit_reached"

    @pytest.mark.asyncio
    @patch(_BUILD_PAIRS)
    @patch(_EVENT_BUS)
    async def test_yesterday_losses_not_counted(self, mock_bus, mock_pairs, db):
        """Losses from yesterday should NOT count toward today's circuit breaker.

        Trade closed yesterday (Feb 9) with huge loss. Today (Feb 10) should start fresh.
        """
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        settings = make_profile_settings(daily_loss_limit=400.0)
        profile_svc = make_profile_config_service(settings)
        mock_pairs.return_value = {("REV", "MES")}
        mock_bus.return_value.publish = AsyncMock()

        alert_id, _ = await insert_alert_and_qualification(db)

        # Yesterday's loss — should not count
        await insert_test_trade(
            db,
            status="closed",
            pnl_points=-200.0,
            closed_at=datetime(2026, 2, 9, 12, 0, tzinfo=PT),
            opened_at=datetime(2026, 2, 9, 7, 30, tzinfo=PT),
        )

        tc = _make_time_context(datetime(2026, 2, 10, 10, 30, tzinfo=PT))
        event = _make_event(alert_id=alert_id, time_context=tc)

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db,
            get_profile_config_service=lambda: profile_svc,
            get_price_provider=lambda: None,
        )

        result = await subscriber.handle(event)

        assert "daily_loss_limit_reached" not in result.get("reason", "")
