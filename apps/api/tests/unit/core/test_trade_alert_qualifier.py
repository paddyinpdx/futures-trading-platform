"""
Unit tests for TradeAlertQualifier.

Tests the trade alert qualification pipeline that processes all trade alerts
through toggleable binary gates (BB %B trend, FVGREV power-candle negation).
"""

from datetime import datetime

import pytest

# Skip if pydantic not installed (required by core modules via schemas)
pydantic = pytest.importorskip(
    "pydantic", reason="pydantic required for trade_alert_qualifier tests"
)

from constants.market import PT_TZ
from services.trading._zone_health_tracker import ZoneHealthTracker, ZoneState


def calculate_zone_health(
    zone_top: float,
    zone_bottom: float,
    zone_created_at: datetime,
    bar_closes: list[tuple[datetime, float]],
    ticker: str = "",
) -> tuple[float, int]:
    """Test helper — compute zone health via ZoneHealthTracker."""
    depth = zone_top - zone_bottom
    if depth <= 0:
        return 1.0, 0

    tracker = ZoneHealthTracker(db_pool=None, ticker=ticker, backtest_mode=True)
    zone = ZoneState(
        zone_id=1,
        direction="demand",
        top=zone_top,
        bottom=zone_bottom,
        created_at=zone_created_at,
        current_hp=tracker._compute_starting_hp(depth),
        starting_hp=tracker._compute_starting_hp(depth),
    )
    damage_bars = 0
    for ts, close in bar_closes:
        ts_aware = ts if ts.tzinfo is not None else ts.replace(tzinfo=zone_created_at.tzinfo)
        if ts_aware <= zone_created_at:
            continue
        if zone_bottom <= close <= zone_top:
            tracker._apply_bar_damage(zone, close)
            damage_bars += 1
    return zone.health, damage_bars


from services.trading._qualification import (
    TradeAlertQualificationResult,
    TradeAlertQualifier,
)


@pytest.fixture
def base_config():
    """Minimal config for testing (no gates enabled)."""
    return {}


@pytest.fixture
def qualifier(base_config):
    """Create a qualifier instance with base config."""
    tz = PT_TZ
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
            tags=["tag1", "tag2"],
            nearest_support={"name": "vwap", "price": 6000, "distance": 5.0, "side": "above"},
        )

        d = result.to_dict()

        assert d["action"] == "trade"
        assert d["tags"] == ["tag1", "tag2"]
        assert d["nearest_support"]["name"] == "vwap"
        assert d["skip_reason"] is None
        assert d["nearest_resistance"] is None
        assert d["qualification_trace"] is None

    def test_skip_result_includes_reason(self):
        """Skip result should include skip_reason."""
        result = TradeAlertQualificationResult(
            action="skip",
            skip_reason="ranging_market",
        )

        d = result.to_dict()
        assert d["action"] == "skip"
        assert d["skip_reason"] == "ranging_market"

    def test_default_fields(self):
        """Default field values should be correct."""
        result = TradeAlertQualificationResult(
            action="trade",
        )

        assert result.tags == []
        assert result.skip_reason is None
        assert result.nearest_support is None
        assert result.nearest_resistance is None
        assert result.qualification_trace is None


