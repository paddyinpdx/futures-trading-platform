"""Tests for the ON key level tag gate."""

from datetime import datetime, timezone

from services.trading._level_tag import check_level_tag, is_on_session


def _candle(price: float) -> tuple[datetime, float, float, float, float]:
    """Create a 5m candle where O=H=L=C=price (single-price candle)."""
    ts = datetime(2026, 1, 15, 20, 0, tzinfo=timezone.utc)
    return (ts, price, price, price, price)


def _candle_range(high: float, low: float) -> tuple[datetime, float, float, float, float]:
    """Create a 5m candle with specified high and low."""
    ts = datetime(2026, 1, 15, 20, 0, tzinfo=timezone.utc)
    mid = (high + low) / 2
    return (ts, mid, high, low, mid)


class TestIsOnSession:
    def test_on_session_evening(self):
        assert is_on_session(15, 0) is True
        assert is_on_session(18, 30) is True
        assert is_on_session(23, 59) is True

    def test_on_session_early_morning(self):
        assert is_on_session(0, 0) is True
        assert is_on_session(3, 45) is True
        assert is_on_session(6, 29) is True

    def test_not_on_session(self):
        assert is_on_session(6, 30) is False
        assert is_on_session(7, 0) is False
        assert is_on_session(12, 0) is False
        assert is_on_session(13, 0) is False
        assert is_on_session(14, 59) is False


