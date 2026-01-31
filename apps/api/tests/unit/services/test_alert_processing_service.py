"""
Unit tests for TradeAlertProcessingService.

Tests the alert processing and trade decision logic including:
- Alert storage
- Qualification pipeline execution
- Execution decisions (trading enabled, market hours, allowed tickers)
- Confidence thresholds
- Max open trades limits
- Last entry time checks
- Require approval flow
"""

from datetime import datetime, time
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
import pytz

# Skip if pydantic not installed (required by core/services via schemas)
pydantic = pytest.importorskip("pydantic", reason="pydantic required for alert_processing tests")

from context import TimeContext
from schemas.system_config import SystemConfig
from services.trading._qualification import TradeAlertQualificationResult
from services.alert_processing import TradeAlertProcessingService


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
def base_config():
    """Base trading configuration for tests (as SystemConfig)."""
    return SystemConfig(
        enabled=True,
        timezone="America/Los_Angeles",
        market_open="06:30",
        market_close="13:00",
        last_entry_time="12:30",
        allowed_tickers=["SPX", "SPY"],
    )


@pytest.fixture
def qualification_config():
    """Qualification config dict (profile-level settings)."""
    return {
        "min_qualified_trade_alert_score": 65,
    }


@pytest.fixture
def mock_db_pool():
    """Mock database pool."""
    return MagicMock()


@pytest.fixture
def mock_alert_repo():
    """Mock AlertRepository."""
    repo = AsyncMock()
    repo.store_trade_alert = AsyncMock(return_value=(uuid4(), True))
    repo.store_confidence = AsyncMock(return_value=uuid4())
    return repo


@pytest.fixture
def mock_trade_repo():
    """Mock TradeRepository."""
    repo = AsyncMock()
    repo.get_open_trades_by_ticker = AsyncMock(return_value=[])
    return repo


@pytest.fixture
def default_qualification_result():
    """Default qualification result for mocking."""
    return TradeAlertQualificationResult(
        action="trade",
        qualified_score=75,
        raw_score=70,
        stop_loss_pct=30,
        profit_target_pct=50,
        tags=["test_tag"],
    )


@pytest.fixture
def mock_qualifier(default_qualification_result):
    """Mock TradeAlertQualifier."""
    qualifier = MagicMock()
    qualifier.process = MagicMock(return_value=default_qualification_result)
    return qualifier


@pytest.fixture
def sample_alert():
    """Sample alert for testing."""
    return {
        "ticker": "SPX",
        "direction": "bullish",
        "raw_score": 70,
        "price": 6000.0,
        "source": "test",
    }


@pytest.fixture
def trading_time():
    """Return a datetime during trading hours (10 AM PT)."""
    tz = pytz.timezone("America/Los_Angeles")
    return tz.localize(datetime(2026, 1, 6, 10, 0, 0))


@pytest.fixture
def time_context():
    """Return a TimeContext for testing (current_time=None for live-mode behavior).

    When current_time=None, the service falls back to _now() which tests can patch.
    Uses MES1 as position ticker (SPX not allowed - can only trade futures).
    """
    return TimeContext(ticker="MES1", current_time=None)


@pytest.fixture
def mock_level_repo():
    """Mock LevelRepository."""
    repo = MagicMock()
    repo.get_levels_as_dict = AsyncMock(return_value={})
    return repo


@pytest.fixture
def mock_zone_repo():
    """Mock ZoneRepository."""
    repo = MagicMock()
    repo.get_current_zones = AsyncMock(return_value=[])
    return repo


@pytest.fixture
def mock_conditions_repo():
    """Mock ConditionsRepository."""
    repo = MagicMock()
    repo.get_latest = AsyncMock(return_value={})
    return repo


