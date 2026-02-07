"""
Unit tests for TradeAlertQualifier.

Tests the trade alert qualification pipeline that processes all trade alerts
through toggleable binary gates for ranging market, opposing zone wall,
freight train, and level congestion checks.
"""

from datetime import datetime, timedelta

import pytest
import pytz

# Skip if pydantic not installed (required by core modules via schemas)
pydantic = pytest.importorskip(
    "pydantic", reason="pydantic required for trade_alert_qualifier tests"
)

from services.trading._qualification import (
    TradeAlertQualificationResult,
    TradeAlertQualifier,
    _calculate_zone_health,
    _normalize_zone_direction,
    _resample_to_5m_closes,
)


@pytest.fixture
def base_config():
    """Minimal config for testing (no gates enabled)."""
    return {}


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
            raw_score=70,
            tags=["tag1", "tag2"],
            nearest_support={"name": "vwap", "price": 6000, "distance": 5.0, "side": "above"},
        )

        d = result.to_dict()

        assert d["action"] == "trade"
        assert d["raw_score"] == 70
        assert d["tags"] == ["tag1", "tag2"]
        assert d["nearest_support"]["name"] == "vwap"
        assert d["skip_reason"] is None
        assert d["nearest_resistance"] is None
        assert d["qualification_trace"] is None

    def test_skip_result_includes_reason(self):
        """Skip result should include skip_reason."""
        result = TradeAlertQualificationResult(
            action="skip",
            raw_score=50,
            skip_reason="ranging_market",
        )

        d = result.to_dict()
        assert d["action"] == "skip"
        assert d["skip_reason"] == "ranging_market"

    def test_default_fields(self):
        """Default field values should be correct."""
        result = TradeAlertQualificationResult(
            action="trade",
            raw_score=75,
        )

        assert result.tags == []
        assert result.skip_reason is None
        assert result.nearest_support is None
        assert result.nearest_resistance is None
        assert result.qualification_trace is None


