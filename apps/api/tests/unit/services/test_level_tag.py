"""Tests for the ON key level tag gate."""

from services.trading._level_tag import check_level_tag, is_on_session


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
    """Tests for check_level_tag function."""

    LEVELS = {
        "prior_rth_high": {"price": 25000.0, "display_name": "Prior RTH High", "created_at": ""},
        "prior_rth_low": {"price": 24800.0, "display_name": "Prior RTH Low", "created_at": ""},
        "settlement": {"price": 24900.0, "display_name": "Settlement", "created_at": ""},
        "prior_halfback": {"price": 24850.0, "display_name": "Halfback", "created_at": ""},
        "rvw_d": {"price": 24950.0, "display_name": "Daily VWAP", "created_at": ""},
    }

    def test_bearish_tags_level_above(self):
        """Bearish alert at/above prior_rth_high should tag it."""
        result = check_level_tag(25005.0, "bearish", self.LEVELS, 15.0)
        assert result is not None
        assert result["level"] == "prior_rth_high"
        assert result["overshoot"] == 5.0

    def test_bearish_exact_touch(self):
        """Bearish alert exactly at level = 0 overshoot."""
        result = check_level_tag(25000.0, "bearish", self.LEVELS, 15.0)
        assert result is not None
        assert result["level"] == "prior_rth_high"
        assert result["overshoot"] == 0.0

    def test_bearish_overshoot_within_buffer(self):
        """Bearish 14pts past level = within 15pt buffer."""
        result = check_level_tag(25014.0, "bearish", self.LEVELS, 15.0)
        assert result is not None
        assert result["overshoot"] == 14.0

    def test_bearish_overshoot_exceeds_buffer(self):
        """Bearish 20pts past level = exceeds 15pt buffer."""
        result = check_level_tag(25020.0, "bearish", self.LEVELS, 15.0)
        # Should still tag settlement (25020 - 24900 = 120 > 15) — no, too far
        # Actually all levels are below 25020 by more than 15... check
        # prior_rth_high = 25000, overshoot = 20 > 15 → skip
        # settlement = 24900, overshoot = 120 > 15 → skip
        assert result is None

    def test_bearish_does_not_tag_level_below(self):
        """Bearish alert below all levels → no tag."""
        result = check_level_tag(24700.0, "bearish", self.LEVELS, 15.0)
        assert result is None

    def test_bullish_tags_level_below(self):
        """Bullish alert at/below prior_rth_low should tag it."""
        result = check_level_tag(24795.0, "bullish", self.LEVELS, 15.0)
        assert result is not None
        assert result["level"] == "prior_rth_low"
        assert result["overshoot"] == 5.0

    def test_bullish_exact_touch(self):
        result = check_level_tag(24800.0, "bullish", self.LEVELS, 15.0)
        assert result is not None
        assert result["level"] == "prior_rth_low"
        assert result["overshoot"] == 0.0

    def test_bullish_does_not_tag_level_above(self):
        """Bullish alert above all levels → no tag."""
        result = check_level_tag(25100.0, "bullish", self.LEVELS, 15.0)
        assert result is None

    def test_picks_smallest_overshoot(self):
        """When multiple levels are tagged, pick the one with smallest overshoot."""
        # Bearish at 24905 tags settlement (24900, overshoot=5) and halfback (24850, overshoot=55>15)
        result = check_level_tag(24905.0, "bearish", self.LEVELS, 15.0)
        assert result is not None
        assert result["level"] == "settlement"
        assert result["overshoot"] == 5.0

    def test_ignores_non_target_levels(self):
        """Levels not in LEVEL_TAG_LEVELS (e.g., rvw_d) should be ignored."""
        # Only rvw_d (24950) would be taggable for bearish at 24955, but it's not a target level
        levels = {"rvw_d": {"price": 24955.0, "display_name": "VWAP", "created_at": ""}}
        result = check_level_tag(24960.0, "bearish", levels, 15.0)
        assert result is None

    def test_supports_plain_float_levels(self):
        """Should work with dict[str, float] format too."""
        levels = {"settlement": 24900.0, "prior_rth_high": 25000.0}
        result = check_level_tag(24895.0, "bullish", levels, 15.0)
        assert result is not None
        assert result["level"] == "settlement"

    def test_empty_levels(self):
        result = check_level_tag(25000.0, "bearish", {}, 15.0)
        assert result is None

    def test_zero_buffer(self):
        """With 0 buffer, only exact touches count."""
        result = check_level_tag(25000.0, "bearish", self.LEVELS, 0.0)
        assert result is not None
        assert result["overshoot"] == 0.0

        result = check_level_tag(25001.0, "bearish", self.LEVELS, 0.0)
        assert result is None
