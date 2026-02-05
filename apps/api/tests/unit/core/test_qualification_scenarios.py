"""
Trade Alert Qualification Scenario Tests

These tests verify that the trade alert qualification mechanism produces
sensible results that an end user would expect in various market scenarios.

The qualification system evaluates trade signals based on:
1. Level Alignment: Distance-weighted scoring of all nearby levels
2. Market Conditions: Momentum, opinion, overextension
3. Hard rejections: Signals at opposing levels
4. FVG zones: In-zone bonuses and zone proximity
5. Trade gating: Market hours, max trades, etc.

Each test represents a realistic trading scenario with expected behavior.
"""

import pytest
from datetime import datetime
import pytz

# Skip if pydantic not installed (required by core modules via schemas)
pydantic = pytest.importorskip("pydantic", reason="pydantic required for qualification tests")

from services.trading._qualification import TradeAlertQualifier


@pytest.fixture
def qualifier():
    """Create a qualifier with default config.

    Note: TradeAlertQualifier receives the 'trade_alert_qualification' section
    directly (extracted by AlertProcessingService), not the full config.
    """
    config = {
        "min_qualified_trade_alert_score": 65,
        "level_alignment": {
            "max_distance": 30.0,
            "aligned_bonus": 15,
            "opposing_penalty": -20,
            "max_bonus": 25,
            "max_penalty": -25,
            "weights": {
                "1m200SMA": 0.5,
                "5m8EMA": 0.7,
                "vwap": 1.2,
                "poc": 1.3,
                "prior_rth_high": 1.4,
                "prior_rth_low": 1.4,
            },
        },
        "conditions": {
            "opinion_boost": {
                "prime": 20,
                "developing": 10,
                "weak": -15,
            },
        },
    }
    tz = pytz.timezone("America/Los_Angeles")
    return TradeAlertQualifier(config, tz)


@pytest.fixture
def trading_time():
    """Return a datetime during lunch doldrums (10 AM PT = 0.85x multiplier)."""
    tz = pytz.timezone("America/Los_Angeles")
    return tz.localize(datetime(2026, 1, 9, 10, 0, 0))


@pytest.fixture
def prime_time():
    """Return a datetime during prime trading (8 AM PT = no time adjustment)."""
    tz = pytz.timezone("America/Los_Angeles")
    return tz.localize(datetime(2026, 1, 9, 8, 0, 0))


@pytest.fixture
def opening_time():
    """Return a datetime during opening hour (6:45 AM PT = 1.2x bonus)."""
    tz = pytz.timezone("America/Los_Angeles")
    return tz.localize(datetime(2026, 1, 9, 6, 45, 0))


