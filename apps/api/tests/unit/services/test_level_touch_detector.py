"""
Unit tests for LevelTouchDetector service.

Tests:
- Level touch detection with travel filter
- Session state management
- Duplicate prevention
- High/Low level directionality
- Edge cases
"""

from datetime import datetime, date
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from constants.market import PT_TZ

pydantic = pytest.importorskip("pydantic", reason="pydantic required for level_touch tests")

from services.level_touch_detector import (
    LevelTouchDetector,
    LevelTouchConfig,
    SessionState,
)


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
def pt_tz():
    """Pacific timezone for timestamps."""
    return PT_TZ


@pytest.fixture
def mock_db_pool():
    """Mock database pool."""
    return MagicMock()


@pytest.fixture
def basic_config():
    """Basic level touch configuration."""
    return LevelTouchConfig(
        enabled=True,
        levels=["PrevHigh", "PrevLow"],
        min_travel_points=20.0,
        touch_threshold_points=0.5,
    )


@pytest.fixture
def mock_repos():
    """Create mock repositories."""
    repos = MagicMock()
    repos.levels = AsyncMock()
    repos.levels.get_current_levels = AsyncMock(return_value=[])
    return repos


@pytest.fixture
def detector(mock_db_pool, basic_config, mock_repos):
    """Create LevelTouchDetector with mocked dependencies."""
    d = LevelTouchDetector(
        db_pool=mock_db_pool,
        ticker="SPX",
        config=basic_config,
    )
    d.repos = mock_repos
    return d


# =============================================================================
# Tests: Travel Filter
# =============================================================================


class TestTravelFilter:
    """Test that the travel filter works correctly."""

    def test_touch_high_with_sufficient_travel(self, detector, pt_tz):
        """Touch PrevHigh after traveling up 25 pts should generate bearish alert."""
        detector._session = SessionState(
            date=date(2026, 1, 28),
            session_open_price=6000.0,  # Opened at 6000
            touched_levels=set(),
            level_prices={"PrevHigh": 6025.0},  # High at 6025
        )

        # Price at 6025 = traveled +25 from open (> 20 min travel)
        result = detector._check_level_touch(
            level_name="PrevHigh",
            level_price=6025.0,
            current_price=6025.0,  # Touching the high
            session_open=6000.0,
        )

        assert result == "bearish"  # Touch of resistance = bearish

    def test_touch_high_with_insufficient_travel(self, detector, pt_tz):
        """Touch PrevHigh without sufficient travel should NOT trigger."""
        detector._session = SessionState(
            date=date(2026, 1, 28),
            session_open_price=6020.0,  # Opened at 6020 (close to high)
            touched_levels=set(),
            level_prices={"PrevHigh": 6025.0},  # High at 6025
        )

        # Only traveled 5 pts (need 20)
        result = detector._check_level_touch(
            level_name="PrevHigh",
            level_price=6025.0,
            current_price=6025.0,
            session_open=6020.0,
        )

        assert result is None

    def test_touch_low_with_sufficient_travel(self, detector, pt_tz):
        """Touch PrevLow after traveling down 25 pts should generate bullish alert."""
        detector._session = SessionState(
            date=date(2026, 1, 28),
            session_open_price=6050.0,  # Opened at 6050
            touched_levels=set(),
            level_prices={"PrevLow": 6025.0},  # Low at 6025
        )

        # Price at 6025 = traveled -25 from open (> 20 min travel)
        result = detector._check_level_touch(
            level_name="PrevLow",
            level_price=6025.0,
            current_price=6025.0,
            session_open=6050.0,
        )

        assert result == "bullish"  # Touch of support = bullish

    def test_touch_low_with_insufficient_travel(self, detector, pt_tz):
        """Touch PrevLow without sufficient travel should NOT trigger."""
        detector._session = SessionState(
            date=date(2026, 1, 28),
            session_open_price=6030.0,  # Opened at 6030 (close to low)
            touched_levels=set(),
            level_prices={"PrevLow": 6025.0},  # Low at 6025
        )

        # Only traveled 5 pts down (need 20)
        result = detector._check_level_touch(
            level_name="PrevLow",
            level_price=6025.0,
            current_price=6025.0,
            session_open=6030.0,
        )

        assert result is None


# =============================================================================
# Tests: Touch Threshold
# =============================================================================


