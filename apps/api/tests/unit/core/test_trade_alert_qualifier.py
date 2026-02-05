"""
Unit tests for TradeAlertQualifier.

Tests the trade alert qualification pipeline that processes all trade signals
through configurable rules for confidence adjustment, level context scoring,
min confidence threshold, and hard rejections.
"""

from datetime import datetime, time

import pytest
import pytz

# Skip if pydantic not installed (required by core modules via schemas)
pydantic = pytest.importorskip(
    "pydantic", reason="pydantic required for trade_alert_qualifier tests"
)

from services.trading._qualification import (
    TradeAlertQualificationResult,
    TradeAlertQualifier,
)


@pytest.fixture
def base_config():
    """Minimal config for testing."""
    return {
        "min_qualified_trade_alert_score": 65,
        "level_alignment": {
            "max_distance": 30.0,
            "aligned_bonus": 15,
            "opposing_penalty": -20,
            "max_bonus": 25,
            "max_penalty": -25,
        },
        "hard_rejections": {
            "bullish_at_resistance_distance": 2,
            "bearish_at_support_distance": 2,
        },
        "fvg": {"in_zone_bonus": 10},
        "conditions": {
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


class TestTradeAlertQualificationResult:
    """Tests for TradeAlertQualificationResult dataclass."""

    def test_to_dict_returns_all_fields(self):
        """to_dict should return all fields."""
        result = TradeAlertQualificationResult(
            action="trade",
            qualified_score=80,
            raw_score=70,
            tags=["tag1", "tag2"],
            nearest_support={"name": "vwap", "price": 6000},
            confluence_count=3,
        )

        d = result.to_dict()

        assert d["action"] == "trade"
        assert d["qualified_score"] == 80
        assert d["raw_score"] == 70
        assert d["tags"] == ["tag1", "tag2"]
        assert d["nearest_support"] == {"name": "vwap", "price": 6000}
        assert d["confluence_count"] == 3

    def test_skip_result_includes_reason(self):
        """Skip result should include skip_reason."""
        result = TradeAlertQualificationResult(
            action="skip",
            qualified_score=40,
            raw_score=50,
            skip_reason="score_below_minimum",
        )

        d = result.to_dict()
        assert d["action"] == "skip"
        assert d["skip_reason"] == "score_below_minimum"


class TestMinConfidenceThreshold:
    """Tests for min score threshold check."""

    def test_below_min_score_disqualifies(self, qualifier, sample_levels):
        """Score below min threshold should disqualify."""
        alert = {"direction": "bullish", "raw_score": 50}  # Below 65 threshold
        pt_tz = pytz.timezone("America/Los_Angeles")
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))

        result = qualifier.process(alert, sample_levels, 6000.0, alert_time=alert_time)

        assert result.action == "skip"
        assert "below_min_score" in str(result.tags)

    def test_at_min_score_qualifies(self, qualifier, sample_levels):
        """Confidence exactly at min_qualified_trade_alert_score should qualify."""
        alert = {"direction": "bullish", "raw_score": 65}  # Exactly at threshold
        pt_tz = pytz.timezone("America/Los_Angeles")
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))

        result = qualifier.process(alert, {}, 6000.0, alert_time=alert_time)

        assert result.action == "trade"

    def test_above_min_score_qualifies(self, qualifier, sample_levels):
        """Confidence above min_qualified_trade_alert_score should qualify."""
        alert = {"direction": "bullish", "raw_score": 80}
        pt_tz = pytz.timezone("America/Los_Angeles")
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))

        result = qualifier.process(alert, {}, 6000.0, alert_time=alert_time)

        assert result.action == "trade"

    def test_min_score_step_in_trace(self, qualifier, sample_levels):
        """Min confidence check should appear in qualification trace."""
        alert = {"direction": "bullish", "raw_score": 80}
        pt_tz = pytz.timezone("America/Los_Angeles")
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))

        result = qualifier.process(alert, {}, 6000.0, alert_time=alert_time)

        assert result.qualification_trace is not None
        step_checks = [s["check"] for s in result.qualification_trace["steps"]]
        assert "Min Score Threshold" in step_checks