class TestLevelAlignmentBullish:
    """
    Test Level Alignment for BULLISH signals.

    For bullish signals:
    - Support BELOW price = GOOD (price has floor to bounce from)
    - Resistance ABOVE price = BAD (price might stall)
    """

    def test_bullish_with_support_below_gets_bonus(self, qualifier, trading_time):
        """
        Scenario: Bullish reversal signal with POC support 3 points below.
        Expected: Positive level context adjustment (POC weight=4).
        """
        alert = {"direction": "bullish", "raw_score": 75, "price": 6000.0}
        levels = {"poc": {"price": 5997.0, "ticker": "SPX"}}  # 3 pts below

        result = qualifier.process(alert, levels, 6000.0, alert_time=trading_time)

        # POC below price for bullish = aligned = bonus × weight × decay
        assert result.qualified_score >= 75, "Bullish with support below should get bonus"
        assert "level_alignment" in str(result.tags) or result.confluence_count >= 1

    def test_bullish_with_resistance_above_gets_penalty(self, qualifier, trading_time):
        """
        Scenario: Bullish signal but prior day high is 2 points above.
        Expected: Negative adjustment (price might fail at resistance).
        """
        alert = {"direction": "bullish", "raw_score": 75, "price": 6000.0}
        levels = {"prior_rth_high": {"price": 6002.0, "ticker": "SPX"}}  # 2 pts above

        result = qualifier.process(alert, levels, 6000.0, alert_time=trading_time)

        # Resistance above for bullish = opposing = penalty × weight × decay
        assert result.qualified_score <= 75, "Bullish into resistance should get penalty"

    def test_bullish_with_multiple_support_levels(self, qualifier, trading_time):
        """
        Scenario: Bullish signal with VWAP and POC both below price.
        Expected: Cumulative bonus from both levels.
        """
        alert = {"direction": "bullish", "raw_score": 70, "price": 6000.0}
        levels = {
            "vwap": {"price": 5998.0, "ticker": "SPX"},  # 2 pts below
            "poc": {"price": 5996.0, "ticker": "SPX"},  # 4 pts below
        }

        result = qualifier.process(alert, levels, 6000.0, alert_time=trading_time)

        # Both VWAP and POC below = compounding decay-weighted bonuses
        assert result.qualified_score > 70, "Multiple support levels should compound bonus"
        assert result.confluence_count == 2

    def test_bullish_with_conflicting_levels(self, qualifier, trading_time):
        """
        Scenario: Bullish signal with support below BUT resistance above.
        Expected: Net effect depends on weights (could be positive, negative, or neutral).
        """
        alert = {"direction": "bullish", "raw_score": 75, "price": 6000.0}
        levels = {
            "poc": {"price": 5998.0, "ticker": "SPX"},  # 2 pts below (supportive)
            "prior_rth_high": {"price": 6002.0, "ticker": "SPX"},  # 2 pts above (opposing)
        }

        result = qualifier.process(alert, levels, 6000.0, alert_time=trading_time)

        # POC below = aligned, prior_rth_high above = opposing
        # Net depends on weights and decay
        assert result.confluence_count == 2


class TestLevelAlignmentBearish:
    """
    Test Level Alignment for BEARISH signals.

    For bearish signals:
    - Resistance ABOVE price = GOOD (price has ceiling to reject from)
    - Support BELOW price = BAD (price might bounce)
    """

    def test_bearish_with_resistance_above_gets_bonus(self, qualifier, trading_time):
        """
        Scenario: Bearish reversal signal with prior day high 3 points above.
        Expected: Positive adjustment (price rejecting from resistance).
        """
        alert = {"direction": "bearish", "raw_score": 75, "price": 6000.0}
        levels = {"prior_rth_high": {"price": 6003.0, "ticker": "SPX"}}  # 3 pts above

        result = qualifier.process(alert, levels, 6000.0, alert_time=trading_time)

        # prior_rth_high above for bearish = aligned = bonus × weight × decay
        assert result.qualified_score >= 75, "Bearish with resistance above should get bonus"

    def test_bearish_with_support_below_gets_penalty(self, qualifier, trading_time):
        """
        Scenario: Bearish signal but POC support is 2 points below.
        Expected: Negative adjustment (price might bounce off support).
        """
        alert = {"direction": "bearish", "raw_score": 75, "price": 6000.0}
        levels = {"poc": {"price": 5998.0, "ticker": "SPX"}}  # 2 pts below

        result = qualifier.process(alert, levels, 6000.0, alert_time=trading_time)

        # Support below for bearish = opposing = penalty × weight × decay
        assert result.qualified_score <= 75, "Bearish into support should get penalty"

    def test_bearish_near_200sma_below_price(self, qualifier, trading_time):
        """
        Scenario: Bearish signal with 1m 200 SMA just below current price.
        This is the exact bug scenario that was fixed - SMA below should be
        treated as support (bad for bears), not resistance.
        """
        alert = {"direction": "bearish", "raw_score": 75, "price": 6921.50}
        levels = {"1m200SMA": {"price": 6921.34, "ticker": "SPX"}}  # 0.16 pts below

        result = qualifier.process(alert, levels, 6921.50, alert_time=trading_time)

        # 1m200SMA BELOW price for bearish = support = opposing
        # penalty × weight × decay should be negative
        assert result.qualified_score <= 75, "Bearish with support below should NOT get bonus"


