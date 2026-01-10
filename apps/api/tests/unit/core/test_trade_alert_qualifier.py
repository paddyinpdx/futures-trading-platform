"""
Unit tests for TradeAlertQualifier.

Tests the trade alert qualification pipeline that processes all trade signals
through configurable rules for confidence adjustment, level context scoring,
time-of-day multipliers, and hard rejections.
"""

from datetime import datetime, time

import pytest
import pytz

# Skip if pydantic not installed (required by core modules via schemas)
pydantic = pytest.importorskip(
    "pydantic", reason="pydantic required for trade_alert_qualifier tests"
)

from core.trade_alert_qualifier import (
    QualificationConstants as C,
    TradeAlertQualificationResult,
    TradeAlertQualifier,
)


@pytest.fixture
def base_config():
    """Minimal config for testing."""
    return {
        "min_confidence": 65,
        "stop_loss_pct": 30,
        "profit_target_pct": 50,
        "level_context": {
            "threshold": 5,
            "resistance_penalty": 0.5,
            "max_bonus": 25,
            "max_penalty": -25,
            "weights": {
                "vwap": 6,
                "poc": 6,
                "prior_rth_high": 10,
                "prior_rth_low": 10,
                "settlement": 8,
            },
        },
        "proximity": {
            "max_distance": 5,
            "near_support": 15,
            "near_resistance": 15,
            "into_resistance": -20,
            "into_support": -20,
            "support_stop_modifier": -10,
            "resistance_stop_modifier": -10,
        },
        "hard_rejections": {
            "bullish_at_resistance_distance": 2,
            "bearish_at_support_distance": 2,
        },
        "time_adjustments": {
            "lunch_doldrums_multiplier": 0.85,
            "unfavorable_stop_modifier": 5,
        },
        "fvg": {"in_zone_bonus": 10},
        "conditions": {
            "min_volatility_percentile": 25,
            "freight_train_penalty": -25,
            "opinion_boost": {"prime": 20, "developing": 10, "weak": -15},
            "overextension_boost": {"extreme": 15, "high": 10},
            "deceleration_boost": 10,
        },
    }


@pytest.fixture
def qualifier(base_config):
    """Create a qualifier instance with base config."""
    tz = pytz.timezone("America/Los_Angeles")
    return TradeAlertQualifier(base_config, tz)


@pytest.fixture
def sample_levels():
    """Sample levels for testing."""
    return {
        "vwap": {"price": 6000.0, "display_name": "VWAP"},
        "poc": {"price": 6010.0, "display_name": "POC"},
        "prior_rth_high": {"price": 6050.0, "display_name": "Prior RTH High"},
        "prior_rth_low": {"price": 5950.0, "display_name": "Prior RTH Low"},
        "settlement": {"price": 5990.0, "display_name": "Settlement"},
    }


class TestQualificationConstants:
    """Tests for QualificationConstants values."""

    def test_time_boundaries_are_valid(self):
        """Time boundaries should be ordered correctly."""
        assert C.MARKET_OPEN < C.OPENING_HOUR_END
        assert C.OPENING_HOUR_END < C.DOLDRUMS_START
        assert C.DOLDRUMS_START < C.DOLDRUMS_END
        assert C.DOLDRUMS_END < C.POWER_HOUR_START
        assert C.POWER_HOUR_START < C.MARKET_CLOSE

    def test_multipliers_have_correct_range(self):
        """Time multipliers should be in valid range."""
        assert 0 < C.MULTIPLIER_PRE_POST_MARKET <= 1.0
        assert C.MULTIPLIER_NORMAL == 1.0
        assert C.MULTIPLIER_OPENING_HOUR >= 1.0
        assert C.MULTIPLIER_POWER_HOUR >= C.MULTIPLIER_OPENING_HOUR

    def test_stop_target_clamps_are_ordered(self):
        """Stop/target clamps should have min < max."""
        assert C.MIN_STOP_LOSS_PCT < C.MAX_STOP_LOSS_PCT
        assert C.MIN_PROFIT_TARGET_PCT < C.MAX_PROFIT_TARGET_PCT