class TestQualificationGates:
    """Tests for the toggleable binary qualification gates."""

    def _make_qualifier(self, config):
        tz = pytz.timezone("America/Los_Angeles")
        return TradeAlertQualifier(config, tz)

    def _make_alert_time(self):
        pt_tz = pytz.timezone("America/Los_Angeles")
        return pt_tz.localize(datetime(2026, 1, 6, 8, 0))

    # --- All gates disabled ---

    def test_all_gates_disabled_always_trades(self):
        """With no gates configured, alert should always result in action='trade'."""
        qualifier = self._make_qualifier({})
        alert = {"direction": "bullish", "raw_score": 70}

        result = qualifier.process(alert, {}, 6000.0, alert_time=self._make_alert_time())

        assert result.action == "trade"

    # --- Ranging Market Gate ---

    def test_ranging_market_blocks_when_ranging(self):
        """Ranging market gate enabled + price_structure='Ranging' should block."""
        config = {"gates": {"ranging_market": {"enabled": True}}}
        qualifier = self._make_qualifier(config)
        alert = {"direction": "bullish", "raw_score": 70}
        market_conditions = {"price_structure": "Ranging"}

        result = qualifier.process(
            alert,
            {},
            6000.0,
            market_conditions=market_conditions,
            alert_time=self._make_alert_time(),
        )

        assert result.action == "skip"
        assert result.skip_reason == "ranging_market"

    def test_ranging_market_passes_when_trending(self):
        """Ranging market gate enabled + price_structure='TrendingUp' should pass."""
        config = {"gates": {"ranging_market": {"enabled": True}}}
        qualifier = self._make_qualifier(config)
        alert = {"direction": "bullish", "raw_score": 70}
        market_conditions = {"price_structure": "TrendingUp"}

        result = qualifier.process(
            alert,
            {},
            6000.0,
            market_conditions=market_conditions,
            alert_time=self._make_alert_time(),
        )

        assert result.action == "trade"

    def test_ranging_market_passes_when_no_conditions(self):
        """Ranging market gate enabled but no market_conditions should pass (permissive)."""
        config = {"gates": {"ranging_market": {"enabled": True}}}
        qualifier = self._make_qualifier(config)
        alert = {"direction": "bullish", "raw_score": 70}

        result = qualifier.process(
            alert,
            {},
            6000.0,
            alert_time=self._make_alert_time(),
        )

        assert result.action == "trade"

    def test_ranging_with_require_acceleration_blocks_on_accel(self):
        """require_acceleration=True, Ranging + BearAccel should block."""
        config = {
            "gates": {
                "ranging_market": {"enabled": True, "require_acceleration": True},
            }
        }
        qualifier = self._make_qualifier(config)
        alert = {"direction": "bullish", "raw_score": 70}
        market_conditions = {"price_structure": "Ranging", "momentum_state": "BearAccel"}

        result = qualifier.process(
            alert,
            {},
            6000.0,
            market_conditions=market_conditions,
            alert_time=self._make_alert_time(),
        )

        assert result.action == "skip"
        assert "ranging_market" in result.skip_reason

    def test_ranging_with_require_acceleration_passes_on_decel(self):
        """require_acceleration=True, Ranging + BearDecel should pass (decel is not accel)."""
        config = {
            "gates": {
                "ranging_market": {"enabled": True, "require_acceleration": True},
            }
        }
        qualifier = self._make_qualifier(config)
        alert = {"direction": "bullish", "raw_score": 70}
        market_conditions = {"price_structure": "Ranging", "momentum_state": "BearDecel"}

        result = qualifier.process(
            alert,
            {},
            6000.0,
            market_conditions=market_conditions,
            alert_time=self._make_alert_time(),
        )

        assert result.action == "trade"

    # --- Freight Train Gate ---

    def test_freight_train_blocks_bullish_into_bear_accel(self):
        """Freight train gate: bullish trade into BearAccel should block."""
        config = {"gates": {"freight_train": {"enabled": True}}}
        qualifier = self._make_qualifier(config)
        alert = {"direction": "bullish", "raw_score": 75}
        market_conditions = {"momentum_state": "BearAccel"}

        result = qualifier.process(
            alert,
            {},
            6000.0,
            market_conditions=market_conditions,
            alert_time=self._make_alert_time(),
        )

        assert result.action == "skip"
        assert "freight_train" in result.skip_reason
        assert "BearAccel" in result.skip_reason

    def test_freight_train_blocks_bearish_into_bull_accel(self):
        """Freight train gate: bearish trade into BullAccel should block."""
        config = {"gates": {"freight_train": {"enabled": True}}}
        qualifier = self._make_qualifier(config)
        alert = {"direction": "bearish", "raw_score": 75}
        market_conditions = {"momentum_state": "BullAccel"}

        result = qualifier.process(
            alert,
            {},
            6000.0,
            market_conditions=market_conditions,
            alert_time=self._make_alert_time(),
        )

        assert result.action == "skip"
        assert "freight_train" in result.skip_reason
        assert "BullAccel" in result.skip_reason

    def test_freight_train_passes_aligned_momentum(self):
        """Freight train gate: bullish + BullAccel (aligned) should pass."""
        config = {"gates": {"freight_train": {"enabled": True}}}
        qualifier = self._make_qualifier(config)
        alert = {"direction": "bullish", "raw_score": 75}
        market_conditions = {"momentum_state": "BullAccel"}

        result = qualifier.process(
            alert,
            {},
            6000.0,
            market_conditions=market_conditions,
            alert_time=self._make_alert_time(),
        )

        assert result.action == "trade"

    def test_freight_train_passes_no_data(self):
        """Freight train gate enabled but no market_conditions should pass (permissive)."""
        config = {"gates": {"freight_train": {"enabled": True}}}
        qualifier = self._make_qualifier(config)
        alert = {"direction": "bullish", "raw_score": 75}

        result = qualifier.process(
            alert,
            {},
            6000.0,
            alert_time=self._make_alert_time(),
        )

        assert result.action == "trade"

    # --- Level Congestion Gate ---

    def test_level_congestion_blocks_when_enough_opposing(self):
        """Level congestion: 3+ opposing levels within scan distance should block."""
        config = {
            "gates": {
                "level_congestion": {
                    "enabled": True,
                    "min_opposing_levels": 3,
                    "scan_distance": 20.0,
                }
            }
        }
        qualifier = self._make_qualifier(config)
        alert = {"direction": "bullish", "raw_score": 70}
        # For bullish, levels above price are opposing (resistance)
        levels = {
            "level_a": {"price": 6005.0, "display_name": "A"},
            "level_b": {"price": 6010.0, "display_name": "B"},
            "level_c": {"price": 6015.0, "display_name": "C"},
        }

        result = qualifier.process(
            alert,
            levels,
            6000.0,
            alert_time=self._make_alert_time(),
        )

        assert result.action == "skip"
        assert "level_congestion" in result.skip_reason

    def test_level_congestion_passes_below_threshold(self):
        """Level congestion: 2 opposing levels when threshold is 3 should pass."""
        config = {
            "gates": {
                "level_congestion": {
                    "enabled": True,
                    "min_opposing_levels": 3,
                    "scan_distance": 20.0,
                }
            }
        }
        qualifier = self._make_qualifier(config)
        alert = {"direction": "bullish", "raw_score": 70}
        # Only 2 opposing levels (above price for bullish)
        levels = {
            "level_a": {"price": 6005.0, "display_name": "A"},
            "level_b": {"price": 6010.0, "display_name": "B"},
        }

        result = qualifier.process(
            alert,
            levels,
            6000.0,
            alert_time=self._make_alert_time(),
        )

        assert result.action == "trade"

    # --- Opposing Zone Wall Gate ---

    def test_opposing_zone_wall_blocks_healthy_supply_for_bullish(self):
        """Bullish trade with healthy supply zone above should be blocked."""
        config = {
            "gates": {
                "opposing_zone_wall": {
                    "enabled": True,
                    "min_health": 0.5,
                    "max_distance": 30.0,
                }
            }
        }
        qualifier = self._make_qualifier(config)
        alert = {"direction": "bullish", "raw_score": 70}
        pt_tz = pytz.timezone("America/Los_Angeles")
        zone_created = pt_tz.localize(datetime(2026, 1, 6, 7, 0))
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        # Supply zone above price (opposing for bullish), within max_distance
        fvg_zones = [
            {"direction": "supply", "top": 6020.0, "bottom": 6010.0, "created_at": zone_created},
        ]

        result = qualifier.process(
            alert,
            {},
            6000.0,
            fvg_zones=fvg_zones,
            alert_time=alert_time,
        )

        assert result.action == "skip"
        assert "opposing_zone_wall" in result.skip_reason

    def test_opposing_zone_wall_passes_damaged_zone(self):
        """Supply zone with health below min_health should not block."""
        config = {
            "gates": {
                "opposing_zone_wall": {
                    "enabled": True,
                    "min_health": 0.8,
                    "max_distance": 30.0,
                }
            }
        }
        qualifier = self._make_qualifier(config)
        alert = {"direction": "bullish", "raw_score": 70}
        pt_tz = pytz.timezone("America/Los_Angeles")
        zone_created = pt_tz.localize(datetime(2026, 1, 6, 7, 0))
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        fvg_zones = [
            {"direction": "supply", "top": 6020.0, "bottom": 6010.0, "created_at": zone_created},
        ]
        # Price series with bars inside the zone to cause damage
        prices = []
        base_time = pt_tz.localize(datetime(2026, 1, 6, 7, 5, 0))
        for i in range(120):  # 10 minutes of 5-second bars inside zone
            ts = base_time + timedelta(seconds=i * 5)
            prices.append((ts, 6015.0))  # Inside zone

        result = qualifier.process(
            alert,
            {},
            6000.0,
            fvg_zones=fvg_zones,
            alert_time=alert_time,
            price_series=prices,
        )

        assert result.action == "trade"

    def test_opposing_zone_wall_passes_far_zone(self):
        """Supply zone beyond max_distance should not block."""
        config = {
            "gates": {
                "opposing_zone_wall": {
                    "enabled": True,
                    "min_health": 0.5,
                    "max_distance": 30.0,
                }
            }
        }
        qualifier = self._make_qualifier(config)
        alert = {"direction": "bullish", "raw_score": 70}
        pt_tz = pytz.timezone("America/Los_Angeles")
        zone_created = pt_tz.localize(datetime(2026, 1, 6, 7, 0))
        alert_time = pt_tz.localize(datetime(2026, 1, 6, 8, 0))
        # Supply zone far above price (bottom at 6050, distance = 50 > max_distance 30)
        fvg_zones = [
            {"direction": "supply", "top": 6060.0, "bottom": 6050.0, "created_at": zone_created},
        ]

        result = qualifier.process(
            alert,
            {},
            6000.0,
            fvg_zones=fvg_zones,
            alert_time=alert_time,
        )

        assert result.action == "trade"


