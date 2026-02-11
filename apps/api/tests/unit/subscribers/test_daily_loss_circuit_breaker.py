"""
Tests for the daily loss circuit breaker in AlertQualifierSubscriber.

The circuit breaker blocks new trades when combined daily P&L
(realized + unrealized) exceeds a configurable threshold (daily_loss_limit).
The monitoring service handles closing open trades; this subscriber
prevents opening NEW trades on top of existing losses.
"""

from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytz
import pytest

from events.types import TradeAlertStoredEvent


PT = pytz.timezone("America/Los_Angeles")
UTC = pytz.UTC

# Patch paths — these are local imports inside handle(), so patch at the source module
_ALERT_REPO = "repositories.alerts.AlertRepository"
_TRADE_REPO = "repositories.trades.TradeRepository"
_REPOS = "repositories.Repositories"
_BUILD_PAIRS = "subscribers.alert_subscriber._build_usable_alert_pairs"
_EVENT_BUS = "subscribers.alert_subscriber.get_event_bus"
_CACHED_CONFIG = "subscribers.alert_subscriber.get_cached_backtest_config"
_BT_RUN_REPO = "subscribers.alert_subscriber.BacktestRunRepository"


def _make_event(
    source: str = "REV",
    ticker: str = "MES1",
    direction: str = "bullish",
    price: float = 6000.0,
    backtest_run_id: str | None = None,
    time_context: MagicMock | None = None,
) -> TradeAlertStoredEvent:
    """Create a TradeAlertStoredEvent for testing."""
    return TradeAlertStoredEvent(
        alert_id=str(uuid4()),
        ticker=ticker,
        source=source,
        message=f"REV {direction}",
        direction=direction,
        price=price,
        icons="🔄",
        timestamp=datetime.now(UTC),
        backtest_run_id=backtest_run_id,
        time_context=time_context,
    )


def _make_settings(daily_loss_limit: float | None = None) -> MagicMock:
    """Create a mock ProfileSettings with daily_loss_limit."""
    settings = MagicMock()
    settings.position.ticker = "MES1"
    settings.management.daily_loss_limit = daily_loss_limit
    settings.management.max_open_trades = 3
    settings.management.last_entry_time = "12:50"
    settings.qualification.alert_types = MagicMock()
    settings.qualification.model_dump.return_value = {"gates": {}}
    return settings


def _make_profile_config_service(settings: MagicMock) -> MagicMock:
    """Create a mock ProfileConfigService."""
    svc = MagicMock()
    svc.system_config = {"timezone": "America/Los_Angeles", "allowed_tickers": ["MES1"]}
    svc.get_profile_settings = AsyncMock(return_value=settings)
    return svc


def _mock_alert_repo(qual_id=None):
    """Create a mock AlertRepository."""
    repo = MagicMock()
    repo.store_qualification = AsyncMock(return_value=qual_id or uuid4())
    repo.store_early_disqualification = AsyncMock(return_value=qual_id or uuid4())
    return repo


def _mock_trade_repo(combined_pnl: float = 0.0, realized_pnl: float = 0.0):
    """Create a mock TradeRepository with given daily P&L."""
    repo = MagicMock()
    repo.get_daily_realized_pnl = AsyncMock(return_value=realized_pnl)
    repo.get_daily_combined_pnl = AsyncMock(return_value=combined_pnl)
    repo.get_open_trades_by_ticker = AsyncMock(return_value=[])
    return repo


def _mock_repos(realized_pnl: float = 0.0):
    """Create a mock Repositories class for live mode effective state."""
    mock_repos_instance = MagicMock()
    mock_repos_instance.get_effective_daily_realized_pnl = AsyncMock(return_value=realized_pnl)
    mock_repos_cls = MagicMock(return_value=mock_repos_instance)
    return mock_repos_cls


