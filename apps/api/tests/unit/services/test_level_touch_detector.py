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
        levels=["prior_rth_high", "prior_rth_low"],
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
            level_prices={"prior_rth_high": 6025.0},  # High at 6025
        )

        # Price at 6025 = traveled +25 from open (> 20 min travel)
        result = detector._check_level_touch(
            level_name="prior_rth_high",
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
            level_prices={"prior_rth_high": 6025.0},  # High at 6025
        )

        # Only traveled 5 pts (need 20)
        result = detector._check_level_touch(
            level_name="prior_rth_high",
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
            level_prices={"prior_rth_low": 6025.0},  # Low at 6025
        )

        # Price at 6025 = traveled -25 from open (> 20 min travel)
        result = detector._check_level_touch(
            level_name="prior_rth_low",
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
            level_prices={"prior_rth_low": 6025.0},  # Low at 6025
        )

        # Only traveled 5 pts down (need 20)
        result = detector._check_level_touch(
            level_name="prior_rth_low",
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
            level_prices={"prior_rth_high": 6025.0},
        )

        # Price at 6024.7 = 0.3 pts from high (within 0.5 threshold)
        result = detector._check_level_touch(
            level_name="prior_rth_high",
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
            level_prices={"prior_rth_high": 6025.0},
        )

        # Price at 6024.0 = 1.0 pts from high (outside 0.5 threshold)
        result = detector._check_level_touch(
            level_name="prior_rth_high",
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
            {"name": "prior_rth_high", "price": Decimal("6025.0")},
        ]

        detector._session = SessionState(
            date=date(2026, 1, 28),
            session_open_price=6000.0,
            touched_levels={"prior_rth_high"},  # Already touched!
            level_prices={"prior_rth_high": 6025.0},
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
            {"name": "prior_rth_high", "price": Decimal("6050.0")},
            {"name": "prior_rth_low", "price": Decimal("5975.0")},
        ]

        detector._session = SessionState(
            date=date(2026, 1, 28),
            session_open_price=6000.0,
            touched_levels={"prior_rth_high"},  # High already touched
            level_prices={"prior_rth_high": 6050.0, "prior_rth_low": 5975.0},
        )

        timestamp = pt_tz.localize(datetime(2026, 1, 28, 11, 0, 0))

        with patch.object(detector, "_generate_alert", new_callable=AsyncMock) as mock_gen:
            result = await detector.handle_price_update(
                ticker="SPX",
                price=5975.0,  # At PrevLow
                timestamp=timestamp,
            )

        assert result == "prior_rth_low"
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
            {"name": "prior_rth_high", "price": Decimal("6025.0")},
        ]

        # Day 1 - touched PrevHigh
        detector._session = SessionState(
            date=date(2026, 1, 27),
            session_open_price=6000.0,
            touched_levels={"prior_rth_high"},
            level_prices={"prior_rth_high": 6025.0},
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
            {"name": "prior_rth_high", "price": Decimal("6050.0")},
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
            level_prices={"prior_rth_high": 6025.0},
        )

        result = detector._check_level_touch(
            level_name="prior_rth_high",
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
            level_prices={"prior_rth_low": 6025.0},
        )

        result = detector._check_level_touch(
            level_name="prior_rth_low",
            level_price=6025.0,
            current_price=6025.0,
            session_open=6050.0,
        )

        assert result == "bullish"

    def test_on_low_generates_bullish(self, detector):
        """on_low (has 'low') should generate bullish."""
        detector._session = SessionState(
            date=date(2026, 1, 28),
            session_open_price=6050.0,
            touched_levels=set(),
            level_prices={"on_low": 6025.0},
        )

        result = detector._check_level_touch(
            level_name="on_low",
            level_price=6025.0,
            current_price=6025.0,
            session_open=6050.0,
        )

        assert result == "bullish"

    def test_on_high_generates_bearish(self, detector):
        """on_high (has 'high') should generate bearish."""
        detector._session = SessionState(
            date=date(2026, 1, 28),
            session_open_price=6000.0,
            touched_levels=set(),
            level_prices={"on_high": 6025.0},
        )

        result = detector._check_level_touch(
            level_name="on_high",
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
        detector._session = SessionState(
            date=date(2026, 1, 28),
            session_open_price=6000.0,
            touched_levels=set(),
            level_prices={"prior_rth_high": 6025.0},
            level_display_names={"prior_rth_high": "Prior RTH High"},
        )

        timestamp = pt_tz.localize(datetime(2026, 1, 28, 10, 0, 0))
        await detector._generate_alert(
            level_name="prior_rth_high",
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
        detector._session = SessionState(
            date=date(2026, 1, 28),
            session_open_price=6050.0,
            touched_levels=set(),
            level_prices={"prior_rth_low": 5975.0},
            level_display_names={"prior_rth_low": "Prior RTH Low"},
        )

        timestamp = pt_tz.localize(datetime(2026, 1, 28, 10, 0, 0))
        await detector._generate_alert(
            level_name="prior_rth_low",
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

    def test_neutral_level_approached_from_below(self, detector):
        """Neutral level (e.g., settlement) approached from below → bearish."""
        detector._session = SessionState(
            date=date(2026, 1, 28),
            session_open_price=6000.0,
            touched_levels=set(),
            level_prices={"settlement": 6025.0},
        )

        result = detector._check_level_touch(
            level_name="settlement",
            level_price=6025.0,
            current_price=6025.0,  # Price traveled up from 6000 to 6025
            session_open=6000.0,
        )

        assert result == "bearish"  # Approached from below = resistance

    def test_neutral_level_approached_from_above(self, detector):
        """Neutral level (e.g., settlement) approached from above → bullish."""
        detector._session = SessionState(
            date=date(2026, 1, 28),
            session_open_price=6050.0,
            touched_levels=set(),
            level_prices={"settlement": 6025.0},
        )

        result = detector._check_level_touch(
            level_name="settlement",
            level_price=6025.0,
            current_price=6025.0,  # Price traveled down from 6050 to 6025
            session_open=6050.0,
        )

        assert result == "bullish"  # Approached from above = support

    def test_neutral_level_insufficient_travel(self, detector):
        """Neutral level with insufficient travel should return None."""
        detector._session = SessionState(
            date=date(2026, 1, 28),
            session_open_price=6020.0,
            touched_levels=set(),
            level_prices={"settlement": 6025.0},
        )

        result = detector._check_level_touch(
            level_name="settlement",
            level_price=6025.0,
            current_price=6025.0,  # Only 5 pts travel (need 20)
            session_open=6020.0,
        )

        assert result is None

    def test_session_open_equals_level_price(self, detector):
        """Session open at level price - travel is 0."""
        detector._session = SessionState(
            date=date(2026, 1, 28),
            session_open_price=6025.0,  # Opened exactly at high
            touched_levels=set(),
            level_prices={"prior_rth_high": 6025.0},
        )

        result = detector._check_level_touch(
            level_name="prior_rth_high",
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
            level_prices={"prior_rth_high": 6025.0},
        )

        result = detector._check_level_touch(
            level_name="prior_rth_high",
            level_price=6025.0,
            current_price=6030.0,  # 5 pts past high (> 0.5 threshold)
            session_open=6000.0,
        )

        assert result is None


# =============================================================================
# Tests: Realistic MES Data (Feb 20, 2026)
# =============================================================================


class TestLevelTouchWithRealisticData:
    """
    Test level touch detection using real MES price/level data from Feb 20, 2026.

    Known prices:
    - Session open (midnight PT): 6893.00
    - prior_rth_high: 6894.50
    - prior_rth_low: 6847.50
    - on_high: 6904.75
    - on_low: 6847.75
    - settlement: 6878.00

    This verifies the travel filter and touch threshold work correctly
    with real-world level distances.
    """

    LEVELS = {
        "prior_rth_high": 6894.50,
        "prior_rth_low": 6847.50,
        "on_high": 6904.75,
        "on_low": 6847.75,
        "settlement": 6878.00,
    }
    SESSION_OPEN = 6893.00

    @pytest.fixture
    def mes_detector(self, mock_db_pool, mock_repos):
        """Create detector configured for MES with real levels."""
        config = LevelTouchConfig(
            enabled=True,
            levels=list(self.LEVELS.keys()),
            min_travel_points=20.0,
            touch_threshold_points=0.5,
        )
        d = LevelTouchDetector(
            db_pool=mock_db_pool,
            ticker="MES",
            config=config,
        )
        d.repos = mock_repos
        return d

    @pytest.fixture
    def session_with_levels(self):
        """Session state with real Feb 20 levels and midnight PT open."""
        return SessionState(
            date=date(2026, 2, 20),
            session_open_price=self.SESSION_OPEN,
            touched_levels=set(),
            level_prices=dict(self.LEVELS),
        )

    def test_touch_on_low_at_exact_threshold(self, mes_detector, session_with_levels):
        """on_low @ 6847.75, price 6848.25 → distance 0.50 (exactly at threshold) → touch."""
        mes_detector._session = session_with_levels

        # session_open=6893.00, on_low=6847.75 → travel = 6893.00 - 6847.75 = 45.25 > 20 ✓
        # distance = 6848.25 - 6847.75 = 0.50 ≤ 0.50 ✓
        result = mes_detector._check_level_touch(
            level_name="on_low",
            level_price=6847.75,
            current_price=6848.25,
            session_open=self.SESSION_OPEN,
        )

        assert result == "bullish"  # Support touch = bullish reversal

    def test_no_touch_on_low_outside_threshold(self, mes_detector, session_with_levels):
        """on_low @ 6847.75, price 6848.50 → distance 0.75 (> 0.50) → no touch."""
        mes_detector._session = session_with_levels

        result = mes_detector._check_level_touch(
            level_name="on_low",
            level_price=6847.75,
            current_price=6848.50,
            session_open=self.SESSION_OPEN,
        )

        assert result is None

    def test_travel_filter_blocks_prior_rth_high(self, mes_detector, session_with_levels):
        """prior_rth_high @ 6894.50, open 6893.00 → travel 1.50 pts < 20 → blocked."""
        mes_detector._session = session_with_levels

        # Travel = 6894.50 - 6893.00 = 1.50 < 20 → insufficient
        result = mes_detector._check_level_touch(
            level_name="prior_rth_high",
            level_price=6894.50,
            current_price=6894.50,  # Touching the level
            session_open=self.SESSION_OPEN,
        )

        assert result is None  # Blocked by travel filter

    def test_travel_filter_blocks_on_high(self, mes_detector, session_with_levels):
        """on_high @ 6904.75, open 6893.00 → travel 11.75 pts < 20 → blocked."""
        mes_detector._session = session_with_levels

        result = mes_detector._check_level_touch(
            level_name="on_high",
            level_price=6904.75,
            current_price=6904.75,
            session_open=self.SESSION_OPEN,
        )

        assert result is None

    def test_travel_filter_blocks_settlement(self, mes_detector, session_with_levels):
        """settlement @ 6878.00, open 6893.00 → travel down 15 pts < 20 → blocked."""
        mes_detector._session = session_with_levels

        # Settlement is neutral; price is below open → traveled down
        # travel = 6893.00 - 6878.00 = 15.00 < 20 → insufficient
        result = mes_detector._check_level_touch(
            level_name="settlement",
            level_price=6878.00,
            current_price=6878.00,
            session_open=self.SESSION_OPEN,
        )

        assert result is None

    def test_settlement_touch_with_sufficient_travel(self, mes_detector):
        """Settlement with higher open → enough travel → bullish touch."""
        mes_detector._session = SessionState(
            date=date(2026, 2, 20),
            session_open_price=6900.0,  # 22 pts above settlement
            touched_levels=set(),
            level_prices={"settlement": 6878.00},
        )

        # travel = 6900.00 - 6878.00 = 22.00 > 20 ✓
        result = mes_detector._check_level_touch(
            level_name="settlement",
            level_price=6878.00,
            current_price=6878.25,  # 0.25 pts away, within threshold
            session_open=6900.0,
        )

        assert result == "bullish"  # Approached from above = support

    def test_session_open_determines_travel_baseline(self, mes_detector):
        """Travel is measured from session_open, not midnight or any other reference."""
        # With session_open at 6860, travel to on_low (6847.75) = 12.25 < 20
        mes_detector._session = SessionState(
            date=date(2026, 2, 20),
            session_open_price=6860.0,
            touched_levels=set(),
            level_prices={"on_low": 6847.75},
        )

        result = mes_detector._check_level_touch(
            level_name="on_low",
            level_price=6847.75,
            current_price=6848.00,
            session_open=6860.0,
        )

        assert result is None  # 12.25 pts travel < 20

        # With higher session_open, same level now has enough travel
        mes_detector._session.session_open_price = 6870.0

        result = mes_detector._check_level_touch(
            level_name="on_low",
            level_price=6847.75,
            current_price=6848.00,
            session_open=6870.0,
        )

        assert result == "bullish"  # 22.25 pts travel > 20

    def test_prior_rth_low_barely_blocked_by_distance(self, mes_detector, session_with_levels):
        """prior_rth_low @ 6847.50, closest approach 6848.25 → distance 0.75 → blocked."""
        mes_detector._session = session_with_levels

        # Travel = 6893.00 - 6847.50 = 45.50 > 20 ✓ (enough travel)
        # Distance = 6848.25 - 6847.50 = 0.75 > 0.50 ✗ (outside threshold)
        result = mes_detector._check_level_touch(
            level_name="prior_rth_low",
            level_price=6847.50,
            current_price=6848.25,
            session_open=self.SESSION_OPEN,
        )

        assert result is None  # Travel OK, but distance too far

    @pytest.mark.asyncio
    async def test_full_price_sequence_with_midnight_open(self, mes_detector, mock_repos, pt_tz):
        """Full handle_price_update flow: midnight open, then prices declining to on_low."""
        mock_repos.levels.get_current_levels.return_value = [
            {"name": "prior_rth_high", "price": Decimal("6894.50")},
            {"name": "prior_rth_low", "price": Decimal("6847.50")},
            {"name": "on_high", "price": Decimal("6904.75")},
            {"name": "on_low", "price": Decimal("6847.75")},
            {"name": "settlement", "price": Decimal("6878.00")},
        ]

        # First price at midnight PT → sets session open
        ts1 = pt_tz.localize(datetime(2026, 2, 20, 0, 0, 0))
        result = await mes_detector.handle_price_update("MES", 6893.00, ts1)
        assert result is None  # Session init, open price set on next call

        # Second price → becomes session open (first call inits session, second sets open)
        ts2 = pt_tz.localize(datetime(2026, 2, 20, 0, 0, 5))
        result = await mes_detector.handle_price_update("MES", 6893.00, ts2)
        assert result is None  # Session open set, no touch yet

        # Price declining but not near any level
        ts3 = pt_tz.localize(datetime(2026, 2, 20, 2, 0, 0))
        result = await mes_detector.handle_price_update("MES", 6870.00, ts3)
        assert result is None

        # Price reaches on_low threshold (6847.75 + 0.50 = 6848.25)
        ts4 = pt_tz.localize(datetime(2026, 2, 20, 4, 30, 0))

        with patch.object(mes_detector, "_generate_alert", new_callable=AsyncMock) as mock_gen:
            result = await mes_detector.handle_price_update("MES", 6848.25, ts4)

        assert result == "on_low"
        mock_gen.assert_called_once()
        # Verify direction is bullish (support touch)
        call_kwargs = mock_gen.call_args
        assert call_kwargs.kwargs["direction"] == "bullish"

    @pytest.mark.asyncio
    async def test_midnight_open_blocks_most_levels(self, mes_detector, mock_repos, pt_tz):
        """With midnight open at 6893.00, most levels lack sufficient travel."""
        mock_repos.levels.get_current_levels.return_value = [
            {"name": "prior_rth_high", "price": Decimal("6894.50")},
            {"name": "on_high", "price": Decimal("6904.75")},
            {"name": "settlement", "price": Decimal("6878.00")},
        ]
        mes_detector.config.levels = ["prior_rth_high", "on_high", "settlement"]

        # Init + set session open
        ts1 = pt_tz.localize(datetime(2026, 2, 20, 0, 0, 0))
        await mes_detector.handle_price_update("MES", 6893.00, ts1)
        ts2 = pt_tz.localize(datetime(2026, 2, 20, 0, 0, 5))
        await mes_detector.handle_price_update("MES", 6893.00, ts2)

        # Touch prior_rth_high → travel = 1.5 < 20 → blocked
        ts3 = pt_tz.localize(datetime(2026, 2, 20, 1, 0, 0))
        with patch.object(mes_detector, "_generate_alert", new_callable=AsyncMock) as mock_gen:
            result = await mes_detector.handle_price_update("MES", 6894.50, ts3)
        assert result is None
        mock_gen.assert_not_called()

        # Touch settlement → travel = 15 < 20 → blocked
        ts4 = pt_tz.localize(datetime(2026, 2, 20, 2, 0, 0))
        with patch.object(mes_detector, "_generate_alert", new_callable=AsyncMock) as mock_gen:
            result = await mes_detector.handle_price_update("MES", 6878.00, ts4)
        assert result is None
        mock_gen.assert_not_called()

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