@pytest.fixture
def service_with_mocks(
    mock_db_pool,
    mock_alert_repo,
    mock_trade_repo,
    mock_qualifier,
    mock_level_repo,
    mock_zone_repo,
    mock_conditions_repo,
):
    """Create service with mocked dependencies."""

    def _create(system_config, qualification_config=None):
        with (
            patch(
                "services.alert_processing.AlertRepository",
                return_value=mock_alert_repo,
            ),
            patch(
                "services.alert_processing.TradeRepository",
                return_value=mock_trade_repo,
            ),
            patch(
                "services.alert_processing.LevelRepository",
                return_value=mock_level_repo,
            ),
            patch(
                "services.alert_processing.ZoneRepository",
                return_value=mock_zone_repo,
            ),
            patch(
                "services.alert_processing.ConditionsRepository",
                return_value=mock_conditions_repo,
            ),
            patch(
                "services.alert_processing.TradeAlertQualifier",
                return_value=mock_qualifier,
            ),
        ):
            service = TradeAlertProcessingService(
                mock_db_pool, system_config, None, qualification_config
            )

        # Inject mocked repos and qualifier after construction
        service.alert_repo = mock_alert_repo
        service.trade_repo = mock_trade_repo
        service.level_repo = mock_level_repo
        service.zone_repo = mock_zone_repo
        service.conditions_repo = mock_conditions_repo
        service.qualifier = mock_qualifier
        return service

    return _create


def create_patches(market_hours=True, max_open_trades=3):
    """Create the common patches needed for each test."""
    # Mock profile config service to return management settings
    mock_profile_service = MagicMock()
    mock_management = MagicMock()
    mock_management.max_open_trades = max_open_trades
    mock_profile_service.get_management_settings = AsyncMock(return_value=mock_management)

    # Mock repository classes - these are instantiated by the service
    mock_level_repo = MagicMock()
    mock_level_repo.get_levels_as_dict = AsyncMock(return_value={})

    mock_zone_repo = MagicMock()
    mock_zone_repo.get_current_zones = AsyncMock(return_value=[])

    mock_conditions_repo = MagicMock()
    mock_conditions_repo.get_latest = AsyncMock(return_value={})

    return [
        patch(
            "services.alert_processing.LevelRepository",
            return_value=mock_level_repo,
        ),
        patch(
            "services.alert_processing.ZoneRepository",
            return_value=mock_zone_repo,
        ),
        patch(
            "services.alert_processing.ConditionsRepository",
            return_value=mock_conditions_repo,
        ),
        patch(
            "services.alert_processing.is_market_hours_for_ticker",
            return_value=market_hours,
        ),
        patch(
            "services.alert_processing.get_profile_config_service",
            return_value=mock_profile_service,
        ),
    ]


# =============================================================================
# Alert Storage Tests
# =============================================================================


class TestAlertStorage:
    """Tests for alert storage functionality."""

    @pytest.mark.asyncio
    async def test_stores_new_alert(
        self,
        base_config,
        qualification_config,
        service_with_mocks,
        mock_alert_repo,
        sample_alert,
        trading_time,
        time_context,
    ):
        service = service_with_mocks(base_config, qualification_config)

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches():
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert, time_context)
                finally:
                    patch.stopall()

        mock_alert_repo.store_trade_alert.assert_called_once()
        assert result.alert_id is not None

    @pytest.mark.asyncio
    async def test_uses_existing_alert_id_when_provided(
        self,
        base_config,
        qualification_config,
        service_with_mocks,
        mock_alert_repo,
        sample_alert,
        trading_time,
        time_context,
    ):
        service = service_with_mocks(base_config, qualification_config)
        existing_id = uuid4()

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches():
                    p.start()
                try:
                    result = await service.process_trade_alert(
                        sample_alert, time_context, existing_alert_id=str(existing_id)
                    )
                finally:
                    patch.stopall()

        mock_alert_repo.store_trade_alert.assert_not_called()
        assert result.alert_id == existing_id


# =============================================================================
# Qualification Pipeline Tests
# =============================================================================


