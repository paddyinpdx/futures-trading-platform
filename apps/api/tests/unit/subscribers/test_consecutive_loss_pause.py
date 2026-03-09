"""
Tests for the consecutive loss pause gate in AlertQualifierSubscriber.

Uses db fixture (testcontainers) — see test_daily_loss_circuit_breaker.py for pattern.

The gate blocks new trades when:
1. The first closed trade of the day is FVGREV with pnl <= 0
2. The last N consecutive closed trades all have pnl <= 0

These tests exercise REAL trade queries against a real PostgreSQL database.
Only true externals are mocked: event bus and alert pair routing.
"""

from datetime import datetime
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytz
import pytest

from constants.market import PT_TZ
from events.types import TradeAlertStoredEvent
from schemas.trading_profiles import (
    ConsecutiveLossPauseGateSettings,
    ExitSettings,
    ManagementSettings,
    PositionSettings,
    ProfileSettings,
    QualificationSettings,
    StopLossSettings,
    TradeGatesSettings,
)
from tests.unit.conftest import (
    insert_alert_and_qualification,
    make_profile_config_service,
)

PT = PT_TZ
UTC = pytz.UTC

# Patch paths — true externals only
_BUILD_PAIRS = "subscribers.alert_subscriber._build_usable_alert_pairs"
_EVENT_BUS = "subscribers.alert_subscriber.get_event_bus"


def _make_settings(
    *,
    enabled: bool = True,
    max_consecutive_losses: int = 2,
    pause_on_first_fvgrev_loss: bool = True,
) -> ProfileSettings:
    """Create ProfileSettings with consecutive loss pause gate configured."""
    return ProfileSettings(
        position=PositionSettings(ticker="MES", quantity=1),
        qualification=QualificationSettings(
            gates=TradeGatesSettings(
                consecutive_loss_pause=ConsecutiveLossPauseGateSettings(
                    enabled=enabled,
                    max_consecutive_losses=max_consecutive_losses,
                    pause_on_first_fvgrev_loss=pause_on_first_fvgrev_loss,
                ),
            ),
        ),
        management=ManagementSettings(
            exit_settings=ExitSettings(stop_loss=StopLossSettings(initial=10.0)),
            max_open_contracts_rth=3,
            last_entry_time_during_rth="12:50",
        ),
    )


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
        message=f"{source} {direction}",
        direction=direction,
        price=price,
        icons="🔄",
        timestamp=datetime.now(UTC),
        backtest_run_id=None,
        time_context=time_context,
    )


def _make_time_context(current_time: datetime) -> MagicMock:
    """Create a minimal time_context mock."""
    tc = MagicMock()
    tc.current_time = current_time
    tc.get_levels = MagicMock(return_value={})
    tc.get_active_zones = MagicMock(return_value=[])
    tc.get_market_conditions = MagicMock(return_value=None)
    tc.prices = []
    tc.get_price = MagicMock(return_value=None)
    return tc


async def _insert_trade_with_source(
    db,
    *,
    source: str = "REV",
    ticker: str = "MES",
    direction: str = "long",
    entry_price: float = 6000.0,
    status: str = "closed",
    pnl_points: float = 0.0,
    opened_at: datetime | None = None,
    closed_at: datetime | None = None,
    backtest_run_id=None,
) -> str:
    """Insert a trade linked to a trade_alert so the JOIN returns the source.

    Creates: trade_alert → trade_alert_qualification → trade (with FK link).
    Returns the trade_id as a string.
    """
    alert_id = uuid4()
    qual_id = uuid4()
    trade_id = uuid4()

    if opened_at is None:
        opened_at = datetime(2026, 2, 10, 7, 30, tzinfo=PT)

    # Insert trade_alert — use opened_at as created_at to avoid unique constraint
    # violation when inserting multiple alerts with same ticker/source/direction/price
    await db.execute(
        """
        INSERT INTO trade_alerts (id, ticker, source, direction, price, tv_alert_message, created_at)
        VALUES ($1, $2, $3, $4, $5, $6, $7)
        """,
        alert_id,
        ticker,
        source,
        direction,
        Decimal(str(entry_price)),
        f"{source}|{ticker}|{direction}|{entry_price}",
        opened_at,
    )

    # Insert qualification
    await db.execute(
        """
        INSERT INTO trade_alert_qualifications
            (id, trade_alert_id, qualification_details, backtest_run_id)
        VALUES ($1, $2, '{"action": "trade", "tags": []}'::jsonb, $3)
        """,
        qual_id,
        alert_id,
        backtest_run_id,
    )

    # Insert trade linked to qualification
    await db.execute(
        """
        INSERT INTO trades (
            id, ticker, direction, entry_price, trading_account,
            status, pnl_points, closed_at, opened_at, backtest_run_id,
            exit_settings, quantity, remaining_quantity, initial_quantity,
            trade_alert_qualification_id
        ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15)
        """,
        trade_id,
        ticker,
        direction,
        Decimal(str(entry_price)),
        "Test",
        status,
        Decimal(str(pnl_points)),
        closed_at,
        opened_at,
        backtest_run_id,
        '{"stop_loss": {"initial": 100.0}}',
        1,
        1,
        1,
        qual_id,
    )
    return str(trade_id)


