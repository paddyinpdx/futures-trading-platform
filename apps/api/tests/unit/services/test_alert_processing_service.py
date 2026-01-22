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

from services.trading._qualification import TradeAlertQualificationResult
from services.alert_processing import TradeAlertProcessingService


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
def base_config():
    """Base trading configuration for tests."""
    return {
        "enabled": True,
        "timezone": "America/Los_Angeles",
        "market_open": "06:30",
        "market_close": "13:00",
        "last_entry_time": "12:30",
        "max_open_trades": 3,
        "allowed_tickers": ["SPX", "SPY"],
        "trade_alert_qualification": {
            "min_confidence": 65,
        },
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
        confidence=75,
        original_confidence=70,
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
        "confidence": 70,
        "price": 6000.0,
        "source": "test",
    }


@pytest.fixture
def trading_time():
    """Return a datetime during trading hours (10 AM PT)."""
    tz = pytz.timezone("America/Los_Angeles")
    return tz.localize(datetime(2026, 1, 6, 10, 0, 0))


@pytest.fixture
def service_with_mocks(mock_db_pool, mock_alert_repo, mock_trade_repo, mock_qualifier):
    """Create service with mocked dependencies."""

    def _create(config):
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
            service = TradeAlertProcessingService(mock_db_pool, config)

        # Inject mocked repos and qualifier after construction
        service.alert_repo = mock_alert_repo
        service.trade_repo = mock_trade_repo
        service.qualifier = mock_qualifier
        return service

    return _create


def create_patches(market_hours=True):
    """Create the common patches needed for each test."""
    return [
        patch(
            "services.alert_processing.get_latest_levels_async",
            new_callable=AsyncMock,
            return_value={},
        ),
        patch(
            "services.alert_processing.get_active_fvg_zones",
            new_callable=AsyncMock,
            return_value=[],
        ),
        patch(
            "services.alert_processing.get_latest_market_conditions",
            new_callable=AsyncMock,
            return_value={},
        ),
        patch(
            "services.alert_processing.is_market_hours_for_ticker",
            return_value=market_hours,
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
        service_with_mocks,
        mock_alert_repo,
        sample_alert,
        trading_time,
    ):
        """Should store new alert and return ID."""
        service = service_with_mocks(base_config)

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches():
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert)
                finally:
                    patch.stopall()

        mock_alert_repo.store_trade_alert.assert_called_once()
        assert result.alert_id is not None

    @pytest.mark.asyncio
    async def test_uses_existing_alert_id_when_provided(
        self,
        base_config,
        service_with_mocks,
        mock_alert_repo,
        sample_alert,
        trading_time,
    ):
        """Should use existing alert ID for backtesting."""
        service = service_with_mocks(base_config)
        existing_id = uuid4()

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches():
                    p.start()
                try:
                    result = await service.process_trade_alert(
                        sample_alert, existing_alert_id=str(existing_id)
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
        service_with_mocks,
        mock_qualifier,
        mock_alert_repo,
        sample_alert,
        trading_time,
    ):
        """Should run qualification when confidence > 0."""
        service = service_with_mocks(base_config)

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches():
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert)
                finally:
                    patch.stopall()

        mock_qualifier.process.assert_called_once()
        mock_alert_repo.store_confidence.assert_called_once()
        assert result.confidence_id is not None

    @pytest.mark.asyncio
    async def test_skips_qualification_when_confidence_zero(
        self,
        base_config,
        service_with_mocks,
        mock_qualifier,
        mock_alert_repo,
        trading_time,
    ):
        """Should skip qualification when confidence is 0."""
        service = service_with_mocks(base_config)
        alert = {
            "ticker": "SPX",
            "direction": "bullish",
            "confidence": 0,
            "price": 6000.0,
        }

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches():
                    p.start()
                try:
                    await service.process_trade_alert(alert)
                finally:
                    patch.stopall()

        mock_qualifier.process.assert_not_called()
        mock_alert_repo.store_confidence.assert_not_called()

    @pytest.mark.asyncio
    async def test_stores_confidence_when_trading_disabled(
        self,
        mock_db_pool,
        mock_alert_repo,
        mock_trade_repo,
        mock_qualifier,
        sample_alert,
        trading_time,
    ):
        """Should store confidence record even if trading is disabled."""
        config = {
            "enabled": False,
            "timezone": "America/Los_Angeles",
            "market_open": "06:30",
            "market_close": "13:00",
            "last_entry_time": "12:30",
            "trade_alert_qualification": {"min_confidence": 65},
        }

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
            service = TradeAlertProcessingService(mock_db_pool, config)
        service.alert_repo = mock_alert_repo
        service.trade_repo = mock_trade_repo
        service.qualifier = mock_qualifier

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches():
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert)
                finally:
                    patch.stopall()

        mock_alert_repo.store_confidence.assert_called_once()
        assert result.action == "skip"
        assert result.reason == "trading_disabled"