class TestTouchThreshold:
    """Test the touch threshold (how close price needs to be)."""

    def test_within_threshold(self, detector):
        """Price within 0.5 pts of level should count as touch."""
        detector._session = SessionState(
            date=date(2026, 1, 28),
            session_open_price=6000.0,
            touched_levels=set(),
            level_prices={"PrevHigh": 6025.0},
        )

        # Price at 6024.7 = 0.3 pts from high (within 0.5 threshold)
        result = detector._check_level_touch(
            level_name="PrevHigh",
            level_price=6025.0,
            current_price=6024.7,  # Within threshold
            session_open=6000.0,
        )

        assert result == "bearish"

    def test_outside_threshold(self, detector):
        """Price more than 0.5 pts from level should NOT count."""
        detector._session = SessionState(
            date=date(2026, 1, 28),
            session_open_price=6000.0,
            touched_levels=set(),
            level_prices={"PrevHigh": 6025.0},
        )

        # Price at 6024.0 = 1.0 pts from high (outside 0.5 threshold)
        result = detector._check_level_touch(
            level_name="PrevHigh",
            level_price=6025.0,
            current_price=6024.0,  # Outside threshold
            session_open=6000.0,
        )

        assert result is None


# =============================================================================
# Tests: Duplicate Prevention
# =============================================================================


class TestDuplicatePrevention:
    """Test that levels are only touched once per session."""

    @pytest.mark.asyncio
    async def test_second_touch_same_level_ignored(self, detector, pt_tz, mock_repos):
        """Second touch of same level should NOT generate alert."""
        mock_repos.levels.get_current_levels.return_value = [
            {"name": "PrevHigh", "price": Decimal("6025.0")},
        ]

        detector._session = SessionState(
            date=date(2026, 1, 28),
            session_open_price=6000.0,
            touched_levels={"PrevHigh"},  # Already touched!
            level_prices={"PrevHigh": 6025.0},
        )

        timestamp = pt_tz.localize(datetime(2026, 1, 28, 10, 0, 0))

        with patch.object(detector, "_generate_alert", new_callable=AsyncMock) as mock_gen:
            result = await detector.handle_price_update(
                ticker="SPX",
                price=6025.0,
                timestamp=timestamp,
            )

        assert result is None
        mock_gen.assert_not_called()

    @pytest.mark.asyncio
    async def test_touch_different_level_after_first(self, detector, pt_tz, mock_repos):
        """Touch of different level should generate alert even after first touch."""
        mock_repos.levels.get_current_levels.return_value = [
            {"name": "PrevHigh", "price": Decimal("6050.0")},
            {"name": "PrevLow", "price": Decimal("5975.0")},
        ]

        detector._session = SessionState(
            date=date(2026, 1, 28),
            session_open_price=6000.0,
            touched_levels={"PrevHigh"},  # High already touched
            level_prices={"PrevHigh": 6050.0, "PrevLow": 5975.0},
        )

        timestamp = pt_tz.localize(datetime(2026, 1, 28, 11, 0, 0))

        with patch.object(detector, "_generate_alert", new_callable=AsyncMock) as mock_gen:
            result = await detector.handle_price_update(
                ticker="SPX",
                price=5975.0,  # At PrevLow
                timestamp=timestamp,
            )

        assert result == "PrevLow"
        mock_gen.assert_called_once()


# =============================================================================
# Tests: Session State
# =============================================================================


class TestSessionState:
    """Test session state management."""

    @pytest.mark.asyncio
    async def test_new_day_resets_state(self, detector, pt_tz, mock_repos):
        """New trading day should reset touched levels."""
        mock_repos.levels.get_current_levels.return_value = [
            {"name": "PrevHigh", "price": Decimal("6025.0")},
        ]

        # Day 1 - touched PrevHigh
        detector._session = SessionState(
            date=date(2026, 1, 27),
            session_open_price=6000.0,
            touched_levels={"PrevHigh"},
            level_prices={"PrevHigh": 6025.0},
        )

        # Day 2 - new day
        timestamp_day2 = pt_tz.localize(datetime(2026, 1, 28, 6, 30, 0))

        await detector.handle_price_update(
            ticker="SPX",
            price=6010.0,
            timestamp=timestamp_day2,
        )

        # Session should be reinitialized
        assert detector._session.date == date(2026, 1, 28)
        assert len(detector._session.touched_levels) == 0

    @pytest.mark.asyncio
    async def test_first_price_sets_session_open(self, detector, pt_tz, mock_repos):
        """First price update should set session open price."""
        mock_repos.levels.get_current_levels.return_value = [
            {"name": "PrevHigh", "price": Decimal("6050.0")},
        ]

        detector._session = None  # No session yet

        timestamp = pt_tz.localize(datetime(2026, 1, 28, 6, 30, 0))

        await detector.handle_price_update(
            ticker="SPX",
            price=6015.0,  # First price
            timestamp=timestamp,
        )

        assert detector._session.session_open_price == 6015.0