class TestLevelAlignment:
    """Tests for _calculate_level_alignment method (unified level scoring with decay)."""

    def test_bullish_with_support_below_gets_bonus(self, qualifier, base_config):
        """Bullish signal with support levels below should get positive score."""
        levels = {
            "prior_rth_low": {"price": 5995.0, "display_name": "Prior Low"},
        }

        result = qualifier._calculate_level_alignment(
            6000.0, levels, "bullish", base_config["level_alignment"]
        )

        assert result["score"] > 0
        assert result["nearby_count"] == 1
        assert result["breakdown"][0]["role"] == "support"

    def test_bullish_with_resistance_above_gets_penalty(self, qualifier, base_config):
        """Bullish signal with resistance above should get negative score."""
        levels = {
            "prior_rth_high": {"price": 6002.0, "display_name": "Prior High"},
        }

        result = qualifier._calculate_level_alignment(
            6000.0, levels, "bullish", base_config["level_alignment"]
        )

        assert result["score"] < 0
        assert result["breakdown"][0]["role"] == "resistance"

    def test_bearish_with_resistance_above_gets_bonus(self, qualifier, base_config):
        """Bearish signal with resistance above should get positive score."""
        levels = {
            "prior_rth_high": {"price": 6002.0, "display_name": "Prior High"},
        }

        result = qualifier._calculate_level_alignment(
            6000.0, levels, "bearish", base_config["level_alignment"]
        )

        assert result["score"] > 0
        assert result["breakdown"][0]["role"] == "resistance"

    def test_bearish_with_support_below_gets_penalty(self, qualifier, base_config):
        """Bearish signal with support below should get negative score."""
        levels = {
            "prior_rth_low": {"price": 5997.0, "display_name": "Prior Low"},
        }

        result = qualifier._calculate_level_alignment(
            6000.0, levels, "bearish", base_config["level_alignment"]
        )

        assert result["score"] < 0
        assert result["breakdown"][0]["role"] == "support"

    def test_levels_outside_max_distance_ignored(self, qualifier, base_config):
        """Levels beyond max_distance should be ignored."""
        levels = {
            "prior_rth_high": {"price": 6100.0, "display_name": "Prior High"},  # 100 pts away
        }

        result = qualifier._calculate_level_alignment(
            6000.0, levels, "bullish", base_config["level_alignment"]
        )

        assert result["score"] == 0
        assert result["nearby_count"] == 0

    def test_distance_decay_closer_is_stronger(self, qualifier, base_config):
        """Closer levels should have bigger contributions than farther ones."""
        levels_close = {"vwap": {"price": 5999.0, "display_name": "VWAP"}}  # 1 pt away
        levels_far = {"vwap": {"price": 5980.0, "display_name": "VWAP"}}  # 20 pts away

        result_close = qualifier._calculate_level_alignment(
            6000.0, levels_close, "bullish", base_config["level_alignment"]
        )
        result_far = qualifier._calculate_level_alignment(
            6000.0, levels_far, "bullish", base_config["level_alignment"]
        )

        assert result_close["score"] > result_far["score"]

    def test_decay_included_in_breakdown(self, qualifier, base_config):
        """Breakdown should include decay factor."""
        levels = {"vwap": {"price": 5985.0, "display_name": "VWAP"}}  # 15 pts = half of 30

        result = qualifier._calculate_level_alignment(
            6000.0, levels, "bullish", base_config["level_alignment"]
        )

        assert result["nearby_count"] == 1
        assert result["breakdown"][0]["decay"] == 0.5  # 1 - 15/30

    def test_score_capped_at_max_bonus(self, qualifier, base_config):
        """Score should not exceed max_bonus."""
        # Many supportive levels for bullish, all close
        levels = {
            f"level_{i}": {"price": 5999.0 - i * 0.1, "display_name": f"Level {i}"}
            for i in range(10)
        }
        qualifier.level_weights = {f"level_{i}": 2.0 for i in range(10)}

        result = qualifier._calculate_level_alignment(
            6000.0, levels, "bullish", base_config["level_alignment"]
        )

        assert result["score"] <= 25  # max_bonus from config

    def test_score_capped_at_max_penalty(self, qualifier, base_config):
        """Score should not go below max_penalty."""
        # Many opposing levels for bullish (resistance above), all close
        levels = {
            f"level_{i}": {"price": 6001.0 + i * 0.1, "display_name": f"Level {i}"}
            for i in range(10)
        }
        qualifier.level_weights = {f"level_{i}": 2.0 for i in range(10)}

        result = qualifier._calculate_level_alignment(
            6000.0, levels, "bullish", base_config["level_alignment"]
        )

        assert result["score"] >= -25  # max_penalty from config

    def test_handles_legacy_price_format(self, qualifier, base_config):
        """Should handle old format where level is just a price, not a dict."""
        levels = {
            "vwap": 5998.0,  # Direct price instead of dict
        }

        result = qualifier._calculate_level_alignment(
            6000.0, levels, "bullish", base_config["level_alignment"]
        )

        assert result["nearby_count"] == 1

    def test_level_at_exact_price_has_no_contribution(self, qualifier, base_config):
        """Level at exactly the current price has zero contribution (neither above nor below)."""
        levels = {
            "vwap": {"price": 6000.0, "display_name": "VWAP"},  # Exact match
        }

        result = qualifier._calculate_level_alignment(
            6000.0, levels, "bullish", base_config["level_alignment"]
        )

        # Level is neither above nor below, so contribution is 0 and not in breakdown
        assert result["score"] == 0
        assert result["nearby_count"] == 0

    def test_breakdown_sorted_by_impact(self, qualifier, base_config):
        """Breakdown should be sorted by absolute contribution."""
        levels = {
            "prior_rth_high": {"price": 6002.0, "display_name": "High"},  # Weight 1.4
            "vwap": {"price": 6001.0, "display_name": "VWAP"},  # Weight 1.2
        }

        result = qualifier._calculate_level_alignment(
            6000.0, levels, "bullish", base_config["level_alignment"]
        )

        # prior_rth_high has higher weight than vwap
        # Both above price (resistance for bullish)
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