class TestTradeAlertQualificationResult:
    """Tests for TradeAlertQualificationResult dataclass."""

    def test_to_dict_returns_all_fields(self):
        """to_dict should return all fields."""
        result = TradeAlertQualificationResult(
            action="trade",
            confidence=80,
            original_confidence=70,
            stop_loss_pct=30,
            profit_target_pct=50,
            tags=["tag1", "tag2"],
            nearest_support={"name": "vwap", "price": 6000},
            confluence_count=3,
        )

        d = result.to_dict()

        assert d["action"] == "trade"
        assert d["confidence"] == 80
        assert d["original_confidence"] == 70
        assert d["tags"] == ["tag1", "tag2"]
        assert d["nearest_support"] == {"name": "vwap", "price": 6000}
        assert d["confluence_count"] == 3

    def test_skip_result_includes_reason(self):
        """Skip result should include skip_reason."""
        result = TradeAlertQualificationResult(
            action="skip",
            confidence=40,
            original_confidence=50,
            stop_loss_pct=30,
            profit_target_pct=50,
            skip_reason="low_volatility",
        )

        d = result.to_dict()
        assert d["action"] == "skip"
        assert d["skip_reason"] == "low_volatility"


class TestTimeMultiplier:
    """Tests for get_time_multiplier method."""

    def test_pre_market_returns_penalty(self, qualifier):
        """Before market open should return 0.5x multiplier."""
        et_tz = pytz.timezone("America/New_York")
        pre_market = et_tz.localize(datetime(2026, 1, 6, 8, 30))  # 8:30 AM ET

        multiplier = qualifier.get_time_multiplier(pre_market)

        assert multiplier == C.MULTIPLIER_PRE_POST_MARKET

    def test_post_market_returns_penalty(self, qualifier):
        """After market close should return 0.5x multiplier."""
        et_tz = pytz.timezone("America/New_York")
        post_market = et_tz.localize(datetime(2026, 1, 6, 16, 30))  # 4:30 PM ET

        multiplier = qualifier.get_time_multiplier(post_market)

        assert multiplier == C.MULTIPLIER_PRE_POST_MARKET

    def test_opening_hour_returns_boost(self, qualifier):
        """9:30-10:00 AM ET should return 1.2x multiplier."""
        et_tz = pytz.timezone("America/New_York")
        opening_hour = et_tz.localize(datetime(2026, 1, 6, 9, 45))  # 9:45 AM ET

        multiplier = qualifier.get_time_multiplier(opening_hour)

        assert multiplier == C.MULTIPLIER_OPENING_HOUR

    def test_power_hour_returns_highest_boost(self, qualifier):
        """3:00-4:00 PM ET should return 1.3x multiplier."""
        et_tz = pytz.timezone("America/New_York")
        power_hour = et_tz.localize(datetime(2026, 1, 6, 15, 30))  # 3:30 PM ET

        multiplier = qualifier.get_time_multiplier(power_hour)

        assert multiplier == C.MULTIPLIER_POWER_HOUR

    def test_doldrums_returns_configurable_penalty(self, qualifier):
        """12:00-1:30 PM ET should return configurable doldrums multiplier."""
        et_tz = pytz.timezone("America/New_York")
        lunch_time = et_tz.localize(datetime(2026, 1, 6, 12, 30))  # 12:30 PM ET

        multiplier = qualifier.get_time_multiplier(lunch_time)

        assert multiplier == 0.85  # From config

    def test_normal_hours_returns_neutral(self, qualifier):
        """10:00 AM - 12:00 PM ET should return 1.0x multiplier."""
        et_tz = pytz.timezone("America/New_York")
        normal_time = et_tz.localize(datetime(2026, 1, 6, 11, 0))  # 11:00 AM ET

        multiplier = qualifier.get_time_multiplier(normal_time)

        assert multiplier == C.MULTIPLIER_NORMAL

    def test_exact_market_open_is_opening_hour(self, qualifier):
        """Exactly 9:30 AM ET should be opening hour."""
        et_tz = pytz.timezone("America/New_York")
        market_open = et_tz.localize(datetime(2026, 1, 6, 9, 30))

        multiplier = qualifier.get_time_multiplier(market_open)

        assert multiplier == C.MULTIPLIER_OPENING_HOUR

    def test_exact_power_hour_start_is_power_hour(self, qualifier):
        """Exactly 3:00 PM ET should be power hour."""
        et_tz = pytz.timezone("America/New_York")
        power_start = et_tz.localize(datetime(2026, 1, 6, 15, 0))

        multiplier = qualifier.get_time_multiplier(power_start)

        assert multiplier == C.MULTIPLIER_POWER_HOUR


