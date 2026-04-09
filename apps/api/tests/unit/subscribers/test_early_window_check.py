"""
Tests for the early allowed-window check in AlertQualifierSubscriber.

The window check runs immediately after source/ticker validation, BEFORE
qualification gates. This ensures alerts outside their configured windows
get the correct skip reason ("outside_allowed_window") rather than a
misleading gate rejection (e.g., "opposing_conviction").

Uses db fixture (testcontainers) — needs a real alert row for
store_early_disqualification.
"""

from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytz
import pytest

from constants.market import PT_TZ
from events.types import TradeAlertStoredEvent
from schemas.trading_profiles import (
    AlertTypeConfig,
    AlertTypesSettings,
    BBREVAlertTypeConfig,
    ExitSettings,
    ManagementSettings,
    PositionSettings,
    ProfileSettings,
    QualificationSettings,
    StopLossSettings,
    TimeWindow,
)
from tests.unit.conftest import (
    insert_alert_and_qualification,
    make_profile_config_service,
)

PT = PT_TZ
UTC = pytz.UTC

# Patch paths — true externals only
_EVENT_BUS = "subscribers.alert_subscriber.get_event_bus"


def _make_settings(
    *,
    windows: list[TimeWindow] | None = None,
) -> ProfileSettings:
    """Create ProfileSettings with REV enabled and allowed windows."""
    if windows is None:
        windows = [TimeWindow(start="15:00", end="06:30", enabled=True)]
    return ProfileSettings(
        position=PositionSettings(ticker="MES", quantity=1),
        qualification=QualificationSettings(
            alert_types=AlertTypesSettings(
                rev=AlertTypeConfig(enabled=True, allowed_windows=windows),
            ),
        ),
        management=ManagementSettings(
            exit_settings=ExitSettings(stop_loss=StopLossSettings(initial=10.0)),
            max_open_contracts_rth=3,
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
    tc = MagicMock()
    tc.current_time = current_time
    tc.get_levels = MagicMock(return_value={})
    tc.get_active_zones = MagicMock(return_value=[])
    tc.get_market_conditions = MagicMock(return_value=None)
    tc.prices = []
    tc.get_price = MagicMock(return_value=None)
    return tc


class TestEarlyWindowCheck:
    """Early window check blocks alerts outside allowed windows before gates."""

    @pytest.mark.asyncio
    async def test_outside_overnight_window_returns_correct_reason(self, db):
        """REV at 07:00 with only 15:00-06:30 window → exit_only (REV always flows through)."""
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        alert_id, _ = await insert_alert_and_qualification(db, source="REV", ticker="MES")
        current_time = PT.localize(datetime(2026, 3, 12, 7, 0))
        tc = _make_time_context(current_time)

        settings = _make_settings(windows=[TimeWindow(start="15:00", end="06:30", enabled=True)])
        pcs = make_profile_config_service(settings)

        mock_bus = MagicMock()
        mock_bus.publish = AsyncMock()

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db,
            get_profile_config_service=lambda: pcs,
        )
        event = _make_event(alert_id, time_context=tc)

        with patch(_EVENT_BUS, return_value=mock_bus):
            result = await subscriber.handle(event)

        # REV alerts outside windows are routed as exit_only (qualified), not disqualified
        assert result["action"] == "qualified"
        assert "rev_exit_only" in result["qualification_tags"]

    @pytest.mark.asyncio
    async def test_inside_overnight_window_passes_through(self, db):
        """REV at 05:00 with 15:00-06:30 window → should NOT be blocked by window check."""
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        alert_id, _ = await insert_alert_and_qualification(db, source="REV", ticker="MES")
        current_time = PT.localize(datetime(2026, 3, 12, 5, 0))
        tc = _make_time_context(current_time)

        settings = _make_settings(windows=[TimeWindow(start="15:00", end="06:30", enabled=True)])
        pcs = make_profile_config_service(settings)

        mock_bus = MagicMock()
        mock_bus.publish = AsyncMock()

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db,
            get_profile_config_service=lambda: pcs,
        )
        event = _make_event(alert_id, time_context=tc)

        with patch(_EVENT_BUS, return_value=mock_bus):
            result = await subscriber.handle(event)

        # Should not be blocked by window check — may proceed to later gates
        assert result["reason"] != "outside_allowed_window" if result.get("reason") else True

    @pytest.mark.asyncio
    async def test_disabled_window_is_ignored(self, db):
        """Disabled windows should not restrict alerts."""
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        alert_id, _ = await insert_alert_and_qualification(db, source="REV", ticker="MES")
        current_time = PT.localize(datetime(2026, 3, 12, 10, 0))
        tc = _make_time_context(current_time)

        # All windows disabled — should pass through (no window restriction)
        settings = _make_settings(windows=[TimeWindow(start="15:00", end="06:30", enabled=False)])
        pcs = make_profile_config_service(settings)

        mock_bus = MagicMock()
        mock_bus.publish = AsyncMock()

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db,
            get_profile_config_service=lambda: pcs,
        )
        event = _make_event(alert_id, time_context=tc)

        with patch(_EVENT_BUS, return_value=mock_bus):
            result = await subscriber.handle(event)

        # Should not be blocked by window check
        if result.get("reason"):
            assert not result["reason"].startswith("outside_allowed_window")

    @pytest.mark.asyncio
    async def test_no_windows_configured_passes_through(self, db):
        """No windows configured → no restriction."""
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        alert_id, _ = await insert_alert_and_qualification(db, source="REV", ticker="MES")
        current_time = PT.localize(datetime(2026, 3, 12, 10, 0))
        tc = _make_time_context(current_time)

        settings = _make_settings(windows=[])
        pcs = make_profile_config_service(settings)

        mock_bus = MagicMock()
        mock_bus.publish = AsyncMock()

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db,
            get_profile_config_service=lambda: pcs,
        )
        event = _make_event(alert_id, time_context=tc)

        with patch(_EVENT_BUS, return_value=mock_bus):
            result = await subscriber.handle(event)

        if result.get("reason"):
            assert not result["reason"].startswith("outside_allowed_window")