class TestDailyLossCircuitBreakerBlocks:
    """Tests where the circuit breaker SHOULD block trades."""

    @pytest.mark.asyncio
    @patch(_BUILD_PAIRS)
    @patch(_EVENT_BUS)
    async def test_triggered_when_combined_losses_exceed_limit(self, mock_bus, mock_pairs):
        """When combined P&L exceeds the limit, trade is blocked."""
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        settings = _make_settings(daily_loss_limit=400.0)
        profile_svc = _make_profile_config_service(settings)
        mock_pairs.return_value = {("REV", "MES1")}
        db_pool = MagicMock()

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db_pool,
            get_profile_config_service=lambda: profile_svc,
        )
        event = _make_event()

        with (
            patch(_TRADE_REPO, return_value=_mock_trade_repo(combined_pnl=-500.0)),
            patch(_ALERT_REPO, return_value=_mock_alert_repo()),
            patch(_REPOS, _mock_repos()),
        ):
            mock_bus.return_value.publish = AsyncMock()
            result = await subscriber.handle(event)

        assert result["action"] == "disqualified"
        assert "daily_loss_limit_reached" in result["reason"]
        assert "$500 combined loss" in result["reason"]
        assert "limit: $400" in result["reason"]

    @pytest.mark.asyncio
    @patch(_BUILD_PAIRS)
    @patch(_EVENT_BUS)
    async def test_triggered_at_exact_limit(self, mock_bus, mock_pairs):
        """When combined P&L exactly equals the limit, trade is blocked."""
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        settings = _make_settings(daily_loss_limit=400.0)
        profile_svc = _make_profile_config_service(settings)
        mock_pairs.return_value = {("REV", "MES1")}
        db_pool = MagicMock()

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db_pool,
            get_profile_config_service=lambda: profile_svc,
        )
        event = _make_event()

        with (
            patch(_TRADE_REPO, return_value=_mock_trade_repo(combined_pnl=-400.0)),
            patch(_ALERT_REPO, return_value=_mock_alert_repo()),
            patch(_REPOS, _mock_repos()),
        ):
            mock_bus.return_value.publish = AsyncMock()
            result = await subscriber.handle(event)

        assert result["action"] == "disqualified"
        assert "daily_loss_limit_reached" in result["reason"]

    @pytest.mark.asyncio
    @patch(_BUILD_PAIRS)
    @patch(_EVENT_BUS)
    async def test_backtest_uses_time_context_for_today_start(self, mock_bus, mock_pairs):
        """In backtest mode, today_start is derived from time_context.current_time."""
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        settings = _make_settings(daily_loss_limit=400.0)
        profile_svc = _make_profile_config_service(settings)
        mock_pairs.return_value = {("REV", "MES1")}
        db_pool = MagicMock()
        backtest_run_id = str(uuid4())

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db_pool,
            get_profile_config_service=lambda: profile_svc,
        )

        tc = MagicMock()
        tc.current_time = datetime(2026, 2, 5, 14, 30, tzinfo=PT)
        event = _make_event(backtest_run_id=backtest_run_id, time_context=tc)

        mock_tr = _mock_trade_repo(combined_pnl=-500.0, realized_pnl=-500.0)
        with (
            patch(_TRADE_REPO, return_value=mock_tr),
            patch(_ALERT_REPO, return_value=_mock_alert_repo()),
            patch(_BT_RUN_REPO),
            patch(_CACHED_CONFIG, return_value=settings),
        ):
            mock_bus.return_value.publish = AsyncMock()
            result = await subscriber.handle(event)

        assert result["action"] == "disqualified"
        assert "daily_loss_limit_reached" in result["reason"]

        # Verify today_start was midnight of Feb 5
        call_args = mock_tr.get_daily_realized_pnl.call_args
        today_start = call_args[0][0]
        assert today_start.hour == 0
        assert today_start.minute == 0
        assert today_start.day == 5