class TestQualificationGates:
    """Tests for the toggleable binary qualification gates."""

    def _make_qualifier(self, config):
        tz = PT_TZ
        return TradeAlertQualifier(config, tz)

    def _make_alert_time(self):
        pt_tz = PT_TZ
        return pt_tz.localize(datetime(2026, 1, 6, 8, 0))

    # --- All gates disabled ---

    def test_all_gates_disabled_always_trades(self):
        """With no gates configured, alert should always result in action='trade'."""
        qualifier = self._make_qualifier({})
        alert = {"direction": "bullish"}

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=self._make_alert_time()
        )

        assert result.action == "trade"

    # --- BB %B Trend Gate (FVGREV only) ---

    def _make_bb_series(self, values: list[float], alert_time: datetime | None = None):
        """Build a BB %B time series from a list of values (5-min intervals)."""
        base = alert_time or self._make_alert_time()
        from datetime import timedelta

        return [
            (base - timedelta(minutes=5 * (len(values) - i - 1)), v) for i, v in enumerate(values)
        ]

    def test_bb_pctb_trend_blocks_bearish_fvgrev_uptrend(self):
        """Bearish FVGREV blocked when avg %B > 0.80 (strong uptrend)."""
        config = {"gates": {"bb_pctb_trend": {"enabled": True, "lookback_bars": 8}}}
        qualifier = self._make_qualifier(config)
        alert = {"direction": "bearish", "source": "FVGREV"}
        bb_series = self._make_bb_series([0.85, 0.88, 0.82, 0.90, 0.87, 0.83, 0.86, 0.89])

        result = qualifier.process(
            alert,
            {},
            6000.0,
            level_ticker="MNQ",
            alert_time=self._make_alert_time(),
            bb_pctb_series=bb_series,
        )

        assert result.action == "skip"
        assert "bb_pctb_trend" in result.skip_reason

    def test_bb_pctb_trend_blocks_bullish_fvgrev_downtrend(self):
        """Bullish FVGREV blocked when avg %B < 0.20 (strong downtrend)."""
        config = {"gates": {"bb_pctb_trend": {"enabled": True, "lookback_bars": 8}}}
        qualifier = self._make_qualifier(config)
        alert = {"direction": "bullish", "source": "FVGREV"}
        bb_series = self._make_bb_series([0.12, 0.15, 0.10, 0.08, 0.14, 0.11, 0.13, 0.09])

        result = qualifier.process(
            alert,
            {},
            6000.0,
            level_ticker="MNQ",
            alert_time=self._make_alert_time(),
            bb_pctb_series=bb_series,
        )

        assert result.action == "skip"
        assert "bb_pctb_trend" in result.skip_reason

    def test_bb_pctb_trend_passes_mean_reversion_regime(self):
        """FVGREV passes when avg %B is in mean-reversion range."""
        config = {"gates": {"bb_pctb_trend": {"enabled": True, "lookback_bars": 8}}}
        qualifier = self._make_qualifier(config)
        alert = {"direction": "bearish", "source": "FVGREV"}
        bb_series = self._make_bb_series([0.55, 0.48, 0.52, 0.60, 0.45, 0.50, 0.53, 0.47])

        result = qualifier.process(
            alert,
            {},
            6000.0,
            level_ticker="MNQ",
            alert_time=self._make_alert_time(),
            bb_pctb_series=bb_series,
        )

        assert result.action == "trade"

    # --- HTF Trend Filter Gate (FVGREV only) ---

    def test_trend_filter_blocks_bearish_uptrend(self):
        """Bearish FVGREV blocked when price > HTF MA (uptrend)."""
        config = {"gates": {"trend_filter": {"enabled": True}}}
        qualifier = self._make_qualifier(config)
        alert = {"direction": "bearish", "source": "FVGREV"}
        result = qualifier.process(
            alert,
            {},
            6100.0,
            level_ticker="MNQ",
            alert_time=self._make_alert_time(),
            trend_ma=6000.0,
        )
        assert result.action == "skip"
        assert "trend_filter" in result.skip_reason

    def test_trend_filter_blocks_bullish_downtrend(self):
        """Bullish FVGREV blocked when price < HTF MA (downtrend)."""
        config = {"gates": {"trend_filter": {"enabled": True}}}
        qualifier = self._make_qualifier(config)
        alert = {"direction": "bullish", "source": "FVGREV"}
        result = qualifier.process(
            alert,
            {},
            5900.0,
            level_ticker="MNQ",
            alert_time=self._make_alert_time(),
            trend_ma=6000.0,
        )
        assert result.action == "skip"
        assert "trend_filter" in result.skip_reason

    def test_trend_filter_passes_bullish_uptrend(self):
        """Bullish FVGREV (with-trend) passes in an uptrend (price > MA)."""
        config = {"gates": {"trend_filter": {"enabled": True}}}
        qualifier = self._make_qualifier(config)
        alert = {"direction": "bullish", "source": "FVGREV"}
        result = qualifier.process(
            alert,
            {},
            6100.0,
            level_ticker="MNQ",
            alert_time=self._make_alert_time(),
            trend_ma=6000.0,
        )
        assert result.action == "trade"

    def test_trend_filter_passes_bearish_downtrend(self):
        """Bearish FVGREV (with-trend) passes in a downtrend (price < MA)."""
        config = {"gates": {"trend_filter": {"enabled": True}}}
        qualifier = self._make_qualifier(config)
        alert = {"direction": "bearish", "source": "FVGREV"}
        result = qualifier.process(
            alert,
            {},
            5900.0,
            level_ticker="MNQ",
            alert_time=self._make_alert_time(),
            trend_ma=6000.0,
        )
        assert result.action == "trade"

    def test_trend_filter_chop_band_stands_aside(self):
        """Inside the chop band, BOTH directions are blocked (stand aside)."""
        config = {"gates": {"trend_filter": {"enabled": True, "chop_band": 25.0}}}
        qualifier = self._make_qualifier(config)
        for direction in ("bullish", "bearish"):
            alert = {"direction": direction, "source": "FVGREV"}
            result = qualifier.process(
                alert,
                {},
                6010.0,
                level_ticker="MNQ",
                alert_time=self._make_alert_time(),
                trend_ma=6000.0,
            )
            assert result.action == "skip"
            assert "trend_filter" in result.skip_reason

    def test_trend_filter_passes_non_fvgrev_source(self):
        """Gate is FVGREV-scoped; a non-FVGREV source is never trend-blocked."""
        config = {"gates": {"trend_filter": {"enabled": True}}}
        qualifier = self._make_qualifier(config)
        alert = {"direction": "bearish", "source": "PWR"}
        result = qualifier.process(
            alert,
            {},
            6100.0,
            level_ticker="MNQ",
            alert_time=self._make_alert_time(),
            trend_ma=6000.0,
        )
        assert "trend_filter" not in (result.skip_reason or "")

    def test_trend_filter_passes_when_disabled(self):
        """Disabled gate never blocks."""
        config = {"gates": {"trend_filter": {"enabled": False}}}
        qualifier = self._make_qualifier(config)
        alert = {"direction": "bearish", "source": "FVGREV"}
        result = qualifier.process(
            alert,
            {},
            6100.0,
            level_ticker="MNQ",
            alert_time=self._make_alert_time(),
            trend_ma=6000.0,
        )
        assert result.action == "trade"

    def test_trend_filter_passes_no_ma_data(self):
        """Missing HTF MA = permissive pass."""
        config = {"gates": {"trend_filter": {"enabled": True}}}
        qualifier = self._make_qualifier(config)
        alert = {"direction": "bearish", "source": "FVGREV"}
        result = qualifier.process(
            alert,
            {},
            6100.0,
            level_ticker="MNQ",
            alert_time=self._make_alert_time(),
            trend_ma=None,
        )
        assert result.action == "trade"

    def test_bb_pctb_trend_passes_non_fvgrev_source(self):
        """Gate skips for non-FVGREV sources even with extreme %B."""
        config = {"gates": {"bb_pctb_trend": {"enabled": True, "lookback_bars": 8}}}
        qualifier = self._make_qualifier(config)
        alert = {"direction": "bearish", "source": "REV"}
        bb_series = self._make_bb_series([0.90] * 8)

        result = qualifier.process(
            alert,
            {},
            6000.0,
            level_ticker="MNQ",
            alert_time=self._make_alert_time(),
            bb_pctb_series=bb_series,
        )

        assert result.action == "trade"

    def test_bb_pctb_trend_passes_when_disabled(self):
        """Gate passes when disabled even with extreme %B."""
        config: dict = {}
        qualifier = self._make_qualifier(config)
        alert = {"direction": "bearish", "source": "FVGREV"}
        bb_series = self._make_bb_series([0.90] * 8)

        result = qualifier.process(
            alert,
            {},
            6000.0,
            level_ticker="MNQ",
            alert_time=self._make_alert_time(),
            bb_pctb_series=bb_series,
        )

        assert result.action == "trade"

    def test_bb_pctb_trend_passes_insufficient_data(self):
        """Gate passes when fewer than lookback_bars available."""
        config = {"gates": {"bb_pctb_trend": {"enabled": True, "lookback_bars": 8}}}
        qualifier = self._make_qualifier(config)
        alert = {"direction": "bearish", "source": "FVGREV"}
        bb_series = self._make_bb_series([0.90] * 5)

        result = qualifier.process(
            alert,
            {},
            6000.0,
            level_ticker="MNQ",
            alert_time=self._make_alert_time(),
            bb_pctb_series=bb_series,
        )

        assert result.action == "trade"

    def test_bb_pctb_trend_passes_no_data(self):
        """Gate passes when bb_pctb_series is None."""
        config = {"gates": {"bb_pctb_trend": {"enabled": True, "lookback_bars": 8}}}
        qualifier = self._make_qualifier(config)
        alert = {"direction": "bearish", "source": "FVGREV"}

        result = qualifier.process(
            alert,
            {},
            6000.0,
            level_ticker="MNQ",
            alert_time=self._make_alert_time(),
            bb_pctb_series=None,
        )

        assert result.action == "trade"

    def test_bb_pctb_trend_custom_threshold(self):
        """Custom threshold (0.70) changes the blocking boundary."""
        config = {
            "gates": {
                "bb_pctb_trend": {
                    "enabled": True,
                    "lookback_bars": 8,
                    "extreme_threshold": 0.70,
                }
            }
        }
        qualifier = self._make_qualifier(config)
        alert = {"direction": "bearish", "source": "FVGREV"}
        # avg %B = 0.75, would pass at 0.80 threshold but blocks at 0.70
        bb_series = self._make_bb_series([0.73, 0.76, 0.74, 0.77, 0.75, 0.74, 0.76, 0.75])

        result = qualifier.process(
            alert,
            {},
            6000.0,
            level_ticker="MNQ",
            alert_time=self._make_alert_time(),
            bb_pctb_series=bb_series,
        )

        assert result.action == "skip"
        assert "bb_pctb_trend" in result.skip_reason