class TestBasicQualification:
    """Basic process() tests without gates."""

    @pytest.fixture
    def qualifier(self):
        tz = pytz.timezone("America/Los_Angeles")
        return TradeAlertQualifier({}, tz)

    def _make_alert_time(self):
        pt_tz = pytz.timezone("America/Los_Angeles")
        return pt_tz.localize(datetime(2026, 1, 6, 8, 0))

    def test_basic_bullish_qualification(self, qualifier):
        """Basic bullish trade with no gates should result in action='trade'."""
        alert = {"direction": "bullish", "raw_score": 70}

        result = qualifier.process(alert, {}, 6000.0, alert_time=self._make_alert_time())

        assert result.action == "trade"
        assert result.raw_score == 70

    def test_basic_bearish_qualification(self, qualifier):
        """Basic bearish trade with no gates should result in action='trade'."""
        alert = {"direction": "bearish", "raw_score": 80}

        result = qualifier.process(alert, {}, 6000.0, alert_time=self._make_alert_time())

        assert result.action == "trade"
        assert result.raw_score == 80

    def test_qualification_trace_built(self, qualifier, sample_levels):
        """Qualification trace should be built with signal, steps, and result."""
        alert = {"direction": "bullish", "raw_score": 70}

        result = qualifier.process(alert, sample_levels, 6000.0, alert_time=self._make_alert_time())

        assert result.qualification_trace is not None
        assert "signal" in result.qualification_trace
        assert "steps" in result.qualification_trace
        assert "result" in result.qualification_trace

    def test_raw_score_preserved(self, qualifier):
        """raw_score in result should match raw_score from input alert."""
        alert = {"direction": "bullish", "raw_score": 85}

        result = qualifier.process(alert, {}, 6000.0, alert_time=self._make_alert_time())

        assert result.raw_score == 85

    def test_missing_raw_score_defaults_to_zero(self, qualifier, sample_levels):
        """Missing raw_score should default to 0."""
        alert = {"direction": "bullish"}  # No raw_score

        result = qualifier.process(alert, sample_levels, 6000.0, alert_time=self._make_alert_time())

        assert result.raw_score == 0

    def test_none_raw_score_defaults_to_zero(self, qualifier, sample_levels):
        """None raw_score should default to 0."""
        alert = {"direction": "bullish", "raw_score": None}

        result = qualifier.process(alert, sample_levels, 6000.0, alert_time=self._make_alert_time())

        assert result.raw_score == 0

    def test_empty_levels_handled(self, qualifier):
        """Should handle empty levels dict gracefully."""
        alert = {"direction": "bullish", "raw_score": 70}

        result = qualifier.process(alert, {}, 6000.0, alert_time=self._make_alert_time())

        assert result.action == "trade"
        assert result.nearest_support is None
        assert result.nearest_resistance is None

    def test_no_alert_time_uses_now(self, qualifier, sample_levels):
        """Should use current time if alert_time not provided."""
        alert = {"direction": "bullish", "raw_score": 70}

        # This should not raise - will use datetime.now()
        result = qualifier.process(alert, sample_levels, 6000.0)

        assert result.action in ["trade", "skip"]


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