class TestMarketConditions:
    """
    Test Market Conditions adjustments.

    Market conditions affect qualification through:
    - Volatility: Must be above minimum percentile
    - Opinion: Reflects market sentiment (prime/developing/weak)
    - Momentum: Accelerating or decelerating
    """

    def test_weak_conditions_penalty(self, qualifier, prime_time):
        """
        Scenario: Signal during weak market conditions (opinion < 4.0).
        Expected: -15 penalty per config.
        """
        alert = {"direction": "bullish", "raw_score": 75, "price": 6000.0}
        market_conditions = {
            "opinion_score": 3.0,  # Weak (< 4.0 threshold)
            "momentum_state": "BullAccel",
            "volatility_percentile": 50,
        }

        result = qualifier.process(
            alert,
            {},
            6000.0,
            market_conditions=market_conditions,
            alert_time=prime_time,  # Use prime_time to avoid time adjustments
        )

        # Weak conditions = -15 penalty
        assert result.qualified_score == 60, f"Expected 75-15=60, got {result.qualified_score}"
        assert "weak" in str(result.tags).lower()

    def test_prime_conditions_bonus(self, qualifier, prime_time):
        """
        Scenario: Signal during prime market conditions (opinion >= 8.0).
        Expected: +20 bonus per config.
        """
        alert = {"direction": "bullish", "raw_score": 70, "price": 6000.0}
        market_conditions = {
            "opinion_score": 8.5,  # Prime (>= 8.0 threshold)
            "momentum_state": "BullAccel",
            "volatility_percentile": 50,
        }

        result = qualifier.process(
            alert,
            {},
            6000.0,
            market_conditions=market_conditions,
            alert_time=prime_time,  # Use prime_time to avoid time adjustments
        )

        # Prime conditions = +20 bonus
        assert result.qualified_score == 90, f"Expected 70+20=90, got {result.qualified_score}"
        assert "prime" in str(result.tags).lower()

    def test_freight_train_momentum_against_signal(self, qualifier, trading_time):
        """
        Scenario: Bullish reversal during strong bearish acceleration.
        Expected: Penalty for fighting the momentum.
        """
        alert = {"direction": "bullish", "raw_score": 75, "price": 6000.0}
        market_conditions = {
            "opinion": 5.0,
            "momentum_state": "BearAccel",  # Strong bearish momentum
            "volatility_percentile": 50,
        }

        result = qualifier.process(
            alert, {}, 6000.0, market_conditions=market_conditions, alert_time=trading_time
        )

        # Bullish into BearAccel = freight train penalty
        assert result.qualified_score < 75, "Bullish into BearAccel should get penalty"


class TestHardRejections:
    """
    Test Hard Rejection rules.

    Some setups are automatically rejected:
    - Bullish signals very close to overhead resistance
    - Bearish signals very close to underlying support
    """

    def test_bullish_at_resistance_rejected(self, qualifier, trading_time):
        """
        Scenario: Bullish signal with prior day high only 1 point above.
        Expected: Skip - too close to resistance.
        """
        alert = {"direction": "bullish", "raw_score": 85, "price": 6000.0}
        levels = {"prior_rth_high": {"price": 6001.0, "ticker": "SPX"}}  # Only 1 pt above

        result = qualifier.process(alert, levels, 6000.0, alert_time=trading_time)

        # Within 2pt rejection distance for bullish at resistance
        assert result.action == "skip", "Bullish too close to resistance should be rejected"
        assert "bullish_at_resistance" in result.skip_reason

    def test_bearish_at_support_rejected(self, qualifier, trading_time):
        """
        Scenario: Bearish signal with prior day low only 1.5 points below.
        Expected: Skip - too close to support.
        """
        alert = {"direction": "bearish", "raw_score": 85, "price": 6000.0}
        levels = {"prior_rth_low": {"price": 5998.5, "ticker": "SPX"}}  # Only 1.5 pts below

        result = qualifier.process(alert, levels, 6000.0, alert_time=trading_time)

        # Within 2pt rejection distance for bearish at support
        assert result.action == "skip", "Bearish too close to support should be rejected"
        assert "bearish_at_support" in result.skip_reason