class TestLevelContext:
    """Tests for _calculate_level_context method."""

    def test_bullish_with_support_below_gets_bonus(self, qualifier):
        """Bullish signal with support levels below should get positive score."""
        levels = {
            "prior_rth_low": {"price": 5995.0, "display_name": "Prior Low"},
        }

        result = qualifier._calculate_level_context(6000.0, levels, "bullish")

        assert result["score"] > 0
        assert result["nearby_count"] == 1
        assert result["breakdown"][0]["role"] == "support"

    def test_bullish_with_resistance_above_gets_penalty(self, qualifier):
        """Bullish signal with resistance above should get negative score."""
        levels = {
            "prior_rth_high": {"price": 6002.0, "display_name": "Prior High"},
        }

        result = qualifier._calculate_level_context(6000.0, levels, "bullish")

        assert result["score"] < 0
        assert result["breakdown"][0]["role"] == "resistance"

    def test_bearish_with_resistance_above_gets_bonus(self, qualifier):
        """Bearish signal with resistance above should get positive score."""
        levels = {
            "prior_rth_high": {"price": 6002.0, "display_name": "Prior High"},
        }

        result = qualifier._calculate_level_context(6000.0, levels, "bearish")

        assert result["score"] > 0
        assert result["breakdown"][0]["role"] == "resistance"

    def test_bearish_with_support_below_gets_penalty(self, qualifier):
        """Bearish signal with support below should get negative score."""
        levels = {
            "prior_rth_low": {"price": 5997.0, "display_name": "Prior Low"},
        }

        result = qualifier._calculate_level_context(6000.0, levels, "bearish")

        assert result["score"] < 0
        assert result["breakdown"][0]["role"] == "support"

    def test_levels_outside_threshold_ignored(self, qualifier):
        """Levels beyond threshold distance should be ignored."""
        levels = {
            "prior_rth_high": {"price": 6100.0, "display_name": "Prior High"},  # 100 pts away
        }

        result = qualifier._calculate_level_context(6000.0, levels, "bullish")

        assert result["score"] == 0
        assert result["nearby_count"] == 0

    def test_score_capped_at_max_bonus(self, qualifier):
        """Score should not exceed max_bonus."""
        # Many supportive levels for bullish
        levels = {
            f"level_{i}": {"price": 5999.0 - i, "display_name": f"Level {i}"} for i in range(10)
        }
        # Need to add these to the config weights
        qualifier.level_weights = {f"level_{i}": 10 for i in range(10)}

        result = qualifier._calculate_level_context(6000.0, levels, "bullish")

        assert result["score"] <= 25  # max_bonus from config

    def test_score_capped_at_max_penalty(self, qualifier):
        """Score should not go below max_penalty."""
        # Many opposing levels for bullish (resistance above)
        levels = {
            f"level_{i}": {"price": 6001.0 + i, "display_name": f"Level {i}"} for i in range(10)
        }
        qualifier.level_weights = {f"level_{i}": 10 for i in range(10)}

        result = qualifier._calculate_level_context(6000.0, levels, "bullish")

        assert result["score"] >= -25  # max_penalty from config

    def test_handles_legacy_price_format(self, qualifier):
        """Should handle old format where level is just a price, not a dict."""
        levels = {
            "vwap": 5998.0,  # Direct price instead of dict
        }

        result = qualifier._calculate_level_context(6000.0, levels, "bullish")

        assert result["nearby_count"] == 1

    def test_breakdown_sorted_by_impact(self, qualifier):
        """Breakdown should be sorted by absolute contribution."""
        levels = {
            "prior_rth_high": {"price": 6002.0, "display_name": "High"},  # High weight
            "vwap": {"price": 6001.0, "display_name": "VWAP"},  # Lower weight
        }

        result = qualifier._calculate_level_context(6000.0, levels, "bullish")

        # prior_rth_high has weight 10, vwap has weight 6
        # Both are above price (resistance for bullish)
        assert len(result["breakdown"]) == 2
        assert abs(result["breakdown"][0]["contribution"]) >= abs(
            result["breakdown"][1]["contribution"]
        )