class TestCheckLevelTag:
    """Tests for check_level_tag function.

    The function checks if recent candle highs/lows reached a structural level,
    AND that the alert price confirms the reversal direction (bearish alert below
    the level, bullish alert above).
    """

    LEVELS = {
        "prior_rth_high": {"price": 25000.0, "display_name": "Prior RTH High", "created_at": ""},
        "prior_rth_low": {"price": 24800.0, "display_name": "Prior RTH Low", "created_at": ""},
        "settlement": {"price": 24900.0, "display_name": "Settlement", "created_at": ""},
        "prior_halfback": {"price": 24850.0, "display_name": "Halfback", "created_at": ""},
        "rvw_d": {"price": 24950.0, "display_name": "Daily VWAP", "created_at": ""},
    }

    def test_bearish_candle_swept_level(self):
        """Bearish: candle high reached level, alert price below level → tag."""
        candles = [_candle_range(high=25005.0, low=24980.0)]
        result = check_level_tag(24990.0, "bearish", self.LEVELS, 15.0, 5.0, candles)
        assert result is not None
        assert result["level"] == "prior_rth_high"
        assert result["distance"] == 5.0

    def test_bearish_alert_above_level_no_tag(self):
        """Bearish: candle swept level but alert price is above it → no tag."""
        candles = [_candle_range(high=25010.0, low=25002.0)]
        result = check_level_tag(25002.0, "bearish", self.LEVELS, 15.0, 5.0, candles)
        assert result is None

    def test_bearish_candle_within_tag_buffer(self):
        """Bearish: candle high didn't reach level but within tag_buffer → tag."""
        # Level at 25000, candle high at 24997 (3pts away), tag_buffer=5
        candles = [_candle_range(high=24997.0, low=24980.0)]
        result = check_level_tag(24980.0, "bearish", self.LEVELS, 15.0, 5.0, candles)
        assert result is not None
        assert result["level"] == "prior_rth_high"

    def test_bearish_candle_outside_tag_buffer(self):
        """Bearish: candle high too far from level → no tag."""
        # Level at 25000, candle high at 24990 (10pts away), tag_buffer=5
        candles = [_candle_range(high=24990.0, low=24970.0)]
        result = check_level_tag(24970.0, "bearish", self.LEVELS, 15.0, 5.0, candles)
        assert result is None

    def test_bearish_overshoot_within_buffer(self):
        """Bearish: candle overshot level by 14pts, within 15pt buffer."""
        candles = [_candle_range(high=25014.0, low=24990.0)]
        result = check_level_tag(24990.0, "bearish", self.LEVELS, 15.0, 5.0, candles)
        assert result is not None
        assert result["distance"] == 14.0

    def test_bearish_overshoot_exceeds_buffer(self):
        """Bearish: candle overshot level by 20pts, exceeds 15pt buffer."""
        candles = [_candle_range(high=25020.0, low=24990.0)]
        result = check_level_tag(24990.0, "bearish", self.LEVELS, 15.0, 5.0, candles)
        assert result is None

    def test_bullish_candle_swept_level(self):
        """Bullish: candle low reached level, alert price above level → tag."""
        candles = [_candle_range(high=24820.0, low=24795.0)]
        result = check_level_tag(24810.0, "bullish", self.LEVELS, 15.0, 5.0, candles)
        assert result is not None
        assert result["level"] == "prior_rth_low"
        assert result["distance"] == 5.0

    def test_bullish_alert_below_level_no_tag(self):
        """Bullish: candle swept level but alert price is below it → no tag."""
        candles = [_candle_range(high=24810.0, low=24790.0)]
        result = check_level_tag(24790.0, "bullish", self.LEVELS, 15.0, 5.0, candles)
        assert result is None

    def test_bullish_candle_within_tag_buffer(self):
        """Bullish: candle low didn't reach level but within tag_buffer → tag."""
        # Level at 24800, candle low at 24803 (3pts away), tag_buffer=5
        candles = [_candle_range(high=24830.0, low=24803.0)]
        result = check_level_tag(24830.0, "bullish", self.LEVELS, 15.0, 5.0, candles)
        assert result is not None
        assert result["level"] == "prior_rth_low"

    def test_multiple_candles_uses_extreme(self):
        """Uses max high across candles for bearish, min low for bullish."""
        # Three candles, only the second one reached the level
        c1 = _candle_range(high=24990.0, low=24970.0)
        c2 = _candle_range(high=25005.0, low=24985.0)
        c3 = _candle_range(high=24995.0, low=24975.0)
        result = check_level_tag(24990.0, "bearish", self.LEVELS, 15.0, 5.0, [c1, c2, c3])
        assert result is not None
        assert result["level"] == "prior_rth_high"

    def test_picks_smallest_distance(self):
        """When multiple levels are tagged, pick smallest distance."""
        # Candle sweeps both settlement (24900) and halfback (24850)
        candles = [_candle_range(high=24910.0, low=24840.0)]
        # Alert at 24880 (below both levels, confirming bearish)
        result = check_level_tag(24880.0, "bearish", self.LEVELS, 15.0, 5.0, candles)
        assert result is not None
        assert result["level"] == "settlement"  # 24910 - 24900 = 10pts vs 24910 - 24850 = 60pts

    def test_ignores_non_target_levels(self):
        """Levels not in LEVEL_TAG_LEVELS (e.g., rvw_d) should be ignored."""
        levels = {"rvw_d": {"price": 24955.0, "display_name": "VWAP", "created_at": ""}}
        candles = [_candle_range(high=24960.0, low=24940.0)]
        result = check_level_tag(24940.0, "bearish", levels, 15.0, 5.0, candles)
        assert result is None

    def test_supports_plain_float_levels(self):
        """Should work with dict[str, float] format too."""
        levels = {"settlement": 24900.0, "prior_rth_high": 25000.0}
        candles = [_candle_range(high=24920.0, low=24890.0)]
        result = check_level_tag(24920.0, "bullish", levels, 15.0, 5.0, candles)
        assert result is not None
        assert result["level"] == "settlement"

    def test_empty_levels(self):
        candles = [_candle(25000.0)]
        result = check_level_tag(25000.0, "bearish", {}, 15.0, 5.0, candles)
        assert result is None

    def test_empty_candles(self):
        result = check_level_tag(25000.0, "bearish", self.LEVELS, 15.0, 5.0, [])
        assert result is None

    def test_zero_buffers(self):
        """With 0 buffers, only exact candle touch + alert reversal counts."""
        candles = [_candle(25000.0)]
        # Alert at 24999 (below level, bearish confirmed)
        result = check_level_tag(24999.0, "bearish", self.LEVELS, 0.0, 0.0, candles)
        assert result is not None
        assert result["distance"] == 0.0

        # 1pt overshoot with 0 buffer → no tag
        candles = [_candle(25001.0)]
        result = check_level_tag(24999.0, "bearish", self.LEVELS, 0.0, 0.0, candles)
        assert result is None