class TestTimeAdjustments:
    """
    Test Time-of-Day adjustments.

    Different trading sessions have different characteristics:
    - Early session (6:30-7:00 PT): Volatile, less reliable
    - Lunch doldrums (11:00-12:00 PT): Low volume, choppy
    - Late session (12:30-13:00 PT): Near close, time decay critical
    """

    def test_lunch_doldrums_adjustment(self, qualifier):
        """
        Scenario: Signal during lunch hour (11:30 AM PT).
        Expected: Lunch doldrums adjustment applied.
        """
        tz = pytz.timezone("America/Los_Angeles")
        lunch_time = tz.localize(datetime(2026, 1, 9, 11, 30, 0))

        alert = {"direction": "bullish", "raw_score": 80, "price": 6000.0}
        result = qualifier.process(alert, {}, 6000.0, alert_time=lunch_time)

        # Lunch session multiplier or penalty
        assert result.qualified_score <= 80, "Lunch doldrums should adjust confidence"


class TestEdgeCases:
    """
    Test edge cases and boundary conditions.
    """

    def test_no_levels_available(self, qualifier, prime_time):
        """
        Scenario: Signal with no levels data available.
        Expected: No level-based adjustments, rely on other factors.
        """
        alert = {"direction": "bullish", "raw_score": 75, "price": 6000.0}

        result = qualifier.process(alert, {}, 6000.0, alert_time=prime_time)

        # No levels = no level context adjustment (use prime_time to avoid time adjustments)
        assert result.qualified_score == 75, "No levels should mean no level adjustment"

    def test_level_at_exact_max_distance_has_zero_decay(self, qualifier, trading_time):
        """
        Scenario: Level exactly 30 points away (at max_distance boundary).
        Expected: Decay reaches 0.0, so no contribution despite passing the distance filter.
        """
        alert = {"direction": "bullish", "raw_score": 75, "price": 6000.0}
        levels = {"poc": {"price": 5970.0, "ticker": "SPX"}}  # Exactly 30 pts below

        result = qualifier.process(alert, levels, 6000.0, alert_time=trading_time)

        # decay = max(0, 1 - 30/30) = 0.0 → contribution = 0 → not in breakdown
        assert result.confluence_count == 0, "Level at exact max_distance has zero decay"
        assert result.qualified_score == 75, "No adjustment from zero-decay level"

    def test_level_just_inside_max_distance(self, qualifier, trading_time):
        """
        Scenario: Level 29.9 points away (just inside max_distance).
        Expected: Small but nonzero contribution from the decay tail.
        """
        alert = {"direction": "bullish", "raw_score": 75, "price": 6000.0}
        levels = {"poc": {"price": 5970.1, "ticker": "SPX"}}  # 29.9 pts below

        result = qualifier.process(alert, levels, 6000.0, alert_time=trading_time)

        assert result.confluence_count == 1, "Level just inside max_distance should contribute"

    def test_level_just_outside_threshold(self, qualifier, trading_time):
        """
        Scenario: Level 30.1 points away (just outside max_distance).
        Expected: Level should NOT be included.
        """
        alert = {"direction": "bullish", "raw_score": 75, "price": 6000.0}
        levels = {"poc": {"price": 5969.9, "ticker": "SPX"}}  # 30.1 pts below

        result = qualifier.process(alert, levels, 6000.0, alert_time=trading_time)

        assert result.confluence_count == 0, "Level outside max_distance should not be included"

    def test_very_high_confidence_signal(self, qualifier, prime_time):
        """
        Scenario: Very high confidence signal (100).
        Expected: Can still be adjusted but has high base.
        """
        alert = {"direction": "bullish", "raw_score": 100, "price": 6000.0}
        market_conditions = {
            "opinion_score": 3.0,  # Weak = -15
            "volatility_percentile": 50,
        }

        result = qualifier.process(
            alert,
            {},
            6000.0,
            market_conditions=market_conditions,
            alert_time=prime_time,  # Use prime_time to avoid time adjustments
        )

        # 100 - 15 (weak) = 85
        assert result.qualified_score == 85, (
            f"High confidence signal still gets adjusted, got {result.qualified_score}"
        )

    def test_low_confidence_unchanged(self, qualifier, prime_time):
        """
        Scenario: Low confidence signal with no adjustments.
        Expected: Confidence stays at original value when no factors apply.
        """
        alert = {"direction": "bullish", "raw_score": 40, "price": 6000.0}

        result = qualifier.process(alert, {}, 6000.0, alert_time=prime_time)

        # No levels, no market conditions, prime_time = no adjustments
        # Confidence should remain at 40
        assert result.qualified_score == 40, (
            f"Low confidence should stay at 40, got {result.qualified_score}"
        )
        assert result.raw_score == 40