class TestConsecutiveLossPauseBlocks:
    """Tests where the consecutive loss pause gate SHOULD block trades."""

    @pytest.mark.asyncio
    @patch(_BUILD_PAIRS)
    @patch(_EVENT_BUS)
    async def test_first_fvgrev_loss_blocks(self, mock_bus, mock_pairs, db):
        """When first closed trade of the day is FVGREV with pnl <= 0, block."""
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        settings = _make_settings()
        profile_svc = make_profile_config_service(settings)
        mock_pairs.return_value = {("REV", "MES")}
        mock_bus.return_value.publish = AsyncMock()

        alert_id, _ = await insert_alert_and_qualification(db)

        await _insert_trade_with_source(
            db,
            source="FVGREV",
            pnl_points=-5.0,
            opened_at=datetime(2026, 2, 10, 7, 0, tzinfo=PT),
            closed_at=datetime(2026, 2, 10, 7, 30, tzinfo=PT),
        )

        tc = _make_time_context(datetime(2026, 2, 10, 8, 0, tzinfo=PT))
        event = _make_event(alert_id=alert_id, time_context=tc)

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db,
            get_profile_config_service=lambda: profile_svc,
            get_price_provider=lambda: None,
        )

        result = await subscriber.handle(event)

        assert result["action"] == "disqualified"
        assert result["reason"] == "consecutive_loss_pause:first_fvgrev_loss"

    @pytest.mark.asyncio
    @patch(_BUILD_PAIRS)
    @patch(_EVENT_BUS)
    async def test_first_fvgrev_zero_pnl_blocks(self, mock_bus, mock_pairs, db):
        """FVGREV with pnl == 0 (breakeven) is also considered a loss for this gate."""
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        settings = _make_settings()
        profile_svc = make_profile_config_service(settings)
        mock_pairs.return_value = {("REV", "MES")}
        mock_bus.return_value.publish = AsyncMock()

        alert_id, _ = await insert_alert_and_qualification(db)

        await _insert_trade_with_source(
            db,
            source="FVGREV",
            pnl_points=0.0,
            opened_at=datetime(2026, 2, 10, 7, 0, tzinfo=PT),
            closed_at=datetime(2026, 2, 10, 7, 30, tzinfo=PT),
        )

        tc = _make_time_context(datetime(2026, 2, 10, 8, 0, tzinfo=PT))
        event = _make_event(alert_id=alert_id, time_context=tc)

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db,
            get_profile_config_service=lambda: profile_svc,
            get_price_provider=lambda: None,
        )

        result = await subscriber.handle(event)

        assert result["action"] == "disqualified"
        assert result["reason"] == "consecutive_loss_pause:first_fvgrev_loss"

    @pytest.mark.asyncio
    @patch(_BUILD_PAIRS)
    @patch(_EVENT_BUS)
    async def test_two_consecutive_losses_blocks(self, mock_bus, mock_pairs, db):
        """When last 2 closed trades both have pnl <= 0, block."""
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        settings = _make_settings(max_consecutive_losses=2)
        profile_svc = make_profile_config_service(settings)
        mock_pairs.return_value = {("REV", "MES")}
        mock_bus.return_value.publish = AsyncMock()

        alert_id, _ = await insert_alert_and_qualification(db)

        # Two consecutive losses (REV, not FVGREV — so rule 1 doesn't apply)
        await _insert_trade_with_source(
            db,
            source="REV",
            pnl_points=-10.0,
            opened_at=datetime(2026, 2, 10, 7, 0, tzinfo=PT),
            closed_at=datetime(2026, 2, 10, 7, 30, tzinfo=PT),
        )
        await _insert_trade_with_source(
            db,
            source="REV",
            pnl_points=-5.0,
            opened_at=datetime(2026, 2, 10, 8, 0, tzinfo=PT),
            closed_at=datetime(2026, 2, 10, 8, 30, tzinfo=PT),
        )

        tc = _make_time_context(datetime(2026, 2, 10, 9, 0, tzinfo=PT))
        event = _make_event(alert_id=alert_id, time_context=tc)

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db,
            get_profile_config_service=lambda: profile_svc,
            get_price_provider=lambda: None,
        )

        result = await subscriber.handle(event)

        assert result["action"] == "disqualified"
        assert result["reason"] == "consecutive_loss_pause:streak_2"

    @pytest.mark.asyncio
    @patch(_BUILD_PAIRS)
    @patch(_EVENT_BUS)
    async def test_disqualification_persisted_in_db(self, mock_bus, mock_pairs, db):
        """Verify the disqualification record is stored in the database."""
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        settings = _make_settings()
        profile_svc = make_profile_config_service(settings)
        mock_pairs.return_value = {("REV", "MES")}
        mock_bus.return_value.publish = AsyncMock()

        alert_id, _ = await insert_alert_and_qualification(db)

        await _insert_trade_with_source(
            db,
            source="FVGREV",
            pnl_points=-5.0,
            opened_at=datetime(2026, 2, 10, 7, 0, tzinfo=PT),
            closed_at=datetime(2026, 2, 10, 7, 30, tzinfo=PT),
        )

        tc = _make_time_context(datetime(2026, 2, 10, 8, 0, tzinfo=PT))
        event = _make_event(alert_id=alert_id, time_context=tc)

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db,
            get_profile_config_service=lambda: profile_svc,
            get_price_provider=lambda: None,
        )

        await subscriber.handle(event)

        row = await db.fetchrow(
            """
            SELECT trade_skip_reason FROM trade_alert_qualifications
            WHERE trade_alert_id = $1 ORDER BY created_at DESC LIMIT 1
            """,
            __import__("uuid").UUID(alert_id),
        )
        assert row is not None
        assert row["trade_skip_reason"] == "consecutive_loss_pause:first_fvgrev_loss"