class TestFindNearestLevel:
    """Tests for _find_nearest_level method."""

    def test_finds_nearest_support_level(self, qualifier, sample_levels):
        """Should find the nearest support level."""
        result = qualifier._find_nearest_level(6000.0, sample_levels, "support", "bullish")

        assert result is not None
        # Prior RTH low at 5950 is 50 points away
        # Settlement at 5990 is 10 points away - nearest support
        assert result["name"] == "settlement"
        assert result["distance"] == 10.0

    def test_finds_nearest_resistance_level(self, qualifier, sample_levels):
        """Should find the nearest resistance level."""
        result = qualifier._find_nearest_level(6000.0, sample_levels, "resistance", "bullish")

        assert result is not None
        # POC at 6010, Prior RTH high at 6050
        # POC is also resistance (in RESISTANCE_LEVELS)
        assert result["name"] in ["poc", "settlement"]  # settlement is both

    def test_returns_none_when_no_levels(self, qualifier):
        """Should return None when no matching levels exist."""
        result = qualifier._find_nearest_level(6000.0, {}, "support", "bullish")

        assert result is None

    def test_indicates_side_correctly(self, qualifier, sample_levels):
        """Should indicate if level is above or below price."""
        result = qualifier._find_nearest_level(6000.0, sample_levels, "support", "bullish")

        # Settlement at 5990 is below price
        assert result["side"] == "above"  # Price is above the level

    def test_handles_dict_and_direct_price_formats(self, qualifier):
        """Should handle both dict format and direct price format."""
        levels = {
            "prior_rth_low": 5995.0,  # Direct price
            "settlement": {"price": 5998.0, "display_name": "Settlement"},  # Dict format
        }

        result = qualifier._find_nearest_level(6000.0, levels, "support", "bullish")

        # Settlement is closest (2 pts vs 5 pts)
        assert result["name"] == "settlement"


class TestFvgZones:
    """Tests for _check_fvg_zones method."""

    def test_in_aligned_bullish_zone_returns_zone(self, qualifier):
        """Price in bullish zone with bullish direction should return zone."""
        zones = [{"direction": "bullish", "top": 6010, "bottom": 5990, "filled": False}]

        result = qualifier._check_fvg_zones(6000.0, "bullish", zones)

        assert result is not None
        assert result["direction"] == "bullish"

    def test_in_aligned_bearish_zone_returns_zone(self, qualifier):
        """Price in bearish zone with bearish direction should return zone."""
        zones = [{"direction": "bearish", "top": 6010, "bottom": 5990, "filled": False}]

        result = qualifier._check_fvg_zones(6000.0, "bearish", zones)

        assert result is not None
        assert result["direction"] == "bearish"

    def test_in_opposing_zone_returns_none(self, qualifier):
        """Price in zone but wrong direction should return None."""
        zones = [{"direction": "bearish", "top": 6010, "bottom": 5990, "filled": False}]

        result = qualifier._check_fvg_zones(6000.0, "bullish", zones)

        assert result is None

    def test_filled_zone_returns_none(self, qualifier):
        """Filled zone should be ignored."""
        zones = [{"direction": "bullish", "top": 6010, "bottom": 5990, "filled": True}]

        result = qualifier._check_fvg_zones(6000.0, "bullish", zones)

        assert result is None

    def test_price_outside_zone_returns_none(self, qualifier):
        """Price outside zone boundaries should return None."""
        zones = [{"direction": "bullish", "top": 6010, "bottom": 6005, "filled": False}]

        result = qualifier._check_fvg_zones(6000.0, "bullish", zones)

        assert result is None

    def test_empty_zones_returns_none(self, qualifier):
        """Empty zones list should return None."""
        result = qualifier._check_fvg_zones(6000.0, "bullish", [])

        assert result is None


class TestCustomRules:
    """Tests for _apply_custom_rule method."""

    def test_direction_match_required(self, qualifier):
        """Rule should only apply if direction matches."""
        rule = {
            "name": "bullish_only",
            "condition": {"direction": "bullish"},
            "adjustment": 10,
        }
        alert = {"direction": "bearish"}

        result = qualifier._apply_custom_rule(rule, alert, {}, 6000.0, time(10, 0))

        assert result is None

    def test_price_above_condition(self, qualifier):
        """Rule should check price_above condition."""
        rule = {
            "name": "above_vwap",
            "condition": {"price_above": ["vwap"]},
            "adjustment": 10,
        }
        levels = {"vwap": 5990.0}

        result = qualifier._apply_custom_rule(rule, {}, levels, 6000.0, time(10, 0))

        assert result is not None
        assert result["adjustment"] == 10

    def test_price_below_condition(self, qualifier):
        """Rule should check price_below condition."""
        rule = {
            "name": "below_resistance",
            "condition": {"price_below": ["prior_rth_high"]},
            "adjustment": 5,
        }
        levels = {"prior_rth_high": 6050.0}

        result = qualifier._apply_custom_rule(rule, {}, levels, 6000.0, time(10, 0))

        assert result is not None
        assert result["adjustment"] == 5

    def test_price_above_fails_when_below(self, qualifier):
        """Rule should not apply if price is below required level."""
        rule = {
            "name": "above_vwap",
            "condition": {"price_above": ["vwap"]},
            "adjustment": 10,
        }
        levels = {"vwap": 6010.0}  # Price 6000 is below vwap

        result = qualifier._apply_custom_rule(rule, {}, levels, 6000.0, time(10, 0))

        assert result is None

    def test_time_range_condition(self, base_config):
        """Rule should check time range condition."""
        config = {
            **base_config,
            "time_rules": [
                {
                    "name": "morning_boost",
                    "condition": {"time_range": ["09:30", "10:00"]},
                    "adjustment": 15,
                }
            ],
        }
        qualifier = TradeAlertQualifier(config, pytz.timezone("America/Los_Angeles"))

        rule = qualifier.time_rules[0]

        # Inside time range
        result = qualifier._apply_custom_rule(rule, {}, {}, 6000.0, time(9, 45))
        assert result is not None

        # Outside time range
        result = qualifier._apply_custom_rule(rule, {}, {}, 6000.0, time(10, 30))
        assert result is None