class TestRevExitOnlyRouting:
    """REV alerts are routed as exit_only when disabled or outside windows."""

    @pytest.mark.asyncio
    async def test_rev_disabled_routes_as_exit_only(self, db):
        """REV alert with rev.enabled=false → exit_only (not disqualified)."""
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        alert_id, _ = await insert_alert_and_qualification(db, source="REV", ticker="MES")
        current_time = PT.localize(datetime(2026, 3, 12, 8, 0))
        tc = _make_time_context(current_time)

        # REV disabled, FVGREV enabled
        settings = ProfileSettings(
            position=PositionSettings(ticker="MES", quantity=1),
            qualification=QualificationSettings(
                alert_types=AlertTypesSettings(
                    rev=AlertTypeConfig(enabled=False),
                    fvgrev=AlertTypeConfig(enabled=True),
                ),
            ),
            management=ManagementSettings(
                exit_settings=ExitSettings(stop_loss=StopLossSettings(initial=10.0)),
                max_open_contracts_rth=3,
            ),
        )
        pcs = make_profile_config_service(settings)

        mock_bus = MagicMock()
        mock_bus.publish = AsyncMock()

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db,
            get_profile_config_service=lambda: pcs,
        )
        event = _make_event(alert_id, time_context=tc)

        with patch(_EVENT_BUS, return_value=mock_bus):
            result = await subscriber.handle(event)

        assert result["action"] == "qualified"
        assert "rev_exit_only" in result["qualification_tags"]

    @pytest.mark.asyncio
    async def test_non_rev_disabled_is_disqualified(self, db):
        """FVGREV alert with fvgrev.enabled=false → disqualified (not exit_only)."""
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        alert_id, _ = await insert_alert_and_qualification(db, source="FVGREV", ticker="MES")
        current_time = PT.localize(datetime(2026, 3, 12, 8, 0))
        tc = _make_time_context(current_time)

        # FVGREV disabled
        settings = ProfileSettings(
            position=PositionSettings(ticker="MES", quantity=1),
            qualification=QualificationSettings(
                alert_types=AlertTypesSettings(
                    rev=AlertTypeConfig(enabled=True),
                    fvgrev=AlertTypeConfig(enabled=False),
                ),
            ),
            management=ManagementSettings(
                exit_settings=ExitSettings(stop_loss=StopLossSettings(initial=10.0)),
                max_open_contracts_rth=3,
            ),
        )
        pcs = make_profile_config_service(settings)

        mock_bus = MagicMock()
        mock_bus.publish = AsyncMock()

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db,
            get_profile_config_service=lambda: pcs,
        )
        event = _make_event(alert_id, source="FVGREV", time_context=tc)

        with patch(_EVENT_BUS, return_value=mock_bus):
            result = await subscriber.handle(event)

        assert result["action"] == "disqualified"
        assert "alert_type_disabled" in result["reason"]