class TestConsecutiveLossPausePassThrough:
    """Tests where the gate should NOT block trades."""

    @pytest.mark.asyncio
    @patch(_BUILD_PAIRS)
    @patch(_EVENT_BUS)
    async def test_gate_disabled_passes_through(self, mock_bus, mock_pairs, db):
        """When gate is disabled, trades pass through regardless of losses."""
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        settings = _make_settings(enabled=False)
        profile_svc = make_profile_config_service(settings)
        mock_pairs.return_value = {("REV", "MES")}
        mock_bus.return_value.publish = AsyncMock()

        alert_id, _ = await insert_alert_and_qualification(db)

        # FVGREV loss — would block if enabled
        await _insert_trade_with_source(
            db,
            source="FVGREV",
            pnl_points=-5.0,
            opened_at=datetime(2026, 2, 10, 7, 0, tzinfo=PT),
            closed_at=datetime(2026, 2, 10, 7, 30, tzinfo=PT),
        )

        tc = _make_time_context(datetime(2026, 2, 10, 8, 0, tzinfo=PT))
        event = _make_event(alert_id=alert_id, time_context=tc)

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db,
            get_profile_config_service=lambda: profile_svc,
            get_price_provider=lambda: None,
        )

        result = await subscriber.handle(event)

        assert "consecutive_loss_pause" not in result.get("reason", "")

    @pytest.mark.asyncio
    @patch(_BUILD_PAIRS)
    @patch(_EVENT_BUS)
    async def test_first_fvgrev_win_passes_through(self, mock_bus, mock_pairs, db):
        """When first FVGREV trade wins, rule 1 does not trigger."""
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        settings = _make_settings()
        profile_svc = make_profile_config_service(settings)
        mock_pairs.return_value = {("REV", "MES")}
        mock_bus.return_value.publish = AsyncMock()

        alert_id, _ = await insert_alert_and_qualification(db)

        await _insert_trade_with_source(
            db,
            source="FVGREV",
            pnl_points=10.0,  # Win
            opened_at=datetime(2026, 2, 10, 7, 0, tzinfo=PT),
            closed_at=datetime(2026, 2, 10, 7, 30, tzinfo=PT),
        )

        tc = _make_time_context(datetime(2026, 2, 10, 8, 0, tzinfo=PT))
        event = _make_event(alert_id=alert_id, time_context=tc)

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db,
            get_profile_config_service=lambda: profile_svc,
            get_price_provider=lambda: None,
        )

        result = await subscriber.handle(event)

        assert "consecutive_loss_pause" not in result.get("reason", "")

    @pytest.mark.asyncio
    @patch(_BUILD_PAIRS)
    @patch(_EVENT_BUS)
    async def test_first_rev_loss_does_not_trigger_fvgrev_rule(self, mock_bus, mock_pairs, db):
        """When first trade is REV (not FVGREV) with loss, rule 1 does not trigger."""
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        # Only rule 1 active (set max_consecutive_losses high so rule 2 won't fire)
        settings = _make_settings(max_consecutive_losses=99)
        profile_svc = make_profile_config_service(settings)
        mock_pairs.return_value = {("REV", "MES")}
        mock_bus.return_value.publish = AsyncMock()

        alert_id, _ = await insert_alert_and_qualification(db)

        await _insert_trade_with_source(
            db,
            source="REV",
            pnl_points=-10.0,
            opened_at=datetime(2026, 2, 10, 7, 0, tzinfo=PT),
            closed_at=datetime(2026, 2, 10, 7, 30, tzinfo=PT),
        )

        tc = _make_time_context(datetime(2026, 2, 10, 8, 0, tzinfo=PT))
        event = _make_event(alert_id=alert_id, time_context=tc)

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db,
            get_profile_config_service=lambda: profile_svc,
            get_price_provider=lambda: None,
        )

        result = await subscriber.handle(event)

        assert "consecutive_loss_pause" not in result.get("reason", "")

    @pytest.mark.asyncio
    @patch(_BUILD_PAIRS)
    @patch(_EVENT_BUS)
    async def test_win_then_loss_does_not_trigger_streak(self, mock_bus, mock_pairs, db):
        """Win followed by loss = only 1 consecutive loss, below threshold of 2."""
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        settings = _make_settings(pause_on_first_fvgrev_loss=False, max_consecutive_losses=2)
        profile_svc = make_profile_config_service(settings)
        mock_pairs.return_value = {("REV", "MES")}
        mock_bus.return_value.publish = AsyncMock()

        alert_id, _ = await insert_alert_and_qualification(db)

        await _insert_trade_with_source(
            db,
            source="REV",
            pnl_points=10.0,  # Win
            opened_at=datetime(2026, 2, 10, 7, 0, tzinfo=PT),
            closed_at=datetime(2026, 2, 10, 7, 30, tzinfo=PT),
        )
        await _insert_trade_with_source(
            db,
            source="REV",
            pnl_points=-5.0,  # Loss
            opened_at=datetime(2026, 2, 10, 8, 0, tzinfo=PT),
            closed_at=datetime(2026, 2, 10, 8, 30, tzinfo=PT),
        )

        tc = _make_time_context(datetime(2026, 2, 10, 9, 0, tzinfo=PT))
        event = _make_event(alert_id=alert_id, time_context=tc)

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db,
            get_profile_config_service=lambda: profile_svc,
            get_price_provider=lambda: None,
        )

        result = await subscriber.handle(event)

        assert "consecutive_loss_pause" not in result.get("reason", "")

    @pytest.mark.asyncio
    @patch(_BUILD_PAIRS)
    @patch(_EVENT_BUS)
    async def test_loss_win_loss_not_consecutive(self, mock_bus, mock_pairs, db):
        """Loss-Win-Loss pattern = non-consecutive, should not trigger streak of 2."""
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        settings = _make_settings(pause_on_first_fvgrev_loss=False, max_consecutive_losses=2)
        profile_svc = make_profile_config_service(settings)
        mock_pairs.return_value = {("REV", "MES")}
        mock_bus.return_value.publish = AsyncMock()

        alert_id, _ = await insert_alert_and_qualification(db)

        await _insert_trade_with_source(
            db,
            source="REV",
            pnl_points=-5.0,
            opened_at=datetime(2026, 2, 10, 7, 0, tzinfo=PT),
            closed_at=datetime(2026, 2, 10, 7, 30, tzinfo=PT),
        )
        await _insert_trade_with_source(
            db,
            source="REV",
            pnl_points=10.0,  # Win breaks the streak
            opened_at=datetime(2026, 2, 10, 8, 0, tzinfo=PT),
            closed_at=datetime(2026, 2, 10, 8, 30, tzinfo=PT),
        )
        await _insert_trade_with_source(
            db,
            source="REV",
            pnl_points=-3.0,
            opened_at=datetime(2026, 2, 10, 9, 0, tzinfo=PT),
            closed_at=datetime(2026, 2, 10, 9, 30, tzinfo=PT),
        )

        tc = _make_time_context(datetime(2026, 2, 10, 10, 0, tzinfo=PT))
        event = _make_event(alert_id=alert_id, time_context=tc)

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db,
            get_profile_config_service=lambda: profile_svc,
            get_price_provider=lambda: None,
        )

        result = await subscriber.handle(event)

        assert "consecutive_loss_pause" not in result.get("reason", "")

    @pytest.mark.asyncio
    @patch(_BUILD_PAIRS)
    @patch(_EVENT_BUS)
    async def test_no_closed_trades_passes_through(self, mock_bus, mock_pairs, db):
        """When there are no closed trades, gate does not fire."""
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        settings = _make_settings()
        profile_svc = make_profile_config_service(settings)
        mock_pairs.return_value = {("REV", "MES")}
        mock_bus.return_value.publish = AsyncMock()

        alert_id, _ = await insert_alert_and_qualification(db)
        # No trades inserted

        tc = _make_time_context(datetime(2026, 2, 10, 8, 0, tzinfo=PT))
        event = _make_event(alert_id=alert_id, time_context=tc)

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db,
            get_profile_config_service=lambda: profile_svc,
            get_price_provider=lambda: None,
        )

        result = await subscriber.handle(event)

        assert "consecutive_loss_pause" not in result.get("reason", "")

    @pytest.mark.asyncio
    @patch(_BUILD_PAIRS)
    @patch(_EVENT_BUS)
    async def test_yesterday_losses_not_counted(self, mock_bus, mock_pairs, db):
        """Losses from yesterday should NOT count toward today's gate."""
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        settings = _make_settings(pause_on_first_fvgrev_loss=False, max_consecutive_losses=2)
        profile_svc = make_profile_config_service(settings)
        mock_pairs.return_value = {("REV", "MES")}
        mock_bus.return_value.publish = AsyncMock()

        alert_id, _ = await insert_alert_and_qualification(db)

        # Two losses from yesterday — should not count
        await _insert_trade_with_source(
            db,
            source="REV",
            pnl_points=-10.0,
            opened_at=datetime(2026, 2, 9, 7, 0, tzinfo=PT),
            closed_at=datetime(2026, 2, 9, 7, 30, tzinfo=PT),
        )
        await _insert_trade_with_source(
            db,
            source="REV",
            pnl_points=-5.0,
            opened_at=datetime(2026, 2, 9, 8, 0, tzinfo=PT),
            closed_at=datetime(2026, 2, 9, 8, 30, tzinfo=PT),
        )

        tc = _make_time_context(datetime(2026, 2, 10, 8, 0, tzinfo=PT))
        event = _make_event(alert_id=alert_id, time_context=tc)

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db,
            get_profile_config_service=lambda: profile_svc,
            get_price_provider=lambda: None,
        )

        result = await subscriber.handle(event)

        assert "consecutive_loss_pause" not in result.get("reason", "")