class TestQualificationPipeline:
    """Tests for qualification pipeline execution."""

    @pytest.mark.asyncio
    async def test_runs_qualification_when_confidence_positive(
        self,
        base_config,
        qualification_config,
        service_with_mocks,
        mock_qualifier,
        mock_alert_repo,
        sample_alert,
        trading_time,
        time_context,
    ):
        service = service_with_mocks(base_config, qualification_config)

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches():
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert, time_context)
                finally:
                    patch.stopall()

        mock_qualifier.process.assert_called_once()
        mock_alert_repo.store_confidence.assert_called_once()
        assert result.trade_alert_qualification_id is not None

    @pytest.mark.asyncio
    async def test_skips_qualification_when_confidence_zero(
        self,
        base_config,
        qualification_config,
        service_with_mocks,
        mock_qualifier,
        mock_alert_repo,
        trading_time,
        time_context,
    ):
        service = service_with_mocks(base_config, qualification_config)
        alert = {
            "ticker": "SPX",
            "direction": "bullish",
            "raw_score": 0,
            "price": 6000.0,
        }

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches():
                    p.start()
                try:
                    await service.process_trade_alert(alert, time_context)
                finally:
                    patch.stopall()

        mock_qualifier.process.assert_not_called()
        mock_alert_repo.store_confidence.assert_not_called()


# =============================================================================
# Market Hours Tests
# =============================================================================


class TestMarketHours:
    """Tests for market hours check."""

    @pytest.mark.asyncio
    async def test_skips_outside_market_hours_before_open(
        self,
        base_config,
        qualification_config,
        service_with_mocks,
        sample_alert,
        time_context,
    ):
        service = service_with_mocks(base_config, qualification_config)

        tz = pytz.timezone("America/Los_Angeles")
        before_open = tz.localize(datetime(2026, 1, 6, 5, 0, 0))  # 5 AM PT

        with patch.object(service, "_now", return_value=before_open):
            with patch.object(service, "_current_time", return_value=time(5, 0)):
                for p in create_patches(market_hours=False):  # Outside market hours
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert, time_context)
                finally:
                    patch.stopall()

        assert result.action == "skip"
        assert result.reason == "outside_market_hours"

    @pytest.mark.asyncio
    async def test_skips_after_market_close(
        self,
        base_config,
        qualification_config,
        service_with_mocks,
        sample_alert,
        time_context,
    ):
        service = service_with_mocks(base_config, qualification_config)

        tz = pytz.timezone("America/Los_Angeles")
        after_close = tz.localize(datetime(2026, 1, 6, 14, 0, 0))  # 2 PM PT

        with patch.object(service, "_now", return_value=after_close):
            with patch.object(service, "_current_time", return_value=time(14, 0)):
                for p in create_patches(market_hours=False):  # Outside market hours
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert, time_context)
                finally:
                    patch.stopall()

        assert result.action == "skip"
        assert result.reason == "outside_market_hours"

    @pytest.mark.asyncio
    async def test_accepts_during_market_hours(
        self,
        base_config,
        qualification_config,
        service_with_mocks,
        sample_alert,
        trading_time,
        time_context,
    ):
        service = service_with_mocks(base_config, qualification_config)

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert, time_context)
                finally:
                    patch.stopall()

        assert result.action == "ready_to_trade"


# =============================================================================
# Allowed Tickers Tests
# =============================================================================