class TestBasicQualification:
    """Basic process() tests without gates."""

    @pytest.fixture
    def qualifier(self):
        tz = PT_TZ
        return TradeAlertQualifier({}, tz)

    def _make_alert_time(self):
        pt_tz = PT_TZ
        return pt_tz.localize(datetime(2026, 1, 6, 8, 0))

    def test_basic_bullish_qualification(self, qualifier):
        """Basic bullish trade with no gates should result in action='trade'."""
        alert = {"direction": "bullish"}

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=self._make_alert_time()
        )

        assert result.action == "trade"

    def test_basic_bearish_qualification(self, qualifier):
        """Basic bearish trade with no gates should result in action='trade'."""
        alert = {"direction": "bearish"}

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=self._make_alert_time()
        )

        assert result.action == "trade"

    def test_qualification_trace_built(self, qualifier, sample_levels):
        """Qualification trace should be built with alert, steps, and result."""
        alert = {"direction": "bullish"}

        result = qualifier.process(
            alert, sample_levels, 6000.0, level_ticker="MES", alert_time=self._make_alert_time()
        )

        assert result.qualification_trace is not None
        assert "alert" in result.qualification_trace
        assert "steps" in result.qualification_trace
        assert "result" in result.qualification_trace

    def test_empty_levels_handled(self, qualifier):
        """Should handle empty levels dict gracefully."""
        alert = {"direction": "bullish"}

        result = qualifier.process(
            alert, {}, 6000.0, level_ticker="MES", alert_time=self._make_alert_time()
        )

        assert result.action == "trade"
        assert result.nearest_support is None
        assert result.nearest_resistance is None

    def test_no_alert_time_uses_now(self, qualifier, sample_levels):
        """Should use current time if alert_time not provided."""
        alert = {"direction": "bullish"}

        # This should not raise - will use datetime.now()
        result = qualifier.process(alert, sample_levels, 6000.0, level_ticker="MES")

        assert result.action in ["trade", "skip"]