class TestHardRejections:
    """Tests for _check_hard_rejections method."""

    def test_bullish_at_resistance_rejected(self, qualifier, sample_levels):
        """Bullish very close to resistance should be rejected."""
        alert = {"direction": "bullish"}
        # prior_rth_high is at 6050, price at 6049 is within 2 pts
        price = 6049.0

        reason, level = qualifier._check_hard_rejections(
            alert, sample_levels, price, qualifier.config.get("hard_rejections", {})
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
            alert, sample_levels, price, qualifier.config.get("hard_rejections", {})
        )

        assert reason is None
        assert level is None

    def test_bearish_at_support_rejected(self, qualifier, sample_levels):
        """Bearish very close to support should be rejected."""
        alert = {"direction": "bearish"}
        # prior_rth_low is at 5950, price at 5951 is within 2 pts
        price = 5951.0

        reason, level = qualifier._check_hard_rejections(
            alert, sample_levels, price, qualifier.config.get("hard_rejections", {})
        )

        assert reason is not None
        assert "bearish_at_support" in reason
        assert level == "prior_rth_low"

    def test_bearish_with_room_not_rejected(self, qualifier, sample_levels):
        """Bearish with room to support should not be rejected."""
        alert = {"direction": "bearish"}
        price = 6000.0  # 50 pts above prior_rth_low

        reason, level = qualifier._check_hard_rejections(
            alert, sample_levels, price, qualifier.config.get("hard_rejections", {})
        )

        assert reason is None
        assert level is None