class TestAllowedTickers:
    """Tests for allowed tickers check."""

    @pytest.mark.asyncio
    async def test_skips_when_ticker_not_allowed(
        self,
        base_config,
        qualification_config,
        service_with_mocks,
        trading_time,
        time_context,
    ):
        service = service_with_mocks(base_config, qualification_config)
        alert = {
            "ticker": "AAPL",  # Not in allowed_tickers
            "direction": "bullish",
            "raw_score": 70,
            "price": 150.0,
        }

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    result = await service.process_trade_alert(alert, time_context)
                finally:
                    patch.stopall()

        assert result.action == "skip"
        assert "AAPL" in result.reason
        assert "not_allowed" in result.reason

    @pytest.mark.asyncio
    async def test_allows_ticker_in_list(
        self,
        base_config,
        qualification_config,
        service_with_mocks,
        sample_alert,
        trading_time,
        time_context,
    ):
        service = service_with_mocks(base_config, qualification_config)

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert, time_context)
                finally:
                    patch.stopall()

        assert result.action == "ready_to_trade"

    @pytest.mark.asyncio
    async def test_allows_all_when_list_empty(
        self,
        mock_db_pool,
        mock_alert_repo,
        mock_trade_repo,
        mock_qualifier,
        trading_time,
        time_context,
    ):
        # Create SystemConfig with empty allowed_tickers (allow all)
        system_config = SystemConfig(
            enabled=True,
            timezone="America/Los_Angeles",
            market_open="06:30",
            market_close="13:00",
            last_entry_time="12:30",
            allowed_tickers=[],  # Empty = allow all
        )
        qualification_config = {"min_qualified_trade_alert_score": 0}

        with (
            patch(
                "services.alert_processing.AlertRepository",
                return_value=mock_alert_repo,
            ),
            patch(
                "services.alert_processing.TradeRepository",
                return_value=mock_trade_repo,
            ),
            patch(
                "services.alert_processing.TradeAlertQualifier",
                return_value=mock_qualifier,
            ),
        ):
            service = TradeAlertProcessingService(
                mock_db_pool, system_config, None, qualification_config
            )
        service.alert_repo = mock_alert_repo
        service.trade_repo = mock_trade_repo
        service.qualifier = mock_qualifier

        alert = {
            "ticker": "AAPL",
            "direction": "bullish",
            "raw_score": 70,
            "price": 150.0,
        }

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    result = await service.process_trade_alert(alert, time_context)
                finally:
                    patch.stopall()

        assert result.action == "ready_to_trade"


# =============================================================================
# Hard Rejection Tests
# =============================================================================


class TestHardRejections:
    """Tests for qualification hard rejections."""

    @pytest.mark.asyncio
    async def test_skips_when_qualifier_says_skip(
        self,
        base_config,
        mock_db_pool,
        mock_alert_repo,
        mock_trade_repo,
        sample_alert,
        trading_time,
        time_context,
    ):
        mock_qualifier = MagicMock()
        mock_qualifier.process = MagicMock(
            return_value=TradeAlertQualificationResult(
                action="skip",
                qualified_score=40,
                raw_score=70,
                stop_loss_pct=30,
                profit_target_pct=50,
                skip_reason="bullish_at_resistance",
            )
        )

        with (
            patch(
                "services.alert_processing.AlertRepository",
                return_value=mock_alert_repo,
            ),
            patch(
                "services.alert_processing.TradeRepository",
                return_value=mock_trade_repo,
            ),
            patch(
                "services.alert_processing.TradeAlertQualifier",
                return_value=mock_qualifier,
            ),
        ):
            service = TradeAlertProcessingService(mock_db_pool, base_config)
        service.alert_repo = mock_alert_repo
        service.trade_repo = mock_trade_repo
        service.qualifier = mock_qualifier

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert, time_context)
                finally:
                    patch.stopall()

        assert result.action == "skip"
        assert result.reason == "bullish_at_resistance"


# =============================================================================
# Confidence Threshold Tests
# =============================================================================