class TestFindNearestLevel:
    """Tests for _find_nearest_level method."""

    def test_finds_nearest_support_level(self, qualifier, sample_levels):
        """Should find the nearest support level."""
        result = qualifier._find_nearest_level(6000.0, sample_levels, "support")

        assert result is not None
        # Prior RTH low at 5950 is 50 points away
        # Settlement at 5990 is 10 points away - nearest support
        assert result["name"] == "settlement"
        assert result["distance"] == 10.0

    def test_finds_nearest_resistance_level(self, qualifier, sample_levels):
        """Should find the nearest resistance level."""
        result = qualifier._find_nearest_level(6000.0, sample_levels, "resistance")

        assert result is not None
        # POC at 6010, Prior RTH high at 6050
        # POC is also resistance (in RESISTANCE_LEVELS)
        assert result["name"] in ["poc", "settlement"]  # settlement is both

    def test_returns_none_when_no_levels(self, qualifier):
        """Should return None when no matching levels exist."""
        result = qualifier._find_nearest_level(6000.0, {}, "support")

        assert result is None

    def test_indicates_side_correctly(self, qualifier, sample_levels):
        """Should indicate if level is above or below price."""
        result = qualifier._find_nearest_level(6000.0, sample_levels, "support")

        # Settlement at 5990 is below price
        assert result["side"] == "above"  # Price is above the level

    def test_handles_dict_and_direct_price_formats(self, qualifier):
        """Should handle both dict format and direct price format."""
        levels = {
            "prior_rth_low": 5995.0,  # Direct price
            "settlement": {"price": 5998.0, "display_name": "Settlement"},  # Dict format
        }

        result = qualifier._find_nearest_level(6000.0, levels, "support")

        # Settlement is closest (2 pts vs 5 pts)
        assert result["name"] == "settlement"