# =============================================================================
# Tests: Disabled Config
# =============================================================================


class TestDisabledConfig:
    """Test behavior when level touch is disabled."""

    @pytest.mark.asyncio
    async def test_disabled_returns_none(self, mock_db_pool, pt_tz):
        """Disabled config should always return None."""
        config = LevelTouchConfig(enabled=False)
        detector = LevelTouchDetector(
            db_pool=mock_db_pool,
            ticker="SPX",
            config=config,
        )

        timestamp = pt_tz.localize(datetime(2026, 1, 28, 10, 0, 0))

        result = await detector.handle_price_update(
            ticker="SPX",
            price=6025.0,
            timestamp=timestamp,
        )

        assert result is None


# =============================================================================
# Tests: Wrong Ticker
# =============================================================================


class TestWrongTicker:
    """Test that wrong ticker is ignored."""

    @pytest.mark.asyncio
    async def test_wrong_ticker_ignored(self, detector, pt_tz):
        """Price updates for wrong ticker should be ignored."""
        timestamp = pt_tz.localize(datetime(2026, 1, 28, 10, 0, 0))

        result = await detector.handle_price_update(
            ticker="MES",  # Detector is for SPX
            price=6025.0,
            timestamp=timestamp,
        )

        assert result is None


# =============================================================================
# Tests: Level Direction Logic
# =============================================================================


class TestLevelDirectionLogic:
    """Test that correct direction is generated for different level types."""

    def test_prevhigh_generates_bearish(self, detector):
        """PrevHigh touch should generate bearish (reversal from resistance)."""
        detector._session = SessionState(
            date=date(2026, 1, 28),
            session_open_price=6000.0,
            touched_levels=set(),
            level_prices={"PrevHigh": 6025.0},
        )

        result = detector._check_level_touch(
            level_name="PrevHigh",
            level_price=6025.0,
            current_price=6025.0,
            session_open=6000.0,
        )

        assert result == "bearish"

    def test_prevlow_generates_bullish(self, detector):
        """PrevLow touch should generate bullish (reversal from support)."""
        detector._session = SessionState(
            date=date(2026, 1, 28),
            session_open_price=6050.0,
            touched_levels=set(),
            level_prices={"PrevLow": 6025.0},
        )

        result = detector._check_level_touch(
            level_name="PrevLow",
            level_price=6025.0,
            current_price=6025.0,
            session_open=6050.0,
        )

        assert result == "bullish"

    def test_priorrthlow_generates_bullish(self, detector):
        """PriorRTHLow (has 'Low') should generate bullish."""
        detector._session = SessionState(
            date=date(2026, 1, 28),
            session_open_price=6050.0,
            touched_levels=set(),
            level_prices={"PriorRTHLow": 6025.0},
        )

        result = detector._check_level_touch(
            level_name="PriorRTHLow",
            level_price=6025.0,
            current_price=6025.0,
            session_open=6050.0,
        )

        assert result == "bullish"

    def test_priorrthigh_generates_bearish(self, detector):
        """PriorRTHHigh (has 'High') should generate bearish."""
        detector._session = SessionState(
            date=date(2026, 1, 28),
            session_open_price=6000.0,
            touched_levels=set(),
            level_prices={"PriorRTHHigh": 6025.0},
        )

        result = detector._check_level_touch(
            level_name="PriorRTHHigh",
            level_price=6025.0,
            current_price=6025.0,
            session_open=6000.0,
        )

        assert result == "bearish"


# =============================================================================
# Tests: publish_event Parameter
# =============================================================================