class TestHardRejections:
    """Tests for _check_hard_rejections method."""

    def test_bullish_at_resistance_rejected(self, qualifier, sample_levels):
        """Bullish very close to resistance should be rejected."""
        alert = {"direction": "bullish"}
        # prior_rth_high is at 6050, price at 6049 is within 2 pts
        price = 6049.0

        reason, level = qualifier._check_hard_rejections(
            alert, sample_levels, price, qualifier.config
        )

        assert reason is not None
        assert "bullish_at_resistance" in reason
        assert level == "prior_rth_high"

    def test_bullish_with_room_not_rejected(self, qualifier, sample_levels):
        """Bullish with room to resistance should not be rejected."""
        alert = {"direction": "bullish"}
        # prior_rth_high is at 6050, price at 6000 has 50 pts room
        price = 6000.0

        reason, level = qualifier._check_hard_rejections(
            alert, sample_levels, price, qualifier.config
        )

        assert reason is None
        assert level is None

    def test_bearish_at_support_rejected(self, qualifier, sample_levels):
        """Bearish very close to support should be rejected."""
        alert = {"direction": "bearish"}
        # prior_rth_low is at 5950, price at 5951 is within 2 pts
        price = 5951.0

        reason, level = qualifier._check_hard_rejections(
            alert, sample_levels, price, qualifier.config
        )

        assert reason is not None
        assert "bearish_at_support" in reason
        assert level == "prior_rth_low"

    def test_bearish_with_room_not_rejected(self, qualifier, sample_levels):
        """Bearish with room to support should not be rejected."""
        alert = {"direction": "bearish"}
        price = 6000.0  # 50 pts above prior_rth_low

        reason, level = qualifier._check_hard_rejections(
            alert, sample_levels, price, qualifier.config
        )

        assert reason is None
        assert level is None