def _make_bbrev_settings(
    *,
    windows: list[TimeWindow] | None = None,
) -> ProfileSettings:
    """Create ProfileSettings with BBREV enabled and allowed windows."""
    if windows is None:
        windows = [TimeWindow(start="06:30", end="13:00", enabled=True)]
    return ProfileSettings(
        position=PositionSettings(ticker="MNQ", quantity=1),
        qualification=QualificationSettings(
            alert_types=AlertTypesSettings(
                bbrev=BBREVAlertTypeConfig(
                    enabled=True,
                    source="BBREV_CROSS",
                    allowed_windows=windows,
                ),
            ),
        ),
        management=ManagementSettings(
            exit_settings=ExitSettings(stop_loss=StopLossSettings(initial=10.0)),
            max_open_contracts_rth=3,
        ),
    )


class TestBBREVExitOnlyRouting:
    """BBREV alerts outside allowed windows route as exit_only, not disqualified."""

    @pytest.mark.asyncio
    async def test_bbrev_outside_window_routes_as_exit_only(self, db):
        """BBREV at 16:00 with 06:30-13:00 window → exit_only."""
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        alert_id, _ = await insert_alert_and_qualification(db, source="BBREV_CROSS", ticker="MNQ")
        current_time = PT.localize(datetime(2026, 3, 12, 16, 0))
        tc = _make_time_context(current_time)

        settings = _make_bbrev_settings(
            windows=[TimeWindow(start="06:30", end="13:00", enabled=True)]
        )
        pcs = make_profile_config_service(settings)

        mock_bus = MagicMock()
        mock_bus.publish = AsyncMock()

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db,
            get_profile_config_service=lambda: pcs,
        )
        event = _make_event(alert_id, source="BBREV_CROSS", ticker="MNQ", time_context=tc)

        with patch(_EVENT_BUS, return_value=mock_bus):
            result = await subscriber.handle(event)

        assert result["action"] == "qualified"
        assert "bbrev_exit_only" in result["qualification_tags"]

    @pytest.mark.asyncio
    async def test_bbrev_inside_window_not_blocked(self, db):
        """BBREV at 10:00 with 06:30-13:00 window → not blocked by window check."""
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        alert_id, _ = await insert_alert_and_qualification(db, source="BBREV_CROSS", ticker="MNQ")
        current_time = PT.localize(datetime(2026, 3, 12, 10, 0))
        tc = _make_time_context(current_time)

        settings = _make_bbrev_settings(
            windows=[TimeWindow(start="06:30", end="13:00", enabled=True)]
        )
        pcs = make_profile_config_service(settings)

        mock_bus = MagicMock()
        mock_bus.publish = AsyncMock()

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db,
            get_profile_config_service=lambda: pcs,
        )
        event = _make_event(alert_id, source="BBREV_CROSS", ticker="MNQ", time_context=tc)

        with patch(_EVENT_BUS, return_value=mock_bus):
            result = await subscriber.handle(event)

        # Should not be exit_only — proceeds to normal qualification
        tags = result.get("qualification_tags", [])
        assert "bbrev_exit_only" not in tags