class TestPublishEventParameter:
    """Test the publish_event parameter controls event publishing."""

    @pytest.mark.asyncio
    async def test_publish_event_defaults_to_true(self, mock_db_pool):
        """Default publish_event should be True."""
        detector = LevelTouchDetector(
            db_pool=mock_db_pool,
            ticker="SPX",
        )
        assert detector._publish_event is True

    @pytest.mark.asyncio
    async def test_publish_event_false_for_backfill(self, mock_db_pool):
        """Backfill detector should have publish_event=False."""
        detector = LevelTouchDetector(
            db_pool=mock_db_pool,
            ticker="SPX",
            publish_event=False,
        )
        assert detector._publish_event is False

    @pytest.mark.asyncio
    async def test_publish_event_passed_to_store(
        self, mock_db_pool, basic_config, mock_repos, pt_tz
    ):
        """publish_event value should be forwarded to alert_service.store_trade_alert."""
        detector = LevelTouchDetector(
            db_pool=mock_db_pool,
            ticker="SPX",
            config=basic_config,
            publish_event=False,
        )
        detector.repos = mock_repos
        detector.alert_service = AsyncMock()
        detector.alert_service.store_trade_alert = AsyncMock(return_value=("alert-id", True))

        timestamp = pt_tz.localize(datetime(2026, 1, 28, 10, 0, 0))
        await detector._generate_alert(
            level_name="PrevHigh",
            level_price=6025.0,
            direction="bearish",
            touch_price=6025.0,
            timestamp=timestamp,
        )

        detector.alert_service.store_trade_alert.assert_called_once()
        call_kwargs = detector.alert_service.store_trade_alert.call_args
        assert call_kwargs.kwargs["publish_event"] is False

    @pytest.mark.asyncio
    async def test_publish_event_true_passes_true(
        self, mock_db_pool, basic_config, mock_repos, pt_tz
    ):
        """Live detector (publish_event=True) should forward True to store."""
        detector = LevelTouchDetector(
            db_pool=mock_db_pool,
            ticker="SPX",
            config=basic_config,
            publish_event=True,
        )
        detector.repos = mock_repos
        detector.alert_service = AsyncMock()
        detector.alert_service.store_trade_alert = AsyncMock(return_value=("alert-id", True))

        timestamp = pt_tz.localize(datetime(2026, 1, 28, 10, 0, 0))
        await detector._generate_alert(
            level_name="PrevLow",
            level_price=5975.0,
            direction="bullish",
            touch_price=5975.0,
            timestamp=timestamp,
        )

        call_kwargs = detector.alert_service.store_trade_alert.call_args
        assert call_kwargs.kwargs["publish_event"] is True


# =============================================================================
# Tests: Edge Cases
# =============================================================================


class TestEdgeCases:
    """Test edge cases and unusual scenarios."""

    def test_level_without_high_or_low_in_name(self, detector):
        """Level name without 'High' or 'Low' should return None."""
        detector._session = SessionState(
            date=date(2026, 1, 28),
            session_open_price=6000.0,
            touched_levels=set(),
            level_prices={"VWAP": 6025.0},
        )

        result = detector._check_level_touch(
            level_name="VWAP",  # No High/Low in name
            level_price=6025.0,
            current_price=6025.0,
            session_open=6000.0,
        )

        assert result is None  # Can't determine direction

    def test_session_open_equals_level_price(self, detector):
        """Session open at level price - travel is 0."""
        detector._session = SessionState(
            date=date(2026, 1, 28),
            session_open_price=6025.0,  # Opened exactly at high
            touched_levels=set(),
            level_prices={"PrevHigh": 6025.0},
        )

        result = detector._check_level_touch(
            level_name="PrevHigh",
            level_price=6025.0,
            current_price=6025.0,
            session_open=6025.0,  # 0 travel
        )

        assert result is None  # Insufficient travel

    def test_price_overshoots_level(self, detector):
        """Price overshoots level by more than threshold - no touch."""
        detector._session = SessionState(
            date=date(2026, 1, 28),
            session_open_price=6000.0,
            touched_levels=set(),
            level_prices={"PrevHigh": 6025.0},
        )

        result = detector._check_level_touch(
            level_name="PrevHigh",
            level_price=6025.0,
            current_price=6030.0,  # 5 pts past high (> 0.5 threshold)
            session_open=6000.0,
        )

        assert result is None

    @pytest.mark.asyncio
    async def test_level_not_in_config(self, detector, pt_tz, mock_repos):
        """Level not in config.levels should be ignored."""
        mock_repos.levels.get_current_levels.return_value = [
            {"name": "VWAP", "price": Decimal("6025.0")},  # Not in config
        ]

        detector._session = SessionState(
            date=date(2026, 1, 28),
            session_open_price=6000.0,
            touched_levels=set(),
            level_prices={},  # VWAP not loaded because not in config
        )

        timestamp = pt_tz.localize(datetime(2026, 1, 28, 10, 0, 0))

        with patch.object(detector, "_generate_alert", new_callable=AsyncMock) as mock_gen:
            result = await detector.handle_price_update(
                ticker="SPX",
                price=6025.0,
                timestamp=timestamp,
            )

        assert result is None
        mock_gen.assert_not_called()