# =============================================================================
# Trading Disabled Tests
# =============================================================================


class TestTradingDisabled:
    """Tests for trading disabled check."""

    @pytest.mark.asyncio
    async def test_skips_when_trading_disabled(
        self,
        mock_db_pool,
        mock_alert_repo,
        mock_trade_repo,
        mock_qualifier,
        sample_alert,
        trading_time,
    ):
        """Should return skip with trading_disabled reason."""
        config = {
            "enabled": False,
            "timezone": "America/Los_Angeles",
            "market_open": "06:30",
            "market_close": "13:00",
            "last_entry_time": "12:30",
            "trade_alert_qualification": {"min_confidence": 0},
        }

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
            service = TradeAlertProcessingService(mock_db_pool, config)
        service.alert_repo = mock_alert_repo
        service.trade_repo = mock_trade_repo
        service.qualifier = mock_qualifier

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches():
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert)
                finally:
                    patch.stopall()

        assert result.action == "skip"
        assert result.reason == "trading_disabled"


# =============================================================================
# Market Hours Tests
# =============================================================================


class TestMarketHours:
    """Tests for market hours check."""

    @pytest.mark.asyncio
    async def test_skips_outside_market_hours_before_open(
        self,
        base_config,
        service_with_mocks,
        sample_alert,
    ):
        """Should skip SPX alerts before market open."""
        service = service_with_mocks(base_config)

        tz = pytz.timezone("America/Los_Angeles")
        before_open = tz.localize(datetime(2026, 1, 6, 5, 0, 0))  # 5 AM PT

        with patch.object(service, "_now", return_value=before_open):
            with patch.object(service, "_current_time", return_value=time(5, 0)):
                for p in create_patches(market_hours=False):  # Outside market hours
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert)
                finally:
                    patch.stopall()

        assert result.action == "skip"
        assert result.reason == "outside_market_hours"

    @pytest.mark.asyncio
    async def test_skips_after_market_close(
        self,
        base_config,
        service_with_mocks,
        sample_alert,
    ):
        """Should skip alerts after market close."""
        service = service_with_mocks(base_config)

        tz = pytz.timezone("America/Los_Angeles")
        after_close = tz.localize(datetime(2026, 1, 6, 14, 0, 0))  # 2 PM PT

        with patch.object(service, "_now", return_value=after_close):
            with patch.object(service, "_current_time", return_value=time(14, 0)):
                for p in create_patches(market_hours=False):  # Outside market hours
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert)
                finally:
                    patch.stopall()

        assert result.action == "skip"
        assert result.reason == "outside_market_hours"

    @pytest.mark.asyncio
    async def test_accepts_during_market_hours(
        self,
        base_config,
        service_with_mocks,
        sample_alert,
        trading_time,
    ):
        """Should accept alerts during market hours."""
        service = service_with_mocks(base_config)

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert)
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
        service_with_mocks,
        trading_time,
    ):
        """Should skip when ticker is not in allowed list."""
        service = service_with_mocks(base_config)
        alert = {
            "ticker": "AAPL",  # Not in allowed_tickers
            "direction": "bullish",
            "confidence": 70,
            "price": 150.0,
        }

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    result = await service.process_trade_alert(alert)
                finally:
                    patch.stopall()

        assert result.action == "skip"
        assert "AAPL" in result.reason
        assert "not_allowed" in result.reason

    @pytest.mark.asyncio
    async def test_allows_ticker_in_list(
        self,
        base_config,
        service_with_mocks,
        sample_alert,
        trading_time,
    ):
        """Should allow tickers in the allowed list."""
        service = service_with_mocks(base_config)

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert)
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
    ):
        """Should allow all tickers when allowed_tickers is empty."""
        config = {
            "enabled": True,
            "timezone": "America/Los_Angeles",
            "market_open": "06:30",
            "market_close": "13:00",
            "last_entry_time": "12:30",
            "allowed_tickers": [],  # Empty = allow all
            "trade_alert_qualification": {"min_confidence": 0},
        }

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
            service = TradeAlertProcessingService(mock_db_pool, config)
        service.alert_repo = mock_alert_repo
        service.trade_repo = mock_trade_repo
        service.qualifier = mock_qualifier

        alert = {
            "ticker": "AAPL",
            "direction": "bullish",
            "confidence": 70,
            "price": 150.0,
        }

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    result = await service.process_trade_alert(alert)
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
    ):
        """Should skip when qualifier returns skip action."""
        mock_qualifier = MagicMock()
        mock_qualifier.process = MagicMock(
            return_value=TradeAlertQualificationResult(
                action="skip",
                confidence=40,
                original_confidence=70,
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
                    result = await service.process_trade_alert(sample_alert)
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
    async def test_skips_when_below_min_confidence(
        self,
        mock_db_pool,
        mock_alert_repo,
        mock_trade_repo,
        sample_alert,
        trading_time,
    ):
        """Should skip when qualified confidence is below minimum."""
        mock_qualifier = MagicMock()
        mock_qualifier.process = MagicMock(
            return_value=TradeAlertQualificationResult(
                action="trade",
                confidence=55,  # Below 65 minimum
                original_confidence=70,
                stop_loss_pct=30,
                profit_target_pct=50,
            )
        )

        config = {
            "enabled": True,
            "timezone": "America/Los_Angeles",
            "market_open": "06:30",
            "market_close": "13:00",
            "last_entry_time": "12:30",
            "allowed_tickers": ["SPX"],
            "trade_alert_qualification": {"min_confidence": 65},
        }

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
            service = TradeAlertProcessingService(mock_db_pool, config)
        service.alert_repo = mock_alert_repo
        service.trade_repo = mock_trade_repo
        service.qualifier = mock_qualifier

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert)
                finally:
                    patch.stopall()

        assert result.action == "skip"
        assert "confidence_below_minimum" in result.reason

    @pytest.mark.asyncio
    async def test_accepts_when_at_min_confidence(
        self,
        mock_db_pool,
        mock_alert_repo,
        mock_trade_repo,
        sample_alert,
        trading_time,
    ):
        """Should accept when qualified confidence equals minimum."""
        mock_qualifier = MagicMock()
        mock_qualifier.process = MagicMock(
            return_value=TradeAlertQualificationResult(
                action="trade",
                confidence=65,  # Exactly at minimum
                original_confidence=70,
                stop_loss_pct=30,
                profit_target_pct=50,
            )
        )

        config = {
            "enabled": True,
            "timezone": "America/Los_Angeles",
            "market_open": "06:30",
            "market_close": "13:00",
            "last_entry_time": "12:30",
            "allowed_tickers": ["SPX"],
            "trade_alert_qualification": {"min_confidence": 65},
        }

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
            service = TradeAlertProcessingService(mock_db_pool, config)
        service.alert_repo = mock_alert_repo
        service.trade_repo = mock_trade_repo
        service.qualifier = mock_qualifier

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert)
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
    ):
        """Should skip when max open trades reached."""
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
                    result = await service.process_trade_alert(sample_alert)
                finally:
                    patch.stopall()

        assert result.action == "skip"
        assert "max_trades" in result.reason

    @pytest.mark.asyncio
    async def test_accepts_when_under_max_trades(
        self,
        base_config,
        service_with_mocks,
        mock_trade_repo,
        sample_alert,
        trading_time,
    ):
        """Should accept when under max open trades."""
        mock_trade_repo.get_open_trades_by_ticker = AsyncMock(
            return_value=[
                {"id": uuid4(), "ticker": "SPX"},
                {"id": uuid4(), "ticker": "SPX"},
            ]
        )

        service = service_with_mocks(base_config)

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert)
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
        service_with_mocks,
        sample_alert,
    ):
        """Should return requires_confirmation past last entry time."""
        service = service_with_mocks(base_config)

        tz = pytz.timezone("America/Los_Angeles")
        late_time = tz.localize(datetime(2026, 1, 6, 12, 45, 0))  # Past 12:30

        with patch.object(service, "_now", return_value=late_time):
            with patch.object(service, "_current_time", return_value=time(12, 45)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert)
                finally:
                    patch.stopall()

        assert result.action == "requires_confirmation"
        assert "past_last_entry_time" in result.reason

    @pytest.mark.asyncio
    async def test_ready_to_trade_before_last_entry(
        self,
        base_config,
        service_with_mocks,
        sample_alert,
        trading_time,
    ):
        """Should return ready_to_trade before last entry time."""
        service = service_with_mocks(base_config)

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert)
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
        service_with_mocks,
        sample_alert,
        trading_time,
    ):
        """Should return requires_confirmation when require_approval=True."""
        service = service_with_mocks(base_config)

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert, require_approval=True)
                finally:
                    patch.stopall()

        assert result.action == "requires_confirmation"
        assert "require_approval_enabled" in result.reason

    @pytest.mark.asyncio
    async def test_ready_to_trade_when_approval_not_required(
        self,
        base_config,
        service_with_mocks,
        sample_alert,
        trading_time,
    ):
        """Should return ready_to_trade when require_approval=False."""
        service = service_with_mocks(base_config)

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert, require_approval=False)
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
        service_with_mocks,
        sample_alert,
        trading_time,
    ):
        """Result should include qualified confidence."""
        service = service_with_mocks(base_config)

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert)
                finally:
                    patch.stopall()

        assert result.qualified_confidence == 75  # From mock_qualifier

    @pytest.mark.asyncio
    async def test_result_includes_qualification_tags(
        self,
        base_config,
        service_with_mocks,
        sample_alert,
        trading_time,
    ):
        """Result should include qualification tags."""
        service = service_with_mocks(base_config)

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert)
                finally:
                    patch.stopall()

        assert result.qualification_tags == ["test_tag"]

    @pytest.mark.asyncio
    async def test_result_includes_alert_for_confirmation(
        self,
        base_config,
        service_with_mocks,
        sample_alert,
        trading_time,
    ):
        """Result should include original alert for confirmation flow."""
        service = service_with_mocks(base_config)

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert, require_approval=True)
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
        service_with_mocks,
        mock_qualifier,
        trading_time,
    ):
        """Should handle alert with missing confidence."""
        service = service_with_mocks(base_config)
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
                    await service.process_trade_alert(alert)
                finally:
                    patch.stopall()

        mock_qualifier.process.assert_not_called()

    @pytest.mark.asyncio
    async def test_handles_none_confidence(
        self,
        base_config,
        service_with_mocks,
        mock_qualifier,
        trading_time,
    ):
        """Should handle alert with None confidence."""
        service = service_with_mocks(base_config)
        alert = {
            "ticker": "SPX",
            "direction": "bullish",
            "confidence": None,
            "price": 6000.0,
        }

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    await service.process_trade_alert(alert)
                finally:
                    patch.stopall()

        mock_qualifier.process.assert_not_called()

    @pytest.mark.asyncio
    async def test_to_dict_method(
        self,
        base_config,
        service_with_mocks,
        sample_alert,
        trading_time,
    ):
        """Result to_dict() should return proper structure."""
        service = service_with_mocks(base_config)

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert)
                finally:
                    patch.stopall()

        result_dict = result.to_dict()

        assert "action" in result_dict
        assert "alert_id" in result_dict
        assert "qualified_confidence" in result_dict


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
    ):
        """Should call set_trade_skip_reason when max trades skip a qualified alert."""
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
                    result = await service.process_trade_alert(sample_alert)
                finally:
                    patch.stopall()

        assert result.action == "skip"
        assert "max_trades" in result.reason

        # Verify set_trade_skip_reason was called because confidence_id was set
        mock_alert_repo.set_trade_skip_reason.assert_called_once()
        call_args = mock_alert_repo.set_trade_skip_reason.call_args
        assert "max_trades" in call_args[0][1]  # Skip reason contains max_trades

    @pytest.mark.asyncio
    async def test_set_trade_skip_reason_called_when_trading_disabled(
        self,
        mock_db_pool,
        mock_alert_repo,
        mock_trade_repo,
        mock_qualifier,
        sample_alert,
        trading_time,
    ):
        """Should call set_trade_skip_reason when trading disabled skips a qualified alert."""
        config = {
            "enabled": False,  # Trading disabled
            "timezone": "America/Los_Angeles",
            "market_open": "06:30",
            "market_close": "13:00",
            "last_entry_time": "12:30",
            "trade_alert_qualification": {"min_confidence": 0},
        }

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
            service = TradeAlertProcessingService(mock_db_pool, config)
        service.alert_repo = mock_alert_repo
        service.trade_repo = mock_trade_repo
        service.qualifier = mock_qualifier

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    result = await service.process_trade_alert(sample_alert)
                finally:
                    patch.stopall()

        assert result.action == "skip"
        assert result.reason == "trading_disabled"

        # Verify set_trade_skip_reason was called
        mock_alert_repo.set_trade_skip_reason.assert_called_once()
        call_args = mock_alert_repo.set_trade_skip_reason.call_args
        assert call_args[0][1] == "trading_disabled"

    @pytest.mark.asyncio
    async def test_set_trade_skip_reason_not_called_when_no_confidence_id(
        self,
        mock_db_pool,
        mock_alert_repo,
        mock_trade_repo,
        mock_qualifier,
        trading_time,
    ):
        """Should NOT call set_trade_skip_reason when confidence_id is None (no qualification)."""
        config = {
            "enabled": False,  # Trading disabled
            "timezone": "America/Los_Angeles",
            "market_open": "06:30",
            "market_close": "13:00",
            "last_entry_time": "12:30",
            "trade_alert_qualification": {"min_confidence": 0},
        }

        # Alert with confidence 0 - won't create a qualification record
        alert_no_confidence = {
            "ticker": "SPX",
            "direction": "bullish",
            "confidence": 0,  # No confidence = no qualification
            "price": 6000.0,
        }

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
            service = TradeAlertProcessingService(mock_db_pool, config)
        service.alert_repo = mock_alert_repo
        service.trade_repo = mock_trade_repo
        service.qualifier = mock_qualifier

        with patch.object(service, "_now", return_value=trading_time):
            with patch.object(service, "_current_time", return_value=time(10, 0)):
                for p in create_patches(market_hours=True):
                    p.start()
                try:
                    result = await service.process_trade_alert(alert_no_confidence)
                finally:
                    patch.stopall()

        assert result.action == "skip"

        # Verify set_trade_skip_reason was NOT called (no qualification to update)
        mock_alert_repo.set_trade_skip_reason.assert_not_called()