class TestConfidenceThreshold:
    """Tests for minimum confidence threshold check."""

    @pytest.mark.asyncio
    async def test_skips_when_below_min_qualified_trade_alert_score(
        self,
        mock_db_pool,
        mock_alert_repo,
        mock_trade_repo,
        sample_alert,
        trading_time,
        time_context,
    ):
        mock_qualifier = MagicMock()
        mock_qualifier.process = MagicMock(
            return_value=TradeAlertQualificationResult(
                action="trade",
                qualified_score=55,  # Below 65 minimum
                raw_score=70,
                stop_loss_pct=30,
                profit_target_pct=50,
            )
        )

        system_config = SystemConfig(
            enabled=True,
            timezone="America/Los_Angeles",
            market_open="06:30",
            market_close="13:00",
            last_entry_time="12:30",
            allowed_tickers=["SPX"],
        )
        qualification_config = {"min_qualified_trade_alert_score": 65}

        with (
            patch(
                "services.alert_processing.AlertRepository",
                return_value=mock_alert_repo,
            ),
            patch(
                "services.alert_processing.TradeRepository",
                return_value=mock_trade_repo,
            ),
            patch(
                "services.alert_processing.TradeAlertQualifier",
                return_value=mock_qualifier,
            ),
        ):
            service = TradeAlertProcessingService(
                mock_db_pool, system_config, None, qualification_config
            )
        service.alert_repo = mock_alert_repo
        service.trade_repo = mock_trade_repo
        service.qualifier = mock_qualifier

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert, time_context)
                finally:
                    patch.stopall()

        assert result.action == "skip"
        assert "score_below_minimum" in result.reason

    @pytest.mark.asyncio
    async def test_accepts_when_at_min_qualified_trade_alert_score(
        self,
        mock_db_pool,
        mock_alert_repo,
        mock_trade_repo,
        sample_alert,
        trading_time,
        time_context,
    ):
        mock_qualifier = MagicMock()
        mock_qualifier.process = MagicMock(
            return_value=TradeAlertQualificationResult(
                action="trade",
                qualified_score=65,  # Exactly at minimum
                raw_score=70,
                stop_loss_pct=30,
                profit_target_pct=50,
            )
        )

        system_config = SystemConfig(
            enabled=True,
            timezone="America/Los_Angeles",
            market_open="06:30",
            market_close="13:00",
            last_entry_time="12:30",
            allowed_tickers=["SPX"],
        )
        qualification_config = {"min_qualified_trade_alert_score": 65}

        with (
            patch(
                "services.alert_processing.AlertRepository",
                return_value=mock_alert_repo,
            ),
            patch(
                "services.alert_processing.TradeRepository",
                return_value=mock_trade_repo,
            ),
            patch(
                "services.alert_processing.TradeAlertQualifier",
                return_value=mock_qualifier,
            ),
        ):
            service = TradeAlertProcessingService(
                mock_db_pool, system_config, None, qualification_config
            )
        service.alert_repo = mock_alert_repo
        service.trade_repo = mock_trade_repo
        service.qualifier = mock_qualifier

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert, time_context)
                finally:
                    patch.stopall()

        assert result.action == "ready_to_trade"


# =============================================================================
# Max Open Trades Tests
# =============================================================================


class TestMaxOpenTrades:
    """Tests for max open trades check."""

    @pytest.mark.asyncio
    async def test_skips_when_max_trades_reached(
        self,
        base_config,
        mock_db_pool,
        mock_alert_repo,
        mock_qualifier,
        sample_alert,
        trading_time,
        time_context,
    ):
        mock_trade_repo = AsyncMock()
        mock_trade_repo.get_open_trades_by_ticker = AsyncMock(
            return_value=[
                {"id": uuid4(), "ticker": "SPX"},
                {"id": uuid4(), "ticker": "SPX"},
                {"id": uuid4(), "ticker": "SPX"},
            ]
        )

        with (
            patch(
                "services.alert_processing.AlertRepository",
                return_value=mock_alert_repo,
            ),
            patch(
                "services.alert_processing.TradeRepository",
                return_value=mock_trade_repo,
            ),
            patch(
                "services.alert_processing.TradeAlertQualifier",
                return_value=mock_qualifier,
            ),
        ):
            service = TradeAlertProcessingService(mock_db_pool, base_config)
        service.alert_repo = mock_alert_repo
        service.trade_repo = mock_trade_repo
        service.qualifier = mock_qualifier

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert, time_context)
                finally:
                    patch.stopall()

        assert result.action == "skip"
        assert "max_trades" in result.reason

    @pytest.mark.asyncio
    async def test_accepts_when_under_max_trades(
        self,
        base_config,
        qualification_config,
        service_with_mocks,
        mock_trade_repo,
        sample_alert,
        trading_time,
        time_context,
    ):
        mock_trade_repo.get_open_trades_by_ticker = AsyncMock(
            return_value=[
                {"id": uuid4(), "ticker": "SPX"},
                {"id": uuid4(), "ticker": "SPX"},
            ]
        )

        service = service_with_mocks(base_config, qualification_config)

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert, time_context)
                finally:
                    patch.stopall()

        assert result.action == "ready_to_trade"