# ======================================================================
# Zone Health Tests
# ======================================================================


class TestCalculateZoneHealth:
    """Tests for calculate_zone_health."""

    def setup_method(self):
        self.tz = PT_TZ
        self.zone_created = self.tz.localize(datetime(2026, 1, 5, 9, 0, 0))

    def test_no_bars_inside_zone_full_health(self):
        """Zone with no damaging bars should have health 1.0."""
        # Bar closes outside zone
        bar_closes = [
            (self.tz.localize(datetime(2026, 1, 5, 9, 5, 0)), 6020.0),  # Above zone
            (self.tz.localize(datetime(2026, 1, 5, 9, 10, 0)), 6025.0),  # Above zone
        ]
        health, damage_bars = calculate_zone_health(6010.0, 6000.0, self.zone_created, bar_closes)

        assert health == 1.0
        assert damage_bars == 0

    def test_bars_inside_zone_reduce_health(self):
        """Bars closing inside zone should reduce health."""
        bar_closes = [
            (self.tz.localize(datetime(2026, 1, 5, 9, 5, 0)), 6005.0),  # Inside zone
            (self.tz.localize(datetime(2026, 1, 5, 9, 10, 0)), 6005.0),  # Inside zone
        ]
        health, damage_bars = calculate_zone_health(6010.0, 6000.0, self.zone_created, bar_closes)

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
        shallow_health, _ = calculate_zone_health(6008.0, 6003.0, self.zone_created, bar_closes)
        # Deep zone: 15 pts depth (6000-6015), bar at 6005 is in the zone
        deep_health, _ = calculate_zone_health(6015.0, 6000.0, self.zone_created, bar_closes)

        # Deep zone should retain more health (more starting HP)
        assert deep_health > shallow_health

    def test_bars_before_zone_creation_ignored(self):
        """Bars from before zone creation should not deal damage."""
        bar_closes = [
            (self.tz.localize(datetime(2026, 1, 5, 8, 55, 0)), 6005.0),  # Before zone
        ]
        health, damage_bars = calculate_zone_health(6010.0, 6000.0, self.zone_created, bar_closes)

        assert health == 1.0
        assert damage_bars == 0

    def test_empty_bar_closes(self):
        """No bar data should return full health."""
        health, damage_bars = calculate_zone_health(6010.0, 6000.0, self.zone_created, [])

        assert health == 1.0
        assert damage_bars == 0