class TestMarketConditions:
    """Tests for market conditions processing in process()."""

    def test_low_volatility_blocks_trade(self, qualifier, sample_levels):
        """Trade should be blocked if volatility too low."""
        alert = {"direction": "bullish", "confidence": 75}
        market_conditions = {"volatility_percentile": 10}  # Below 25 threshold

        result = qualifier.process(
            alert, sample_levels, 6000.0, market_conditions=market_conditions
        )

        assert result.action == "skip"
        assert "low_volatility" in str(result.tags) or "volatility" in result.skip_reason

    def test_freight_train_penalizes_bullish(self, qualifier, sample_levels):
        """Bullish into bear acceleration should apply penalty."""
        alert = {"direction": "bullish", "confidence": 75}
        market_conditions = {"momentum_state": "BearAccel", "volatility_percentile": 50}
        pt_tz = pytz.timezone("America/Los_Angeles")
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))

        result = qualifier.process(
            alert, sample_levels, 6000.0, market_conditions=market_conditions, alert_time=alert_time
        )

        # Should apply penalty (not block), trade may still proceed
        assert "freight_train" in str(result.tags).lower()
        # Default penalty is -25
        assert "freight_train:BearAccel:-25" in result.tags

    def test_freight_train_penalizes_bearish(self, qualifier, sample_levels):
        """Bearish into bull acceleration should apply penalty."""
        alert = {"direction": "bearish", "confidence": 75}
        market_conditions = {"momentum_state": "BullAccel", "volatility_percentile": 50}
        pt_tz = pytz.timezone("America/Los_Angeles")
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))

        result = qualifier.process(
            alert, sample_levels, 6000.0, market_conditions=market_conditions, alert_time=alert_time
        )

        # Should apply penalty (not block), trade may still proceed
        assert "freight_train" in str(result.tags).lower()
        assert "freight_train:BullAccel:-25" in result.tags

    def test_freight_train_penalty_configurable(self, sample_levels):
        """Freight train penalty should be configurable."""
        config = {
            "min_confidence": 65,
            "stop_loss_pct": 30,
            "profit_target_pct": 50,
            "conditions": {
                "freight_train_penalty": -15,  # Custom penalty
                "min_volatility_percentile": 25,
            },
        }
        tz = pytz.timezone("America/Los_Angeles")
        qualifier = TradeAlertQualifier(config, tz)

        alert = {"direction": "bullish", "confidence": 75}
        market_conditions = {"momentum_state": "BearAccel", "volatility_percentile": 50}
        alert_time = tz.localize(datetime(2026, 1, 6, 8, 0))

        result = qualifier.process(
            alert, {}, 6000.0, market_conditions=market_conditions, alert_time=alert_time
        )

        # Should use custom penalty value
        assert "freight_train:BearAccel:-15" in result.tags

    def test_freight_train_pass_no_penalty(self, qualifier, sample_levels):
        """Aligned momentum state should pass without penalty."""
        alert = {"direction": "bullish", "confidence": 75}
        # BullAccel aligns with bullish direction
        market_conditions = {"momentum_state": "BullAccel", "volatility_percentile": 50}
        pt_tz = pytz.timezone("America/Los_Angeles")
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))

        result = qualifier.process(
            alert, sample_levels, 6000.0, market_conditions=market_conditions, alert_time=alert_time
        )

        # Should not have freight_train penalty
        assert "freight_train" not in str(result.tags).lower()

    def test_prime_conditions_boost_confidence(self, qualifier, sample_levels):
        """Prime opinion score should boost confidence."""
        alert = {"direction": "bullish", "confidence": 70}
        market_conditions = {
            "opinion_score": 8.5,  # Prime >= 8.0
            "volatility_percentile": 50,
        }
        pt_tz = pytz.timezone("America/Los_Angeles")
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))  # Normal trading hours

        result = qualifier.process(
            alert, sample_levels, 6000.0, market_conditions=market_conditions, alert_time=alert_time
        )

        # Should include +20 from prime conditions
        assert "prime" in str(result.tags).lower()

    def test_weak_conditions_penalize_confidence(self, qualifier, sample_levels):
        """Weak opinion score should penalize confidence."""
        alert = {"direction": "bullish", "confidence": 70}
        market_conditions = {
            "opinion_score": 3.0,  # Weak < 4.0
            "volatility_percentile": 50,
        }
        pt_tz = pytz.timezone("America/Los_Angeles")
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))

        result = qualifier.process(
            alert, sample_levels, 6000.0, market_conditions=market_conditions, alert_time=alert_time
        )

        assert "weak" in str(result.tags).lower()

    def test_overextension_boosts_confidence(self, qualifier, sample_levels):
        """High overextension should boost confidence (rubber band)."""
        alert = {"direction": "bullish", "confidence": 70}
        market_conditions = {
            "overextension": 2.5,  # Extreme >= 2.0
            "volatility_percentile": 50,
        }
        pt_tz = pytz.timezone("America/Los_Angeles")
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))

        result = qualifier.process(
            alert, sample_levels, 6000.0, market_conditions=market_conditions, alert_time=alert_time
        )

        assert "overext" in str(result.tags).lower()

    def test_deceleration_boosts_confidence(self, qualifier, sample_levels):
        """Trend deceleration aligned with signal should boost confidence."""
        alert = {"direction": "bullish", "confidence": 70}
        market_conditions = {
            "momentum_state": "BearDecel",  # Bears weakening = good for bullish
            "volatility_percentile": 50,
        }
        pt_tz = pytz.timezone("America/Los_Angeles")
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))

        result = qualifier.process(
            alert, sample_levels, 6000.0, market_conditions=market_conditions, alert_time=alert_time
        )

        assert "decel" in str(result.tags).lower()