# =============================================================================
# Last Entry Time Tests
# =============================================================================


class TestLastEntryTime:
    """Tests for last entry time check."""

    @pytest.mark.asyncio
    async def test_requires_confirmation_past_last_entry(
        self,
        base_config,
        qualification_config,
        service_with_mocks,
        sample_alert,
        time_context,
    ):
        service = service_with_mocks(base_config, qualification_config)

        tz = pytz.timezone("America/Los_Angeles")
        late_time = tz.localize(datetime(2026, 1, 6, 12, 45, 0))  # Past 12:30

        with patch.object(service, "_now", return_value=late_time):
            with patch.object(service, "_current_time", return_value=time(12, 45)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert, time_context)
                finally:
                    patch.stopall()

        assert result.action == "requires_confirmation"
        assert "past_last_entry_time" in result.reason

    @pytest.mark.asyncio
    async def test_ready_to_trade_before_last_entry(
        self,
        base_config,
        qualification_config,
        service_with_mocks,
        sample_alert,
        trading_time,
        time_context,
    ):
        service = service_with_mocks(base_config, qualification_config)

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert, time_context)
                finally:
                    patch.stopall()

        assert result.action == "ready_to_trade"


# =============================================================================
# Require Approval Tests
# =============================================================================


class TestRequireApproval:
    """Tests for require_approval flag."""

    @pytest.mark.asyncio
    async def test_requires_confirmation_when_approval_enabled(
        self,
        base_config,
        qualification_config,
        service_with_mocks,
        sample_alert,
        trading_time,
        time_context,
    ):
        service = service_with_mocks(base_config, qualification_config)

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    result = await service.process_trade_alert(
                        sample_alert, time_context, require_approval=True
                    )
                finally:
                    patch.stopall()

        assert result.action == "requires_confirmation"
        assert "require_approval_enabled" in result.reason

    @pytest.mark.asyncio
    async def test_ready_to_trade_when_approval_not_required(
        self,
        base_config,
        qualification_config,
        service_with_mocks,
        sample_alert,
        trading_time,
        time_context,
    ):
        service = service_with_mocks(base_config, qualification_config)

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    result = await service.process_trade_alert(
                        sample_alert, time_context, require_approval=False
                    )
                finally:
                    patch.stopall()

        assert result.action == "ready_to_trade"


# =============================================================================
# Result Data Tests
# =============================================================================


class TestResultData:
    """Tests for result data completeness."""

    @pytest.mark.asyncio
    async def test_result_includes_qualified_confidence(
        self,
        base_config,
        qualification_config,
        service_with_mocks,
        sample_alert,
        trading_time,
        time_context,
    ):
        service = service_with_mocks(base_config, qualification_config)

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert, time_context)
                finally:
                    patch.stopall()

        assert result.qualified_score == 75  # From mock_qualifier

    @pytest.mark.asyncio
    async def test_result_includes_qualification_tags(
        self,
        base_config,
        qualification_config,
        service_with_mocks,
        sample_alert,
        trading_time,
        time_context,
    ):
        service = service_with_mocks(base_config, qualification_config)

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert, time_context)
                finally:
                    patch.stopall()

        assert result.qualification_tags == ["test_tag"]

    @pytest.mark.asyncio
    async def test_result_includes_alert_for_confirmation(
        self,
        base_config,
        qualification_config,
        service_with_mocks,
        sample_alert,
        trading_time,
        time_context,
    ):
        service = service_with_mocks(base_config, qualification_config)

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    result = await service.process_trade_alert(
                        sample_alert, time_context, require_approval=True
                    )
                finally:
                    patch.stopall()

        assert result.action == "requires_confirmation"
        assert result.alert == sample_alert