# ======================================================================
# Zone Health Tests
# ======================================================================


class TestNormalizeZoneDirection:
    """Tests for _normalize_zone_direction."""

    def test_demand_stays_demand(self):
        assert _normalize_zone_direction("demand") == "demand"

    def test_supply_stays_supply(self):
        assert _normalize_zone_direction("supply") == "supply"

    def test_bullish_becomes_demand(self):
        assert _normalize_zone_direction("bullish") == "demand"

    def test_bearish_becomes_supply(self):
        assert _normalize_zone_direction("bearish") == "supply"

    def test_case_insensitive(self):
        assert _normalize_zone_direction("Demand") == "demand"
        assert _normalize_zone_direction("SUPPLY") == "supply"
        assert _normalize_zone_direction("Bullish") == "demand"


class TestResampleTo5mCloses:
    """Tests for _resample_to_5m_closes."""

    def setup_method(self):
        self.tz = pytz.timezone("America/Los_Angeles")

    def test_empty_prices_returns_empty(self):
        up_to = self.tz.localize(datetime(2026, 1, 5, 10, 0, 0))
        assert _resample_to_5m_closes([], up_to) == []

    def test_prices_spanning_3_bars(self):
        """Prices across 3 five-minute bars should produce 3 closes."""
        base = self.tz.localize(datetime(2026, 1, 5, 10, 0, 0))
        prices = [
            # Bar 1: 10:00-10:04
            (base.replace(minute=0, second=0), 6000.0),
            (base.replace(minute=1, second=0), 6001.0),
            (base.replace(minute=4, second=55), 6002.0),  # last in bar 1
            # Bar 2: 10:05-10:09
            (base.replace(minute=5, second=0), 6003.0),
            (base.replace(minute=9, second=55), 6005.0),  # last in bar 2
            # Bar 3: 10:10-10:14
            (base.replace(minute=10, second=0), 6006.0),
            (base.replace(minute=14, second=55), 6008.0),  # last in bar 3
        ]
        up_to = base.replace(minute=20, second=0)

        result = _resample_to_5m_closes(prices, up_to)

        assert len(result) == 3
        # Check closes are the last price in each bar
        assert result[0][1] == 6002.0  # Bar 1 close
        assert result[1][1] == 6005.0  # Bar 2 close
        assert result[2][1] == 6008.0  # Bar 3 close

    def test_prices_after_up_to_excluded(self):
        """Prices at or after up_to should be excluded."""
        base = self.tz.localize(datetime(2026, 1, 5, 10, 0, 0))
        prices = [
            (base.replace(minute=0, second=0), 6000.0),
            (base.replace(minute=4, second=0), 6001.0),
            (base.replace(minute=5, second=0), 6002.0),  # At up_to - excluded
            (base.replace(minute=10, second=0), 6003.0),  # After up_to - excluded
        ]
        up_to = base.replace(minute=5, second=0)

        result = _resample_to_5m_closes(prices, up_to)

        assert len(result) == 1
        assert result[0][1] == 6001.0