class TestFullProcessPipeline:
    """Integration tests for the full process() pipeline."""

    def test_basic_bullish_qualification(self, qualifier, sample_levels):
        """Basic bullish trade should be qualified."""
        alert = {"direction": "bullish", "confidence": 70}
        pt_tz = pytz.timezone("America/Los_Angeles")
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))  # 11 AM ET

        result = qualifier.process(alert, sample_levels, 6000.0, alert_time=alert_time)

        assert result.action == "trade"
        assert result.original_confidence == 70
        assert result.stop_loss_pct > 0
        assert result.profit_target_pct > 0

    def test_basic_bearish_qualification(self, qualifier, sample_levels):
        """Basic bearish trade should be qualified."""
        alert = {"direction": "bearish", "confidence": 70}
        pt_tz = pytz.timezone("America/Los_Angeles")
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))

        result = qualifier.process(alert, sample_levels, 6000.0, alert_time=alert_time)

        assert result.action == "trade"
        assert result.original_confidence == 70

    def test_qualification_trace_built(self, qualifier, sample_levels):
        """Qualification trace should be built for visualization."""
        alert = {"direction": "bullish", "confidence": 70}
        pt_tz = pytz.timezone("America/Los_Angeles")
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))

        result = qualifier.process(alert, sample_levels, 6000.0, alert_time=alert_time)

        assert result.qualification_trace is not None
        assert "signal" in result.qualification_trace
        assert "steps" in result.qualification_trace
        assert "result" in result.qualification_trace

    def test_confidence_clamped_to_zero_for_trades(self, qualifier):
        """Final confidence should be clamped to 0 minimum for accepted trades."""
        alert = {"direction": "bullish", "confidence": 10}
        # Use empty levels so trade passes but confidence stays low
        levels = {}
        pt_tz = pytz.timezone("America/Los_Angeles")
        # Pre-market to apply 0.5x multiplier (cuts confidence in half)
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 5, 0))

        result = qualifier.process(alert, levels, 6000.0, alert_time=alert_time)

        # Trade should pass (no levels = no rejections)
        assert result.action == "trade"
        # Confidence should be clamped to 0 minimum
        assert result.confidence >= 0

    def test_skipped_trade_confidence_not_clamped(self, qualifier):
        """Skipped trades don't have confidence clamped (it's irrelevant)."""
        alert = {"direction": "bullish", "confidence": 10}
        # Opposing levels very close to drive confidence negative AND trigger hard rejection
        levels = {
            "prior_rth_high": {"price": 6001.0, "display_name": "Prior High"},
        }
        pt_tz = pytz.timezone("America/Los_Angeles")
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 5, 0))

        result = qualifier.process(alert, levels, 6000.0, alert_time=alert_time)

        # Should be skipped due to hard rejection
        assert result.action == "skip"
        # Confidence may be negative for skipped trades (clamping is skipped)
        # This is fine because the trade won't be taken anyway

    def test_stop_loss_clamped_to_range(self, qualifier, sample_levels):
        """Stop loss should be clamped to min/max range."""
        alert = {"direction": "bullish", "confidence": 70}
        pt_tz = pytz.timezone("America/Los_Angeles")
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))

        result = qualifier.process(alert, sample_levels, 6000.0, alert_time=alert_time)

        assert C.MIN_STOP_LOSS_PCT <= result.stop_loss_pct <= C.MAX_STOP_LOSS_PCT

    def test_profit_target_clamped_to_range(self, qualifier, sample_levels):
        """Profit target should be clamped to min/max range."""
        alert = {"direction": "bullish", "confidence": 70}
        pt_tz = pytz.timezone("America/Los_Angeles")
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))

        result = qualifier.process(alert, sample_levels, 6000.0, alert_time=alert_time)

        assert C.MIN_PROFIT_TARGET_PCT <= result.profit_target_pct <= C.MAX_PROFIT_TARGET_PCT

    def test_fvg_bonus_applied(self, qualifier, sample_levels):
        """FVG zone bonus should be applied when price is in aligned zone."""
        alert = {"direction": "bullish", "confidence": 70}
        fvg_zones = [{"direction": "bullish", "top": 6010, "bottom": 5990, "filled": False}]
        pt_tz = pytz.timezone("America/Los_Angeles")
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))

        result = qualifier.process(
            alert, sample_levels, 6000.0, fvg_zones=fvg_zones, alert_time=alert_time
        )

        assert "fvg" in str(result.tags).lower()

    def test_level_evaluation_uses_current_price(self, qualifier, sample_levels):
        """Level evaluation now always uses current_price, not cached prices.

        This test verifies the fix for the stale cache bug where cached prices
        could cause incorrect level context calculations. The qualifier now
        always uses the current_price parameter for level evaluation.
        """
        alert = {"direction": "bullish", "confidence": 70}

        pt_tz = pytz.timezone("America/Los_Angeles")
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))

        # current_price (6000) is used for level evaluation, not cached prices
        result = qualifier.process(
            alert,
            sample_levels,
            6000.0,  # This price is used for level calculations
            alert_time=alert_time,
        )

        # With price at 6000, levels at 5950 (support) and 5990 (resistance) are evaluated
        # No level_price tag is generated - we use current_price directly
        assert result.action == "trade"
        assert result.confidence == 70  # No adjustments (levels too far away)

    def test_override_config_applies(self, qualifier, sample_levels):
        """Override config should be applied for backtesting."""
        alert = {"direction": "bullish", "confidence": 70}
        override_config = {"stop_loss_pct": 40, "profit_target_pct": 80}
        pt_tz = pytz.timezone("America/Los_Angeles")
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))

        result = qualifier.process(
            alert, sample_levels, 6000.0, override_config=override_config, alert_time=alert_time
        )

        # Base values should come from override
        # (may be modified by proximity rules)
        assert result.stop_loss_pct >= 10  # At least min

    def test_hard_rejection_skips_trade(self, qualifier, sample_levels):
        """Hard rejection should skip the trade."""
        alert = {"direction": "bullish", "confidence": 90}
        # Price very close to resistance (prior_rth_high at 6050)
        price = 6049.0
        pt_tz = pytz.timezone("America/Los_Angeles")
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))

        result = qualifier.process(alert, sample_levels, price, alert_time=alert_time)

        assert result.action == "skip"
        assert "bullish_at_resistance" in result.skip_reason