# =============================================================================
# Edge Cases
# =============================================================================


class TestEdgeCases:
    """Tests for edge cases and error handling."""

    @pytest.mark.asyncio
    async def test_handles_missing_confidence(
        self,
        base_config,
        qualification_config,
        service_with_mocks,
        mock_qualifier,
        trading_time,
        time_context,
    ):
        service = service_with_mocks(base_config, qualification_config)
        alert = {
            "ticker": "SPX",
            "direction": "bullish",
            "price": 6000.0,
        }

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    await service.process_trade_alert(alert, time_context)
                finally:
                    patch.stopall()

        mock_qualifier.process.assert_not_called()

    @pytest.mark.asyncio
    async def test_handles_none_confidence(
        self,
        base_config,
        qualification_config,
        service_with_mocks,
        mock_qualifier,
        trading_time,
        time_context,
    ):
        service = service_with_mocks(base_config, qualification_config)
        alert = {
            "ticker": "SPX",
            "direction": "bullish",
            "raw_score": None,
            "price": 6000.0,
        }

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    await service.process_trade_alert(alert, time_context)
                finally:
                    patch.stopall()

        mock_qualifier.process.assert_not_called()

    @pytest.mark.asyncio
    async def test_to_dict_method(
        self,
        base_config,
        qualification_config,
        service_with_mocks,
        sample_alert,
        trading_time,
        time_context,
    ):
        service = service_with_mocks(base_config, qualification_config)

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert, time_context)
                finally:
                    patch.stopall()

        result_dict = result.to_dict()

        assert "action" in result_dict
        assert "alert_id" in result_dict
        assert "qualified_score" in result_dict


# =============================================================================
# Skip Reason Persistence Tests
# =============================================================================


class TestSkipReasonPersistence:
    """Tests for persisting trade_skip_reason when qualified alerts are skipped."""

    @pytest.mark.asyncio
    async def test_set_trade_skip_reason_called_when_max_trades_reached(
        self,
        base_config,
        mock_db_pool,
        mock_alert_repo,
        mock_qualifier,
        sample_alert,
        trading_time,
        time_context,
    ):
        mock_trade_repo = AsyncMock()
        mock_trade_repo.get_open_trades_by_ticker = AsyncMock(
            return_value=[
                {"id": uuid4(), "ticker": "SPX"},
                {"id": uuid4(), "ticker": "SPX"},
                {"id": uuid4(), "ticker": "SPX"},
            ]
        )

        with (
            patch(
                "services.alert_processing.AlertRepository",
                return_value=mock_alert_repo,
            ),
            patch(
                "services.alert_processing.TradeRepository",
                return_value=mock_trade_repo,
            ),
            patch(
                "services.alert_processing.TradeAlertQualifier",
                return_value=mock_qualifier,
            ),
        ):
            service = TradeAlertProcessingService(mock_db_pool, base_config)
        service.alert_repo = mock_alert_repo
        service.trade_repo = mock_trade_repo
        service.qualifier = mock_qualifier

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert, time_context)
                finally:
                    patch.stopall()

        assert result.action == "skip"
        assert "max_trades" in result.reason

        # Verify set_trade_skip_reason was called because confidence_id was set
        mock_alert_repo.set_trade_skip_reason.assert_called_once()
        call_args = mock_alert_repo.set_trade_skip_reason.call_args
        assert "max_trades" in call_args[0][1]  # Skip reason contains max_trades