class TestCalculateZoneHealth:
    """Tests for _calculate_zone_health."""

    def setup_method(self):
        self.tz = pytz.timezone("America/Los_Angeles")
        self.zone_created = self.tz.localize(datetime(2026, 1, 5, 9, 0, 0))

    def test_no_bars_inside_zone_full_health(self):
        """Zone with no damaging bars should have health 1.0."""
        # Bar closes outside zone
        bar_closes = [
            (self.tz.localize(datetime(2026, 1, 5, 9, 5, 0)), 6020.0),  # Above zone
            (self.tz.localize(datetime(2026, 1, 5, 9, 10, 0)), 6025.0),  # Above zone
        ]
        health, damage_bars = _calculate_zone_health(6010.0, 6000.0, self.zone_created, bar_closes)

        assert health == 1.0
        assert damage_bars == 0

    def test_bars_inside_zone_reduce_health(self):
        """Bars closing inside zone should reduce health."""
        bar_closes = [
            (self.tz.localize(datetime(2026, 1, 5, 9, 5, 0)), 6005.0),  # Inside zone
            (self.tz.localize(datetime(2026, 1, 5, 9, 10, 0)), 6005.0),  # Inside zone
        ]
        health, damage_bars = _calculate_zone_health(6010.0, 6000.0, self.zone_created, bar_closes)

        # Zone depth=10, baseline=5 → starting HP=200
        # Each bar at 6005: penetration=min(5,5)=5, damage=50
        # Two bars: HP=200-100=100, health=100/200=0.5
        assert health == 0.5
        assert damage_bars == 2

    def test_deep_zone_more_resilient(self):
        """Deeper zones have more starting HP and are more resilient."""
        # Bar close in the middle of both zones
        bar_closes = [
            (self.tz.localize(datetime(2026, 1, 5, 9, 5, 0)), 6005.0),
        ]
        # Shallow zone: 5 pts depth (6003-6008), bar at 6005 is in the middle
        shallow_health, _ = _calculate_zone_health(6008.0, 6003.0, self.zone_created, bar_closes)
        # Deep zone: 15 pts depth (6000-6015), bar at 6005 is in the zone
        deep_health, _ = _calculate_zone_health(6015.0, 6000.0, self.zone_created, bar_closes)

        # Deep zone should retain more health (more starting HP)
        assert deep_health > shallow_health

    def test_bars_before_zone_creation_ignored(self):
        """Bars from before zone creation should not deal damage."""
        bar_closes = [
            (self.tz.localize(datetime(2026, 1, 5, 8, 55, 0)), 6005.0),  # Before zone
        ]
        health, damage_bars = _calculate_zone_health(6010.0, 6000.0, self.zone_created, bar_closes)

        assert health == 1.0
        assert damage_bars == 0

    def test_empty_bar_closes(self):
        """No bar data should return full health."""
        health, damage_bars = _calculate_zone_health(6010.0, 6000.0, self.zone_created, [])

        assert health == 1.0
        assert damage_bars == 0
