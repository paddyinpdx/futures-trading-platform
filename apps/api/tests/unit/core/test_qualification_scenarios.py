"""
Trade Alert Qualification Scenario Tests

These tests verify that the trade alert qualification mechanism produces
sensible results that an end user would expect in various market scenarios.

The qualification system evaluates trade signals based on:
1. Level Context: Is price near supportive or opposing levels?
2. Support/Resistance Proximity: How close is price to key S/R levels?
3. Market Conditions: Volatility, momentum, opinion
4. Time adjustments: Early session, lunch doldrums, late session
5. Hard rejections: Signals at opposing levels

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
        "min_confidence": 65,
        "level_context": {
            "threshold": 5.0,
            "max_bonus": 25,
            "max_penalty": -25,
            "resistance_penalty": 0.5,
            "weights": {
                "1m200SMA": 2,
                "5m8EMA": 1,
                "vwap": 3,
                "poc": 4,
                "prior_rth_high": 5,
                "prior_rth_low": 5,
            },
        },
        "conditions": {
            "min_volatility_percentile": 25,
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


class TestLevelContextBullish:
    """
    Test Level Context for BULLISH signals.

    For bullish signals:
    - Support BELOW price = GOOD (price has floor to bounce from)
    - Resistance ABOVE price = BAD (price might stall)
    """

    def test_bullish_with_support_below_gets_bonus(self, qualifier, trading_time):
        """
        Scenario: Bullish reversal signal with POC support 3 points below.
        Expected: Positive level context adjustment (POC weight=4).
        """
        alert = {"direction": "bullish", "confidence": 75, "price": 6000.0}
        levels = {"poc": {"price": 5997.0, "ticker": "SPX"}}  # 3 pts below

        result = qualifier.process(alert, levels, 6000.0, alert_time=trading_time)

        # POC below price for bullish = supportive = +weight
        assert result.confidence >= 75, "Bullish with support below should get bonus"
        assert "level_context" in str(result.tags) or result.confluence_count >= 1

    def test_bullish_with_resistance_above_gets_penalty(self, qualifier, trading_time):
        """
        Scenario: Bullish signal but prior day high is 2 points above.
        Expected: Negative adjustment (price might fail at resistance).
        """
        alert = {"direction": "bullish", "confidence": 75, "price": 6000.0}
        levels = {"prior_rth_high": {"price": 6002.0, "ticker": "SPX"}}  # 2 pts above

        result = qualifier.process(alert, levels, 6000.0, alert_time=trading_time)

        # Resistance above for bullish = opposing = -weight * 0.5
        assert result.confidence <= 75, "Bullish into resistance should get penalty"

    def test_bullish_with_multiple_support_levels(self, qualifier, trading_time):
        """
        Scenario: Bullish signal with VWAP and POC both below price.
        Expected: Cumulative bonus from both levels.
        """
        alert = {"direction": "bullish", "confidence": 70, "price": 6000.0}
        levels = {
            "vwap": {"price": 5998.0, "ticker": "SPX"},  # 2 pts below
            "poc": {"price": 5996.0, "ticker": "SPX"},  # 4 pts below
        }

        result = qualifier.process(alert, levels, 6000.0, alert_time=trading_time)

        # Both VWAP (weight=3) and POC (weight=4) below = +7 total
        assert result.confidence > 70, "Multiple support levels should compound bonus"
        assert result.confluence_count == 2

    def test_bullish_with_conflicting_levels(self, qualifier, trading_time):
        """
        Scenario: Bullish signal with support below BUT resistance above.
        Expected: Net effect depends on weights (could be positive, negative, or neutral).
        """
        alert = {"direction": "bullish", "confidence": 75, "price": 6000.0}
        levels = {
            "poc": {"price": 5998.0, "ticker": "SPX"},  # 2 pts below (supportive)
            "prior_rth_high": {"price": 6002.0, "ticker": "SPX"},  # 2 pts above (opposing)
        }

        result = qualifier.process(alert, levels, 6000.0, alert_time=trading_time)

        # POC below = +4, prior_rth_high above = -5 * 0.5 = -2.5
        # Net = +4 - 2.5 = +1.5 rounds to +2
        assert result.confluence_count == 2


class TestLevelContextBearish:
    """
    Test Level Context for BEARISH signals.

    For bearish signals:
    - Resistance ABOVE price = GOOD (price has ceiling to reject from)
    - Support BELOW price = BAD (price might bounce)
    """

    def test_bearish_with_resistance_above_gets_bonus(self, qualifier, trading_time):
        """
        Scenario: Bearish reversal signal with prior day high 3 points above.
        Expected: Positive adjustment (price rejecting from resistance).
        """
        alert = {"direction": "bearish", "confidence": 75, "price": 6000.0}
        levels = {"prior_rth_high": {"price": 6003.0, "ticker": "SPX"}}  # 3 pts above

        result = qualifier.process(alert, levels, 6000.0, alert_time=trading_time)

        # prior_rth_high above for bearish = supportive = +weight
        assert result.confidence >= 75, "Bearish with resistance above should get bonus"

    def test_bearish_with_support_below_gets_penalty(self, qualifier, trading_time):
        """
        Scenario: Bearish signal but POC support is 2 points below.
        Expected: Negative adjustment (price might bounce off support).
        """
        alert = {"direction": "bearish", "confidence": 75, "price": 6000.0}
        levels = {"poc": {"price": 5998.0, "ticker": "SPX"}}  # 2 pts below

        result = qualifier.process(alert, levels, 6000.0, alert_time=trading_time)

        # Support below for bearish = opposing = -weight * 0.5
        assert result.confidence <= 75, "Bearish into support should get penalty"

    def test_bearish_near_200sma_below_price(self, qualifier, trading_time):
        """
        Scenario: Bearish signal with 1m 200 SMA just below current price.
        This is the exact bug scenario that was fixed - SMA below should be
        treated as support (bad for bears), not resistance.
        """
        alert = {"direction": "bearish", "confidence": 75, "price": 6921.50}
        levels = {"1m200SMA": {"price": 6921.34, "ticker": "SPX"}}  # 0.16 pts below

        result = qualifier.process(alert, levels, 6921.50, alert_time=trading_time)

        # 1m200SMA BELOW price for bearish = support = opposing = -weight * 0.5
        # With weight=2, penalty = -2 * 0.5 = -1
        # But this rounds to 0 or -1, should NOT be positive
        assert result.confidence <= 75, "Bearish with support below should NOT get bonus"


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
        alert = {"direction": "bullish", "confidence": 75, "price": 6000.0}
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
        assert result.confidence == 60, f"Expected 75-15=60, got {result.confidence}"
        assert "weak" in str(result.tags).lower()

    def test_prime_conditions_bonus(self, qualifier, prime_time):
        """
        Scenario: Signal during prime market conditions (opinion >= 8.0).
        Expected: +20 bonus per config.
        """
        alert = {"direction": "bullish", "confidence": 70, "price": 6000.0}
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
        assert result.confidence == 90, f"Expected 70+20=90, got {result.confidence}"
        assert "prime" in str(result.tags).lower()

    def test_low_volatility_skips_signal(self, qualifier, trading_time):
        """
        Scenario: Signal during very low volatility (below minimum percentile).
        Expected: Skip the signal entirely.
        """
        alert = {"direction": "bullish", "confidence": 80, "price": 6000.0}
        market_conditions = {
            "opinion": 5.0,
            "volatility_percentile": 20,  # Below 25% minimum
        }

        result = qualifier.process(
            alert, {}, 6000.0, market_conditions=market_conditions, alert_time=trading_time
        )

        assert result.action == "skip", "Low volatility should skip signal"
        assert "volatility" in result.skip_reason.lower()

    def test_freight_train_momentum_against_signal(self, qualifier, trading_time):
        """
        Scenario: Bullish reversal during strong bearish acceleration.
        Expected: Penalty for fighting the momentum.
        """
        alert = {"direction": "bullish", "confidence": 75, "price": 6000.0}
        market_conditions = {
            "opinion": 5.0,
            "momentum_state": "BearAccel",  # Strong bearish momentum
            "volatility_percentile": 50,
        }

        result = qualifier.process(
            alert, {}, 6000.0, market_conditions=market_conditions, alert_time=trading_time
        )

        # Bullish into BearAccel = freight train penalty
        assert result.confidence < 75, "Bullish into BearAccel should get penalty"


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
        alert = {"direction": "bullish", "confidence": 85, "price": 6000.0}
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
        alert = {"direction": "bearish", "confidence": 85, "price": 6000.0}
        levels = {"prior_rth_low": {"price": 5998.5, "ticker": "SPX"}}  # Only 1.5 pts below

        result = qualifier.process(alert, levels, 6000.0, alert_time=trading_time)

        # Within 2pt rejection distance for bearish at support
        assert result.action == "skip", "Bearish too close to support should be rejected"
        assert "bearish_at_support" in result.skip_reason

    @pytest.mark.skip(reason="Hard rejection distance feature needs review")
    def test_bullish_above_rejection_distance_allowed(self, qualifier, trading_time):
        """
        Scenario: Bullish signal with resistance 3 points above.
        Expected: Not rejected (outside rejection distance), but may get penalty.
        """
        alert = {"direction": "bullish", "confidence": 75, "price": 6000.0}
        levels = {"prior_rth_high": {"price": 6003.0, "ticker": "SPX"}}  # 3 pts above

        result = qualifier.process(alert, levels, 6000.0, alert_time=trading_time)

        # Outside 2pt rejection distance, should not be hard rejected
        assert result.action == "trade", "Bullish 3pts from resistance should not be rejected"


class TestTimeAdjustments:
    """
    Test Time-of-Day adjustments.

    Different trading sessions have different characteristics:
    - Early session (6:30-7:00 PT): Volatile, less reliable
    - Lunch doldrums (11:00-12:00 PT): Low volume, choppy
    - Late session (12:30-13:00 PT): Near close, time decay critical
    """

    @pytest.mark.skip(reason="Opening hour bonus feature not implemented")
    def test_opening_hour_bonus(self, qualifier, opening_time):
        """
        Scenario: Signal at market open (6:45 AM PT).
        Expected: Opening hour BONUS (1.2x multiplier) - early session is prime time for 0DTE.
        """
        alert = {"direction": "bullish", "confidence": 75, "price": 6000.0}
        result = qualifier.process(alert, {}, 6000.0, alert_time=opening_time)

        # Opening hour = 1.2x multiplier bonus
        assert result.confidence > 75, f"Opening hour should apply bonus, got {result.confidence}"
        assert "opening" in str(result.tags).lower()

    def test_lunch_doldrums_adjustment(self, qualifier):
        """
        Scenario: Signal during lunch hour (11:30 AM PT).
        Expected: Lunch doldrums adjustment applied.
        """
        tz = pytz.timezone("America/Los_Angeles")
        lunch_time = tz.localize(datetime(2026, 1, 9, 11, 30, 0))

        alert = {"direction": "bullish", "confidence": 80, "price": 6000.0}
        result = qualifier.process(alert, {}, 6000.0, alert_time=lunch_time)

        # Lunch session multiplier or penalty
        assert result.confidence <= 80, "Lunch doldrums should adjust confidence"


class TestEdgeCases:
    """
    Test edge cases and boundary conditions.
    """

    def test_no_levels_available(self, qualifier, prime_time):
        """
        Scenario: Signal with no levels data available.
        Expected: No level-based adjustments, rely on other factors.
        """
        alert = {"direction": "bullish", "confidence": 75, "price": 6000.0}

        result = qualifier.process(alert, {}, 6000.0, alert_time=prime_time)

        # No levels = no level context adjustment (use prime_time to avoid time adjustments)
        assert result.confidence == 75, "No levels should mean no level adjustment"

    def test_level_at_exact_threshold_distance(self, qualifier, trading_time):
        """
        Scenario: Level exactly 5 points away (at threshold boundary).
        Expected: Level should be included (threshold is inclusive).
        """
        alert = {"direction": "bullish", "confidence": 75, "price": 6000.0}
        levels = {"poc": {"price": 5995.0, "ticker": "SPX"}}  # Exactly 5 pts below

        result = qualifier.process(alert, levels, 6000.0, alert_time=trading_time)

        assert result.confluence_count >= 1, "Level at threshold should be included"

    def test_level_just_outside_threshold(self, qualifier, trading_time):
        """
        Scenario: Level 5.1 points away (just outside threshold).
        Expected: Level should NOT be included.
        """
        alert = {"direction": "bullish", "confidence": 75, "price": 6000.0}
        levels = {"poc": {"price": 5994.9, "ticker": "SPX"}}  # 5.1 pts below

        result = qualifier.process(alert, levels, 6000.0, alert_time=trading_time)

        assert result.confluence_count == 0, "Level outside threshold should not be included"

    def test_very_high_confidence_signal(self, qualifier, prime_time):
        """
        Scenario: Very high confidence signal (100).
        Expected: Can still be adjusted but has high base.
        """
        alert = {"direction": "bullish", "confidence": 100, "price": 6000.0}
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
        assert (
            result.confidence == 85
        ), f"High confidence signal still gets adjusted, got {result.confidence}"

    def test_low_confidence_unchanged(self, qualifier, prime_time):
        """
        Scenario: Low confidence signal with no adjustments.
        Expected: Confidence stays at original value when no factors apply.
        """
        alert = {"direction": "bullish", "confidence": 40, "price": 6000.0}

        result = qualifier.process(alert, {}, 6000.0, alert_time=prime_time)

        # No levels, no market conditions, prime_time = no adjustments
        # Confidence should remain at 40
        assert result.confidence == 40, f"Low confidence should stay at 40, got {result.confidence}"
        assert result.original_confidence == 40


class TestCombinedScenarios:
    """
    Test realistic combined scenarios with multiple factors.
    """

    def test_ideal_bullish_setup(self, qualifier, prime_time):
        """
        Scenario: Perfect bullish setup - support below, prime conditions.
        Expected: Maximum possible boost.
        """
        alert = {"direction": "bullish", "confidence": 70, "price": 6000.0}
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

        # 70 + level_context_bonus + support_proximity + 20 (prime) = high confidence
        assert (
            result.confidence > 85
        ), f"Ideal setup should produce high confidence, got {result.confidence}"

    def test_poor_bullish_setup(self, qualifier, prime_time):
        """
        Scenario: Poor bullish setup - resistance above, weak conditions, bearish momentum.
        Expected: Significant penalty.
        """
        alert = {"direction": "bullish", "confidence": 75, "price": 6000.0}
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
        assert (
            result.confidence < 65
        ), f"Poor setup should produce low confidence, got {result.confidence}"

    def test_mixed_signals(self, qualifier, prime_time):
        """
        Scenario: Mixed signals - some good, some bad factors.
        Expected: Net effect reflects the balance.
        """
        alert = {"direction": "bearish", "confidence": 75, "price": 6000.0}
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
        assert (
            60 <= result.confidence <= 95
        ), f"Mixed signals should produce moderate confidence, got {result.confidence}"


class TestQualificationTrace:
    """
    Test that qualification trace provides useful debugging info.
    """

    def test_trace_includes_level_context(self, qualifier, trading_time):
        """
        Verify trace includes Level Context step with details.
        """
        alert = {"direction": "bullish", "confidence": 75, "price": 6000.0}
        levels = {"poc": {"price": 5997.0, "ticker": "SPX"}}

        result = qualifier.process(alert, levels, 6000.0, alert_time=trading_time)

        trace = result.qualification_trace
        assert trace is not None, "Should have qualification trace"

        steps = trace.get("steps", [])
        level_context_step = next((s for s in steps if s["check"] == "Level Context"), None)
        assert level_context_step is not None, "Trace should include Level Context step"
        assert "effect" in level_context_step, "Step should include effect"

    def test_trace_includes_market_conditions(self, qualifier, trading_time):
        """
        Verify trace includes market condition checks.
        """
        alert = {"direction": "bullish", "confidence": 75, "price": 6000.0}
        market_conditions = {
            "opinion": 3.0,
            "volatility_percentile": 50,
        }

        result = qualifier.process(
            alert, {}, 6000.0, market_conditions=market_conditions, alert_time=trading_time
        )

        trace = result.qualification_trace
        steps = trace.get("steps", [])

        # Should have volatility and weak conditions steps
        step_names = [s["check"] for s in steps]
        assert "Volatility Check" in step_names or any("olat" in n for n in step_names)