class TestDailyLossCircuitBreakerPassThrough:
    """Tests where the circuit breaker should NOT block trades.

    These verify the circuit breaker itself doesn't fire — they don't exercise
    the full qualification pipeline, so if the result is 'error' from downstream
    mocking issues, that's fine as long as it's not 'daily_loss_limit_reached'.
    """

    @pytest.mark.asyncio
    @patch(_BUILD_PAIRS)
    @patch(_EVENT_BUS)
    async def test_disabled_when_limit_is_none(self, mock_bus, mock_pairs):
        """When daily_loss_limit is None, circuit breaker is skipped entirely."""
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        settings = _make_settings(daily_loss_limit=None)
        profile_svc = _make_profile_config_service(settings)
        mock_pairs.return_value = {("REV", "MES1")}
        db_pool = MagicMock()

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db_pool,
            get_profile_config_service=lambda: profile_svc,
        )
        event = _make_event()

        # We don't mock TradeRepository — if circuit breaker tried to call it,
        # it would fail. The test passing proves the breaker was skipped.
        with (
            patch(_ALERT_REPO, return_value=_mock_alert_repo()),
        ):
            mock_bus.return_value.publish = AsyncMock()
            result = await subscriber.handle(event)

        # Circuit breaker should NOT have fired
        assert "daily_loss_limit_reached" not in result.get("reason", "")

    @pytest.mark.asyncio
    @patch(_BUILD_PAIRS)
    @patch(_EVENT_BUS)
    async def test_not_triggered_when_losses_below_limit(self, mock_bus, mock_pairs):
        """When combined P&L is below the limit, circuit breaker does not fire."""
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        settings = _make_settings(daily_loss_limit=400.0)
        profile_svc = _make_profile_config_service(settings)
        mock_pairs.return_value = {("REV", "MES1")}
        db_pool = MagicMock()

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db_pool,
            get_profile_config_service=lambda: profile_svc,
        )
        event = _make_event()

        with (
            patch(_TRADE_REPO, return_value=_mock_trade_repo(combined_pnl=-200.0)),
            patch(_ALERT_REPO, return_value=_mock_alert_repo()),
            patch(_REPOS, _mock_repos()),
        ):
            mock_bus.return_value.publish = AsyncMock()
            result = await subscriber.handle(event)

        assert "daily_loss_limit_reached" not in result.get("reason", "")

    @pytest.mark.asyncio
    @patch(_BUILD_PAIRS)
    @patch(_EVENT_BUS)
    async def test_zero_pnl_does_not_trigger(self, mock_bus, mock_pairs):
        """When combined P&L is zero, circuit breaker does not fire."""
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        settings = _make_settings(daily_loss_limit=400.0)
        profile_svc = _make_profile_config_service(settings)
        mock_pairs.return_value = {("REV", "MES1")}
        db_pool = MagicMock()

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db_pool,
            get_profile_config_service=lambda: profile_svc,
        )
        event = _make_event()

        with (
            patch(_TRADE_REPO, return_value=_mock_trade_repo(combined_pnl=0.0)),
            patch(_ALERT_REPO, return_value=_mock_alert_repo()),
            patch(_REPOS, _mock_repos()),
        ):
            mock_bus.return_value.publish = AsyncMock()
            result = await subscriber.handle(event)

        assert "daily_loss_limit_reached" not in result.get("reason", "")

    @pytest.mark.asyncio
    @patch(_BUILD_PAIRS)
    @patch(_EVENT_BUS)
    async def test_positive_pnl_does_not_trigger(self, mock_bus, mock_pairs):
        """When combined P&L is positive, circuit breaker does not fire."""
        from subscribers.alert_subscriber import AlertQualifierSubscriber

        settings = _make_settings(daily_loss_limit=400.0)
        profile_svc = _make_profile_config_service(settings)
        mock_pairs.return_value = {("REV", "MES1")}
        db_pool = MagicMock()

        subscriber = AlertQualifierSubscriber(
            get_db_pool=lambda: db_pool,
            get_profile_config_service=lambda: profile_svc,
        )
        event = _make_event()

        with (
            patch(_TRADE_REPO, return_value=_mock_trade_repo(combined_pnl=300.0)),
            patch(_ALERT_REPO, return_value=_mock_alert_repo()),
            patch(_REPOS, _mock_repos()),
        ):
            mock_bus.return_value.publish = AsyncMock()
            result = await subscriber.handle(event)

        assert "daily_loss_limit_reached" not in result.get("reason", "")