class TestCombinedScenarios:
    """
    Test realistic combined scenarios with multiple factors.
    """

    def test_ideal_bullish_setup(self, qualifier, prime_time):
        """
        Scenario: Perfect bullish setup - support below, prime conditions.
        Expected: Maximum possible boost.
        """
        alert = {"direction": "bullish", "raw_score": 70, "price": 6000.0}
        levels = {
            "vwap": {"price": 5998.0, "ticker": "SPX"},
            "poc": {"price": 5997.0, "ticker": "SPX"},
        }
        market_conditions = {
            "opinion_score": 9.0,  # Prime = +20
            "momentum_state": "BullAccel",
            "volatility_percentile": 80,
        }

        result = qualifier.process(
            alert,
            levels,
            6000.0,
            market_conditions=market_conditions,
            alert_time=prime_time,  # Use prime_time to avoid time adjustments
        )

        # 70 + level_alignment_bonus + 20 (prime) = high confidence
        assert result.qualified_score > 85, (
            f"Ideal setup should produce high confidence, got {result.qualified_score}"
        )

    def test_poor_bullish_setup(self, qualifier, prime_time):
        """
        Scenario: Poor bullish setup - resistance above, weak conditions, bearish momentum.
        Expected: Significant penalty.
        """
        alert = {"direction": "bullish", "raw_score": 75, "price": 6000.0}
        levels = {
            "prior_rth_high": {"price": 6003.0, "ticker": "SPX"},  # Resistance above
        }
        market_conditions = {
            "opinion_score": 3.0,  # Weak = -15
            "momentum_state": "BearAccel",  # Freight train
            "volatility_percentile": 50,
        }

        result = qualifier.process(
            alert,
            levels,
            6000.0,
            market_conditions=market_conditions,
            alert_time=prime_time,  # Use prime_time to isolate condition effects
        )

        # 75 - level_penalty - 15 (weak) - freight_train_penalty = low confidence
        assert result.qualified_score < 65, (
            f"Poor setup should produce low confidence, got {result.qualified_score}"
        )

    def test_mixed_signals(self, qualifier, prime_time):
        """
        Scenario: Mixed signals - some good, some bad factors.
        Expected: Net effect reflects the balance.
        """
        alert = {"direction": "bearish", "raw_score": 75, "price": 6000.0}
        levels = {
            "prior_rth_high": {
                "price": 6002.0,
                "ticker": "SPX",
            },  # Good for bearish (resistance above)
            "prior_rth_low": {"price": 5997.0, "ticker": "SPX"},  # Bad for bearish (into support)
        }
        market_conditions = {
            "opinion_score": 6.0,  # Developing = +10
            "volatility_percentile": 60,
        }

        result = qualifier.process(
            alert,
            levels,
            6000.0,
            market_conditions=market_conditions,
            alert_time=prime_time,  # Use prime_time to avoid time adjustments
        )

        # The resistance bonus and support penalty should partially cancel out
        # With developing opinion (+10), expect moderate change from 75
        assert 60 <= result.qualified_score <= 95, (
            f"Mixed signals should produce moderate confidence, got {result.qualified_score}"
        )