class TestMarketConditions:
    """Tests for market conditions processing in process()."""

    def test_low_volatility_does_not_block_trade(self, qualifier, sample_levels):
        """Low volatility should not block trades (blocker removed for futures)."""
        alert = {"direction": "bullish", "raw_score": 75}
        market_conditions = {"volatility_percentile": 10}

        result = qualifier.process(
            alert, sample_levels, 6000.0, market_conditions=market_conditions
        )

        assert result.action == "trade"
        assert "low_volatility" not in str(result.tags)

    def test_freight_train_penalizes_bullish(self, qualifier, sample_levels):
        """Bullish into bear acceleration should apply penalty."""
        alert = {"direction": "bullish", "raw_score": 75}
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
        alert = {"direction": "bearish", "raw_score": 75}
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
            "min_qualified_trade_alert_score": 65,
            "level_alignment": {
                "max_distance": 30.0,
                "aligned_bonus": 15,
                "opposing_penalty": -20,
                "max_bonus": 25,
                "max_penalty": -25,
            },
            "conditions": {
                "freight_train_penalty": -15,  # Custom penalty
            },
        }
        tz = pytz.timezone("America/Los_Angeles")
        qualifier = TradeAlertQualifier(config, tz)

        alert = {"direction": "bullish", "raw_score": 75}
        market_conditions = {"momentum_state": "BearAccel", "volatility_percentile": 50}
        alert_time = tz.localize(datetime(2026, 1, 6, 8, 0))

        result = qualifier.process(
            alert, {}, 6000.0, market_conditions=market_conditions, alert_time=alert_time
        )

        # Should use custom penalty value
        assert "freight_train:BearAccel:-15" in result.tags

    def test_freight_train_pass_no_penalty(self, qualifier, sample_levels):
        """Aligned momentum state should pass without penalty."""
        alert = {"direction": "bullish", "raw_score": 75}
        # BullAccel aligns with bullish direction
        market_conditions = {"momentum_state": "BullAccel", "volatility_percentile": 50}
        pt_tz = pytz.timezone("America/Los_Angeles")
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))

        result = qualifier.process(
            alert, sample_levels, 6000.0, market_conditions=market_conditions, alert_time=alert_time
        )

        # Should not have freight_train penalty
        assert "freight_train" not in str(result.tags).lower()

    def test_prime_conditions_boost_score(self, qualifier, sample_levels):
        """Prime opinion score should boost confidence."""
        alert = {"direction": "bullish", "raw_score": 70}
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

    def test_weak_conditions_penalize_score(self, qualifier, sample_levels):
        """Weak opinion score should penalize confidence."""
        alert = {"direction": "bullish", "raw_score": 70}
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

    def test_overextension_boosts_score(self, qualifier, sample_levels):
        """High overextension should boost confidence (rubber band)."""
        alert = {"direction": "bullish", "raw_score": 70}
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

    def test_deceleration_boosts_score(self, qualifier, sample_levels):
        """Trend deceleration aligned with signal should boost confidence."""
        alert = {"direction": "bullish", "raw_score": 70}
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
        alert = {"direction": "bullish", "raw_score": 70}
        pt_tz = pytz.timezone("America/Los_Angeles")
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))  # 11 AM ET

        result = qualifier.process(alert, sample_levels, 6000.0, alert_time=alert_time)

        assert result.action == "trade"
        assert result.raw_score == 70

    def test_basic_bearish_qualification(self, qualifier, sample_levels):
        """Basic bearish trade should be qualified."""
        alert = {"direction": "bearish", "raw_score": 80}
        pt_tz = pytz.timezone("America/Los_Angeles")
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))

        result = qualifier.process(alert, sample_levels, 6000.0, alert_time=alert_time)

        assert result.action == "trade"
        assert result.raw_score == 80

    def test_qualification_trace_built(self, qualifier, sample_levels):
        """Qualification trace should be built for visualization."""
        alert = {"direction": "bullish", "raw_score": 70}
        pt_tz = pytz.timezone("America/Los_Angeles")
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))

        result = qualifier.process(alert, sample_levels, 6000.0, alert_time=alert_time)

        assert result.qualification_trace is not None
        assert "signal" in result.qualification_trace
        assert "steps" in result.qualification_trace
        assert "result" in result.qualification_trace

    def test_score_clamped_to_zero_for_trades(self, qualifier):
        """Final confidence should be clamped to 0 minimum for accepted trades."""
        # Use high enough confidence that it passes min_qualified_trade_alert_score check
        # even after level context penalties
        alert = {"direction": "bullish", "raw_score": 70}
        # Use empty levels so trade passes but confidence stays the same
        levels = {}
        pt_tz = pytz.timezone("America/Los_Angeles")
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))

        result = qualifier.process(alert, levels, 6000.0, alert_time=alert_time)

        # Trade should pass (no levels = no rejections)
        assert result.action == "trade"
        # Confidence should be clamped to 0 minimum
        assert result.qualified_score >= 0

    def test_skipped_trade_due_to_hard_rejection(self, qualifier):
        """Hard rejections should skip the trade regardless of confidence."""
        alert = {"direction": "bullish", "raw_score": 90}  # High confidence
        # Place level very close to trigger hard rejection (bullish at resistance)
        levels = {
            "prior_rth_high": {"price": 6001.0, "display_name": "Prior High"},
        }
        pt_tz = pytz.timezone("America/Los_Angeles")
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))

        result = qualifier.process(alert, levels, 6000.0, alert_time=alert_time)

        # Should be skipped due to hard rejection
        assert result.action == "skip"
        assert "bullish_at_resistance" in result.skip_reason

    def test_fvg_bonus_applied(self, qualifier, sample_levels):
        """FVG zone bonus should be applied when price is in aligned zone."""
        alert = {"direction": "bullish", "raw_score": 70}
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
        alert = {"direction": "bullish", "raw_score": 70}

        pt_tz = pytz.timezone("America/Los_Angeles")
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))

        # current_price (6000) is used for level evaluation, not cached prices
        result = qualifier.process(
            alert,
            sample_levels,
            6000.0,  # This price is used for level calculations
            alert_time=alert_time,
        )

        # With price at 6000, nearby levels (settlement=5990, poc=6010) contribute via decay
        # settlement (support, aligned for bullish): +15 × 1.5 × 0.667 = +15.0
        # poc (resistance, opposing for bullish): -20 × 1.3 × 0.667 = -17.3
        # net = -2.3 → -2 after rounding
        assert result.action == "trade"
        assert result.qualified_score == 68

    def test_override_config_applies(self, qualifier, sample_levels):
        """Override config should be applied for backtesting."""
        alert = {"direction": "bullish", "raw_score": 70}
        # Override min_qualified_trade_alert_score to test config override mechanism
        override_config = {"min_qualified_trade_alert_score": 50}
        pt_tz = pytz.timezone("America/Los_Angeles")
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))

        result = qualifier.process(
            alert, sample_levels, 6000.0, override_config=override_config, alert_time=alert_time
        )

        # Trade should pass with the overridden threshold
        assert result.action == "trade"
        assert result.qualified_score >= 50

    def test_hard_rejection_skips_trade(self, qualifier, sample_levels):
        """Hard rejection should skip the trade."""
        alert = {"direction": "bullish", "raw_score": 90}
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
        alert = {"direction": "bullish", "raw_score": 70}
        pt_tz = pytz.timezone("America/Los_Angeles")
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))

        result = qualifier.process(alert, {}, 6000.0, alert_time=alert_time)

        assert result.action == "trade"
        assert result.nearest_support is None
        assert result.nearest_resistance is None

    def test_missing_raw_score_defaults_to_zero(self, qualifier, sample_levels):
        """Missing raw_score should default to 0 (makes parsing issues obvious)."""
        alert = {"direction": "bullish"}  # No raw_score
        pt_tz = pytz.timezone("America/Los_Angeles")
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))

        result = qualifier.process(alert, sample_levels, 6000.0, alert_time=alert_time)

        assert result.raw_score == 0

    def test_none_raw_score_defaults_to_zero(self, qualifier, sample_levels):
        """None raw_score should default to 0 (makes parsing issues obvious)."""
        alert = {"direction": "bullish", "raw_score": None}
        pt_tz = pytz.timezone("America/Los_Angeles")
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))

        result = qualifier.process(alert, sample_levels, 6000.0, alert_time=alert_time)

        assert result.raw_score == 0

    def test_missing_direction_handled(self, qualifier, sample_levels):
        """Missing direction should be handled gracefully."""
        alert = {"raw_score": 70}  # No direction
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

        result = qualifier._calculate_level_alignment(
            6000.0, levels, "bullish", qualifier.config.get("level_alignment", {})
        )

        # Only POC should be counted
        assert result["nearby_count"] == 1

    def test_zero_weight_level_ignored(self, qualifier):
        """Levels with weight 0 should be ignored in alignment calc."""
        config = {
            "level_alignment": {
                "max_distance": 30.0,
                "aligned_bonus": 15,
                "opposing_penalty": -20,
                "max_bonus": 25,
                "max_penalty": -25,
                "weights": {"vwap": 0},  # Explicitly ignored
            }
        }
        qualifier_with_zero = TradeAlertQualifier(config, pytz.timezone("America/Los_Angeles"))
        levels = {"vwap": {"price": 5999.0, "display_name": "VWAP"}}

        result = qualifier_with_zero._calculate_level_alignment(
            6000.0, levels, "bullish", config["level_alignment"]
        )

        assert result["nearby_count"] == 0

    def test_no_alert_time_uses_now(self, qualifier, sample_levels):
        """Should use current time if alert_time not provided."""
        alert = {"direction": "bullish", "raw_score": 70}

        # This should not raise - will use datetime.now()
        result = qualifier.process(alert, sample_levels, 6000.0)

        assert result.action in ["trade", "skip"]