class TestEdgeCases:
    """Tests for edge cases and error handling."""

    def test_empty_levels_handled(self, qualifier):
        """Should handle empty levels dict."""
        alert = {"direction": "bullish", "confidence": 70}
        pt_tz = pytz.timezone("America/Los_Angeles")
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))

        result = qualifier.process(alert, {}, 6000.0, alert_time=alert_time)

        assert result.action == "trade"
        assert result.nearest_support is None
        assert result.nearest_resistance is None

    def test_missing_confidence_defaults_to_50(self, qualifier, sample_levels):
        """Missing confidence should default to 50."""
        alert = {"direction": "bullish"}  # No confidence
        pt_tz = pytz.timezone("America/Los_Angeles")
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))

        result = qualifier.process(alert, sample_levels, 6000.0, alert_time=alert_time)

        assert result.original_confidence == 50

    def test_none_confidence_defaults_to_50(self, qualifier, sample_levels):
        """None confidence should default to 50."""
        alert = {"direction": "bullish", "confidence": None}
        pt_tz = pytz.timezone("America/Los_Angeles")
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))

        result = qualifier.process(alert, sample_levels, 6000.0, alert_time=alert_time)

        assert result.original_confidence == 50

    def test_missing_direction_handled(self, qualifier, sample_levels):
        """Missing direction should be handled gracefully."""
        alert = {"confidence": 70}  # No direction
        pt_tz = pytz.timezone("America/Los_Angeles")
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))

        result = qualifier.process(alert, sample_levels, 6000.0, alert_time=alert_time)

        # Empty direction won't match bullish/bearish, so level context will be neutral
        assert result.action == "trade"

    def test_level_with_none_price_ignored(self, qualifier):
        """Levels with None price should be ignored."""
        levels = {
            "vwap": {"price": None, "display_name": "VWAP"},
            "poc": {"price": 6005.0, "display_name": "POC"},
        }

        result = qualifier._calculate_level_context(6000.0, levels, "bullish")

        # Only POC should be counted
        assert result["nearby_count"] == 1

    def test_zero_weight_level_ignored(self, qualifier):
        """Levels with weight 0 should be ignored in context calc."""
        config = {
            "level_context": {
                "threshold": 5,
                "weights": {"vwap": 0},  # Explicitly ignored
            }
        }
        qualifier_with_zero = TradeAlertQualifier(config, pytz.timezone("America/Los_Angeles"))
        levels = {"vwap": {"price": 5999.0, "display_name": "VWAP"}}

        result = qualifier_with_zero._calculate_level_context(6000.0, levels, "bullish")

        assert result["nearby_count"] == 0

    def test_no_alert_time_uses_now(self, qualifier, sample_levels):
        """Should use current time if alert_time not provided."""
        alert = {"direction": "bullish", "confidence": 70}

        # This should not raise - will use datetime.now()
        result = qualifier.process(alert, sample_levels, 6000.0)

        assert result.action in ["trade", "skip"]