class TestQualificationTrace:
    """
    Test that qualification trace provides useful debugging info.
    """

    def test_trace_includes_level_alignment(self, qualifier, trading_time):
        """
        Verify trace includes Level Alignment step with details.
        """
        alert = {"direction": "bullish", "raw_score": 75, "price": 6000.0}
        levels = {"poc": {"price": 5997.0, "ticker": "SPX"}}

        result = qualifier.process(alert, levels, 6000.0, alert_time=trading_time)

        trace = result.qualification_trace
        assert trace is not None, "Should have qualification trace"

        steps = trace.get("steps", [])
        alignment_step = next((s for s in steps if s["check"] == "Level Alignment"), None)
        assert alignment_step is not None, "Trace should include Level Alignment step"
        assert "effect" in alignment_step, "Step should include effect"

    def test_trace_includes_market_conditions(self, qualifier, trading_time):
        """
        Verify trace includes market condition checks.
        """
        alert = {"direction": "bullish", "raw_score": 75, "price": 6000.0}
        market_conditions = {
            "opinion": 3.0,
            "volatility_percentile": 50,
        }

        result = qualifier.process(
            alert, {}, 6000.0, market_conditions=market_conditions, alert_time=trading_time
        )

        trace = result.qualification_trace
        steps = trace.get("steps", [])

        # Should have market conditions steps (volatility blocker removed, but momentum/opinion remain)
        step_names = [s["check"] for s in steps]
        assert "Momentum Check" in step_names or "Opinion Score" in step_names


class TestLevelTouchCounting:
    """
    Test the _count_level_touches() pure function.

    Uses a state machine to count transitions from outside → inside the
    threshold zone around a level price.
    """

    def test_empty_price_list(self):
        """Empty price list → 0 touches."""
        from services.trading._qualification import _count_level_touches

        up_to = datetime(2026, 1, 9, 12, 0, 0, tzinfo=pytz.UTC)
        assert _count_level_touches([], 6000.0, 5.0, up_to) == 0

    def test_price_never_enters_threshold(self):
        """All prices far from level → 0 touches."""
        from services.trading._qualification import _count_level_touches

        up_to = datetime(2026, 1, 9, 12, 0, 0, tzinfo=pytz.UTC)
        prices = [
            (datetime(2026, 1, 9, 10, 0, tzinfo=pytz.UTC), 6020.0),
            (datetime(2026, 1, 9, 10, 5, tzinfo=pytz.UTC), 6025.0),
            (datetime(2026, 1, 9, 10, 10, tzinfo=pytz.UTC), 6030.0),
        ]
        assert _count_level_touches(prices, 6000.0, 5.0, up_to) == 0

    def test_single_touch(self):
        """Price enters zone once → 1 touch."""
        from services.trading._qualification import _count_level_touches

        up_to = datetime(2026, 1, 9, 12, 0, 0, tzinfo=pytz.UTC)
        prices = [
            (datetime(2026, 1, 9, 10, 0, tzinfo=pytz.UTC), 6020.0),  # Far away
            (datetime(2026, 1, 9, 10, 5, tzinfo=pytz.UTC), 6003.0),  # Within 5 pts
            (datetime(2026, 1, 9, 10, 10, tzinfo=pytz.UTC), 6002.0),  # Still in zone
        ]
        assert _count_level_touches(prices, 6000.0, 5.0, up_to) == 1

    def test_multiple_touches_with_exits(self):
        """Price enters zone, exits, enters again → 2 touches."""
        from services.trading._qualification import _count_level_touches

        up_to = datetime(2026, 1, 9, 12, 0, 0, tzinfo=pytz.UTC)
        prices = [
            (datetime(2026, 1, 9, 10, 0, tzinfo=pytz.UTC), 6020.0),  # Far
            (datetime(2026, 1, 9, 10, 5, tzinfo=pytz.UTC), 6003.0),  # Touch 1 (enter)
            (datetime(2026, 1, 9, 10, 10, tzinfo=pytz.UTC), 6001.0),  # Still in zone
            (datetime(2026, 1, 9, 10, 15, tzinfo=pytz.UTC), 6015.0),  # Exit zone
            (datetime(2026, 1, 9, 10, 20, tzinfo=pytz.UTC), 6004.0),  # Touch 2 (re-enter)
            (datetime(2026, 1, 9, 10, 25, tzinfo=pytz.UTC), 6020.0),  # Exit again
        ]
        assert _count_level_touches(prices, 6000.0, 5.0, up_to) == 2

    def test_staying_in_zone_is_one_touch(self):
        """Price stays in zone for multiple bars → still 1 touch."""
        from services.trading._qualification import _count_level_touches

        up_to = datetime(2026, 1, 9, 12, 0, 0, tzinfo=pytz.UTC)
        prices = [
            (datetime(2026, 1, 9, 10, 0, tzinfo=pytz.UTC), 6002.0),
            (datetime(2026, 1, 9, 10, 5, tzinfo=pytz.UTC), 6001.0),
            (datetime(2026, 1, 9, 10, 10, tzinfo=pytz.UTC), 5999.0),
            (datetime(2026, 1, 9, 10, 15, tzinfo=pytz.UTC), 6000.0),
        ]
        assert _count_level_touches(prices, 6000.0, 5.0, up_to) == 1

    def test_respects_up_to_cutoff(self):
        """Touches after up_to time are ignored."""
        from services.trading._qualification import _count_level_touches

        # Cutoff at 10:12 — only the first touch counts
        up_to = datetime(2026, 1, 9, 10, 12, 0, tzinfo=pytz.UTC)
        prices = [
            (datetime(2026, 1, 9, 10, 0, tzinfo=pytz.UTC), 6020.0),  # Far
            (datetime(2026, 1, 9, 10, 5, tzinfo=pytz.UTC), 6003.0),  # Touch 1 (before cutoff)
            (datetime(2026, 1, 9, 10, 10, tzinfo=pytz.UTC), 6015.0),  # Exit
            (datetime(2026, 1, 9, 10, 15, tzinfo=pytz.UTC), 6004.0),  # Touch 2 (after cutoff)
            (datetime(2026, 1, 9, 10, 20, tzinfo=pytz.UTC), 6020.0),  # Far
        ]
        assert _count_level_touches(prices, 6000.0, 5.0, up_to) == 1

    def test_three_distinct_touches(self):
        """Three distinct enter/exit cycles → 3 touches."""
        from services.trading._qualification import _count_level_touches

        up_to = datetime(2026, 1, 9, 12, 0, 0, tzinfo=pytz.UTC)
        prices = [
            (datetime(2026, 1, 9, 10, 0, tzinfo=pytz.UTC), 6003.0),  # Touch 1
            (datetime(2026, 1, 9, 10, 5, tzinfo=pytz.UTC), 6015.0),  # Exit
            (datetime(2026, 1, 9, 10, 10, tzinfo=pytz.UTC), 6002.0),  # Touch 2
            (datetime(2026, 1, 9, 10, 15, tzinfo=pytz.UTC), 6020.0),  # Exit
            (datetime(2026, 1, 9, 10, 20, tzinfo=pytz.UTC), 5998.0),  # Touch 3
            (datetime(2026, 1, 9, 10, 25, tzinfo=pytz.UTC), 6010.0),  # Exit
        ]
        assert _count_level_touches(prices, 6000.0, 5.0, up_to) == 3


class TestFreshnessFactor:
    """Test the _freshness_factor() pure function."""

    def test_zero_touches_is_fresh(self):
        from services.trading._qualification import _freshness_factor

        assert _freshness_factor(0) == 1.0

    def test_one_touch_is_fresh(self):
        from services.trading._qualification import _freshness_factor

        assert _freshness_factor(1) == 1.0

    def test_two_touches_is_fresh(self):
        from services.trading._qualification import _freshness_factor

        assert _freshness_factor(2) == 1.0

    def test_three_touches_is_stale(self):
        from services.trading._qualification import _freshness_factor, STALE_LEVEL_FACTOR

        assert _freshness_factor(3) == STALE_LEVEL_FACTOR

    def test_five_touches_is_stale(self):
        from services.trading._qualification import _freshness_factor, STALE_LEVEL_FACTOR

        assert _freshness_factor(5) == STALE_LEVEL_FACTOR


class TestLevelFreshness:
    """
    Integration tests for level freshness with the qualifier.

    Verifies that freshness multiplies into the level alignment scoring
    formula: contribution = base_adjustment x weight x decay x freshness
    """

    def test_fresh_opposing_level_full_penalty(self, qualifier, trading_time):
        """
        Scenario: Bullish signal with fresh resistance above (< 3 touches).
        Expected: Full penalty applied (freshness = 1.0).
        """
        alert = {"direction": "bullish", "raw_score": 75, "price": 6000.0}
        levels = {"prior_rth_high": {"price": 6002.0, "ticker": "SPX"}}

        # Price series with only 1 touch of the resistance level
        price_series = [
            (datetime(2026, 1, 9, 9, 0, tzinfo=pytz.UTC), 6001.0),  # Touch 1 (within 5 pts)
            (datetime(2026, 1, 9, 9, 5, tzinfo=pytz.UTC), 5990.0),  # Away
        ]

        result = qualifier.process(
            alert,
            levels,
            6000.0,
            alert_time=trading_time,
            price_series=price_series,
        )

        # Fresh level (1 touch < 3) → full penalty
        assert result.qualified_score < 75, "Fresh opposing level should apply full penalty"
        # Check breakdown has freshness = 1.0
        assert len(result.level_alignment_breakdown) == 1
        bd = result.level_alignment_breakdown[0]
        assert bd["touch_count"] == 1
        assert bd["freshness"] == 1.0

    def test_stale_opposing_level_reduced_penalty(self, qualifier, trading_time):
        """
        Scenario: Bullish signal with stale resistance above (4 touches).
        Expected: 25% penalty (freshness = 0.25).
        """
        alert = {"direction": "bullish", "raw_score": 75, "price": 6000.0}
        levels = {"prior_rth_high": {"price": 6002.0, "ticker": "SPX"}}

        # Price series with 4 touches of the resistance level (enter/exit 4 times)
        price_series = [
            (datetime(2026, 1, 9, 8, 0, tzinfo=pytz.UTC), 6001.0),  # Touch 1
            (datetime(2026, 1, 9, 8, 5, tzinfo=pytz.UTC), 5985.0),  # Away
            (datetime(2026, 1, 9, 8, 10, tzinfo=pytz.UTC), 6003.0),  # Touch 2
            (datetime(2026, 1, 9, 8, 15, tzinfo=pytz.UTC), 5980.0),  # Away
            (datetime(2026, 1, 9, 8, 20, tzinfo=pytz.UTC), 5999.0),  # Touch 3
            (datetime(2026, 1, 9, 8, 25, tzinfo=pytz.UTC), 5985.0),  # Away
            (datetime(2026, 1, 9, 8, 30, tzinfo=pytz.UTC), 6004.0),  # Touch 4
            (datetime(2026, 1, 9, 8, 35, tzinfo=pytz.UTC), 5980.0),  # Away
        ]

        result_stale = qualifier.process(
            alert,
            levels,
            6000.0,
            alert_time=trading_time,
            price_series=price_series,
        )

        # Also get result without freshness for comparison
        result_fresh = qualifier.process(
            alert,
            levels,
            6000.0,
            alert_time=trading_time,
        )

        # Stale level should have less penalty than fresh level
        assert result_stale.qualified_score > result_fresh.qualified_score, (
            f"Stale level ({result_stale.qualified_score}) should have less penalty "
            f"than fresh level ({result_fresh.qualified_score})"
        )
        # Check breakdown
        assert len(result_stale.level_alignment_breakdown) == 1
        bd = result_stale.level_alignment_breakdown[0]
        assert bd["touch_count"] == 4
        assert bd["freshness"] == 0.25

    def test_no_price_series_backward_compatible(self, qualifier, trading_time):
        """
        Scenario: No price_series provided (backward compatibility).
        Expected: Contribution unchanged, touch_count=0, freshness=1.0.
        """
        alert = {"direction": "bullish", "raw_score": 75, "price": 6000.0}
        levels = {"poc": {"price": 5998.0, "ticker": "SPX"}}

        result = qualifier.process(
            alert,
            levels,
            6000.0,
            alert_time=trading_time,
        )

        assert len(result.level_alignment_breakdown) == 1
        bd = result.level_alignment_breakdown[0]
        assert bd["touch_count"] == 0
        assert bd["freshness"] == 1.0
